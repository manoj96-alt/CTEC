#!/usr/bin/env bash
# Shared Azure-facing operations for every Noetva lifecycle workflow
# (CDD-095 AZCO-I1). This is the ONLY place lifecycle automation invokes
# `az`; decisions live in lifecycle_controller.py / ownership.py and are
# reached through lifecycle_cli.py. Sourced by the lifecycle workflows and
# by azure-deploy.yml / azure-golden-demo-restore.yml.
#
# Invariants (static-checked by validation/lifecycle_static_checks.py):
#   * Every Azure mutation runs inside `mutate_with_ownership` (V1-S2):
#     write-ahead intent -> mutation -> OBSERVED terminal success -> outcome.
#     ANY failure -- a non-zero CLI exit, timeout, polling or network error,
#     cancellation -- is OUTCOME_UNKNOWN: never evidence of non-mutation (F1).
#   * Taking over a held ownership requires proof that the previous owner's
#     GitHub run completed and settled; expiry alone never suffices (F4/F5).
#   * Every failed or unparseable query is a refusal, never "safe".
#   * Public workflow logs only ever receive PUBLIC-SAFE values: az output
#     is captured, never echoed raw (CDD-095 s.17).
#   * Only dev and demo are representable (H-10); prod is never addressable.
#
# NOTHING here has been executed against Azure in AZCO-I1 (source only).
set -euo pipefail

LIFECYCLE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

lc_cli() { python3 "$LIFECYCLE_DIR/lifecycle_cli.py" "$@"; }

# Clock and sleep go through these two functions so the V2 suite can drive
# time deterministically (by redefining them after sourcing this file).
lifecycle_utc_now() { date -u +%Y-%m-%dT%H:%M:%S+00:00; }
lifecycle_sleep() { sleep "$1"; }
NOETVA_POLL_SECONDS="${NOETVA_POLL_SECONDS:-15}"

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

# ---- per-environment Table Storage (B-02; CDD-096 s.9) ------------------------
# Two tables per environment. `state` (trusted fingerprint, integrity, READY,
# reconciliation record) lives in the PROTECTED noetvalifecycle<env> table that
# only id-lifecycle-<env> may write; the coordination row `ownership` lives in
# noetvaownership<env>. Any other row key is refused. No write ever spans both
# tables: each row is written alone, ETag-conditionally (CDD-096 s.9.4).

lifecycle_table() {  # lifecycle_table <env> <rowkey>
  lifecycle_require_env "$1" || return 1
  case "${2:-}" in
    state) echo "noetvalifecycle$1" ;;
    ownership) echo "noetvaownership$1" ;;
    *) echo "lifecycle_table: unknown row key '${2:-}'" >&2; return 1 ;;
  esac
}

# Reads one row. Prints the entity JSON (with Azure's `etag`), or `{}` when the
# ROW is genuinely absent. A missing TABLE, an authorization failure or any
# other error is a hard failure (L-20): exit 3 + ResourceNotFound is the only
# "absent" signal accepted, and TableNotFound is explicitly not.
lifecycle_row_read() {
  local env="$1" rowkey="$2" table out err rc
  table=$(lifecycle_table "$env" "$rowkey") || return 1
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
  table=$(lifecycle_table "$env" "$rowkey") || return 1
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

# Evidence that the CURRENT owner's run has completed (runner gone, its CLI
# processes dead), from the GitHub API. Any failure yields `{}` -> refusal.
_takeover_evidence_json() {  # <ownership-row-json>
  local run_id run
  run_id=$(lc_json "$1" "d.get('ownerRunId') or ''" 2>/dev/null || echo "")
  case "$run_id" in ''|local) echo '{}'; return 0 ;; esac
  run=$(gh run view "$run_id" --json status,updatedAt 2>/dev/null) || { echo '{}'; return 0; }
  python3 -I -c 'import json,sys
r=json.loads(sys.argv[1])
print(json.dumps({"priorRunCompleted": r.get("status") == "completed", "priorRunCompletedAt": (r.get("updatedAt") or "").replace("Z", "+00:00") or None}))' "$run"
}

ownership_acquire() {  # ownership_acquire <env> <kind>
  local env="$1" kind="$2" op result prior evidence='{}'
  op=$(lifecycle_new_id)
  prior=$(lifecycle_row_read "$env" ownership) || return 1
  if [ "$(lc_cli ownership status --ownership-row-json "$prior" | jq -r .held)" = "true" ]; then
    evidence=$(_takeover_evidence_json "$prior")
  fi
  result=$(_ownership_step "$env" acquire --operation-id "$op" --kind "$kind" --actor "${NOETVA_LIFECYCLE_ACTOR:-unknown}" \
    --run-id "${GITHUB_RUN_ID:-local}" --run-attempt "${GITHUB_RUN_ATTEMPT:-1}" --takeover-evidence-json "$evidence") || return 1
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
# Optional caller-set MUT_EXPECTED / MUT_PRIOR describe an update's intended
# and prior configuration (required for app_update / job_update, F3).
# The mutation function's exit code contract (F1):
#   0      = the expected TERMINAL state was OBSERVED
#   other  = OUTCOME_UNKNOWN. A failed CLI call, timeout, polling or network
#            failure is never treated as proof that nothing changed.
mutate_with_ownership() {
  local env="$1" kind="$2" target="$3" fn="$4"; shift 4
  local mid rc
  ownership_renew "$env" || { echo "::error::ownership invalid; refusing $kind on $target" >&2; return 1; }
  mid=$(lifecycle_new_id)
  _ownership_step "$env" intent --operation-id "$NOETVA_OPERATION_ID" --fencing-token "$NOETVA_FENCING_TOKEN" \
    --mutation-id "$mid" --mutation-kind "$kind" --target "$target" \
    --expected "${MUT_EXPECTED:-}" --prior "${MUT_PRIOR:-}" >/dev/null \
    || { echo "::error::could not persist mutation intent; $kind NOT issued" >&2; return 1; }
  rc=0
  MUT_ENV="$env" MUT_ID="$mid" "$fn" "$@" || rc=$?
  if [ "$rc" -eq 0 ] && _ownership_step "$env" outcome --operation-id "$NOETVA_OPERATION_ID" \
      --fencing-token "$NOETVA_FENCING_TOKEN" --mutation-id "$mid" >/dev/null; then
    return 0
  fi
  echo "::error::$kind outcome on $target is UNKNOWN; environment blocked until Reconcile (action=reconcile-mutation)" >&2
  ownership_mark_unknown "$env"
  return 2
}

# Inside a mutation function: attach the execution name / correlation ID to
# the pending intent (F3/F7). A no-op outside mutate_with_ownership.
mutation_record_detail() {  # [--execution NAME] [--correlation ID]
  [ -n "${MUT_ID:-}" ] || return 0
  _ownership_step "$MUT_ENV" detail --operation-id "$NOETVA_OPERATION_ID" --fencing-token "$NOETVA_FENCING_TOKEN" \
    --mutation-id "$MUT_ID" "$@" >/dev/null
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
    lifecycle_sleep "$NOETVA_POLL_SECONDS"; waited=$((waited + NOETVA_POLL_SECONDS))
  done
  return 2
}

postgres_start_wait() {
  local rg="$1" server="$2"
  az postgres flexible-server start --resource-group "$rg" --name "$server" --no-wait --output none || return 2
  _wait_for_state postgres_state Ready 1200 "$rg" "$server"
}

postgres_stop_wait() {
  local rg="$1" server="$2"
  az postgres flexible-server stop --resource-group "$rg" --name "$server" --no-wait --output none || return 2
  _wait_for_state postgres_state Stopped 1200 "$rg" "$server"
}

# ---- Container Apps: app-level start/stop is the governed DORMANT mechanism (L-01/L-02)

containerapp_running_status() {
  az containerapp show --resource-group "$1" --name "$2" --query properties.runningStatus --output tsv
}

containerapp_start_wait() {
  local rg="$1" app="$2"
  az containerapp start --resource-group "$rg" --name "$app" --output none || return 2
  _wait_for_state containerapp_running_status Running 600 "$rg" "$app"
}

containerapp_stop_wait() {
  local rg="$1" app="$2"
  az containerapp stop --resource-group "$rg" --name "$app" --output none || return 2
  _wait_for_state containerapp_running_status Stopped 600 "$rg" "$app"
}

# F3: the authorized update contract is {image, templateSha256 of the rest of
# the template}; see `lifecycle_cli.py contract-digest`.
containerapp_contract() { local j; j=$(az containerapp show --resource-group "$1" --name "$2" --output json) && lc_cli contract-digest --resource-json "$j"; }
containerapp_job_contract() { local j; j=$(az containerapp job show --resource-group "$1" --name "$2" --output json) && lc_cli contract-digest --resource-json "$j"; }

_contract_applied() {  # <contract-json> <image> <template-sha256>
  python3 -I -c 'import json,sys
d=json.loads(sys.argv[1])
raise SystemExit(0 if (d.get("image"), d.get("templateSha256"), d.get("provisioningState")) == (sys.argv[2], sys.argv[3], "Succeeded") else 1)' "$1" "$2" "$3" 2>/dev/null
}

# Update an app / job image under the recorded contract; success only when the
# read-back shows the requested image, a terminally Succeeded provisioning
# state AND an otherwise unchanged template (F1/F3).
containerapp_update_wait() {  # <rg> <app> <image> <template-sha256>
  local rg="$1" app="$2" image="$3" sha="$4" got
  az containerapp update --resource-group "$rg" --name "$app" --image "$image" --output none || return 2
  got=$(containerapp_contract "$rg" "$app" 2>/dev/null) || return 2
  _contract_applied "$got" "$image" "$sha" || return 2
}

containerapp_job_update_wait() {  # <rg> <job> <image> <template-sha256>
  local rg="$1" job="$2" image="$3" sha="$4" got
  az containerapp job update --resource-group "$rg" --name "$job" --image "$image" --output none || return 2
  got=$(containerapp_job_contract "$rg" "$job" 2>/dev/null) || return 2
  _contract_applied "$got" "$image" "$sha" || return 2
}

# Prints "<expected-json>\t<prior-json>\t<template-sha256>" for an image
# update, from the current contract (the MUT_EXPECTED / MUT_PRIOR pair).
update_contract_pair() {  # <contract-json> <new-image>
  python3 -I -c 'import json,sys
c=json.loads(sys.argv[1]); t=c["templateSha256"]
print(json.dumps({"image": sys.argv[2], "templateSha256": t}) + "\t" + json.dumps({"image": c["image"], "templateSha256": t}) + "\t" + t)' "$1" "$2"
}

# Start a (non-verify) job with NO override; record its execution name on the
# pending intent; success = that execution reached a terminal status. The
# execution name is also written to $NOETVA_LAST_EXECUTION_FILE for the caller.
containerapp_job_start_wait() {  # <rg> <job> <timeout-seconds>
  local rg="$1" job="$2" timeout="$3" started name status waited=0
  started=$(az containerapp job start --resource-group "$rg" --name "$job" --output json) || return 2
  name=$(lc_json "$started" "d.get('name')" 2>/dev/null || echo "")
  [ -n "$name" ] || return 2
  echo "$name" > "${NOETVA_LAST_EXECUTION_FILE:-/dev/null}"
  mutation_record_detail --execution "$name" || return 2
  while [ "$waited" -lt "$timeout" ]; do
    status=$(az containerapp job execution show --resource-group "$rg" --name "$job" --job-execution-name "$name" \
      --query properties.status --output tsv 2>/dev/null || echo "QUERY_ERROR")
    case "$status" in Succeeded|Failed|Stopped|Degraded) return 0 ;; esac
    lifecycle_sleep "$NOETVA_POLL_SECONDS"; waited=$((waited + NOETVA_POLL_SECONDS))
  done
  return 2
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

# Starts the pinned verification job WITHOUT any override, through ARM with a
# client-supplied correlation ID (recorded on the intent BEFORE the request),
# and waits for a terminal execution (F7). Writes the execution name and the
# correlation ID for verify_job_run.
_verify_job_start_wait() {  # <rg> <job> <job-resource-id>
  local rg="$1" job="$2" job_id="$3" corr started name status waited=0
  corr=$(lifecycle_new_id)
  mutation_record_detail --correlation "$corr" || return 2
  echo "$corr" > "$NOETVA_VERIFY_CORRELATION_FILE"
  started=$(az rest --method post --url "https://management.azure.com${job_id}/start?api-version=2024-03-01" \
    --headers "x-ms-correlation-request-id=$corr" --output json) || return 2
  name=$(lc_json "$started" "d.get('name')" 2>/dev/null || echo "")
  [ -n "$name" ] || return 2
  echo "$name" > "$NOETVA_VERIFY_EXECUTION_FILE"
  mutation_record_detail --execution "$name" || return 2
  while [ "$waited" -lt 1200 ]; do
    status=$(az containerapp job execution show --resource-group "$rg" --name "$job" --job-execution-name "$name" \
      --query properties.status --output tsv 2>/dev/null || echo "QUERY_ERROR")
    case "$status" in Succeeded|Failed|Stopped|Degraded) return 0 ;; esac
    lifecycle_sleep "$NOETVA_POLL_SECONDS"; waited=$((waited + NOETVA_POLL_SECONDS))
  done
  return 2
}

# verify_job_run <env> <rg> -> prints the ACCEPTED evidence JSON on stdout.
# Requires NOETVA_VERIFY_CONTRACT_SHA256, NOETVA_VERIFY_EXECUTOR_PRINCIPAL_ID and
# an active ownership (the start is a mutation under that ownership).
verify_job_run() {
  local env="$1" rg="$2" job job_json job_id execution_json evidence_file name corr since activity tries=0
  _require_digest_pinned_verify_image || return 1
  job=$(verify_job_name "$env")
  job_json=$(_verify_job_json "$rg" "$job") || { echo "::error::cannot read the verify job definition" >&2; return 1; }
  _verify_job_image_is_pinned "$job_json" || return 1
  lc_cli verify-contract --job-json "$job_json" --expected-contract-sha256 "$NOETVA_VERIFY_CONTRACT_SHA256" >/dev/null \
    || { echo "::error::verify job definition deviates from the pinned contract; not starting it" >&2; return 1; }
  job_id=$(lc_json "$job_json" "d['id']")
  NOETVA_VERIFY_EXECUTION_FILE=$(mktemp); NOETVA_VERIFY_CORRELATION_FILE=$(mktemp)
  export NOETVA_VERIFY_EXECUTION_FILE NOETVA_VERIFY_CORRELATION_FILE
  since=$(lifecycle_utc_now)
  mutate_with_ownership "$env" verify_job_start "$job" _verify_job_start_wait "$rg" "$job" "$job_id" || return 1
  name=$(cat "$NOETVA_VERIFY_EXECUTION_FILE"); corr=$(cat "$NOETVA_VERIFY_CORRELATION_FILE")
  execution_json=$(az containerapp job execution show --resource-group "$rg" --name "$job" --job-execution-name "$name" --output json) || return 1
  job_json=$(_verify_job_json "$rg" "$job") || return 1
  _verify_job_image_is_pinned "$job_json" || return 1
  evidence_file=$(mktemp)
  az storage blob download --account-name "$NOETVA_LIFECYCLE_STORAGE_ACCOUNT" --container-name "verify-evidence-$env" \
    --name "$name.json" --file "$evidence_file" --auth-mode login --output none || { echo "::error::verify evidence not found" >&2; return 1; }
  # Activity-log ingestion lags: retry acceptance for up to ~10 minutes; any
  # residual missing, extra or conflicting correlation is a rejection (F7).
  while :; do
    activity=$(az monitor activity-log list --resource-id "$job_id" --start-time "$since" --output json 2>/dev/null || echo "[]")
    if lc_cli verify-accept --job-json "$job_json" --execution-json "$execution_json" --evidence-json "$(cat "$evidence_file")" \
        --expected-contract-sha256 "$NOETVA_VERIFY_CONTRACT_SHA256" --activity-json "$activity" --correlation-id "$corr" \
        --started-execution-name "$name" --executor-principal-id "$NOETVA_VERIFY_EXECUTOR_PRINCIPAL_ID" >/dev/null; then
      cat "$evidence_file"; return 0
    fi
    tries=$((tries + 1))
    [ "$tries" -ge 20 ] && { echo "::error::verify evidence rejected (E4/F7): execution-specific start evidence not established" >&2; return 1; }
    lifecycle_sleep 30
  done
}

# CDD-096 s.8: trust is only ever established with a digest-pinned verify image.
_require_digest_pinned_verify_image() {
  [[ "${NOETVA_VERIFY_IMAGE:-}" =~ ^[^[:space:]@]+@sha256:[0-9a-f]{64}$ ]] && return 0
  echo "::error::NOETVA_VERIFY_IMAGE must be digest-pinned (<registry>/<repo>@sha256:<64 hex>); refusing" >&2
  return 1
}

# CDD-096 s.8 (P1-VM): the job must EXECUTE exactly the pinned digest. A tag in the
# job definition could be moved by a registry push, so an image that is not
# byte-for-byte NOETVA_VERIFY_IMAGE never produces evidence (checked before the
# start and again after the execution).
_verify_job_image_is_pinned() {  # <job-json>
  [ "$(echo "$1" | jq -r --arg img "${NOETVA_VERIFY_IMAGE:-}" \
      '[(.properties.template.containers // [])[].image, (.properties.template.initContainers // [])[].image] | (length > 0 and all(. == $img))' 2>/dev/null)" = true ] \
    && return 0
  echo "::error::the verify job does not run exactly NOETVA_VERIFY_IMAGE (digest); refusing" >&2
  return 1
}

# ---- F9: persisted Start verification --------------------------------------------

# Records THIS operation's verification in one ETag-conditional write: PASS
# marks the data chain verified; a mismatch records FAILED_START with the
# observed evidence and leaves the trusted fingerprint untouched. Returns 0
# only on PASS.
lifecycle_record_start_verification() {  # <env> <evidence-json>
  local env="$1" evidence="$2" row ownrow result
  _require_digest_pinned_verify_image || return 1
  row=$(lifecycle_row_read "$env" state) || return 1
  ownrow=$(lifecycle_row_read "$env" ownership) || return 1
  if ! result=$(lc_cli record-start-verification --environment "$env" --current-row-json "$row" --ownership-row-json "$ownrow" \
      --evidence-json "$evidence" --verify-image "$NOETVA_VERIFY_IMAGE" --actor "${NOETVA_LIFECYCLE_ACTOR:-unknown}" \
      --operation-id "$NOETVA_OPERATION_ID" --fencing-token "$NOETVA_FENCING_TOKEN" --workflow-run-id "${GITHUB_RUN_ID:-local}"); then
    echo "::error::start verification refused: $(lc_json "$result" "d.get('error')")" >&2
    return 1
  fi
  _write_cli_result "$env" state "$row" "$result" || return 1
  if [ "$(lc_json "$result" "d['verdict']")" != "PASS" ]; then
    echo "::error::$(lc_json "$result" "d['verdict']"): FAILED_START recorded; the trusted fingerprint is preserved and this failure stays unresolved until a separately authorized governed reconciliation (guide Part 39a)" >&2
    return 1
  fi
}

# ---- reconciliation (F2/F3): kind-specific observations, never re-issued ------

_reconcile_observe() {  # <rg> <kind> <target>; prints a JSON observation or null
  local rg="$1" kind="$2" target="$3" v
  case "$kind" in
    pg_start|pg_stop) v=$(postgres_state "$rg" "$target" 2>/dev/null) && jq -cn --arg v "$v" '{state:$v}' || echo null ;;
    app_start|app_stop) v=$(containerapp_running_status "$rg" "$target" 2>/dev/null) && jq -cn --arg v "$v" '{runningStatus:$v}' || echo null ;;
    app_update) containerapp_contract "$rg" "$target" 2>/dev/null || echo null ;;
    job_update) containerapp_job_contract "$rg" "$target" 2>/dev/null || echo null ;;
    verify_job_start|migration_job_start|golden_restore_start)
      az containerapp job execution list -g "$rg" -n "$target" --query "[].{name:name, status:properties.status, startTime:properties.startTime}" -o json 2>/dev/null \
        | jq -c '{executions: .}' || echo null ;;
    *) echo null ;;
  esac
}

_reconcile_resource_id() {  # <rg> <kind> <target>
  case "$2" in
    pg_*) az postgres flexible-server show -g "$1" -n "$3" --query id -o tsv ;;
    app_*) az containerapp show -g "$1" -n "$3" --query id -o tsv ;;
    *) az containerapp job show -g "$1" -n "$3" --query id -o tsv ;;
  esac
}

# Establishes the outcome of the pending intent from evidence (a)-(d) and, on
# APPLIED/NOT_APPLIED only, clears it and records the interrupted operation as
# failed so a governed retry can follow. AMBIGUOUS keeps everything blocked.
lifecycle_reconcile_pending() {  # <env> <rg>
  local env="$1" rg="$2" own kind target issued run_ev first second t1 t2 rid ops counts evidence result
  own=$(lifecycle_row_read "$env" ownership) || return 1
  kind=$(lc_json "$own" "d.get('pendingMutationKind') or ''"); target=$(lc_json "$own" "d.get('pendingMutationTarget') or ''")
  issued=$(lc_json "$own" "d.get('pendingMutationIssuedAt') or ''")
  [ -n "$kind" ] && [ -n "$target" ] || { echo "::error::no pending mutation to reconcile" >&2; return 1; }
  run_ev=$(_takeover_evidence_json "$own")
  first=$(_reconcile_observe "$rg" "$kind" "$target"); t1=$(lifecycle_utc_now)
  lifecycle_sleep "${NOETVA_RECONCILE_GAP_SECONDS:-330}"
  second=$(_reconcile_observe "$rg" "$kind" "$target"); t2=$(lifecycle_utc_now)
  rid=$(_reconcile_resource_id "$rg" "$kind" "$target" 2>/dev/null || echo "")
  ops=$([ -n "$rid" ] && az monitor activity-log list --resource-id "$rid" --start-time "$issued" --output json 2>/dev/null || echo "")
  counts=$(python3 -I -c 'import json,sys
raw=sys.argv[1]
if not raw:
    print(json.dumps({"nt": None, "starts": None})); raise SystemExit
ev=json.loads(raw); by={}
for e in ev:
    by.setdefault(e.get("correlationId"), set()).add((e.get("status") or {}).get("value", ""))
starts=sum(1 for e in ev if ((e.get("operationName") or {}).get("value") or "").lower()=="microsoft.app/jobs/start/action" and (e.get("status") or {}).get("value")=="Succeeded")
print(json.dumps({"nt": sum(1 for s in by.values() if not s & {"Succeeded","Failed","Canceled"}), "starts": starts}))' "$ops")
  evidence=$(jq -cn --argjson run "$run_ev" --argjson f "$first" --argjson s "$second" --arg t1 "$t1" --arg t2 "$t2" --argjson c "$counts" \
    '{priorRunCompleted: $run.priorRunCompleted, priorRunCompletedAt: $run.priorRunCompletedAt, firstAt: $t1, first: $f, secondAt: $t2, second: $s, activityNonTerminalOps: $c.nt, activityStartEvents: $c.starts}')
  if ! result=$(lc_cli ownership reconcile --ownership-row-json "$own" --evidence-json "$evidence"); then
    echo "::error::outcome of $kind on $target remains UNKNOWN: $(lc_json "$result" "d.get('error')")" >&2
    return 1
  fi
  # CDD-096 s.9.3: the PROTECTED reconciliation record (state table, written by
  # id-lifecycle only) precedes the ownership clear. If the clear then fails,
  # the intent stays unresolved and a rerun re-records the same verdict.
  lifecycle_metadata "$env" --reconciliation-json "$(jq -cn --arg k "$kind" --arg t "$target" \
      --arg m "$(lc_json "$own" "d.get('pendingMutationId') or ''")" --arg v "$(lc_json "$result" "d['verdict']")" \
      --arg d "$(lc_json "$result" "d['detail']")" '{kind:$k, target:$t, mutationId:$m, verdict:$v, detail:$d}')" >/dev/null || return 1
  lifecycle_row_write "$env" ownership "$(echo "$result" | jq -c .entity)" "$(lc_json "$own" "d['etag']")" || return 1
  echo "::notice::$kind on $target reconciled: $(lc_json "$result" "d['verdict']") ($(lc_json "$result" "d['detail']")). Nothing was re-issued."
  ownership_acquire "$env" RECONCILE_MUTATION || return 1
  lifecycle_fail_current_operation "$env" "interrupted operation reconciled: $kind $(lc_json "$result" "d['verdict']")" || return 1
  ownership_release "$env"
}

# ---- Stop sequence (callable steps; used by azure-lifecycle-stop.yml) -----------

lifecycle_stop_mode() { lc_cli stop-mode --environment "$1" --current-row-json "$(lifecycle_row_read "$1" state)" | jq -r .mode; }

lifecycle_stop_begin() {  # <env> <rg>  -- normal Stop from READY/IN_USE/FAILED_*
  local env="$1" rg="$2" state row mode
  state=$(lifecycle_state_of "$env") || return 1
  case "$state" in READY|IN_USE|FAILED_START|FAILED_STOP) ;; *) echo "::error::cannot stop from $state" >&2; return 1 ;; esac
  row=$(lifecycle_row_read "$env" state) || return 1
  lc_cli evaluate-stop --environment "$env" --current-row-json "$row" \
    --migration-executions-json "$(migration_executions_json "$rg" "noetva-${env}-eus2-migrate")" \
    --deploy-runs-json "$(deploy_runs_json)" >/dev/null || { echo "::error::stop preconditions refused" >&2; return 1; }
  mode=$(lifecycle_stop_mode "$env") || return 1
  lifecycle_export NOETVA_STOP_MODE "$mode"
  ownership_acquire "$env" STOP || return 1
  if [ "$mode" = "INTEGRITY_SHUTDOWN" ]; then
    lifecycle_stop_integrity_shutdown "$env" "$rg"
    return
  fi
  lifecycle_transition "$env" DRAIN_REQUESTED || return 1
  # Only a verified data chain is re-fingerprinted; PostgreSQL is never
  # restarted merely to (re-)establish a trusted fingerprint (F9).
  [ "$mode" = "CHECKPOINT" ] || return 0
  _stop_database_online "$env" "$rg"
}

# F9: an unresolved integrity failure never enters the Stop state machine (no
# DORMANT, no fingerprint). Apps and PostgreSQL are stopped (cost-safe); the
# FAILED_* state, the trusted fingerprint and the mismatch evidence remain.
lifecycle_stop_integrity_shutdown() {  # <env> <rg>
  lifecycle_contain "$1" "$2" || return 1
  lifecycle_metadata "$1" --pg-restopped --pg-monitor-state "" || return 1
  ownership_release "$1" || return 1
  echo "::warning::integrity failure unresolved: apps and PostgreSQL stopped; state, trusted fingerprint and evidence preserved (guide Part 39a)"
}

# The DORMANT fingerprint must come from the live database. If PostgreSQL is
# already Stopped (an interrupted Stop that stopped it, or a contained
# FAILED_START), start it under this STOP ownership before verification; the
# apps stop first, so no client connects. An unreadable state refuses.
_stop_database_online() {  # <env> <rg>
  local server="noetva-${1}-eus2-pg" pg
  pg=$(postgres_state "$2" "$server" 2>/dev/null || echo UNREADABLE)
  case "$pg" in
    Ready) return 0 ;;
    Stopped) mutate_with_ownership "$1" pg_start "$server" postgres_start_wait "$2" "$server" ;;
    *) echo "::error::PostgreSQL is $pg; the Stop cannot fingerprint it" >&2; return 1 ;;
  esac
}

# F4: governed recovery of a Stop abandoned in DRAIN_REQUESTED/STOPPING_*.
# Requires: journal consistency (the state row's operation is the STOP owner),
# no unresolved intent (reconcile first), and a takeover backed by proof that
# the previous Stop run completed and settled (enforced by ownership.py).
lifecycle_stop_recover_begin() {  # <env> <rg>
  local env="$1" rg="$2" state row own fe be pg
  state=$(lifecycle_state_of "$env") || return 1
  case "$state" in DRAIN_REQUESTED|STOPPING_APPLICATION|STOPPING_VERIFYING_DATA|STOPPING_DATABASE) ;;
    *) echo "::error::nothing to recover: state is $state" >&2; return 1 ;; esac
  row=$(lifecycle_row_read "$env" state) || return 1
  own=$(lifecycle_row_read "$env" ownership) || return 1
  [ "$(lc_json "$own" "d.get('ownerKind')")" = "STOP" ] && [ "$(lc_json "$own" "d.get('ownerOperationId')")" = "$(lc_json "$row" "d.get('operationId')")" ] \
    || { echo "::error::ownership and state journal are inconsistent; refusing recovery" >&2; return 1; }
  [ -z "$(lc_json "$own" "d.get('pendingMutationId') or ''")" ] && [ "$(lc_json "$own" "d.get('condition')")" = "CLEAR" ] \
    || { echo "::error::the interrupted Stop has an unresolved mutation: run Reconcile (action=reconcile-mutation) first" >&2; return 1; }
  fe=$(containerapp_running_status "$rg" "noetva-${env}-eus2-frontend" 2>/dev/null || echo UNREADABLE)
  be=$(containerapp_running_status "$rg" "noetva-${env}-eus2-backend" 2>/dev/null || echo UNREADABLE)
  pg=$(postgres_state "$rg" "noetva-${env}-eus2-pg" 2>/dev/null || echo UNREADABLE)
  case "$fe $be $pg" in *UNREADABLE*) echo "::error::actual app/database state could not be established; refusing recovery" >&2; return 1 ;; esac
  echo "recovering interrupted Stop from $state; observed frontend=$fe backend=$be postgres=$pg"
  ownership_acquire "$env" STOP || return 1
  lifecycle_fail_current_operation "$env" "interrupted Stop taken over for governed recovery" || return 1
  lifecycle_transition "$env" DRAIN_REQUESTED || return 1
  lifecycle_export NOETVA_STOP_MODE "$(lifecycle_stop_mode "$env")"
  [ "$NOETVA_STOP_MODE" = "CHECKPOINT" ] || return 0
  _stop_database_online "$env" "$rg"
}

lifecycle_stop_apps() {  # <env> <rg>  -- idempotent: already-Stopped apps are not touched
  local env="$1" rg="$2" app name
  lifecycle_transition "$env" STOPPING_APPLICATION || return 1
  for app in frontend backend; do
    name="noetva-${env}-eus2-${app}"
    [ "$(containerapp_running_status "$rg" "$name" 2>/dev/null || echo UNREADABLE)" = "Stopped" ] && continue
    mutate_with_ownership "$env" app_stop "$name" containerapp_stop_wait "$rg" "$name" || return 1
  done
  lifecycle_transition "$env" STOPPING_VERIFYING_DATA
}

lifecycle_stop_database() {  # <env> <rg> [verify-evidence-file, CHECKPOINT mode only]
  local env="$1" rg="$2" evidence="${3:-}" server="noetva-${1}-eus2-pg" mode
  local -a stopped_at=() fingerprint=()
  mode=$(lifecycle_stop_mode "$env") || return 1
  if [ "$mode" = "CHECKPOINT" ]; then
    _require_digest_pinned_verify_image || return 1
    [ -s "$evidence" ] || { echo "::error::a verified data chain requires its Stop checkpoint evidence" >&2; return 1; }
    fingerprint=(--fingerprint-evidence-json "$(cat "$evidence")" --verify-image "$NOETVA_VERIFY_IMAGE")
  fi
  lifecycle_transition "$env" STOPPING_DATABASE || return 1
  if [ "$(postgres_state "$rg" "$server" 2>/dev/null || echo UNREADABLE)" != "Stopped" ]; then
    mutate_with_ownership "$env" pg_stop "$server" postgres_stop_wait "$rg" "$server" || return 1
    stopped_at=(--pg-stopped-at "$(lifecycle_utc_now)")
  fi
  # When PostgreSQL was already stopped (recovery), its stop time is unknown:
  # none is recorded and the auto-restart risk is treated pessimistically.
  # NO_CHECKPOINT keeps the last trusted fingerprint unchanged (F9).
  lifecycle_transition "$env" DORMANT ${stopped_at[@]+"${stopped_at[@]}"} ${fingerprint[@]+"${fingerprint[@]}"} || return 1
  ownership_release "$env"
}

# F5: release an abandoned ownership on a STEADY environment without touching
# any resource, once its run is proven completed and no intent is unresolved.
lifecycle_release_abandoned() {  # <env>
  local env="$1" own state status
  state=$(lifecycle_state_of "$env") || return 1
  case "$state" in READY|IN_USE|DORMANT) ;; *) echo "::error::release-abandoned only applies to steady states (state is $state)" >&2; return 1 ;; esac
  own=$(lifecycle_row_read "$env" ownership) || return 1
  status=$(lc_cli ownership status --ownership-row-json "$own")
  [ "$(lc_json "$status" "d['held']")" = "True" ] && [ "$(lc_json "$status" "d['deadlinePassed']")" = "True" ] \
    || { echo "::error::no abandoned ownership to release" >&2; return 1; }
  ownership_acquire "$env" RECONCILE_MUTATION || return 1
  ownership_release "$env"
  echo "::notice::abandoned ownership released; no Azure resource was changed"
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
