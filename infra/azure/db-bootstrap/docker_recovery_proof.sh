#!/usr/bin/env bash
# CDD-097 §9.5 (G4P-SRC) -- DOCKER recovery proof for the database role/grant
# bootstrap. LOCAL ONLY: a disposable PostgreSQL 17 container (TLS on, with a
# throwaway self-signed certificate) on a temporary Docker network. It never
# connects to any Azure database, never uses an Azure credential, and never
# runs an Azure job. Every password is random, generated here, held only in
# 0600 files inside a 0700 temp directory, and never printed.
#
# It runs the REAL, unmodified repository bootstrap: the image built from
# infra/azure/db-bootstrap/Dockerfile, whose entrypoint is
# infra/azure/scripts/run_db_bootstrap.sh applying
# 001_create_roles_and_grants.sql (PGSSLMODE=require, as in Azure).
#
# What it proves (labelled DOCKER, never Azure-runtime):
#   G4P(1)  fresh run: noetva_app / noetva_migrate exist with the declared
#           attributes; 002_validate_role_privileges.sql passes as noetva_app
#   G4P(2)  idempotency: a second identical run gives a byte-identical
#           snapshot of role attributes, table/usage grants, database/schema/
#           relation/default ACLs and the object list (no new objects)
#   G4P(3)  data preservation: the per-table content hash (ordered, all
#           columns) is identical before and after EVERY run, failed or not
#   G4P(4)  noetva_verify (003) attributes and grants are unchanged
#   G4P(R)  role and grant restoration: a dropped noetva_app role and revoked
#           migrate grants are restored by one run to the (2) snapshot
#   G4P(5a) interrupted run: the bootstrap container is killed while blocked
#           mid-script; a re-run with the same values converges to (2)
#   G4P(5b) induced statement failure (lock timeout mid-script); a re-run
#           with the same values converges to (2)
#   G4P(6)  roll-forward: a wrong app password makes noetva_app login (and the
#           synthetic application DSN) fail; a re-run with the correct value
#           restores it; data and privileges unchanged
#   G4P(N)  negative authorization: missing input, a non-admin authority and a
#           wrong admin password are each refused and change nothing
#   G4P(W)  recovery-window compatibility (§9.3): with the application role
#           broken, noetva_verify still logs in and the real db-verify image
#           still returns PASS with the trusted fingerprints
#   G4P(7)  no test password, DSN or row value appears in any captured output
#   G4P(8)  cleanup: containers, network, images and temp directory removed;
#           no azco container remains
#
# Every resource is named azco-g4p-*; the EXIT trap removes exactly those.
# Set AZCO_G4P_KEEP=1 to keep them for debugging (the temp dir then holds
# the test passwords: delete it yourself).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../../.." && pwd)"
AZ="$REPO/infra/azure"
NET=azco-g4p-net
PG=azco-g4p-pg
BOOT_IMAGE=azco-g4p-bootstrap:local
BACKEND_IMAGE=azco-g4p-backend:local
VERIFY_IMAGE=azco-g4p-verify:local
CLIENT_IMAGE=postgres:17-alpine

umask 077
WORK="$(mktemp -d "${TMPDIR:-/tmp}/azco-g4p.XXXXXX")"
chmod 700 "$WORK"
LOGS="$WORK/logs"; ENV="$WORK/env"; SNAP="$WORK/snap"; EVID="$WORK/evidence"
mkdir -p "$LOGS" "$ENV" "$SNAP" "$EVID" "$WORK/tls"
chmod 777 "$EVID"   # the verify image writes evidence as its non-root user
PASSES=0
FAILS=0
FAILED_CASES=()
CLEANED=0

cleanup() {
  [ "$CLEANED" = "1" ] && return 0
  CLEANED=1
  if [ "${AZCO_G4P_KEEP:-0}" = "1" ]; then echo "AZCO_G4P_KEEP=1: leaving azco-g4p-* resources and $WORK for debugging"; return 0; fi
  docker ps -aq --filter "name=^azco-g4p-" | xargs -r docker rm -fv >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
  docker image rm -f "$BOOT_IMAGE" "$BACKEND_IMAGE" "$VERIFY_IMAGE" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT

# All proof output is also captured, so G4P(7) can scan it.
exec > >(tee -a "$LOGS/proof.log") 2>&1

ok()    { PASSES=$((PASSES + 1)); echo "[DOCKER PASS] $*"; }
bad()   { FAILS=$((FAILS + 1)); FAILED_CASES+=("$*"); echo "[DOCKER FAIL] $*"; }
check() { if [ "$1" = "true" ]; then ok "$2"; else bad "$2"; fi; }
is()    { if "$@"; then echo true; else echo false; fi; }

rand() { openssl rand -hex 24; }
ADMIN_PW=$(rand); APP_PW=$(rand); MIGRATE_PW=$(rand); VERIFY_PW=$(rand); WRONG_PW=$(rand)
FP_KEY=$(openssl rand -hex 32)
ROW_A="azco-g4p-row-$(openssl rand -hex 8)"
ROW_B="azco-g4p-row-$(openssl rand -hex 8)"
SENTINEL="AZCO-G4P-SENTINEL-$(openssl rand -hex 8)"

# ---- env files (0600; values never on a command line or in output) ---------
put() { printf '%s\n' "${@:2}" > "$ENV/$1"; }
put pg.env        "POSTGRES_DB=ctec" "POSTGRES_USER=azco_admin" "POSTGRES_PASSWORD=$ADMIN_PW"
boot_env() {  # boot_env <file> <admin-user> <admin-pw> <app-pw> <migrate-pw> [extra lines...]
  put "$1" "NOETVA_PG_HOST=$PG" "NOETVA_PG_ADMIN_USER=$2" "NOETVA_PG_ADMIN_PASSWORD=$3" \
    "NOETVA_PG_APP_PASSWORD=$4" "NOETVA_PG_MIGRATE_PASSWORD=$5" "${@:6}"
}
boot_env boot.env           azco_admin     "$ADMIN_PW"   "$APP_PW"   "$MIGRATE_PW"
boot_env boot-wrongapp.env  azco_admin     "$ADMIN_PW"   "$WRONG_PW" "$MIGRATE_PW"
boot_env boot-locktmo.env   azco_admin     "$ADMIN_PW"   "$APP_PW"   "$MIGRATE_PW" "PGOPTIONS=-c lock_timeout=3s"
boot_env boot-nonadmin.env  noetva_migrate "$MIGRATE_PW" "$APP_PW"   "$MIGRATE_PW"
boot_env boot-badadmin.env  azco_admin     "$WRONG_PW"   "$APP_PW"   "$MIGRATE_PW"
put boot-missing.env "NOETVA_PG_HOST=$PG" "NOETVA_PG_ADMIN_USER=azco_admin" "NOETVA_PG_ADMIN_PASSWORD=$ADMIN_PW" \
  "NOETVA_PG_APP_PASSWORD=$APP_PW"
login_env() { put "$1" "PGUSER=$2" "PGPASSWORD=$3" "PGSSLMODE=require"; }
login_env admin.env   azco_admin     "$ADMIN_PW"
login_env app.env     noetva_app     "$APP_PW"
login_env migrate.env noetva_migrate "$MIGRATE_PW"
login_env verify.env  noetva_verify  "$VERIFY_PW"
# Synthetic credential pair, shaped like ctec-database-url / postgres-app-password.
put app-dsn.env  "NOETVA_DSN=postgresql://noetva_app:${APP_PW}@${PG}:5432/ctec?sslmode=require"
put schema.env   "CTEC_DATABASE_URL=postgresql+psycopg://noetva_migrate:${MIGRATE_PW}@${PG}:5432/ctec?sslmode=require"
put verify-pw.env "AZCO_G4P_VERIFY_PW=$VERIFY_PW"
put verify-image.env "NOETVA_VERIFY_DSN=host=${PG} port=5432 dbname=ctec user=noetva_verify password=${VERIFY_PW} sslmode=require" \
  "NOETVA_VERIFY_FINGERPRINT_KEY=${FP_KEY}"

# ---- helpers ----------------------------------------------------------------
admin_sql() {  # local socket inside the container, as the server admin
  docker exec -i "$PG" psql -X -q -tA -v ON_ERROR_STOP=1 -U azco_admin -d ctec "$@"
}
pgc() {  # pgc <env-file> [psql args...]: TLS client connection over the network
  docker run --rm --network "$NET" --env-file "$ENV/$1" "$CLIENT_IMAGE" psql -X -h "$PG" -d ctec "${@:2}" </dev/null
}
pgc_in() {  # as pgc, reading SQL from stdin
  docker run -i --rm --network "$NET" --env-file "$ENV/$1" "$CLIENT_IMAGE" psql -X -h "$PG" -d ctec "${@:2}"
}
can_login() {  # can_login <env-file> <log-label>: prints true/false
  if pgc "$1" -tA -c "SELECT 'login-ok'" > "$LOGS/login-$2.log" 2>&1 && grep -q '^login-ok$' "$LOGS/login-$2.log"; then echo true; else echo false; fi
}
dsn_login() {  # the synthetic application DSN, exactly as a backend would use it
  if docker run --rm --network "$NET" --env-file "$ENV/app-dsn.env" "$CLIENT_IMAGE" \
      sh -c 'psql -X -tA "$NOETVA_DSN" -c "SELECT current_user"' > "$LOGS/dsn-$1.log" 2>&1 </dev/null \
     && grep -q '^noetva_app$' "$LOGS/dsn-$1.log"; then echo true; else echo false; fi
}
echo 0 > "$WORK/boot_counter"
boot() {  # boot <label> <env-file>: runs the real bootstrap image; prints its exit code
  local rc=0
  docker run --rm --name "azco-g4p-boot-$1" --network "$NET" --env-file "$ENV/$2" "$BOOT_IMAGE" \
    > "$LOGS/boot-$1.log" 2>&1 </dev/null || rc=$?
  echo $(( $(cat "$WORK/boot_counter") + 1 )) > "$WORK/boot_counter"
  echo "$rc"
}
boot_ok() { grep -q '^\[run_db_bootstrap\] roles and grants applied' "$LOGS/boot-$1.log"; }

cat > "$WORK/snapshot.sql" <<'SQL'
SELECT 'role|' || rolname || '|' || rolsuper || '|' || rolinherit || '|' || rolcreaterole || '|' || rolcreatedb
       || '|' || rolcanlogin || '|' || rolreplication || '|' || rolbypassrls || '|' || rolconnlimit
       || '|' || coalesce(rolvaliduntil::text, '-') || '|' || coalesce(array_to_string(rolconfig, ','), '-')
FROM pg_roles WHERE rolname !~ '^pg_' ORDER BY 1;
SELECT 'member|' || r.rolname || '|' || m.rolname || '|' || a.admin_option
FROM pg_auth_members a JOIN pg_roles r ON r.oid = a.roleid JOIN pg_roles m ON m.oid = a.member
WHERE m.rolname !~ '^pg_' ORDER BY 1;
SELECT 'tablegrant|' || grantor || '|' || grantee || '|' || table_schema || '|' || table_name || '|' || privilege_type || '|' || is_grantable
FROM information_schema.role_table_grants WHERE table_schema NOT IN ('pg_catalog', 'information_schema') ORDER BY 1;
SELECT 'usagegrant|' || grantor || '|' || grantee || '|' || object_schema || '|' || object_name || '|' || object_type || '|' || privilege_type || '|' || is_grantable
FROM information_schema.role_usage_grants WHERE object_schema NOT IN ('pg_catalog', 'information_schema') ORDER BY 1;
SELECT 'dbacl|' || d.datname || '|' || CASE WHEN x.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(x.grantee) END
       || '|' || pg_get_userbyid(x.grantor) || '|' || x.privilege_type || '|' || x.is_grantable
FROM pg_database d, aclexplode(coalesce(d.datacl, acldefault('d', d.datdba))) x ORDER BY 1;
SELECT 'schemaacl|' || n.nspname || '|' || CASE WHEN x.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(x.grantee) END
       || '|' || pg_get_userbyid(x.grantor) || '|' || x.privilege_type || '|' || x.is_grantable
FROM pg_namespace n, aclexplode(coalesce(n.nspacl, acldefault('n', n.nspowner))) x
WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' ORDER BY 1;
SELECT 'relacl|' || n.nspname || '.' || c.relname || '|' || CASE WHEN x.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(x.grantee) END
       || '|' || pg_get_userbyid(x.grantor) || '|' || x.privilege_type || '|' || x.is_grantable
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace,
     aclexplode(coalesce(c.relacl, acldefault((CASE WHEN c.relkind = 'S' THEN 's' ELSE 'r' END)::"char", c.relowner))) x
WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f') ORDER BY 1;
SELECT 'defacl|' || pg_get_userbyid(d.defaclrole) || '|' || coalesce(n.nspname, '-') || '|' || d.defaclobjtype::text
       || '|' || CASE WHEN x.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(x.grantee) END || '|' || x.privilege_type || '|' || x.is_grantable
FROM pg_default_acl d LEFT JOIN pg_namespace n ON n.oid = d.defaclnamespace, aclexplode(d.defaclacl) x ORDER BY 1;
SELECT 'object|' || n.nspname || '|' || c.relname || '|' || c.relkind::text || '|' || pg_get_userbyid(c.relowner)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' ORDER BY 1;
SELECT 'function|' || n.nspname || '|' || p.oid::regprocedure::text || '|' || pg_get_userbyid(p.proowner)
FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' ORDER BY 1;
SELECT 'type|' || n.nspname || '|' || t.typname FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' ORDER BY 1;
SELECT 'schema|' || nspname || '|' || pg_get_userbyid(nspowner) FROM pg_namespace ORDER BY 1;
SELECT 'extension|' || extname || '|' || extversion || '|' || pg_get_userbyid(extowner) FROM pg_extension ORDER BY 1;
SELECT 'database|' || datname || '|' || pg_get_userbyid(datdba) FROM pg_database ORDER BY 1;
SQL
cat > "$WORK/datahash.sql" <<'SQL'
SELECT format('SELECT %L || ''|'' || count(*) || ''|'' || coalesce(md5(string_agg(t::text, chr(10) ORDER BY t::text)), ''-'') FROM %I.%I t',
              n.nspname || '.' || c.relname, n.nspname, c.relname)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind = 'r' AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
ORDER BY n.nspname, c.relname
\gexec
SQL
snapshot() { admin_sql -f - < "$WORK/snapshot.sql" > "$SNAP/$1.snap"; }
datahash() { admin_sql -f - < "$WORK/datahash.sql" > "$SNAP/$1.hash"; }
verify_lines() { grep -F 'noetva_verify' "$SNAP/$1.snap" > "$SNAP/$1.verify" || true; }
same_snap() {  # same_snap <reference> <label>: true when byte-identical (diff of catalog lines on mismatch)
  if cmp -s "$SNAP/$1.snap" "$SNAP/$2.snap"; then echo true; else
    { echo "  snapshot diff $1 vs $2 (catalog names only):"; diff "$SNAP/$1.snap" "$SNAP/$2.snap" | head -20 | sed 's/^/    /'; } >&2
    echo false; fi
}
data_unchanged() {  # data_unchanged <label>: G4P(3) after a run
  datahash "$1"
  if cmp -s "$SNAP/H0.hash" "$SNAP/$1.hash"; then ok "G4P(3) data hash unchanged after run '$1' ($(wc -l < "$SNAP/H0.hash" | tr -d ' ') tables)"
  else bad "G4P(3) data hash CHANGED after run '$1': $(diff "$SNAP/H0.hash" "$SNAP/$1.hash" | grep '^[<>]' | cut -d'|' -f1 | sort -u | tr '\n' ' ')"; fi
}
verify_unchanged() {  # verify_unchanged <label>: G4P(4)
  snapshot "$1"; verify_lines "$1"
  check "$(is cmp -s "$SNAP/V0.verify" "$SNAP/$1.verify")" "G4P(4) noetva_verify attributes and grants unchanged after '$1' ($(wc -l < "$SNAP/V0.verify" | tr -d ' ') lines)"
}
validate_002() {  # validate_002 <label>: 002 as noetva_app over TLS; three 42501 denials, DML ok, 4 tenant FKs
  # stdout and stderr are captured separately: Docker does not preserve their relative order.
  local out="$LOGS/002-$1.out" err="$LOGS/002-$1.err"
  pgc_in app.env -tA -v VERBOSITY=sqlstate -f - < "$AZ/db-bootstrap/002_validate_role_privileges.sql" > "$out" 2> "$err" || true
  local denied errors fks dml intact
  denied=$(grep -c 'ERROR:  42501' "$err" || true)
  errors=$(grep -c 'ERROR:' "$err" || true)
  fks=$(grep -c '^fk_' "$out" || true)
  # probe 4's result (a bare count) must be the stdout line right after its marker
  dml=$(awk '/^--- probe 4:/ { getline; print; exit }' "$out" | grep -Eq '^[0-9]+$' && echo ok || echo FAILED)
  intact=$(admin_sql -c "SELECT to_regclass('public.__privilege_probe') IS NULL AND to_regclass('public.source_objects') IS NOT NULL
                         AND NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE column_name = '__privilege_probe_col')")
  [ "$intact" = t ] && intact=intact || intact=CHANGED
  check "$( [ "$denied" = 3 ] && [ "$errors" = 3 ] && [ "$fks" = 4 ] && [ "$dml" = ok ] && [ "$intact" = intact ] && echo true || echo false)" \
    "$2 002_validate_role_privileges.sql passes as noetva_app ($denied/3 DDL denied 42501, $errors error(s), DML $dml, $fks/4 tenant FKs, schema $intact)"
}
start_blocker() {  # start_blocker <sql>: an admin transaction that holds a catalog row lock until terminated
  docker exec -d -e PGAPPNAME=azco_g4p_blocker "$PG" psql -X -U azco_admin -d ctec -c "BEGIN; $1; SELECT pg_sleep(600);"
  for _ in $(seq 1 30); do
    [ "$(admin_sql -c "SELECT count(*) FROM pg_stat_activity WHERE application_name = 'azco_g4p_blocker' AND state = 'active' AND wait_event = 'PgSleep'")" = 1 ] && return 0
    sleep 1
  done
  return 1
}
stop_sessions() {  # terminate the blocker and any orphaned bootstrap backend, then wait until gone
  admin_sql -c "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity
                WHERE pid <> pg_backend_pid() AND usename = 'azco_admin' AND backend_type = 'client backend'" >/dev/null
  for _ in $(seq 1 30); do
    [ "$(admin_sql -c "SELECT count(*) FROM pg_stat_activity WHERE pid <> pg_backend_pid() AND backend_type = 'client backend'")" = 0 ] && return 0
    sleep 1
  done
  return 1
}
run_verify() {  # run_verify <name>: the real db-verify image as noetva_verify; prints the evidence path
  docker run --rm --network "$NET" --env-file "$ENV/verify-image.env" -e NOETVA_VERIFY_EXECUTION_NAME="$1" \
    -v "$EVID:/evidence" "$VERIFY_IMAGE" --evidence-sink file:/evidence >> "$LOGS/verify-stdout.log" 2>&1 </dev/null || true
  echo "$EVID/$1.json"
}
j() {  # j <evidence.json> <python expression over e>
  python3 -I -c 'import json,sys; e=json.load(open(sys.argv[1])); r=eval(sys.argv[2]); print(str(r).lower() if isinstance(r,bool) else r)' "$1" "$2"
}

# ---- 0. images ----------------------------------------------------------------
echo "G4P: building images (bootstrap = repository Dockerfile, unmodified)"
docker build -q -f "$AZ/db-bootstrap/Dockerfile" -t "$BOOT_IMAGE" "$AZ" >/dev/null
docker build -q -t "$BACKEND_IMAGE" "$REPO/backend" >/dev/null
docker build -q -t "$VERIFY_IMAGE" "$AZ/db-verify" >/dev/null

# ---- 1. disposable PostgreSQL 17 with TLS (the bootstrap requires sslmode=require) ----
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=$PG" \
  -keyout "$WORK/tls/server.key" -out "$WORK/tls/server.crt" >/dev/null 2>&1
docker network create "$NET" >/dev/null
docker create --name "$PG" --network "$NET" --env-file "$ENV/pg.env" --entrypoint /bin/sh "$CLIENT_IMAGE" -c '
  mkdir -p /var/lib/postgresql/tls &&
  cp /tmp/tls-in/server.key /tmp/tls-in/server.crt /var/lib/postgresql/tls/ &&
  chown -R postgres:postgres /var/lib/postgresql/tls && chmod 600 /var/lib/postgresql/tls/server.key &&
  exec docker-entrypoint.sh postgres -c ssl=on \
    -c ssl_cert_file=/var/lib/postgresql/tls/server.crt -c ssl_key_file=/var/lib/postgresql/tls/server.key' >/dev/null
docker cp "$WORK/tls" "$PG:/tmp/tls-in" >/dev/null
docker start "$PG" >/dev/null
ready=false
for _ in $(seq 1 90); do
  if pgc admin.env -tA -c "SELECT 1" >/dev/null 2>&1; then ready=true; break; fi
  sleep 1
done
[ "$ready" = true ] || { echo "G4P: disposable PostgreSQL did not become ready"; exit 1; }

# ---- G4P(1): fresh run --------------------------------------------------------
rc=$(boot fresh boot.env)
check "$( [ "$rc" = 0 ] && boot_ok fresh && echo true || echo false)" "G4P(1) fresh run of the real bootstrap image succeeds (exit $rc, TLS required)"
attrs=$(admin_sql -c "SELECT string_agg(rolname || ':' || rolcanlogin || rolsuper || rolcreatedb || rolcreaterole || rolreplication || rolbypassrls || ':' || rolconnlimit, ' ' ORDER BY rolname)
                      FROM pg_roles WHERE rolname IN ('noetva_app', 'noetva_migrate')")
check "$( [ "$attrs" = "noetva_app:truefalsefalsefalsefalsefalse:-1 noetva_migrate:truefalsefalsefalsefalsefalse:-1" ] && echo true || echo false)" \
  "G4P(1) noetva_app and noetva_migrate exist: LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
check "$( [ "$(admin_sql -c "SELECT count(*) FROM pg_extension WHERE extname = 'pgcrypto'")" = 1 ] && echo true || echo false)" "G4P(1) pgcrypto created by the ADMIN authority"
check "$(can_login app.env fresh-app)" "G4P(1) noetva_app logs in over TLS with its value"
check "$(can_login migrate.env fresh-migrate)" "G4P(1) noetva_migrate logs in over TLS with its value"
check "$( [ "$(pgc app.env -tA -c "SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()" 2>/dev/null)" = t ] && echo true || echo false)" "G4P(1) client sessions are TLS-encrypted"

# ---- business schema + representative rows (as docker_verify_proof.sh does) ----
docker run --rm --network "$NET" --env-file "$ENV/schema.env" --entrypoint /bin/sh "$BACKEND_IMAGE" -c '
set -e
python -m alembic upgrade head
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
"' > "$LOGS/schema.log" 2>&1 </dev/null
pgc_in migrate.env -q -v ON_ERROR_STOP=1 > "$LOGS/fixture.log" 2>&1 <<SQL
CREATE TABLE azco_g4p_probe (id serial PRIMARY KEY, val text NOT NULL, note text);
INSERT INTO azco_g4p_probe (val, note) VALUES ('${ROW_A}', '${SENTINEL}'), ('${ROW_B}', '${SENTINEL}');
SQL
docker exec -i --env-file "$ENV/verify-pw.env" "$PG" sh -c \
  'psql -X -q -v ON_ERROR_STOP=1 -U azco_admin -d ctec -v verify_password="$AZCO_G4P_VERIFY_PW" -f -' \
  < "$AZ/db-bootstrap/003_create_verify_role.sql" > "$LOGS/003.log" 2>&1
datahash H0
tables=$(wc -l < "$SNAP/H0.hash" | tr -d ' ')
rows=$(awk -F'|' '{s += $2} END {print s + 0}' "$SNAP/H0.hash")
check "$( [ "$tables" -ge 100 ] && [ "$rows" -gt 0 ] && grep -q '^public.azco_g4p_probe|2|' "$SNAP/H0.hash" && echo true || echo false)" \
  "G4P setup: real migration head + seeders + fixture ($tables tables, $rows rows); 003 applied"
snapshot V0; verify_lines V0
check "$(can_login verify.env setup-verify)" "G4P setup: noetva_verify logs in over TLS"
validate_002 fresh "G4P(1)"

# ---- G4P(2)/(3): recovery runs against the populated database --------------------
rc=$(boot run1 boot.env)
check "$( [ "$rc" = 0 ] && boot_ok run1 && echo true || echo false)" "G4P(2) recovery run 1 on the populated database succeeds"
data_unchanged run1
snapshot S1
EV0=$(run_verify trusted)
check "$(j "$EV0" "e['status']=='PASS' and e['contentFingerprint'] is not None")" "G4P(W) db-verify baseline PASS (trusted fingerprint recorded)"
rc=$(boot run2 boot.env)
check "$( [ "$rc" = 0 ] && boot_ok run2 && echo true || echo false)" "G4P(2) recovery run 2 (identical values) succeeds"
snapshot S2
check "$(same_snap S1 S2)" "G4P(2) idempotent: privilege catalog and role snapshot byte-identical ($(wc -l < "$SNAP/S1.snap" | tr -d ' ') lines, sha256 $(shasum -a 256 "$SNAP/S1.snap" | cut -c1-12))"
check "$(is cmp -s <(grep -E '^(object|function|type|schema|extension|database)\|' "$SNAP/S1.snap") <(grep -E '^(object|function|type|schema|extension|database)\|' "$SNAP/S2.snap"))" \
  "G4P(2) no new objects ($(grep -cE '^(object|function|type)\|' "$SNAP/S1.snap") relations/functions/types)"
data_unchanged run2
verify_unchanged run2
validate_002 run2 "G4P(2)"

# ---- G4P(R): role and grant restoration --------------------------------------------
admin_sql > /dev/null <<'SQL'
DROP OWNED BY noetva_app;
DROP ROLE noetva_app;
REVOKE CREATE ON SCHEMA public FROM noetva_migrate;
REVOKE CONNECT ON DATABASE ctec FROM noetva_migrate;
REVOKE USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public FROM noetva_migrate;  -- only what 001 declares (owner-intrinsic UPDATE is not 001's grant)
SQL
snapshot R0
check "$( [ "$(same_snap S1 R0 2>/dev/null)" = false ] && [ "$(can_login app.env lost-app)" = false ] && [ "$(can_login migrate.env lost-migrate)" = false ] && echo true || echo false)" \
  "G4P(R) degraded state is real: noetva_app dropped, migrate CONNECT/CREATE/sequence grants revoked, both logins fail"
rc=$(boot restore boot.env)
snapshot R1
check "$( [ "$rc" = 0 ] && boot_ok restore && [ "$(same_snap S1 R1)" = true ] && echo true || echo false)" "G4P(R) one run restores roles and grants to the idempotent snapshot"
check "$( [ "$(can_login app.env restored-app)" = true ] && [ "$(can_login migrate.env restored-migrate)" = true ] && echo true || echo false)" "G4P(R) both application logins restored"
data_unchanged restore
verify_unchanged restore
validate_002 restore "G4P(R)"

# ---- G4P(5a): container killed mid-script -------------------------------------------
admin_sql > /dev/null <<'SQL'
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM noetva_app;
ALTER DEFAULT PRIVILEGES FOR ROLE noetva_migrate IN SCHEMA public REVOKE ALL ON TABLES FROM noetva_app;
SQL
# Holds the public-schema ACL row; 001 then blocks at "GRANT USAGE ON SCHEMA public TO noetva_app",
# after its role, password and CONNECT statements and before every table/default grant.
start_blocker "GRANT CREATE ON SCHEMA public TO noetva_verify" || bad "G4P(5a) blocker did not start"
docker run -d --name azco-g4p-boot-killed --network "$NET" --env-file "$ENV/boot.env" "$BOOT_IMAGE" >/dev/null </dev/null
blocked=false
for _ in $(seq 1 60); do
  if [ "$(admin_sql -c "SELECT count(*) FROM pg_stat_activity WHERE usename = 'azco_admin' AND application_name = 'psql'
                         AND wait_event_type = 'Lock' AND query LIKE 'GRANT USAGE ON SCHEMA public TO noetva_app%'")" = 1 ]; then blocked=true; break; fi
  sleep 1
done
docker kill azco-g4p-boot-killed >/dev/null 2>&1 || true
krc=$(docker wait azco-g4p-boot-killed 2>/dev/null || echo unknown)
docker logs azco-g4p-boot-killed > "$LOGS/boot-killed.log" 2>&1 || true
docker rm -fv azco-g4p-boot-killed >/dev/null 2>&1 || true
stop_sessions || bad "G4P(5a) sessions did not terminate"
snapshot K0
check "$( [ "$blocked" = true ] && [ "$krc" = 137 ] && ! boot_ok killed && [ "$(same_snap S1 K0 2>/dev/null)" = false ] && echo true || echo false)" \
  "G4P(5a) bootstrap killed mid-script (blocked at GRANT USAGE ON SCHEMA, exit $krc); partial state differs from the snapshot"
data_unchanged killed
rc=$(boot after-kill boot.env)
snapshot K1
check "$( [ "$rc" = 0 ] && boot_ok after-kill && [ "$(same_snap S1 K1)" = true ] && echo true || echo false)" "G4P(5a) re-run with the same values converges to the idempotent snapshot"
data_unchanged after-kill
verify_unchanged after-kill
validate_002 after-kill "G4P(5a)"

# ---- G4P(5b): induced statement failure -----------------------------------------------
admin_sql > /dev/null <<'SQL'
REVOKE CONNECT ON DATABASE ctec FROM noetva_app;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM noetva_app;
ALTER DEFAULT PRIVILEGES FOR ROLE noetva_migrate IN SCHEMA public REVOKE ALL ON SEQUENCES FROM noetva_app;
SQL
# Holds the database ACL row; with lock_timeout=3s, 001 fails at "GRANT CONNECT ON DATABASE ctec TO noetva_app".
start_blocker "GRANT TEMP ON DATABASE ctec TO noetva_verify" || bad "G4P(5b) blocker did not start"
rc=$(boot failed boot-locktmo.env)
stop_sessions || bad "G4P(5b) sessions did not terminate"
snapshot F0
check "$( [ "$rc" != 0 ] && ! boot_ok failed && grep -q 'lock timeout' "$LOGS/boot-failed.log" && [ "$(same_snap S1 F0 2>/dev/null)" = false ] && echo true || echo false)" \
  "G4P(5b) induced statement failure stops the run (exit $rc, lock timeout at GRANT CONNECT); partial state differs from the snapshot"
data_unchanged failed
rc=$(boot after-failure boot.env)
snapshot F1
check "$( [ "$rc" = 0 ] && boot_ok after-failure && [ "$(same_snap S1 F1)" = true ] && echo true || echo false)" "G4P(5b) re-run with the same values converges to the idempotent snapshot"
data_unchanged after-failure
verify_unchanged after-failure

# ---- G4P(6) + G4P(W): wrong value, then roll forward ------------------------------------
rc=$(boot wrong-app boot-wrongapp.env)
check "$( [ "$rc" = 0 ] && boot_ok wrong-app && echo true || echo false)" "G4P(6) run with a wrong app value completes (the bootstrap cannot detect a wrong value)"
app_now=$(can_login app.env wrong-app)
check "$( [ "$app_now" = false ] && grep -q 'password authentication failed' "$LOGS/login-wrong-app.log" && [ "$(dsn_login wrong)" = false ] && echo true || echo false)" \
  "G4P(6) noetva_app authentication now fails (role password and the synthetic application DSN no longer match)"
check "$(can_login migrate.env wrong-migrate)" "G4P(6) noetva_migrate unaffected by the wrong app value"
snapshot W0
check "$(same_snap S1 W0)" "G4P(6) privileges unchanged by the wrong value"
data_unchanged wrong-app
# §9.3: the integrity gate before the recovery window needs only noetva_verify.
check "$(can_login verify.env window-verify)" "G4P(W) noetva_verify logs in while the application role is broken"
EVW=$(run_verify window)
check "$(j "$EVW" "e['status']=='PASS' and e['contentFingerprint']==json.load(open('$EV0'))['contentFingerprint'] and e['schemaFingerprint']==json.load(open('$EV0'))['schemaFingerprint']")" \
  "G4P(W) db-verify PASS with the trusted content and schema fingerprints while the application role is broken"
rc=$(boot roll-forward boot.env)
check "$( [ "$rc" = 0 ] && boot_ok roll-forward && [ "$(can_login app.env roll-forward)" = true ] && [ "$(dsn_login roll-forward)" = true ] && echo true || echo false)" \
  "G4P(6) roll-forward with the correct value restores noetva_app login and the synthetic DSN"
snapshot W1
check "$(same_snap S1 W1)" "G4P(6) snapshot after roll-forward equals the idempotent snapshot"
data_unchanged roll-forward
verify_unchanged roll-forward

# ---- G4P(N): negative authorization ---------------------------------------------------
rc=$(boot missing-input boot-missing.env)
snapshot N1
check "$( [ "$rc" != 0 ] && grep -q 'NOETVA_PG_MIGRATE_PASSWORD must be set' "$LOGS/boot-missing-input.log" && [ "$(same_snap S1 N1)" = true ] && echo true || echo false)" \
  "G4P(N) missing input refused before any connection (exit $rc); nothing changed"
rc=$(boot non-admin boot-nonadmin.env)
snapshot N2
check "$( [ "$rc" != 0 ] && grep -q 'permission denied' "$LOGS/boot-non-admin.log" && [ "$(same_snap S1 N2)" = true ] && echo true || echo false)" \
  "G4P(N) a non-admin authority (noetva_migrate) cannot run the bootstrap (exit $rc, permission denied); nothing changed"
rc=$(boot bad-admin boot-badadmin.env)
snapshot N3
check "$( [ "$rc" != 0 ] && grep -q 'password authentication failed' "$LOGS/boot-bad-admin.log" && [ "$(same_snap S1 N3)" = true ] && echo true || echo false)" \
  "G4P(N) a wrong admin value is refused at authentication (exit $rc); nothing changed"
check "$( [ "$(can_login app.env after-negative)" = true ] && [ "$(dsn_login after-negative)" = true ] && echo true || echo false)" "G4P(N) noetva_app still logs in after the refused runs"
data_unchanged negative
verify_unchanged negative

EVF=$(run_verify final)
check "$(j "$EVF" "e['status']=='PASS' and e['contentFingerprint']==json.load(open('$EV0'))['contentFingerprint'] and e['schemaFingerprint']==json.load(open('$EV0'))['schemaFingerprint']")" \
  "G4P(W) final db-verify PASS with the trusted fingerprints after $(cat "$WORK/boot_counter") bootstrap runs"

# ---- G4P(7): output scan -------------------------------------------------------------
docker logs "$PG" > "$LOGS/server.log" 2>&1 || true
NEEDLES=("$ADMIN_PW" "$APP_PW" "$MIGRATE_PW" "$VERIFY_PW" "$WRONG_PW" "$FP_KEY" "$ROW_A" "$ROW_B" "$SENTINEL" "postgresql://" "postgresql+psycopg://" "password=")
leaks=0
for f in "$LOGS"/* "$EVID"/*; do
  [ "$(basename "$f")" = server.log ] && continue
  for n in "${NEEDLES[@]}"; do
    if grep -qF -- "$n" "$f"; then leaks=$((leaks + 1)); echo "  leak in $(basename "$f")"; fi
  done
done
captured=$(find "$LOGS" "$EVID" -type f ! -name server.log | wc -l | tr -d ' ')
check "$( [ "$leaks" = 0 ] && echo true || echo false)" \
  "G4P(7) no test password, DSN or row value in $captured captured outputs (bootstrap job logs, client logs, db-verify evidence, this proof's output)"
# The disposable server's own log: PostgreSQL logs the text of a FAILED statement (log_min_error_statement = error).
# 001 supplies passwords as literals in ALTER ROLE, so a failed ALTER ROLE ... PASSWORD is logged with its value.
srv_any=0; srv_alter=0
for n in "${NEEDLES[@]}"; do
  srv_any=$((srv_any + $(grep -cF -- "$n" "$LOGS/server.log" || true)))
  srv_alter=$((srv_alter + $(grep -F -- "$n" "$LOGS/server.log" | grep -cE 'STATEMENT:  ALTER ROLE noetva_(app|migrate) WITH PASSWORD' || true)))
done
check "$( [ "$srv_any" = "$srv_alter" ] && echo true || echo false)" \
  "G4P(7) server log: no secret or row value other than failed ALTER ROLE statements ($srv_alter such line(s))"
if [ "$srv_alter" -gt 0 ]; then
  echo "[DOCKER OBSERVATION] $srv_alter server-log line(s) carry a password: PostgreSQL logs the failed 'ALTER ROLE ... WITH PASSWORD' of the refused non-admin run (G4P(N))."
  echo "                     Any failed bootstrap ALTER ROLE in Azure would do the same in the Flexible Server log; treat that password as exposed and rotate."
fi

# ---- G4P(8): cleanup ----------------------------------------------------------------
cleanup
remaining=$(docker ps -aq --filter "name=azco" | wc -l | tr -d ' ')
net_gone=$(is sh -c "! docker network inspect $NET >/dev/null 2>&1")
img_gone=$(is sh -c "! docker image inspect $BOOT_IMAGE >/dev/null 2>&1 && ! docker image inspect $BACKEND_IMAGE >/dev/null 2>&1 && ! docker image inspect $VERIFY_IMAGE >/dev/null 2>&1")
work_gone=$(is sh -c "[ ! -e '$WORK' ]")
if [ "${AZCO_G4P_KEEP:-0}" = "1" ]; then
  echo "G4P(8) cleanup skipped (AZCO_G4P_KEEP=1)"
else
  check "$( [ "$remaining" = 0 ] && [ "$net_gone" = true ] && [ "$img_gone" = true ] && [ "$work_gone" = true ] && echo true || echo false)" \
    "G4P(8) cleanup: azco containers remaining=$remaining, network removed=$net_gone, images removed=$img_gone, temp dir removed=$work_gone"
fi

TOTAL=$((PASSES + FAILS))
if [ "$FAILS" -eq 0 ]; then
  echo "DOCKER RECOVERY PROOF: PASS (${PASSES}/${TOTAL})"
else
  echo "DOCKER RECOVERY PROOF: FAIL (${PASSES}/${TOTAL}); failing case(s):"
  printf '  - %s\n' "${FAILED_CASES[@]}"
  exit 1
fi
