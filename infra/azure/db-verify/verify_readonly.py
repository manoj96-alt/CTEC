"""Noetva db-verify: read-only PostgreSQL integrity evidence (CDD-095 section 13).

Runs as the dedicated `noetva_verify` role inside the environment's VNet
(a Container Apps Job in Azure, a disposable container in the V3 Docker
proof). It emits ONLY HMACs, counts and non-sensitive metadata -- never a
row value, column value, query text, credential or DSN.

Contract (frozen, CDD-095 section 13.3 as corrected by commit 5c30bad):

* Coverage: every `relkind='r'` relation in schema `public` (partitions
  included), read with `FROM ONLY` so every row is read exactly once.
* Canonicalization is client-side and typed (independent of server text
  formatting): each field is `type_tag || u64be(len) || payload`, SQL NULL is
  a distinct tag with no payload.
* `sorted(...)` is a bytewise-ascending list of raw 32-byte digests with ONE
  ELEMENT PER INPUT ITEM INCLUDING DUPLICATES, encoded as the plain
  concatenation of the fixed-width digests. Deduplication and set semantics
  are prohibited; physical row order never affects any digest.
* One SERIALIZABLE READ ONLY DEFERRABLE snapshot for every table.

Credential confinement (section 13.5 E5): the database is reached only via
the DSN delivered in NOETVA_VERIFY_DSN. The only Azure token this program
ever requests is a storage-audience token for the explicitly pinned
id-dbverify client ID, used solely to create the evidence blob.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import hmac
import json
import os
import platform
import struct
import sys
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

SPEC_PATH_DEFAULT = Path(__file__).with_name("verify_spec_v1.json")
MIN_KEY_BYTES = 32

# ---- canonical byte encoding (pure; unit-tested without a database) ------

NULL_TAG = b"0"


def u64be(value: int) -> bytes:
    return struct.pack(">Q", value)


def lp(value: str | bytes) -> bytes:
    """Length-prefixed string: u32be(len(utf8)) || utf8."""
    raw = value.encode("utf-8") if isinstance(value, str) else value
    return struct.pack(">I", len(raw)) + raw


def encode_field(tag: bytes, payload: bytes) -> bytes:
    if len(tag) != 1:
        raise ValueError("type tags are exactly one byte")
    return tag + u64be(len(payload)) + payload


def numeric_payload(value: Decimal) -> bytes:
    """Preserves scale: Decimal('1.10') and Decimal('1.1') are distinct."""
    if value.is_nan():
        return b"NaN"
    if value.is_infinite():
        return b"+Inf" if value > 0 else b"-Inf"
    sign, digits, exponent = value.as_tuple()
    return f"{sign}:{''.join(str(d) for d in digits)}:{exponent}".encode()


def float_payload(value: float) -> bytes:
    return value.hex().encode()


def jsonb_canonical(text: str) -> bytes:
    """Deterministic JSON: sorted keys, minimal separators, numbers via the
    numeric rule (parsed as Decimal so no float rounding is ever introduced)."""
    parsed = json.loads(text, parse_float=Decimal, parse_int=Decimal)

    def enc(node: Any) -> str:
        if node is None:
            return "null"
        if node is True:
            return "true"
        if node is False:
            return "false"
        if isinstance(node, Decimal):
            return "N" + numeric_payload(node).decode()
        if isinstance(node, str):
            return json.dumps(node, ensure_ascii=False)
        if isinstance(node, list):
            return "[" + ",".join(enc(v) for v in node) + "]"
        if isinstance(node, dict):
            return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + enc(node[k]) for k in sorted(node)) + "}"
        raise TypeError(f"unexpected JSON node type {type(node).__name__}")

    return enc(parsed).encode("utf-8")


@dataclass(frozen=True)
class ColumnType:
    kind: str  # one of KIND_TAGS, or "array"
    element_kind: str | None = None


KIND_TAGS = {
    "int": b"i", "numeric": b"n", "float": b"f", "bool": b"b", "text": b"s", "uuid": b"u",
    "date": b"d", "time": b"t", "timetz": b"T", "timestamp": b"p", "timestamptz": b"P",
    "interval": b"v", "bytea": b"x", "json": b"j", "jsonb": b"J", "enum": b"e",
}

BASE_TYPE_KINDS = {
    "int2": "int", "int4": "int", "int8": "int", "numeric": "numeric", "float4": "float", "float8": "float",
    "bool": "bool", "text": "text", "varchar": "text", "bpchar": "text", "name": "text", "uuid": "uuid",
    "date": "date", "time": "time", "timetz": "timetz", "timestamp": "timestamp", "timestamptz": "timestamptz",
    "interval": "interval", "bytea": "bytea", "json": "json", "jsonb": "jsonb",
}


class UnrepresentableValue(Exception):
    pass


def scalar_payload(kind: str, value: Any) -> bytes:
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise UnrepresentableValue("int column did not load as int")
        return str(value).encode()
    if kind == "numeric":
        if not isinstance(value, Decimal):
            raise UnrepresentableValue("numeric column did not load as Decimal")
        return numeric_payload(value)
    if kind == "float":
        if not isinstance(value, float):
            raise UnrepresentableValue("float column did not load as float")
        return float_payload(value)
    if kind == "bool":
        if not isinstance(value, bool):
            raise UnrepresentableValue("bool column did not load as bool")
        return b"t" if value else b"f"
    if kind in ("text", "enum", "interval", "json"):
        if not isinstance(value, str):
            raise UnrepresentableValue(f"{kind} column did not load as text")
        return value.encode("utf-8")
    if kind == "jsonb":
        if not isinstance(value, str):
            raise UnrepresentableValue("jsonb column did not load as text")
        return jsonb_canonical(value)
    if kind == "uuid":
        if not isinstance(value, uuid.UUID):
            raise UnrepresentableValue("uuid column did not load as UUID")
        return str(value).lower().encode()
    if kind == "date":
        if not isinstance(value, dt.date) or isinstance(value, dt.datetime):
            raise UnrepresentableValue("date column did not load as date")
        return value.isoformat().encode()
    if kind in ("time", "timetz"):
        if not isinstance(value, dt.time):
            raise UnrepresentableValue("time column did not load as time")
        return value.isoformat(timespec="microseconds").encode()
    if kind == "timestamp":
        if not isinstance(value, dt.datetime) or value.tzinfo is not None:
            raise UnrepresentableValue("timestamp column did not load as naive datetime")
        return value.isoformat(timespec="microseconds").encode()
    if kind == "timestamptz":
        if not isinstance(value, dt.datetime) or value.tzinfo is None:
            raise UnrepresentableValue("timestamptz column did not load as aware datetime")
        return value.astimezone(dt.timezone.utc).isoformat(timespec="microseconds").encode()
    if kind == "bytea":
        if not isinstance(value, (bytes, bytearray, memoryview)):
            raise UnrepresentableValue("bytea column did not load as bytes")
        return bytes(value)
    raise UnrepresentableValue(f"unsupported kind {kind}")


def encode_value(column_type: ColumnType, value: Any, array_dims: str | None = None) -> bytes:
    if value is None:
        return NULL_TAG
    if column_type.kind == "array":
        assert column_type.element_kind is not None

        def enc_elems(node: Any) -> bytes:
            if isinstance(node, list):
                return b"[" + u64be(len(node)) + b"".join(enc_elems(v) for v in node) + b"]"
            if node is None:
                return NULL_TAG
            return encode_field(KIND_TAGS[column_type.element_kind], scalar_payload(column_type.element_kind, node))

        if not isinstance(value, list):
            raise UnrepresentableValue("array column did not load as list")
        return encode_field(b"a", lp(array_dims or "") + lp(column_type.element_kind) + enc_elems(value))
    return encode_field(KIND_TAGS[column_type.kind], scalar_payload(column_type.kind, value))


def row_bytes(column_types: list[ColumnType], values: Iterable[Any], array_dims: dict[int, str | None]) -> bytes:
    return b"".join(encode_value(ct, v, array_dims.get(i)) for i, (ct, v) in enumerate(zip(column_types, values, strict=True)))


def sorted_digest_list(digests: Iterable[bytes]) -> bytes:
    """CDD-095 section 13.3 `sorted(...)`: one element per item INCLUDING
    duplicates, bytewise ascending, plain concatenation of raw 32-byte digests."""
    items = list(digests)
    for d in items:
        if len(d) != 32:
            raise ValueError("sorted(...) elements must be raw 32-byte digests")
    return b"".join(sorted(items))


def hmac_sha256(key: bytes, message: bytes) -> bytes:
    return hmac.new(key, message, hashlib.sha256).digest()


def table_hmac(key: bytes, spec_version: str, qualified_table: str, row_digests: list[bytes]) -> bytes:
    return hmac_sha256(key, lp(spec_version) + lp(qualified_table) + u64be(len(row_digests)) + sorted_digest_list(row_digests))


def fk_element(child_identity: bytes, fk_value_tuple: bytes) -> bytes:
    return hashlib.sha256(lp(child_identity) + lp(fk_value_tuple)).digest()


def fk_hmac(key: bytes, constraint_id: str, elements: list[bytes]) -> bytes:
    return hmac_sha256(key, lp(constraint_id) + sorted_digest_list(elements))


def relationship_digest(key: bytes, fk_hmacs: list[bytes]) -> bytes:
    return hmac_sha256(key, sorted_digest_list(fk_hmacs))


def canonical_json(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def content_fingerprint(key: bytes, spec_version: str, alembic_head: str | None, rel_digest_hex: str, tables: list[dict]) -> str:
    body = {
        "specVersion": spec_version,
        "alembicHead": alembic_head,
        "relationshipDigest": rel_digest_hex,
        "tables": sorted(({"name": t["name"], "rowCount": t["rowCount"], "tableHmac": t["tableHmac"]} for t in tables), key=lambda t: t["name"].encode()),
    }
    return hmac_sha256(key, canonical_json(body)).hex()


# ---- database side --------------------------------------------------------

SESSION_SETTINGS = (
    "SET TimeZone = 'UTC'",
    "SET DateStyle = 'ISO, YMD'",
    "SET IntervalStyle = 'iso_8601'",
    "SET extra_float_digits = 3",
    "SET bytea_output = 'hex'",
    "SET client_encoding = 'UTF8'",
    "SET standard_conforming_strings = on",
)


@dataclass
class TableInfo:
    oid: int
    schema: str
    name: str
    columns: list[tuple[int, str, ColumnType | None, str]] = field(default_factory=list)  # (attnum, name, type, typname)
    pk_attnums: list[int] = field(default_factory=list)
    fks: list[tuple[str, list[int]]] = field(default_factory=list)  # (constraint name, conkey attnums)
    rls: bool = False
    force_rls: bool = False
    has_select: bool = False

    @property
    def qualified(self) -> str:
        return f"{self.schema}.{self.name}"


def _resolve_type(row: dict) -> tuple[ColumnType | None, str]:
    """Returns (ColumnType or None when unsupported, display type name)."""
    typtype, typname, base_typname, elem_typname, elem_typtype = (
        row["typtype"], row["typname"], row["base_typname"], row["elem_typname"], row["elem_typtype"])
    if typtype == "d":
        typname, typtype = base_typname, "b"
    if typtype == "e":
        return ColumnType("enum"), typname
    if elem_typname is not None and row["typcategory"] == "A":
        if elem_typtype == "e":
            return ColumnType("array", "enum"), typname
        kind = BASE_TYPE_KINDS.get(elem_typname)
        if kind in (None, "json", "jsonb", "interval"):
            return None, typname
        return ColumnType("array", kind), typname
    kind = BASE_TYPE_KINDS.get(typname)
    return (ColumnType(kind) if kind else None), typname


def load_inventory(cur, schema: str) -> tuple[list[TableInfo], dict]:
    cur.execute(
        """
        SELECT c.oid, c.relname, c.relrowsecurity, c.relforcerowsecurity,
               has_table_privilege(c.oid, 'SELECT') AS has_select
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relkind = 'r'
        """,
        (schema,),
    )
    tables = {r["oid"]: TableInfo(r["oid"], schema, r["relname"], rls=r["relrowsecurity"], force_rls=r["relforcerowsecurity"], has_select=r["has_select"]) for r in cur.fetchall()}
    if tables:
        cur.execute(
            """
            SELECT a.attrelid, a.attnum, a.attname, t.typtype, t.typname, t.typcategory,
                   bt.typname AS base_typname, et.typname AS elem_typname, et.typtype AS elem_typtype
            FROM pg_attribute a
            JOIN pg_type t ON t.oid = a.atttypid
            LEFT JOIN pg_type bt ON bt.oid = t.typbasetype
            LEFT JOIN pg_type et ON et.oid = t.typelem AND t.typcategory = 'A'
            WHERE a.attrelid = ANY(%s::oid[]) AND a.attnum > 0 AND NOT a.attisdropped
            ORDER BY a.attrelid, a.attnum
            """,
            (list(tables),),
        )
        for r in cur.fetchall():
            ct, display = _resolve_type(r)
            tables[r["attrelid"]].columns.append((r["attnum"], r["attname"], ct, display))
        cur.execute("SELECT indrelid, indkey::int2[] AS keys FROM pg_index WHERE indisprimary AND indrelid = ANY(%s::oid[])", (list(tables),))
        for r in cur.fetchall():
            tables[r["indrelid"]].pk_attnums = list(r["keys"])
        cur.execute("SELECT conrelid, conname, conkey FROM pg_constraint WHERE contype = 'f' AND conrelid = ANY(%s::oid[])", (list(tables),))
        for r in cur.fetchall():
            tables[r["conrelid"]].fks.append((r["conname"], list(r["conkey"])))
    schema_doc = load_schema_document(cur, schema)
    return sorted(tables.values(), key=lambda t: t.qualified.encode()), schema_doc


def load_schema_document(cur, schema: str) -> dict:
    cur.execute(
        """SELECT table_name, column_name, ordinal_position, data_type, udt_name, is_nullable, column_default
           FROM information_schema.columns WHERE table_schema = %s""",
        (schema,),
    )
    columns = sorted((list(map(lambda v: None if v is None else str(v), r.values())) for r in cur.fetchall()), key=lambda r: json.dumps(r).encode())
    cur.execute(
        """SELECT c.relname, con.conname, con.contype, pg_get_constraintdef(con.oid) AS def
           FROM pg_constraint con JOIN pg_class c ON c.oid = con.conrelid JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = %s""",
        (schema,),
    )
    constraints = sorted(([r["relname"], r["conname"], r["contype"], r["def"]] for r in cur.fetchall()), key=lambda r: json.dumps(r).encode())
    cur.execute(
        """SELECT child.relname AS child, parent.relname AS parent
           FROM pg_inherits i JOIN pg_class child ON child.oid = i.inhrelid JOIN pg_class parent ON parent.oid = i.inhparent
           JOIN pg_namespace n ON n.oid = parent.relnamespace WHERE n.nspname = %s""",
        (schema,),
    )
    partitions = sorted(([r["child"], r["parent"]] for r in cur.fetchall()), key=lambda r: json.dumps(r).encode())
    cur.execute(
        """SELECT c.relname, c.relkind, c.relrowsecurity, c.relforcerowsecurity FROM pg_class c
           JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s AND c.relkind IN ('r','p')""",
        (schema,),
    )
    relations = sorted(([r["relname"], r["relkind"], r["relrowsecurity"], r["relforcerowsecurity"]] for r in cur.fetchall()), key=lambda r: json.dumps(r).encode())
    return {"columns": columns, "constraints": constraints, "partitions": partitions, "relations": relations}


def attest_privileges(cur, schema: str) -> list[str]:
    """F-01 privilege self-attestation. Every returned string is a violation."""
    violations: list[str] = []
    cur.execute("SELECT rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls, rolinherit FROM pg_roles WHERE rolname = current_user")
    r = cur.fetchone()
    for attr in ("rolsuper", "rolcreaterole", "rolcreatedb", "rolreplication", "rolbypassrls"):
        if r[attr]:
            violations.append(f"role attribute {attr} is set")
    cur.execute("SELECT count(*) AS n FROM pg_auth_members WHERE member = (SELECT oid FROM pg_roles WHERE rolname = current_user)")
    if cur.fetchone()["n"]:
        violations.append("role has memberships (must have none)")
    cur.execute(
        """SELECT c.relname, p.priv FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           CROSS JOIN unnest(ARRAY['INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) AS p(priv)
           WHERE n.nspname = %s AND c.relkind IN ('r','p','v','m','f') AND has_table_privilege(c.oid, p.priv)""",
        (schema,),
    )
    for row in cur.fetchall():
        violations.append(f"write privilege {row['priv']} on {row['relname']}")
    cur.execute(
        """SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = %s AND c.relkind = 'S' AND (has_sequence_privilege(c.oid, 'USAGE') OR has_sequence_privilege(c.oid, 'UPDATE'))""",
        (schema,),
    )
    for row in cur.fetchall():
        violations.append(f"sequence privilege on {row['relname']}")
    cur.execute("SELECT has_schema_privilege(%s, 'CREATE') AS sc, has_database_privilege(current_database(), 'CREATE') AS dc, has_database_privilege(current_database(), 'TEMP') AS tc", (schema,))
    r = cur.fetchone()
    if r["sc"]:
        violations.append(f"CREATE on schema {schema}")
    if r["dc"]:
        violations.append("CREATE on database")
    if r["tc"]:
        violations.append("TEMP on database")
    cur.execute(
        """SELECT p.proname, n.nspname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
           WHERE p.prosecdef AND n.nspname NOT IN ('pg_catalog','information_schema') AND has_function_privilege(p.oid, 'EXECUTE')"""
    )
    for row in cur.fetchall():
        violations.append(f"executable SECURITY DEFINER function {row['nspname']}.{row['proname']}")
    cur.execute(
        """SELECT count(*) AS n FROM pg_class WHERE relowner = (SELECT oid FROM pg_roles WHERE rolname = current_user)"""
    )
    if cur.fetchone()["n"]:
        violations.append("role owns relations")
    return violations


def other_sessions(cur, allowlist: list[str]) -> tuple[int, list[str]]:
    """F-01: counts other sessions without needing query texts. Without
    pg_read_all_stats, PostgreSQL hides another role's session details:
    `query` reads '<insufficient privilege>' and `state`/`backend_type` are
    NULL (proven by the V3 Docker proof). Only datname, usename and pid stay
    visible, so a session is counted when it is in this database, has a role
    (role-less background workers such as autovacuum are excluded) and its
    backend_type is either hidden or 'client backend'."""
    cur.execute(
        """SELECT usename FROM pg_stat_activity
           WHERE datname = current_database() AND pid <> pg_backend_pid() AND usename IS NOT NULL
             AND (backend_type IS NULL OR backend_type = 'client backend')"""
    )
    users = [r["usename"] for r in cur.fetchall()]
    counted = [u for u in users if u not in allowlist]
    return len(counted), sorted(set(counted))


def scan_table(conn, key: bytes, spec_version: str, info: TableInfo, ceiling: int) -> tuple[dict, list[dict]]:
    from psycopg import sql
    from psycopg.rows import tuple_row

    types = [c[2] for c in info.columns]
    select_items = [sql.Identifier(c[1]) for c in info.columns]
    array_positions = [i for i, c in enumerate(info.columns) if c[2] is not None and c[2].kind == "array"]
    for i in array_positions:
        select_items.append(sql.SQL("array_dims({})").format(sql.Identifier(info.columns[i][1])))
    query = sql.SQL("SELECT {} FROM ONLY {}.{}").format(sql.SQL(", ").join(select_items), sql.Identifier(info.schema), sql.Identifier(info.name))
    attnum_index = {c[0]: i for i, c in enumerate(info.columns)}
    pk_idx = [attnum_index[a] for a in info.pk_attnums]
    fk_idx = [(name, [attnum_index[a] for a in conkey]) for name, conkey in info.fks]
    row_digests: list[bytes] = []
    fk_elements: dict[str, list[bytes]] = {name: [] for name, _ in fk_idx}
    n_cols = len(info.columns)
    with conn.cursor(name=f"azco_scan_{info.oid}", row_factory=tuple_row) as cur:
        cur.itersize = 2000
        cur.execute(query)
        for raw in cur:
            values = raw[:n_cols]
            dims = {pos: raw[n_cols + k] for k, pos in enumerate(array_positions)}
            encoded = [encode_value(types[i], values[i], dims.get(i)) for i in range(n_cols)]
            rdigest = hashlib.sha256(b"".join(encoded)).digest()
            row_digests.append(rdigest)
            if len(row_digests) > ceiling:
                raise RowCeilingExceeded(info.qualified)
            identity = (b"K" + b"".join(encoded[i] for i in pk_idx)) if pk_idx else (b"R" + rdigest)
            for name, cols in fk_idx:
                fk_elements[name].append(fk_element(identity, b"".join(encoded[i] for i in cols)))
    table_entry = {
        "name": info.qualified,
        "rowCount": len(row_digests),
        "tableHmac": table_hmac(key, spec_version, info.qualified, row_digests).hex(),
        "noPk": not pk_idx,
    }
    fks = [{"constraint": f"{info.qualified}.{name}", "childTable": info.qualified, "fkHmac": fk_hmac(key, f"{info.qualified}.{name}", elements).hex()} for name, elements in fk_elements.items()]
    return table_entry, fks


class RowCeilingExceeded(Exception):
    pass


def run_verification(dsn: str, key: bytes, spec: dict, *, require_no_sessions: bool, require_critical_nonempty: bool) -> dict:
    import psycopg
    from psycopg.rows import dict_row
    from psycopg.types.string import TextLoader

    reasons: list[str] = []
    schema = spec["schema"]
    spec_version = spec["specVersion"]
    evidence: dict[str, Any] = {"specVersion": spec_version, "startedAt": _utcnow()}
    with psycopg.connect(dsn, autocommit=False, row_factory=dict_row) as conn:
        # json/jsonb/interval are read as text and canonicalized here, never via
        # psycopg's float-producing JSON loader.
        for typ in ("json", "jsonb", "interval"):
            conn.adapters.register_loader(typ, TextLoader)
        conn.isolation_level = psycopg.IsolationLevel.SERIALIZABLE
        conn.read_only = True
        conn.deferrable = True
        with conn.cursor() as cur:
            for stmt in SESSION_SETTINGS:
                cur.execute(stmt)
            cur.execute("SELECT current_setting('server_version_num') AS v")
            server_version_num = cur.fetchone()["v"]
            cur.execute("SELECT extname, extversion FROM pg_extension ORDER BY extname")
            extensions = {r["extname"]: r["extversion"] for r in cur.fetchall()}
            violations = attest_privileges(cur, schema)
            sessions, session_users = other_sessions(cur, spec.get("platformSessionUserAllowlist", []))
            tables, schema_doc = load_inventory(cur, schema)
        evidence["runtimeMetadata"] = {
            "serverVersionNum": server_version_num,
            "extensions": extensions,
            "psycopgVersion": psycopg.__version__,
            "pythonVersion": platform.python_version(),
        }
        evidence["privilegeAttestation"] = {"ok": not violations, "violations": violations}
        if violations:
            reasons.append("PRIVILEGE_ATTESTATION_FAILED")
        evidence["otherSessionsCount"] = sessions
        evidence["otherSessionUsers"] = session_users
        if sessions and require_no_sessions:
            reasons.append("OTHER_SESSIONS_PRESENT")
        missing_select = [t.qualified for t in tables if not t.has_select]
        rls = [t.qualified for t in tables if t.rls or t.force_rls]
        unsupported = [f"{t.qualified}.{c[1]}:{c[3]}" for t in tables for c in t.columns if c[2] is None]
        evidence["coverage"] = {"tablesCovered": len(tables), "missingSelect": missing_select}
        evidence["rlsEnabledTables"] = rls
        evidence["unsupportedColumns"] = unsupported
        if missing_select:
            reasons.append("COVERAGE_PRIVILEGE_MISSING")
        if rls:
            reasons.append("RLS_COVERAGE_UNPROVEN")
        if unsupported:
            reasons.append("UNSUPPORTED_TYPE")
        names = {t.name for t in tables}
        critical_missing = [n for n in spec["criticalTables"] if n not in names]
        evidence["schemaFingerprint"] = hmac_sha256(key, canonical_json(schema_doc)).hex()
        table_entries: list[dict] = []
        fk_entries: list[dict] = []
        if not (missing_select or unsupported or rls):
            try:
                for info in tables:
                    entry, fks = scan_table(conn, key, spec_version, info, spec["rowCeilingPerTable"])
                    table_entries.append(entry)
                    fk_entries.extend(fks)
            except RowCeilingExceeded as exc:
                reasons.append(f"TABLE_TOO_LARGE_FOR_SPEC_V1:{exc}")
            except UnrepresentableValue as exc:
                reasons.append(f"UNREPRESENTABLE_VALUE:{exc}")
            except psycopg.DataError as exc:
                reasons.append(f"UNREPRESENTABLE_VALUE:{type(exc).__name__}")
        alembic_head = None
        if "alembic_version" in names:
            with conn.cursor() as cur:
                cur.execute("SELECT version_num FROM public.alembic_version")
                heads = sorted(r["version_num"] for r in cur.fetchall())
                alembic_head = ",".join(heads) if heads else None
        if alembic_head is None:
            reasons.append("ALEMBIC_HEAD_MISSING")
        conn.rollback()
    empty_critical = [n for n in spec["criticalTables"] if any(e["name"] == f"{schema}.{n}" and e["rowCount"] == 0 for e in table_entries)]
    evidence["criticalSet"] = {"missing": critical_missing, "empty": empty_critical, "nonEmptyRequired": require_critical_nonempty}
    if critical_missing:
        reasons.append("CRITICAL_TABLE_MISSING")
    if require_critical_nonempty and empty_critical:
        reasons.append("CRITICAL_TABLE_EMPTY")
    evidence["alembicHead"] = alembic_head
    evidence["tables"] = table_entries
    evidence["foreignKeys"] = sorted(fk_entries, key=lambda f: f["constraint"].encode())
    if table_entries and not any(r.startswith(("TABLE_TOO_LARGE", "UNREPRESENTABLE")) for r in reasons):
        rel = relationship_digest(key, [bytes.fromhex(f["fkHmac"]) for f in fk_entries]).hex()
        evidence["relationshipDigest"] = rel
        evidence["contentFingerprint"] = content_fingerprint(key, spec_version, alembic_head, rel, table_entries)
    else:
        evidence["relationshipDigest"] = None
        evidence["contentFingerprint"] = None
    evidence["status"] = "PASS" if not reasons and evidence["contentFingerprint"] else "FAIL"
    evidence["reasons"] = reasons
    evidence["finishedAt"] = _utcnow()
    return evidence


def _utcnow() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def write_evidence(evidence: dict, sink: str, name: str) -> None:
    payload = json.dumps(evidence, indent=2, sort_keys=True).encode("utf-8")
    if sink.startswith("file:"):
        target = Path(sink[len("file:"):]) / f"{name}.json"
        with open(target, "xb") as fh:  # create-only, mirroring the blob sink
            fh.write(payload)
        return
    if sink == "blob":
        # The ONLY Azure token this program requests (CDD-095 13.5 E5).
        from azure.identity import ManagedIdentityCredential
        from azure.storage.blob import BlobClient

        credential = ManagedIdentityCredential(client_id=_required_env("NOETVA_VERIFY_IDENTITY_CLIENT_ID"))
        blob = BlobClient(
            account_url=_required_env("NOETVA_VERIFY_EVIDENCE_ACCOUNT_URL"),
            container_name=_required_env("NOETVA_VERIFY_EVIDENCE_CONTAINER"),
            blob_name=f"{name}.json",
            credential=credential,
        )
        blob.upload_blob(payload, overwrite=False)
        return
    raise ValueError("unknown evidence sink")


def _required_env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise SystemExit(f"db-verify: required environment variable {name} is not set")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="verify_readonly")
    parser.add_argument("--spec", default=str(SPEC_PATH_DEFAULT))
    parser.add_argument("--evidence-sink", required=True, help="'blob' (Azure) or 'file:<dir>' (local/Docker proof only)")
    parser.add_argument("--allow-other-sessions", action="store_true", help="BASELINE/diagnostic use only; Stop/Start/Resume never pass this")
    parser.add_argument("--require-critical-nonempty", action="store_true")
    args = parser.parse_args(argv)

    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    key = _required_env("NOETVA_VERIFY_FINGERPRINT_KEY").encode("utf-8")
    if len(key) < MIN_KEY_BYTES:
        raise SystemExit("db-verify: fingerprint key shorter than 32 bytes")
    dsn = _required_env("NOETVA_VERIFY_DSN")
    # Container Apps injects the execution name; the executor binds it to the
    # lifecycle operation (no per-execution override is ever passed).
    execution = os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME") or _required_env("NOETVA_VERIFY_EXECUTION_NAME")
    try:
        evidence = run_verification(dsn, key, spec, require_no_sessions=not args.allow_other_sessions, require_critical_nonempty=args.require_critical_nonempty)
    except Exception as exc:  # never echo exception text: it could carry DSN fragments
        evidence = {"specVersion": spec["specVersion"], "status": "FAIL", "reasons": [f"VERIFY_ERROR:{type(exc).__name__}"], "finishedAt": _utcnow()}
    evidence["executionName"] = execution
    write_evidence(evidence, args.evidence_sink, execution)
    prefix = (evidence.get("contentFingerprint") or "")[:8]
    print(json.dumps({"executionName": execution, "contentFingerprintPrefix8": prefix, "status": evidence["status"]}))
    return 0 if evidence["status"] == "PASS" else 2


if __name__ == "__main__":
    sys.exit(main())
