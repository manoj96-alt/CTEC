#!/usr/bin/env bash
# CDD-095 V3 -- DOCKER proof for the read-only database verification
# capability. LOCAL ONLY: a disposable PostgreSQL 17 container on a private
# Docker network. It never connects to any Azure database and never uses an
# Azure credential (the verify image runs with its file evidence sink).
#
# What it proves (labelled DOCKER, never Azure-runtime):
#   V3(1)  SELECT coverage of every table at the real migration head
#   V3(2)  INSERT/UPDATE/DELETE/TRUNCATE/COPY FROM/nextval/CREATE/ALTER/DROP
#          TABLE/CREATE SCHEMA/CREATE FUNCTION/CREATE TEMP TABLE are denied
#          (SQLSTATE 42501), including after SET default_transaction_read_only=off
#   V3(3)  privilege self-attestation passes, and fails when a write grant is injected
#   V3(4)  two runs give an identical fingerprint
#   V3(5)  a single non-key attribute change changes table_hmac and content_fingerprint
#   V3(6)  FK re-parent and parent swap change relationship_digest
#   V3(7a) duplicate-distribution change with unchanged row count changes
#          table_hmac, the no-PK child's fk_hmac and content_fingerprint
#   V3(7b) physical row-order change alone changes none of them
#   V3(8)  partitioned table rows are covered exactly once
#   V3(9)  an unsupported column type fails closed
#   V3(10) another session is counted while its query text is hidden
#   V3(11) no row value appears in any evidence or output
#   V3(12) row-level security on a covered table fails closed
#          (RLS_COVERAGE_UNPROVEN, no fingerprint) and the case cleans up
#   V3(13) F9: REAL evidence from before/after a data change, fed to the
#          lifecycle's persisted Start verification: the mismatch is recorded
#          as an integrity failure and the trusted fingerprint is preserved;
#          equal evidence verifies the data chain
#
# Every resource is named azco-v3-*; the EXIT trap removes exactly those.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../../.." && pwd)"
NET=azco-v3-net
PG=azco-v3-pg
VERIFY_IMAGE=azco-v3-verify:local
BACKEND_IMAGE=azco-v3-backend:local
WORK="$(mktemp -d "${TMPDIR:-/tmp}/azco-v3.XXXXXX")"
EVID="$WORK/evidence"
mkdir -p "$EVID" && chmod 777 "$EVID"
PASSES=0
FAILS=0

cleanup() {
  if [ "${AZCO_V3_KEEP:-0}" = "1" ]; then echo "AZCO_V3_KEEP=1: leaving azco-v3-* resources and $WORK for debugging"; return; fi
  docker rm -fv "$PG" >/dev/null 2>&1 || true
  docker ps -aq --filter "name=^azco-v3-" | xargs -r docker rm -fv >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
  docker image rm -f "$VERIFY_IMAGE" "$BACKEND_IMAGE" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT

ok()   { PASSES=$((PASSES + 1)); echo "[DOCKER PASS] $*"; }
bad()  { FAILS=$((FAILS + 1)); echo "[DOCKER FAIL] $*"; }
check() { if [ "$1" = "true" ]; then ok "$2"; else bad "$2"; fi; }

rand() { openssl rand -hex 24; }
ADMIN_PW=$(rand); APP_PW=$(rand); MIGRATE_PW=$(rand); VERIFY_PW=$(rand)
FP_KEY=$(openssl rand -hex 32)
SENTINEL="AZCO-V3-SENTINEL-$(openssl rand -hex 6)"

psql_as() {  # psql_as <role> <sql...>  (local socket inside the container)
  local role="$1"; shift
  docker exec -i "$PG" psql -X -q -v ON_ERROR_STOP=1 -U "$role" -d ctec "$@"
}

# ---- 1. disposable PostgreSQL 17 + the governed roles -----------------------
docker network create "$NET" >/dev/null
docker run -d --name "$PG" --network "$NET" \
  -e POSTGRES_DB=ctec -e POSTGRES_USER=azco_admin -e POSTGRES_PASSWORD="$ADMIN_PW" \
  postgres:17-alpine >/dev/null
for _ in $(seq 1 60); do docker exec "$PG" pg_isready -U azco_admin -d ctec >/dev/null 2>&1 && break; sleep 1; done
sleep 2
docker cp "$REPO/infra/azure/db-bootstrap/001_create_roles_and_grants.sql" "$PG:/tmp/001.sql"
docker cp "$REPO/infra/azure/db-bootstrap/003_create_verify_role.sql" "$PG:/tmp/003.sql"
psql_as azco_admin -v app_password="$APP_PW" -v migrate_password="$MIGRATE_PW" -f /tmp/001.sql >/dev/null

# ---- 2. real migration head + production seeders, as noetva_migrate --------
docker build -q -t "$BACKEND_IMAGE" "$REPO/backend" >/dev/null
docker run --rm --network "$NET" \
  -e CTEC_DATABASE_URL="postgresql+psycopg://noetva_migrate:${MIGRATE_PW}@${PG}:5432/ctec" \
  --entrypoint /bin/sh "$BACKEND_IMAGE" -c '
set -e
python -m alembic upgrade head >/dev/null
python -c "
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.core.config import get_settings
from app.infrastructure.persistence.ontology_seed import OntologySeeder
from app.infrastructure.persistence.blueprint_seed import BlueprintSeeder
engine = create_engine(get_settings().database_url)
with sessionmaker(engine)() as s:
    OntologySeeder(s).load(); s.commit()
with sessionmaker(engine)() as s:
    BlueprintSeeder(s).load(); s.commit()
"' >/dev/null
psql_as azco_admin -v verify_password="$VERIFY_PW" -f /tmp/003.sql >/dev/null

# ---- 3. disposable test fixtures, owned by noetva_migrate -------------------
psql_as noetva_migrate <<SQL >/dev/null
CREATE TABLE azco_v3_probe (id serial PRIMARY KEY, val text NOT NULL, note text);
INSERT INTO azco_v3_probe (val, note) VALUES ('alpha', '${SENTINEL}'), ('beta', '${SENTINEL}');
CREATE TABLE azco_v3_parent (id int PRIMARY KEY, label text);
INSERT INTO azco_v3_parent VALUES (1, 'p1'), (2, 'p2');
CREATE TABLE azco_v3_child (id int PRIMARY KEY, parent_id int REFERENCES azco_v3_parent(id));
INSERT INTO azco_v3_child VALUES (10, 1), (20, 2);
CREATE TABLE azco_v3_dup (val text, parent_id int REFERENCES azco_v3_parent(id));
INSERT INTO azco_v3_dup VALUES ('a', 1), ('a', 1), ('b', 2);
CREATE TABLE azco_v3_part (id int, region text) PARTITION BY LIST (region);
CREATE TABLE azco_v3_part_east PARTITION OF azco_v3_part FOR VALUES IN ('east');
CREATE TABLE azco_v3_part_west PARTITION OF azco_v3_part FOR VALUES IN ('west');
INSERT INTO azco_v3_part VALUES (1, 'east'), (2, 'east'), (3, 'west'), (4, 'west');
SQL

# ---- 4. verify image + runner ----------------------------------------------
docker build -q -t "$VERIFY_IMAGE" "$HERE" >/dev/null
ENVFILE="$WORK/verify.env"
umask 077
cat > "$ENVFILE" <<ENV
NOETVA_VERIFY_DSN=host=${PG} port=5432 dbname=ctec user=noetva_verify password=${VERIFY_PW} sslmode=disable
NOETVA_VERIFY_FINGERPRINT_KEY=${FP_KEY}
ENV
umask 022
echo 0 > "$WORK/run_counter"
run_verify() {  # run_verify [extra args...]; prints evidence path (runs inside $(...), so the counter lives in a file)
  local n; n=$(( $(cat "$WORK/run_counter") + 1 )); echo "$n" > "$WORK/run_counter"
  local name="run${n}"
  docker run --rm --network "$NET" --env-file "$ENVFILE" -e NOETVA_VERIFY_EXECUTION_NAME="$name" \
    -v "$EVID:/evidence" "$VERIFY_IMAGE" --evidence-sink file:/evidence "$@" >> "$WORK/stdout.log" 2>&1 || true
  echo "$EVID/$name.json"
}
j() {  # j <evidence.json> <python expression over e>
  python3 -I -c 'import json,sys; e=json.load(open(sys.argv[1])); r=eval(sys.argv[2]); print(str(r).lower() if isinstance(r,bool) else r)' "$1" "$2"
}
table_hmac_of() { j "$1" "next(t['tableHmac'] for t in e['tables'] if t['name']=='public.$2')"; }
fk_hmac_of() { j "$1" "next(f['fkHmac'] for f in e['foreignKeys'] if f['childTable']=='public.$2')"; }

# ---- V3(1),(3),(4): coverage, attestation, determinism ----------------------
E1=$(run_verify); E2=$(run_verify)
check "$(j "$E1" "e['status']=='PASS' and e['coverage']['missingSelect']==[] and e['coverage']['tablesCovered']>=131")" \
  "V3(1) baseline PASS with SELECT coverage of all $(j "$E1" "e['coverage']['tablesCovered']") tables (real migration head, unsupported=$(j "$E1" "len(e['unsupportedColumns'])"))"
check "$(j "$E1" "e['privilegeAttestation']['ok']")" "V3(3a) privilege self-attestation passes for noetva_verify"
check "$(j "$E1" "e['contentFingerprint']==json.load(open('$E2'))['contentFingerprint'] and e['schemaFingerprint']==json.load(open('$E2'))['schemaFingerprint']")" \
  "V3(4) two runs give an identical content and schema fingerprint"

# ---- V3(2): negative privilege tests ---------------------------------------
deny() {  # deny <label> <sql>  -- must fail with SQLSTATE 42501 with the read-only GUC OFF
  local out
  out=$(printf 'SET default_transaction_read_only = off;\n%s\n' "$2" | docker exec -i "$PG" psql -X -U noetva_verify -d ctec -v VERBOSITY=sqlstate -c '\set VERBOSITY sqlstate' -f - 2>&1 || true)
  if echo "$out" | grep -q "42501"; then ok "V3(2) denied (42501): $1"; else bad "V3(2) NOT denied: $1"; fi
}
deny "INSERT"                     "INSERT INTO azco_v3_probe (val) VALUES ('x');"
deny "UPDATE"                     "UPDATE azco_v3_probe SET val = 'x';"
deny "DELETE"                     "DELETE FROM azco_v3_probe;"
deny "TRUNCATE"                   "TRUNCATE azco_v3_probe;"
deny "COPY FROM"                  "COPY azco_v3_probe (val) FROM PROGRAM 'echo x';"
deny "nextval"                    "SELECT nextval('azco_v3_probe_id_seq');"
deny "CREATE TABLE"               "CREATE TABLE azco_v3_evil (x int);"
deny "ALTER TABLE"                "ALTER TABLE azco_v3_probe ADD COLUMN evil int;"
deny "DROP TABLE"                 "DROP TABLE azco_v3_probe;"
deny "CREATE SCHEMA"              "CREATE SCHEMA azco_v3_evil;"
deny "CREATE FUNCTION"            "CREATE FUNCTION azco_v3_evil() RETURNS int LANGUAGE sql AS 'SELECT 1';"
deny "CREATE TEMP TABLE"          "CREATE TEMP TABLE azco_v3_tmp (x int);"
# COPY FROM STDIN needs INSERT privilege; checked separately because it reads stdin.
copy_out=$(echo "x" | docker exec -i "$PG" psql -X -U noetva_verify -d ctec -c '\set VERBOSITY sqlstate' -c "SET default_transaction_read_only = off" -c "COPY azco_v3_probe (val) FROM STDIN" 2>&1 || true)
if echo "$copy_out" | grep -q "42501"; then ok "V3(2) denied (42501): COPY FROM STDIN"; else bad "V3(2) NOT denied: COPY FROM STDIN"; fi

# ---- V3(3b): injected write grant is detected -------------------------------
psql_as azco_admin -c "GRANT INSERT ON azco_v3_probe TO noetva_verify" >/dev/null
E=$(run_verify)
check "$(j "$E" "e['status']=='FAIL' and 'PRIVILEGE_ATTESTATION_FAILED' in e['reasons']")" "V3(3b) injected INSERT grant makes attestation FAIL"
psql_as azco_admin -c "REVOKE INSERT ON azco_v3_probe FROM noetva_verify" >/dev/null

# ---- V3(5): non-key attribute change ----------------------------------------
BEFORE=$(run_verify)
psql_as noetva_migrate -c "UPDATE azco_v3_probe SET val = 'alpha-changed' WHERE id = 1" >/dev/null
AFTER=$(run_verify)
check "$( [ "$(table_hmac_of "$BEFORE" azco_v3_probe)" != "$(table_hmac_of "$AFTER" azco_v3_probe)" ] && [ "$(j "$BEFORE" "e['contentFingerprint']")" != "$(j "$AFTER" "e['contentFingerprint']")" ] && echo true || echo false)" \
  "V3(5) non-key attribute change alters table_hmac and content_fingerprint"
check "$(j "$AFTER" "sum(1 for t in e['tables'] if t['tableHmac']!=next(b['tableHmac'] for b in json.load(open('$BEFORE'))['tables'] if b['name']==t['name']))==1")" \
  "V3(5) exactly one table_hmac changed"

# ---- V3(13): F9 -- real evidence through the persisted Start verification -----
f9_record() {  # <trusted-evidence> <observed-evidence>: prints "verdict state trusted-kept observed-recorded verified-op"
  python3 -I -B - "$1" "$2" "$REPO/infra/azure/lifecycle" <<'PY'
import contextlib, io, json, sys
sys.path.insert(0, sys.argv[3])
from datetime import datetime, timezone
import lifecycle_cli as cli
import ownership as own
trusted, observed = (json.load(open(f)) for f in sys.argv[1:3])
row = {"state": "STARTING_VERIFYING_DATA", "etag": 'W/"1"', "operationId": "op1",
       "contentFingerprint": trusted["contentFingerprint"], "schemaFingerprint": trusted["schemaFingerprint"],
       "fingerprintSpecVersion": trusted["specVersion"], "fingerprintVerifyImage": "azco-v3",
       "fingerprintServerVersionNum": str(trusted["runtimeMetadata"]["serverVersionNum"])}
lease = own.acquire(own.Ownership(), operation_id="op1", kind=own.OwnerKind.START, actor="v3", run_id="1", run_attempt="1",
                    now=datetime.now(timezone.utc))
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    cli.main(["record-start-verification", "--environment", "dev", "--current-row-json", json.dumps(row),
              "--ownership-row-json", json.dumps(own.to_entity(lease) | {"etag": "o"}), "--evidence-json", json.dumps(observed),
              "--verify-image", "azco-v3", "--actor", "v3", "--operation-id", "op1", "--fencing-token", "1"])
out = json.loads(buf.getvalue()); e = out["entity"]
print(out["verdict"], e["state"], e["contentFingerprint"] == trusted["contentFingerprint"],
      e.get("integrityObservedContentFingerprint") == observed["contentFingerprint"], e.get("dataVerifiedOperationId"))
PY
}
check "$( [ "$(f9_record "$BEFORE" "$AFTER")" = "DATA_FINGERPRINT_MISMATCH FAILED_START True True None" ] && echo true || echo false)" \
  "V3(13) real changed data -> integrity failure recorded, trusted fingerprint preserved, no verified chain"
check "$( [ "$(f9_record "$AFTER" "$AFTER")" = "PASS STARTING_VERIFYING_DATA True False op1" ] && echo true || echo false)" \
  "V3(13) real unchanged data -> PASS verifies only this operation's data chain"

# ---- V3(6): re-parent and swap ----------------------------------------------
R0=$(run_verify)
psql_as noetva_migrate -c "UPDATE azco_v3_child SET parent_id = 2 WHERE id = 10" >/dev/null
R1=$(run_verify)
psql_as noetva_migrate -c "UPDATE azco_v3_child SET parent_id = CASE id WHEN 10 THEN 2 WHEN 20 THEN 1 END" >/dev/null
R2=$(run_verify)
check "$( [ "$(j "$R0" "e['relationshipDigest']")" != "$(j "$R1" "e['relationshipDigest']")" ] && echo true || echo false)" "V3(6) FK re-parent changes relationship_digest"
check "$( [ "$(j "$R1" "e['relationshipDigest']")" != "$(j "$R2" "e['relationshipDigest']")" ] && [ "$(j "$R0" "e['relationshipDigest']")" != "$(j "$R2" "e['relationshipDigest']")" ] && echo true || echo false)" "V3(6) parent swap changes relationship_digest"

# ---- V3(7a): duplicate distribution {A,A,B} -> {A,B,B}, same row count -----
D0=$(run_verify)
psql_as noetva_migrate -c "DELETE FROM azco_v3_dup WHERE ctid = (SELECT ctid FROM azco_v3_dup WHERE val = 'a' LIMIT 1); INSERT INTO azco_v3_dup VALUES ('b', 2);" >/dev/null
D1=$(run_verify)
check "$(j "$D1" "next(t['rowCount'] for t in e['tables'] if t['name']=='public.azco_v3_dup')==3 and next(t['noPk'] for t in e['tables'] if t['name']=='public.azco_v3_dup')")" "V3(7a) no-PK table row count unchanged (3)"
check "$( [ "$(table_hmac_of "$D0" azco_v3_dup)" != "$(table_hmac_of "$D1" azco_v3_dup)" ] && echo true || echo false)" "V3(7a) duplicate redistribution changes table_hmac"
check "$( [ "$(fk_hmac_of "$D0" azco_v3_dup)" != "$(fk_hmac_of "$D1" azco_v3_dup)" ] && echo true || echo false)" "V3(7a) duplicate redistribution changes no-PK child fk_hmac"
check "$( [ "$(j "$D0" "e['contentFingerprint']")" != "$(j "$D1" "e['contentFingerprint']")" ] && echo true || echo false)" "V3(7a) duplicate redistribution changes content_fingerprint"

# ---- V3(7b): physical row order only ----------------------------------------
psql_as noetva_migrate -c "CREATE TABLE azco_v3_dup_hold AS SELECT * FROM azco_v3_dup; DELETE FROM azco_v3_dup; INSERT INTO azco_v3_dup SELECT * FROM azco_v3_dup_hold ORDER BY val DESC, parent_id DESC; DROP TABLE azco_v3_dup_hold; VACUUM azco_v3_dup;" >/dev/null 2>&1 || \
  psql_as noetva_migrate -c "CREATE TABLE azco_v3_dup_hold AS SELECT * FROM azco_v3_dup; DELETE FROM azco_v3_dup; INSERT INTO azco_v3_dup SELECT * FROM azco_v3_dup_hold ORDER BY val DESC, parent_id DESC; DROP TABLE azco_v3_dup_hold;" >/dev/null
D2=$(run_verify)
check "$( [ "$(table_hmac_of "$D1" azco_v3_dup)" = "$(table_hmac_of "$D2" azco_v3_dup)" ] && [ "$(fk_hmac_of "$D1" azco_v3_dup)" = "$(fk_hmac_of "$D2" azco_v3_dup)" ] && [ "$(j "$D1" "e['contentFingerprint']")" = "$(j "$D2" "e['contentFingerprint']")" ] && echo true || echo false)" \
  "V3(7b) physical row-order change leaves table_hmac, fk_hmac and content_fingerprint unchanged"

# ---- V3(8): partitions covered once -----------------------------------------
check "$(j "$D2" "'public.azco_v3_part' not in [t['name'] for t in e['tables']] and sum(t['rowCount'] for t in e['tables'] if t['name'].startswith('public.azco_v3_part_'))==4")" \
  "V3(8) partitioned table: parent excluded, 4 rows covered exactly once across leaf partitions"

# ---- V3(9): unsupported type fails closed -----------------------------------
psql_as noetva_migrate -c "ALTER TABLE azco_v3_probe ADD COLUMN pt point" >/dev/null
E=$(run_verify)
check "$(j "$E" "e['status']=='FAIL' and 'UNSUPPORTED_TYPE' in e['reasons'] and e['contentFingerprint'] is None")" "V3(9) unsupported column type (point) fails closed with no fingerprint"
psql_as noetva_migrate -c "ALTER TABLE azco_v3_probe DROP COLUMN pt" >/dev/null

# ---- V3(12): row-level security fails closed (F8) ---------------------------
psql_as noetva_migrate -c "ALTER TABLE azco_v3_probe ENABLE ROW LEVEL SECURITY" >/dev/null
E=$(run_verify)
check "$(j "$E" "e['status']=='FAIL' and 'RLS_COVERAGE_UNPROVEN' in e['reasons'] and 'public.azco_v3_probe' in e['rlsEnabledTables']")" \
  "V3(12) RLS-enabled table is detected and the evidence FAILS with RLS_COVERAGE_UNPROVEN"
check "$(j "$E" "e['contentFingerprint'] is None")" "V3(12) no content fingerprint is produced under RLS"
psql_as noetva_migrate -c "ALTER TABLE azco_v3_probe DISABLE ROW LEVEL SECURITY" >/dev/null
E=$(run_verify)
check "$(j "$E" "e['status']=='PASS' and not e['rlsEnabledTables'] and e['contentFingerprint'] is not None")" "V3(12) cleanup: RLS removed, verification PASSES again"

# ---- V3(10): other session counted, query text hidden -----------------------
docker exec -d "$PG" psql -X -U noetva_app -d ctec -c "SELECT pg_sleep(60)"
sleep 3
E=$(run_verify)
check "$(j "$E" "e['otherSessionsCount']>=1 and 'OTHER_SESSIONS_PRESENT' in e['reasons'] and e['status']=='FAIL'")" "V3(10) another session is counted and refuses the evidence"
hidden=$(docker exec "$PG" psql -X -tA -U noetva_verify -d ctec -c "SELECT query FROM pg_stat_activity WHERE usename = 'noetva_app' LIMIT 1")
check "$( [ "$hidden" = "<insufficient privilege>" ] && echo true || echo false)" "V3(10) other session's query text is hidden from noetva_verify"
psql_as azco_admin -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'noetva_app'" >/dev/null

# ---- V3(11): no row value, secret or key in any output ----------------------
leak=false
for needle in "$SENTINEL" "alpha-changed" "$VERIFY_PW" "$FP_KEY" "$MIGRATE_PW"; do
  if grep -rqF -- "$needle" "$EVID" "$WORK/stdout.log"; then leak=true; fi
done
check "$( [ "$leak" = "false" ] && echo true || echo false)" "V3(11) no row value, password or fingerprint key appears in $(ls "$EVID" | wc -l | tr -d ' ') evidence files or stdout"

echo "V3 DOCKER summary: ${PASSES} passed, ${FAILS} failed"
[ "$FAILS" -eq 0 ]
