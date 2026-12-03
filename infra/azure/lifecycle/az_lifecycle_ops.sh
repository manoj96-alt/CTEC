#!/usr/bin/env bash
# Shared Azure-facing operations for every Noetva lifecycle workflow
# (CDD-095 AZCO-I1). This is the ONLY place lifecycle automation invokes
# `az`; decisions live in lifecycle_controller.py / ownership.py and are
# reached through lifecycle_cli.py. Sourced by the lifecycle workflows and
# by azure-deploy.yml / azure-golden-demo-restore.yml.
#
# Invariants (static-checked by validation/lifecycle_static_checks.py):
#   * Every Azure mutation runs inside `mutate_with_ownership` (V1-S2):
#     write-ahead intent -> mutation -> outcome; an ambiguous result marks
#     the ownership OUTCOME_UNKNOWN and nothing is released (CDD-095 s.12).
#   * Every failed or unparseable query is a refusal, never "safe".
#   * Public workflow logs only ever receive PUBLIC-SAFE values: az output
#     is captured, never echoed raw (CDD-095 s.17).
#   * Only dev and demo are representable (H-10); prod is never addressable.
#
# NOTHING here has been executed against Azure in AZCO-I1 (source only).
set -euo pipefail

LIFECYCLE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

lc_cli() { python3 "$LIFECYCLE_DIR/lifecycle_cli.py" "$@"; }

lc_json() {  # lc_json <json> <python expression over d>; prints result or fails
  python3 -I -c 'import json,sys; d=json.loads(sys.argv[1]); r=eval(sys.argv[2]); print("" if r is None else (json.dumps(r) if isinstance(r,(dict,list)) else r))' "$1" "$2"
}

lifecycle_require_env() {
  case "${1:-}" in
    dev|demo) return 0 ;;
    *) echo "::error::environment '${1:-}' is outside AZCO lifecycle authority (dev|demo only)" >&2; return 1 ;;
  esac
}

lifecycle_mask_identifiers() {
  # Operationally-sensitive identifiers never reach public logs (CDD-095 s.17).
  if [ -n "${GITHUB_ACTIONS:-}" ]; then
    local v
    for v in "${AZURE_SUBSCRIPTION_ID:-}" "${AZURE_TENANT_ID:-}"; do
      [ -n "$v" ] && echo "::add-mask::$v"
    done
  fi
  return 0
}

lifecycle_new_id() { python3 -c 'import uuid; print(uuid.uuid4())'; }

lifecycle_export() {  # persist PUBLIC-SAFE operation context across workflow steps
  local name="$1" value="$2"
  export "$name=$value"
  if [ -n "${GITHUB_ENV:-}" ]; then echo "$name=$value" >> "$GITHUB_ENV"; fi
}

# ---- per-environment Table Storage (B-02) ----------------------------------

lifecycle_table() {
  lifecycle_require_env "$1" || return 1
  echo "noetvalifecycle$1"
}

# Reads one row. Prints the entity JSON (with Azure's `etag`), or `{}` when the
# ROW is genuinely absent. A missing TABLE, an authorization failure or any
# other error is a hard failure (L-20): exit 3 + ResourceNotFound is the only
# "absent" signal accepted, and TableNotFound is explicitly not.
lifecycle_row_read() {
  local env="$1" rowkey="$2" table out err rc
  table=$(lifecycle_table "$env") || return 1
  err=$(mktemp)
  rc=0
  out=$(az storage entity show --account-name "$NOETVA_LIFECYCLE_STORAGE_ACCOUNT" --table-name "$table" \
    --partition-key noetva --row-key "$rowkey" --auth-mode login --output json 2>"$err") || rc=$?
  if [ "$rc" -eq 0 ]; then rm -f "$err"; echo "$out"; return 0; fi
  if [ "$rc" -eq 3 ] && grep -q "ResourceNotFound" "$err" && ! grep -qi "TableNotFound" "$err"; then
    rm -f "$err"; echo "{}"; return 0
  fi
  echo "lifecycle_row_read: FAILED reading $table/$rowkey (exit $rc); refusing to infer any state" >&2
  rm -f "$err"
  return 1
}

_lifecycle_entity_args() {
  echo "$1" | jq -r 'to_entries | map(select(.value != null)) | map("\(.key)=\(.value|tostring)") | .[]'
}

# Writes one row. `INSERT` inserts only (409 if it exists). Anything else must
# be a concrete ETag: an empty or '*' If-Match is an unconditional overwrite in
# az CLI 2.84 and is refused here (L-19). 412/409 = abort, never retry.
lifecycle_row_write() {
  local env="$1" rowkey="$2" entity="$3" etag="$4" table
  table=$(lifecycle_table "$env") || return 1
  local -a kv=() ; local line
  while IFS= read -r line; do [ -n "$line" ] && kv+=("$line"); done < <(_lifecycle_entity_args "$entity")
  if [ "$etag" = "INSERT" ]; then
    az storage entity insert --account-name "$NOETVA_LIFECYCLE_STORAGE_ACCOUNT" --table-name "$table" \
      --entity "PartitionKey=noetva" "RowKey=$rowkey" "${kv[@]}" --auth-mode login --output none
    return
  fi
  if [ -z "$etag" ] || [ "$etag" = "*" ]; then
    echo "lifecycle_row_write: refusing an unconditional write to $table/$rowkey (no concrete ETag)" >&2
    return 1
  fi
  az storage entity replace --account-name "$NOETVA_LIFECYCLE_STORAGE_ACCOUNT" --table-name "$table" \
    --entity "PartitionKey=noetva" "RowKey=$rowkey" "${kv[@]}" --if-match "$etag" --auth-mode login --output none
}

_write_cli_result() {  # _write_cli_result <env> <rowkey> <prior-row-json> <cli-result-json>
  local env="$1" rowkey="$2" prior="$3" result="$4" entity etag
  entity=$(echo "$result" | jq -c '.entity')
  etag=$(echo "$prior" | jq -r '.etag // ""')
  if [ "$prior" = "{}" ]; then etag="INSERT"; fi
  lifecycle_row_write "$env" "$rowkey" "$entity" "$etag"
}

# ---- ownership (CDD-095 s.12) -------------------------------------------------

_ownership_step() {  # _ownership_step <env> <action> [cli args...]; persists the new ownership row
  local env="$1" action="$2"; shift 2
  local prior result
  prior=$(lifecycle_row_read "$env" ownership) || return 1
  if ! result=$(lc_cli ownership "$action" --ownership-row-json "$prior" "$@"); then
    echo "ownership $action refused: $(lc_json "$result" "d.get('error')")" >&2
    return 1
  fi
  _write_cli_result "$env" ownership "$prior" "$result" || return 1
  echo "$result"
}

ownership_acquire() {  # ownership_acquire <env> <kind>
  local env="$1" kind="$2" op result
  op=$(lifecycle_new_id)
  result=$(_ownership_step "$env" acquire --operation-id "$op" --kind "$kind" --actor "${NOETVA_LIFECYCLE_ACTOR:-unknown}" \
    --run-id "${GITHUB_RUN_ID:-local}" --run-attempt "${GITHUB_RUN_ATTEMPT:-1}") || return 1
  lifecycle_export NOETVA_OPERATION_ID "$op"
  lifecycle_export NOETVA_OPERATION_KIND "$kind"
  lifecycle_export NOETVA_FENCING_TOKEN "$(lc_json "$result" "d['fencingToken']")"
  echo "::notice::ownership acquired: $kind operation $op"
}

ownership_continue() {  # ownership_continue <env> <operation-id>  (same operation, new run)
  local env="$1" op="$2" result
  result=$(_ownership_step "$env" continue --operation-id "$op" --actor "${NOETVA_LIFECYCLE_ACTOR:-unknown}" \
    --run-id "${GITHUB_RUN_ID:-local}" --run-attempt "${GITHUB_RUN_ATTEMPT:-1}") || return 1
  lifecycle_export NOETVA_OPERATION_ID "$op"
  lifecycle_export NOETVA_FENCING_TOKEN "$(lc_json "$result" "d['fencingToken']")"
}

ownership_renew() {
  _ownership_step "$1" renew --operation-id "$NOETVA_OPERATION_ID" --fencing-token "$NOETVA_FENCING_TOKEN" >/dev/null
}

# Release only when no intent is pending. A refusal here is reported, never
# forced: a cancelled run with an unresolved intent keeps the environment
# blocked for RECONCILE_MUTATION (CDD-095 s.12.2 step 4).
ownership_release() {
  local env="$1"
  [ -n "${NOETVA_OPERATION_ID:-}" ] || return 0
  if _ownership_step "$env" release --operation-id "$NOETVA_OPERATION_ID" --fencing-token "$NOETVA_FENCING_TOKEN" >/dev/null; then
    echo "::notice::ownership released ($NOETVA_OPERATION_ID)"
  else
    echo "::warning::ownership NOT released (pending intent or fenced out); RECONCILE_MUTATION may be required"
    return 1
  fi
}

ownership_mark_unknown() {
  _ownership_step "$1" unknown >/dev/null || echo "::error::could not even record OUTCOME_UNKNOWN; the pending intent still blocks all mutation" >&2
  return 0
}

# mutate_with_ownership <env> <mutation-kind> <target> <function> [args...]
# The mutation function's exit code contract:
#   0 = reached the expected TERMINAL state
#   1 = request rejected synchronously; provably no change was made
#   2 = accepted/ambiguous: terminal state not established
mutate_with_ownership() {
  local env="$1" kind="$2" target="$3" fn="$4"; shift 4
  local mid rc
  ownership_renew "$env" || { echo "::error::ownership invalid; refusing $kind on $target" >&2; return 1; }
  mid=$(lifecycle_new_id)
  _ownership_step "$env" intent --operation-id "$NOETVA_OPERATION_ID" --fencing-token "$NOETVA_FENCING_TOKEN" \
    --mutation-id "$mid" --mutation-kind "$kind" --target "$target" >/dev/null \
    || { echo "::error::could not persist mutation intent; $kind NOT issued" >&2; return 1; }
  rc=0
  "$fn" "$@" || rc=$?
  if [ "$rc" -eq 0 ] || [ "$rc" -eq 1 ]; then
    if _ownership_step "$env" outcome --operation-id "$NOETVA_OPERATION_ID" --fencing-token "$NOETVA_FENCING_TOKEN" \
        --mutation-id "$mid" >/dev/null; then
      return "$rc"
    fi
  fi
  echo "::error::$kind outcome on $target is UNKNOWN; environment blocked until RECONCILE_MUTATION" >&2
  ownership_mark_unknown "$env"
  return 2
}

# ---- lifecycle state row ---------------------------------------------------------

lifecycle_transition() {  # lifecycle_transition <env> <target> [extra apply-transition args...]
  local env="$1" target="$2"; shift 2
  local row ownrow result
  row=$(lifecycle_row_read "$env" state) || return 1
  ownrow=$(lifecycle_row_read "$env" ownership) || return 1
  if ! result=$(lc_cli apply-transition --environment "$env" --current-row-json "$row" --ownership-row-json "$ownrow" \
      --target "$target" --actor "${NOETVA_LIFECYCLE_ACTOR:-unknown}" --operation-id "$NOETVA_OPERATION_ID" \
      --fencing-token "$NOETVA_FENCING_TOKEN" --operation-kind "${NOETVA_OPERATION_KIND:-}" \
      --workflow-run-id "${GITHUB_RUN_ID:-local}" "$@"); then
    echo "transition $target refused: $(lc_json "$result" "d.get('error')")" >&2
    return 1
  fi
  _write_cli_result "$env" state "$row" "$result"
}

lifecycle_metadata() {  # lifecycle_metadata <env> [persist-metadata args...]
  local env="$1"; shift
  local row result
  row=$(lifecycle_row_read "$env" state) || return 1
  if ! result=$(lc_cli persist-metadata --environment "$env" --current-row-json "$row" \
      --actor "${NOETVA_LIFECYCLE_ACTOR:-unknown}" --workflow-run-id "${GITHUB_RUN_ID:-local}" "$@"); then
    echo "metadata update refused: $(lc_json "$result" "d.get('error')")" >&2
    return 1
  fi
  _write_cli_result "$env" state "$row" "$result"
}

# Moves an interrupted operation's state to its FAILED_* family (requires the
# caller to hold ownership). Steady and FAILED_* states are left unchanged.
lifecycle_fail_current_operation() {  # <env> <reason>
  local env="$1" reason="$2" state target
  state=$(lifecycle_state_of "$env") || return 1
  case "$state" in
    START_REQUESTED|STARTING_*|VERIFYING|START_AWAITING_AUTH_ATTESTATION) target=FAILED_START ;;
    DRAIN_REQUESTED|STOPPING_*) target=FAILED_STOP ;;
    BASELINE_*) target=FAILED_BASELINE ;;
    *) return 0 ;;
  esac
  lifecycle_transition "$env" "$target" --error "$reason"
}

# A-04 cost containment: stop apps (if running) and PostgreSQL (if not Stopped)
# under the caller's ownership. Non-destructive; never deletes anything.
lifecycle_contain() {  # <env> <rg>
  local env="$1" rg="$2" app name server
  for app in frontend backend; do
    name="noetva-${env}-eus2-${app}"
    [ "$(containerapp_running_status "$rg" "$name" 2>/dev/null || echo ERROR)" = "Stopped" ] || \
      mutate_with_ownership "$env" app_stop "$name" containerapp_stop_wait "$rg" "$name" || return 1
  done
  server="noetva-${env}-eus2-pg"
  [ "$(postgres_state "$rg" "$server" 2>/dev/null || echo ERROR)" = "Stopped" ] || \
    mutate_with_ownership "$env" pg_stop "$server" postgres_stop_wait "$rg" "$server" || return 1
}

lifecycle_state_of() {  # prints the state name, or UNINITIALIZED for an absent row
  local row
  row=$(lifecycle_row_read "$1" state) || return 1
  [ "$row" = "{}" ] && { echo "UNINITIALIZED"; return 0; }
  lc_json "$row" "d['state']"
}

# ---- PostgreSQL Flexible Server -----------------------------------------------

postgres_state() {  # prints Ready|Stopped|Starting|Stopping|..., or fails
  az postgres flexible-server show --resource-group "$1" --name "$2" --query state --output tsv
}

_wait_for_state() {  # _wait_for_state <getter> <expected> <timeout-s> <args...>
  local getter="$1" expected="$2" timeout="$3"; shift 3
  local waited=0 state
  while [ "$waited" -lt "$timeout" ]; do
    state=$("$getter" "$@" 2>/dev/null || echo "QUERY_ERROR")
    [ "$state" = "$expected" ] && return 0
    sleep 15; waited=$((waited + 15))
  done
  return 2
}

postgres_start_wait() {
  local rg="$1" server="$2"
  az postgres flexible-server start --resource-group "$rg" --name "$server" --no-wait --output none || return 1
  _wait_for_state postgres_state Ready 1200 "$rg" "$server"
}

postgres_stop_wait() {
  local rg="$1" server="$2"
  az postgres flexible-server stop --resource-group "$rg" --name "$server" --no-wait --output none || return 1
  _wait_for_state postgres_state Stopped 1200 "$rg" "$server"
}

# ---- Container Apps: app-level start/stop is the governed DORMANT mechanism (L-01/L-02)

containerapp_running_status() {
  az containerapp show --resource-group "$1" --name "$2" --query properties.runningStatus --output tsv
}

containerapp_start_wait() {
  local rg="$1" app="$2"
  az containerapp start --resource-group "$rg" --name "$app" --output none || return 1
  _wait_for_state containerapp_running_status Running 600 "$rg" "$app"
}

containerapp_stop_wait() {
  local rg="$1" app="$2"
  az containerapp stop --resource-group "$rg" --name "$app" --output none || return 1
  _wait_for_state containerapp_running_status Stopped 600 "$rg" "$app"
}

# ---- facts for decisions: emit JSON, or the literal ERROR (never "safe") -------

migration_executions_json() {  # full execution list, any order (L-09)
  az containerapp job execution list --resource-group "$1" --name "$2" \
    --query "[].{status: properties.status}" --output json 2>/dev/null || echo "ERROR"
}

deploy_runs_json() {  # azure-deploy.yml runs that are not completed (L-08); requires actions: read
  gh run list --workflow azure-deploy.yml --limit 50 --json displayTitle,status \
    --jq '[.[] | select(.status != "completed")]' 2>/dev/null || echo "ERROR"
}

http_status() { curl -s -o /dev/null -m 20 -w '%{http_code}' "$1" 2>/dev/null || echo "000"; }

# ---- read-only DB verification executor (CDD-095 s.13.5; run as id-verify-exec) ----

verify_job_name() { echo "noetva-$1-eus2-db-verify"; }

_verify_job_json() { az containerapp job show --resource-group "$1" --name "$2" --output json; }

# Starts the pinned verification job WITHOUT any override and waits for a
# terminal execution. Prints the execution name. Exit contract as above.
_verify_job_start_wait() {
  local rg="$1" job="$2" started name status waited=0
  started=$(az containerapp job start --resource-group "$rg" --name "$job" --output json) || return 1
  name=$(lc_json "$started" "d.get('name')")
  [ -n "$name" ] || return 2
  echo "$name" > "$NOETVA_VERIFY_EXECUTION_FILE"
  while [ "$waited" -lt 1200 ]; do
    status=$(az containerapp job execution show --resource-group "$rg" --name "$job" --job-execution-name "$name" \
      --query properties.status --output tsv 2>/dev/null || echo "QUERY_ERROR")
    case "$status" in Succeeded|Failed|Stopped|Degraded) return 0 ;; esac
    sleep 15; waited=$((waited + 15))
  done
  return 2
}

# verify_job_run <env> <rg> -> prints the ACCEPTED evidence JSON on stdout.
# Requires: NOETVA_VERIFY_CONTRACT_SHA256, NOETVA_VERIFY_EXECUTOR_PRINCIPAL_ID,
# an active ownership (the start is a mutation under that ownership).
verify_job_run() {
  local env="$1" rg="$2" job job_json execution_json evidence_file caller name tries=0
  job=$(verify_job_name "$env")
  job_json=$(_verify_job_json "$rg" "$job") || { echo "::error::cannot read the verify job definition" >&2; return 1; }
  lc_cli verify-contract --job-json "$job_json" --expected-contract-sha256 "$NOETVA_VERIFY_CONTRACT_SHA256" >/dev/null \
    || { echo "::error::verify job definition deviates from the pinned contract; not starting it" >&2; return 1; }
  NOETVA_VERIFY_EXECUTION_FILE=$(mktemp); export NOETVA_VERIFY_EXECUTION_FILE
  mutate_with_ownership "$env" verify_job_start "$job" _verify_job_start_wait "$rg" "$job" || return 1
  name=$(cat "$NOETVA_VERIFY_EXECUTION_FILE")
  execution_json=$(az containerapp job execution show --resource-group "$rg" --name "$job" --job-execution-name "$name" --output json) || return 1
  job_json=$(_verify_job_json "$rg" "$job") || return 1
  evidence_file=$(mktemp)
  az storage blob download --account-name "$NOETVA_LIFECYCLE_STORAGE_ACCOUNT" --container-name "verify-evidence-$env" \
    --name "$name.json" --file "$evidence_file" --auth-mode login --output none || { echo "::error::verify evidence not found" >&2; return 1; }
  # Activity-log ingestion lags; the start caller must be proven, never assumed.
  caller=""
  while [ -z "$caller" ] && [ "$tries" -lt 20 ]; do
    caller=$(az monitor activity-log list --resource-id "$(lc_json "$job_json" "d['id']")" --offset 2h \
      --query "[?operationName.value=='Microsoft.App/jobs/start/action' && status.value=='Succeeded'] | [0].caller" \
      --output tsv 2>/dev/null || true)
    [ -n "$caller" ] || { sleep 30; tries=$((tries + 1)); }
  done
  lc_cli verify-accept --job-json "$job_json" --execution-json "$execution_json" --evidence-json "$(cat "$evidence_file")" \
    --expected-contract-sha256 "$NOETVA_VERIFY_CONTRACT_SHA256" --start-caller "$caller" \
    --executor-principal-id "$NOETVA_VERIFY_EXECUTOR_PRINCIPAL_ID" >/dev/null \
    || { echo "::error::verify evidence rejected (E4)" >&2; return 1; }
  cat "$evidence_file"
}

# ---- monitor heartbeat (CDD-095 s.16) -------------------------------------------
# Posts through THIS environment's DCR. The DCR transformation stamps
# Environment itself; the posted value is ignored by design (F-06).
heartbeat_post() {  # heartbeat_post <outcome> <pg-state> <lifecycle-state> <ownership-condition>
  local body
  body=$(python3 -I -c 'import json,sys,datetime
print(json.dumps([{"TimeGenerated": datetime.datetime.now(datetime.timezone.utc).isoformat(),
  "RunId": sys.argv[1], "Outcome": sys.argv[2], "PgState": sys.argv[3], "LifecycleState": sys.argv[4],
  "OwnershipCondition": sys.argv[5]}]))' "${GITHUB_RUN_ID:-local}" "$1" "$2" "$3" "$4")
  az rest --method post --resource "https://monitor.azure.com" --url "$NOETVA_HEARTBEAT_INGEST_URL" \
    --headers "Content-Type=application/json" --body "$body" --output none
}
