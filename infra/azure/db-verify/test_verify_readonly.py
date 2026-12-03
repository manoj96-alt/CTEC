"""LOCAL unit tests for the db-verify canonicalization and digest contract
(CDD-095 section 13.3, V0). Pure functions only: no database, no Azure.
Database-backed proof is the V3 Docker harness (docker_verify_proof.sh)."""

import datetime as dt
import hashlib
import itertools
import uuid
from decimal import Decimal

import pytest

from verify_readonly import (
    NULL_TAG,
    ColumnType,
    UnrepresentableValue,
    content_fingerprint,
    encode_value,
    fk_element,
    fk_hmac,
    jsonb_canonical,
    lp,
    numeric_payload,
    relationship_digest,
    row_bytes,
    sorted_digest_list,
    table_hmac,
)

KEY = b"k" * 32
SPEC = "noetva-azco-fingerprint-v1"


def digest(*values: str) -> list[bytes]:
    return [hashlib.sha256(v.encode()).digest() for v in values]


# ---- C-01: canonical digest list keeps multiplicity, ignores order ---------

def test_sorted_digest_list_is_plain_concatenation_of_fixed_width_digests():
    a, b = digest("A", "B")
    encoded = sorted_digest_list([b, a, a])
    assert len(encoded) == 3 * 32
    assert encoded == b"".join(sorted([a, a, b]))


def test_sorted_digest_list_retains_duplicates():
    a, b = digest("A", "B")
    assert sorted_digest_list([a, a, b]) != sorted_digest_list([a, b])


def test_sorted_digest_list_rejects_non_digest_elements():
    with pytest.raises(ValueError):
        sorted_digest_list([b"short"])


# ---- C-03: duplicate distribution with unchanged row count -----------------

def test_duplicate_distribution_change_changes_table_hmac():
    a, b = digest("A", "B")
    before = table_hmac(KEY, SPEC, "public.t", [a, a, b])
    after = table_hmac(KEY, SPEC, "public.t", [a, b, b])
    assert before != after


def test_duplicate_distribution_change_changes_fk_hmac_for_no_pk_child():
    r1, r2 = digest("r1", "r2")
    # No-PK child: identity is 'R' || row_digest, so identical rows give identical elements.
    e1 = fk_element(b"R" + r1, b"fk-p1")
    e2 = fk_element(b"R" + r2, b"fk-p2")
    assert fk_hmac(KEY, "public.child.fk", [e1, e1, e2]) != fk_hmac(KEY, "public.child.fk", [e1, e2, e2])


def test_duplicate_distribution_change_changes_content_fingerprint():
    a, b = digest("A", "B")
    rel = relationship_digest(KEY, []).hex()
    t_before = [{"name": "public.t", "rowCount": 3, "tableHmac": table_hmac(KEY, SPEC, "public.t", [a, a, b]).hex()}]
    t_after = [{"name": "public.t", "rowCount": 3, "tableHmac": table_hmac(KEY, SPEC, "public.t", [a, b, b]).hex()}]
    assert content_fingerprint(KEY, SPEC, "head", rel, t_before) != content_fingerprint(KEY, SPEC, "head", rel, t_after)


def test_row_order_permutation_leaves_all_digests_unchanged():
    rows = digest("A", "A", "B", "C")
    elements = [fk_element(b"R" + r, b"fk") for r in rows]
    t_ref = table_hmac(KEY, SPEC, "public.t", rows)
    f_ref = fk_hmac(KEY, "public.t.fk", elements)
    for perm in itertools.permutations(range(len(rows))):
        assert table_hmac(KEY, SPEC, "public.t", [rows[i] for i in perm]) == t_ref
        assert fk_hmac(KEY, "public.t.fk", [elements[i] for i in perm]) == f_ref
    rel = relationship_digest(KEY, [f_ref]).hex()
    tables = [{"name": "public.t", "rowCount": 4, "tableHmac": t_ref.hex()}, {"name": "public.u", "rowCount": 0, "tableHmac": "00"}]
    assert content_fingerprint(KEY, SPEC, "h", rel, tables) == content_fingerprint(KEY, SPEC, "h", rel, list(reversed(tables)))


# ---- relationship digest: re-parenting and swaps ---------------------------

def test_reparent_and_swap_change_relationship_digest():
    def fk(rows):
        return fk_hmac(KEY, "public.child.fk", [fk_element(b"K" + ident, parent) for ident, parent in rows])

    base = fk([(b"c1", b"p1"), (b"c2", b"p2")])
    reparented = fk([(b"c1", b"p2"), (b"c2", b"p2")])
    swapped = fk([(b"c1", b"p2"), (b"c2", b"p1")])
    assert len({base, reparented, swapped}) == 3
    assert relationship_digest(KEY, [base]) != relationship_digest(KEY, [swapped])


def test_relationship_digest_retains_duplicate_fk_hmacs():
    h1, h2 = digest("fk1", "fk2")
    assert relationship_digest(KEY, [h1, h1, h2]) != relationship_digest(KEY, [h1, h2])


# ---- typed canonicalization ------------------------------------------------

def test_null_is_distinct_from_empty_string():
    text = ColumnType("text")
    assert encode_value(text, None) == NULL_TAG
    assert encode_value(text, "") != NULL_TAG


def test_length_prefix_prevents_field_boundary_ambiguity():
    text = ColumnType("text")
    one = row_bytes([text, text], ["ab", "c"], {})
    two = row_bytes([text, text], ["a", "bc"], {})
    assert one != two
    assert lp("ab") + lp("c") != lp("a") + lp("bc")


def test_numeric_preserves_scale_and_specials():
    assert numeric_payload(Decimal("1.10")) != numeric_payload(Decimal("1.1"))
    assert numeric_payload(Decimal("NaN")) == b"NaN"
    assert numeric_payload(Decimal("Infinity")) == b"+Inf"


def test_float_negative_zero_is_distinct_and_exact():
    f = ColumnType("float")
    assert encode_value(f, 0.0) != encode_value(f, -0.0)
    assert encode_value(f, 0.1) == encode_value(f, float("0.1"))


def test_jsonb_canonical_is_key_order_independent_and_precise():
    assert jsonb_canonical('{"b": 1, "a": [1.10, null]}') == jsonb_canonical('{"a":[1.10,null],"b":1}')
    assert jsonb_canonical('{"x": 1.10}') != jsonb_canonical('{"x": 1.1}')
    assert jsonb_canonical('{"x": 0.1000000000000000055511151231257827}') != jsonb_canonical('{"x": 0.1}')


def test_timestamptz_normalized_to_utc():
    ts = ColumnType("timestamptz")
    a = dt.datetime(2026, 1, 1, 12, 0, tzinfo=dt.timezone.utc)
    b = dt.datetime(2026, 1, 1, 13, 0, tzinfo=dt.timezone(dt.timedelta(hours=1)))
    assert encode_value(ts, a) == encode_value(ts, b)


def test_type_mismatch_fails_closed():
    with pytest.raises(UnrepresentableValue):
        encode_value(ColumnType("int"), "1")
    with pytest.raises(UnrepresentableValue):
        encode_value(ColumnType("timestamp"), dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc))
    with pytest.raises(UnrepresentableValue):
        encode_value(ColumnType("uuid"), "not-a-uuid-object")


def test_arrays_encode_dimensions_and_null_elements():
    arr = ColumnType("array", "int")
    assert encode_value(arr, [1, None], "[1:2]") != encode_value(arr, [1, None], "[0:1]")
    assert encode_value(arr, [1, None], "[1:2]") != encode_value(arr, [None, 1], "[1:2]")


def test_uuid_and_bytes_encoding():
    u = uuid.UUID("12345678-1234-5678-1234-567812345678")
    assert encode_value(ColumnType("uuid"), u).endswith(b"12345678-1234-5678-1234-567812345678")
    assert encode_value(ColumnType("bytea"), b"\x00\x01") != encode_value(ColumnType("bytea"), b"\x00\x01\x00")


def test_hmac_depends_on_key():
    a, = digest("A")
    assert table_hmac(KEY, SPEC, "public.t", [a]) != table_hmac(b"z" * 32, SPEC, "public.t", [a])
