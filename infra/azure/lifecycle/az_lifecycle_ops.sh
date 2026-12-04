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

# lc_json <json> <expression over d>; prints the result or fails. CDD-097 E97-2 s.3.1.3
# (G-3): a tree-walking interpreter over a default-deny grammar (lifecycle_cli.py
# json-eval); no eval/exec/compile path exists. Output contract unchanged from I1.
lc_json() { python3 "$LIFECYCLE_DIR/lifecycle_cli.py" json-eval "$1" "$2"; }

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
# AZCO-I3 (CDD-097 s.7.2; E97-1 s.5): the guarded I3 wrapper IS this function. Its
# guard is mandatory when the owner (read inside this call, never from the
# environment) is HIBERNATE/RESUME or the kind is i3_*: the protected intent,
# fence, state, step and generation must match, and the protected mutation ID
# becomes the ownership intent's ID. I1 owners with I1 kinds are unaffected.
mutate_with_ownership() {
  local env="$1" kind="$2" target="$3" fn="$4"; shift 4
  local mid rc renewed guarded=""
  renewed=$(_ownership_step "$env" renew --operation-id "$NOETVA_OPERATION_ID" --fencing-token "$NOETVA_FENCING_TOKEN") \
    || { echo "::error::ownership invalid; refusing $kind on $target" >&2; return 1; }
  if _i3_guard_applies "$renewed" "$kind"; then
    guarded=$(_i3_guard "$env" "$kind" "$target") || { echo "::error::I3 guard refused $kind on $target; nothing was issued" >&2; return 1; }
    mid="$guarded"
  else
    mid=$(lifecycle_new_id)
  fi
  _ownership_step "$env" intent --operation-id "$NOETVA_OPERATION_ID" --fencing-token "$NOETVA_FENCING_TOKEN" \
    --mutation-id "$mid" --mutation-kind "$kind" --target "$target" \
    --expected "${MUT_EXPECTED:-}" --prior "${MUT_PRIOR:-}" >/dev/null \
    || { echo "::error::could not persist mutation intent; $kind NOT issued" >&2; return 1; }
  rc=0
  MUT_ENV="$env" MUT_ID="$mid" MUT_KIND="$kind" MUT_I3_GUARDED="$guarded" "$fn" "$@" || rc=$?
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
    HIBERNATE_*) target=FAILED_HIBERNATE ;;
    RESUME_*) target=FAILED_RESUME ;;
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
    [ "$(containerapp_running_status "$rg" "$name" 2>/dev/null || echo ERROR)" = "Stopped" ] && continue
    [ "$(_i3_resource_state "$rg" app "$name")" = "absent" ] && continue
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

# =================== AZCO-I3: Deep Hibernation and governed Resume ===================
# CDD-095 s.11-s.15 as amended by CDD-097 and erratum E97-1. Nothing here has been
# executed against Azure (source only; RUNTIME-UNPROVEN until I3-RT V5/V6).

lifecycle_subscription_id() { az account show --query id --output tsv; }

# ---- protected fencing (CDD-097 s.7.2) ------------------------------------------

_i3_guard_applies() {  # <renewed-ownership-cli-json> <kind>
  case "$2" in i3_*) return 0 ;; esac
  case "$(lc_json "$1" "d['entity'].get('ownerKind') or ''")" in HIBERNATE|RESUME) return 0 ;; esac
  return 1
}

# Fresh observations the controller needs for R-ISO-1/R-ISO-2 (read-only).
_i3_facts() {  # <env> <kind>
  local env="$1" kind="$2" rg="rg-noetva-$1" pg fe be nt=0 ex job
  case "$kind" in
    i3_deploy|i3_hostname_add|i3_cert_create|i3_cert_delete)
      pg=$(postgres_state "$rg" "noetva-${env}-eus2-pg" 2>/dev/null || echo UNREADABLE)
      jq -cn --arg pg "$pg" '{postgresState: $pg}' ;;
    pg_start)
      fe=$(containerapp_running_status "$rg" "noetva-${env}-eus2-frontend" 2>/dev/null || echo UNREADABLE)
      be=$(containerapp_running_status "$rg" "noetva-${env}-eus2-backend" 2>/dev/null || echo UNREADABLE)
      for job in migrate db-verify golden-restore; do
        [ "$job" = golden-restore ] && [ "$env" != demo ] && continue
        ex=$(migration_executions_json "$rg" "noetva-${env}-eus2-$job")
        [ "$ex" = "ERROR" ] && { nt=""; break; }
        nt=$((nt + $(lc_json "$ex" "sum(1 for e in d if (e.get('status') or '') not in ('Succeeded','Failed','Stopped','Degraded'))")))
      done
      jq -cn --arg fe "$fe" --arg be "$be" --arg nt "$nt" '{frontendRunningStatus: $fe, backendRunningStatus: $be, jobExecutionsNonTerminal: (if $nt == "" then null else ($nt|tonumber) end)}' ;;
    *) echo '{}' ;;
  esac
}

_i3_guard() {  # <env> <kind> <target>; prints the protected mutation ID
  local env="$1" kind="$2" target="$3" row ownrow result
  row=$(lifecycle_row_read "$env" state) || return 1
  ownrow=$(lifecycle_row_read "$env" ownership) || return 1
  if ! result=$(lc_cli i3-guard --environment "$env" --current-row-json "$row" --ownership-row-json "$ownrow" \
      --operation-id "$NOETVA_OPERATION_ID" --fencing-token "$NOETVA_FENCING_TOKEN" --mutation-kind "$kind" \
      --target "$target" --expected "${MUT_EXPECTED:-}" --facts-json "$(_i3_facts "$env" "$kind")"); then
    echo "I3 guard: $(lc_json "$result" "d.get('error')")" >&2
    return 1
  fi
  lc_json "$result" "d['mutationId']"
}

# Every I3 wait function calls this FIRST: a direct call, another wrapper or a
# wrong kind never reaches Azure (E97-1 s.5, C-10).
_i3_require_guard() {  # <kind>
  [ -n "${MUT_I3_GUARDED:-}" ] && [ "${MUT_I3_GUARDED}" = "${MUT_ID:-}" ] && [ "${MUT_KIND:-}" = "$1" ] && return 0
  echo "::error::$1 refused: not running under the I3 guard of mutate_with_ownership" >&2
  return 1
}

_i3_state_step() {  # <env> <cli-subcommand> [args...]; ETag-conditional protected write (LIFECYCLE login)
  local env="$1" sub="$2"; shift 2
  local row ownrow result
  row=$(lifecycle_row_read "$env" state) || return 1
  ownrow=$(lifecycle_row_read "$env" ownership) || return 1
  if ! result=$(lc_cli "$sub" --environment "$env" --current-row-json "$row" --ownership-row-json "$ownrow" \
      --operation-id "$NOETVA_OPERATION_ID" --fencing-token "$NOETVA_FENCING_TOKEN" --actor "${NOETVA_LIFECYCLE_ACTOR:-unknown}" "$@"); then
    echo "$sub refused: $(lc_json "$result" "d.get('error')")" >&2
    return 1
  fi
  _write_cli_result "$env" state "$row" "$result" || return 1
  echo "$result"
}

i3_fence_write() { _i3_state_step "$1" i3-fence >/dev/null; }  # after every acquire/continue/takeover

i3_protect_intent() {  # <env> <kind> <target> [expected]  (step 1; expected = the alert's intended enabled value)
  _i3_state_step "$1" i3-protect-intent --mutation-kind "$2" --target "$3" --expected "${4:-}" --facts-json "$(_i3_facts "$1" "$2")" >/dev/null
}

i3_protect_clear() {  # <env>  (step 8: only after the ownership outcome was recorded)
  local mid row
  row=$(lifecycle_row_read "$1" state) || return 1
  mid=$(jq -r '(.protectedPendingMutation // "{}") | fromjson | (.mutationId // "")' <<<"$row") || return 1
  [ -n "$mid" ] || return 0
  _i3_state_step "$1" i3-protect-clear --mutation-id "$mid" >/dev/null
}

i3_record() {  # <env> <field> [value-json]
  _i3_state_step "$1" i3-record --field "$2" --value-json "${3:-}" >/dev/null
}

i3_acquire() {  # <env> <HIBERNATE|RESUME>
  ownership_acquire "$1" "$2" && i3_fence_write "$1"
}

i3_continue() {  # <env> <operation-id> <kind>: a later run (or leg) of the SAME operation
  lifecycle_export NOETVA_OPERATION_KIND "$3"
  ownership_continue "$1" "$2" && i3_fence_write "$1"
}

# ---- read-only probes --------------------------------------------------------------

_i3_resource_state() {  # <rg> <app|job|env> <name> -> absent | present:<provisioningState> | error
  local rg="$1" what="$2" name="$3" err rc=0 out
  err=$(mktemp)
  case "$what" in
    app) out=$(az containerapp show --resource-group "$rg" --name "$name" --query properties.provisioningState --output tsv 2>"$err") || rc=$? ;;
    job) out=$(az containerapp job show --resource-group "$rg" --name "$name" --query properties.provisioningState --output tsv 2>"$err") || rc=$? ;;
    env) out=$(az containerapp env show --resource-group "$rg" --name "$name" --query properties.provisioningState --output tsv 2>"$err") || rc=$? ;;
    *) rc=9 ;;
  esac
  if [ "$rc" -eq 0 ]; then echo "present:$out"
  elif [ "$rc" -eq 3 ] && grep -q "ResourceNotFound" "$err"; then echo "absent"
  else echo "error"; fi
  rm -f "$err"
}

_i3_wait_absent() {  # <rg> <app|job|env> <name>: two consecutive ResourceNotFound reads
  local seen=0 waited=0
  while [ "$waited" -lt 3600 ]; do
    if [ "$(_i3_resource_state "$1" "$2" "$3")" = "absent" ]; then
      seen=$((seen + 1)); [ "$seen" -ge 2 ] && return 0
    else
      seen=0
    fi
    lifecycle_sleep "$NOETVA_POLL_SECONDS"; waited=$((waited + NOETVA_POLL_SECONDS))
  done
  return 2
}

# CDD-097 s.9.1 / E97-1 s.6: the ONLY reference to the bootstrap job. Read-only;
# prints absent | present | unknown. Never passed to mutate_with_ownership.
bootstrap_job_present() {  # <env>
  local env="$1" err rc=0
  lifecycle_require_env "$env" 2>/dev/null || { echo unknown; return 0; }
  err=$(mktemp)
  az containerapp job show --resource-group "rg-noetva-$env" --name "noetva-$env-eus2-db-bootstrap" --query id --output tsv >/dev/null 2>"$err" || rc=$?
  if [ "$rc" -eq 0 ]; then echo present
  elif [ "$rc" -eq 3 ] && grep -q "ResourceNotFound" "$err"; then echo absent
  else echo unknown; fi
  rm -f "$err"
}

# Read-only ARM what-if of the Resume template (E97-1 s.6).
app_tier_whatif() {  # <rg> <parameters-file>
  az deployment group what-if --resource-group "$1" --template-file "$LIFECYCLE_DIR/../app-tier-resume.bicep" \
    --parameters "@$2" --result-format ResourceIdOnly --no-pretty-print --output json
}

# Capture-once manifest write to the immutable container (data-plane evidence
# writer, E97-1 C-1). Prints the blob version ID.
manifest_blob_upload() {  # <env> <file> <blob-name>
  local out
  out=$(az storage blob upload --account-name "$NOETVA_LIFECYCLE_STORAGE_ACCOUNT" --container-name "manifests-$1" --name "$3" \
    --file "$2" --overwrite false --auth-mode login --output json) || return 1
  lc_json "$out" "d.get('version_id') or d.get('versionId') or ''"
}

manifest_blob_read() {  # <env> <blob-name> <version-id> <out-file>  (independent read-back, id-lifecycle)
  az storage blob download --account-name "$NOETVA_LIFECYCLE_STORAGE_ACCOUNT" --container-name "manifests-$1" --name "$2" \
    --version-id "$3" --file "$4" --auth-mode login --output none
}

# ---- the seven I3 wait functions (E97-1 s.4; nothing else may mutate for I3) --------

hibernation_delete_wait() {  # <rg> <app|job|env> <name>
  _i3_require_guard i3_delete || return 1
  local rg="$1" what="$2" name="$3"
  if [ "$what" = app ]; then
    az containerapp delete --resource-group "$rg" --name "$name" --yes --output none || return 2
  elif [ "$what" = job ]; then
    az containerapp job delete --resource-group "$rg" --name "$name" --yes --output none || return 2
  elif [ "$what" = env ]; then
    az containerapp env delete --resource-group "$rg" --name "$name" --yes --output none || return 2
  else
    return 1
  fi
  _i3_wait_absent "$rg" "$what" "$name"
}

app_tier_deploy_wait() {  # <rg> <deployment-name> <parameters-file> <manifest-file> <stage>
  _i3_require_guard i3_deploy || return 1
  local rg="$1" name="$2" params="$3" manifest="$4" stage="$5" app live revs
  az deployment group create --resource-group "$rg" --name "$name" --template-file "$LIFECYCLE_DIR/../app-tier-resume.bicep" \
    --parameters "@$params" --output none || return 2
  # AM-R1: success only when every app's approved revision and configuration reconcile.
  for app in backend frontend; do
    live=$(az containerapp show --resource-group "$rg" --name "noetva-${MUT_ENV}-eus2-$app" --output json 2>/dev/null) || return 2
    revs=$(az containerapp revision list --resource-group "$rg" --name "noetva-${MUT_ENV}-eus2-$app" --all --output json 2>/dev/null) || return 2
    lc_cli revision-check --manifest-file "$manifest" --app "$app" --stage "$stage" --phase post --live-app-json "$live" \
      --revisions-json "$revs" >/dev/null || return 2
  done
}

managed_certificate_create_wait() {  # <rg> <cae> <hostname> <certificate-name>
  _i3_require_guard i3_cert_create || return 1
  local rg="$1" cae="$2" host="$3" cert="$4" waited=0 got
  az containerapp env certificate create --resource-group "$rg" --name "$cae" --hostname "$host" --validation-method CNAME \
    --certificate-name "$cert" --output none || return 2
  while [ "$waited" -lt 2700 ]; do
    got=$(az containerapp env certificate list --resource-group "$rg" --name "$cae" --managed-certificates-only \
      --query "[?name=='$cert'] | [0].[properties.provisioningState, properties.subjectName]" --output tsv 2>/dev/null || echo "QUERY_ERROR")
    [ "$got" = "$(printf 'Succeeded\t%s' "$host")" ] && return 0
    lifecycle_sleep "$NOETVA_POLL_SECONDS"; waited=$((waited + NOETVA_POLL_SECONDS))
  done
  return 2
}

managed_certificate_delete_wait() {  # <rg> <cae> <certificate-name>
  _i3_require_guard i3_cert_delete || return 1
  local rg="$1" cae="$2" cert="$3" seen=0 waited=0 got
  az containerapp env certificate delete --resource-group "$rg" --name "$cae" --certificate "$cert" --yes --output none || return 2
  while [ "$waited" -lt 1200 ]; do
    got=$(az containerapp env certificate list --resource-group "$rg" --name "$cae" --managed-certificates-only \
      --query "length([?name=='$cert'])" --output tsv 2>/dev/null || echo "QUERY_ERROR")
    if [ "$got" = "0" ]; then seen=$((seen + 1)); [ "$seen" -ge 2 ] && return 0; else seen=0; fi
    lifecycle_sleep "$NOETVA_POLL_SECONDS"; waited=$((waited + NOETVA_POLL_SECONDS))
  done
  return 2
}

hostname_add_wait() {  # <rg> <app> <hostname>
  _i3_require_guard i3_hostname_add || return 1
  local rg="$1" app="$2" host="$3"
  az containerapp hostname add --resource-group "$rg" --name "$app" --hostname "$host" --output none || return 2
  [ "$(az containerapp hostname list --resource-group "$rg" --name "$app" --query "[?name=='$host'] | [0].bindingType" --output tsv 2>/dev/null)" = "Disabled" ] || return 2
}

acr_digest_lock_wait() {  # <acr> <repository> <sha256:digest>
  _i3_require_guard i3_acr_lock || return 1
  local acr="$1" repo="$2" digest="$3"
  az acr repository update --name "$acr" --image "$repo@$digest" --delete-enabled false --write-enabled false --output none || return 2
  [ "$(az acr repository show --name "$acr" --image "$repo@$digest" --query "[changeableAttributes.deleteEnabled, changeableAttributes.writeEnabled]" --output tsv 2>/dev/null | tr -d '\r' | paste -sd' ' -)" = "false false" ] || return 2
}

migration_alert_set_wait() {  # <rg> <true|false>  (only this environment's migration alert)
  _i3_require_guard i3_alert_set || return 1
  local rg="$1" enabled="$2" name="noetva-${MUT_ENV}-eus2-alert-migration-job-failed"
  case "$enabled" in true|false) ;; *) return 1 ;; esac
  az monitor metrics alert update --resource-group "$rg" --name "$name" --enabled "$enabled" --output none || return 2
  [ "$(az monitor metrics alert show --resource-group "$rg" --name "$name" --query enabled --output tsv 2>/dev/null)" = "$enabled" ] || return 2
}

# ---- reconciliation observers for I3 kinds (read-only; CDD-097 s.7.3) --------------

i3_reconcile_observe() {  # <env> <kind> <target>; prints a JSON observation or null
  local env="$1" kind="$2" target="$3" rg="rg-noetva-$1" st name what
  name="${target##*/}"
  case "$kind" in
    i3_delete)
      case "$target" in */containerApps/*) what=app ;; */jobs/*) what=job ;; */managedEnvironments/*) what=env ;; *) echo null; return ;; esac
      st=$(_i3_resource_state "$rg" "$what" "$name")
      case "$st" in absent) echo '{"present":false}' ;; present:*) jq -cn --arg p "${st#present:}" '{present:true, provisioningState:$p}' ;; *) echo null ;; esac ;;
    i3_hostname_add)
      name="${target%%/hostname/*}"; name="${name##*/}"
      st=$(az containerapp hostname list --resource-group "$rg" --name "$name" --query "[?name=='${target##*/hostname/}'] | length(@)" --output tsv 2>/dev/null) \
        && jq -cn --arg n "$st" '{present: ($n == "1")}' || echo null ;;
    i3_cert_create|i3_cert_delete)
      st=$(az containerapp env certificate list --resource-group "$rg" --name "noetva-${env}-eus2-cae" --managed-certificates-only \
        --query "[?name=='$name'] | [0].properties.provisioningState" --output tsv 2>/dev/null) || { echo null; return; }
      if [ -z "$st" ]; then echo '{"present":false}'; else jq -cn --arg p "$st" '{present:true, provisioningState:$p}'; fi ;;
    i3_acr_lock)
      st=$(az acr repository show --name "noetva${env}eus2acr" --image "${target#acr:}" --query "[changeableAttributes.deleteEnabled, changeableAttributes.writeEnabled]" --output tsv 2>/dev/null | paste -sd' ' -) \
        && jq -cn --arg s "$st" '{locked: ($s == "false false")}' || echo null ;;
    i3_alert_set)
      st=$(az monitor metrics alert show --resource-group "$rg" --name "noetva-${env}-eus2-alert-migration-job-failed" --query enabled --output tsv 2>/dev/null) \
        && jq -cn --arg e "$st" '{enabled: ($e == "true")}' || echo null ;;
    i3_deploy)
      st=$(_i3_resource_state "$rg" env "noetva-${env}-eus2-cae")
      case "$st" in absent) echo '{"present":false}' ;; present:*) jq -cn --arg p "${st#present:}" '{present:true, provisioningState:$p, reconciled:false}' ;; *) echo null ;; esac ;;
    *) _reconcile_observe "$rg" "$kind" "$target" ;;
  esac
}

# ---- manifest capture, read-back and unit preparation (LIFECYCLE login unless noted) ----

i3_manifest_fetch() {  # <env> <out-file>: independent read-back by version + digest/content check
  local env="$1" out="$2" row
  row=$(lifecycle_row_read "$env" state) || return 1
  manifest_blob_read "$env" "$(lc_json "$row" "d.get('manifestBlobName') or ''")" "$(lc_json "$row" "d.get('manifestBlobVersionId') or ''")" "$out" || return 1
  lc_cli manifest-verify --environment "$env" --current-row-json "$row" --manifest-file "$out" \
    --verify-image "$NOETVA_VERIFY_IMAGE" --verify-contract-sha256 "$NOETVA_VERIFY_CONTRACT_SHA256" >/dev/null \
    || { echo "::error::MANIFEST_DIGEST_MISMATCH or invalid manifest: STOP (fail-closed)" >&2; return 1; }
}

# E-8/E-9/E-10 observations for the capture (LIFECYCLE login; read-only). OS values stay in the file.
i3_capture_observe_lifecycle() {  # <env> <rg> <out-file>
  local env="$1" rg="$2" out="$3" p="noetva-$1-eus2" sub d="$RUNNER_TEMP/capture" scope name type cicd
  mkdir -p "$d"
  sub=$(lifecycle_subscription_id) || return 1
  [ -n "${GITHUB_ACTIONS:-}" ] && echo "::add-mask::$sub"
  az containerapp show --resource-group "$rg" --name "$p-backend" --output json > "$d/backend.json" || return 1
  az containerapp show --resource-group "$rg" --name "$p-frontend" --output json > "$d/frontend.json" || return 1
  az containerapp job show --resource-group "$rg" --name "$p-migrate" --output json > "$d/migrate.json" || return 1
  az containerapp job show --resource-group "$rg" --name "$p-db-verify" --output json > "$d/dbverify.json" || return 1
  if [ "$env" = demo ]; then az containerapp job show --resource-group "$rg" --name "$p-golden-restore" --output json > "$d/golden.json" || return 1
  else echo null > "$d/golden.json"; fi
  az containerapp env show --resource-group "$rg" --name "$p-cae" --output json > "$d/env.json" || return 1
  cicd=$(az identity show --resource-group "$rg" --name "$p-id-cicd" --query principalId --output tsv) || return 1
  : > "$d/assignments.jsonl"
  while IFS=$'\t' read -r type name; do
    scope="/subscriptions/$sub/resourceGroups/$rg/providers/$type/$name"
    az role assignment list --scope "$scope" --output json | jq -c --arg n "$name" --arg t "$type" '{scopeName:$n, scopeType:$t, rows:.}' >> "$d/assignments.jsonl" || return 1
  done < <(lc_cli targets --environment "$env" | jq -r '.targets[] | [.type, .name] | @tsv')
  python3 -I - "$d" "$sub" "$cicd" "${NOETVA_VERIFY_EXECUTOR_PRINCIPAL_ID:-}" "$env" <<'PYEOF' > "$out" || return 1
import json, sys
d, sub, cicd, verify_exec, env = sys.argv[1:]
rd = lambda n: json.load(open(f"{d}/{n}.json"))
app = {k: rd(k) for k in ("backend", "frontend")}
domains = {}
for k, doc in app.items():
    cds = (((doc.get("properties") or {}).get("configuration") or {}).get("ingress") or {}).get("customDomains") or []
    if len(cds) != 1:
        raise SystemExit(f"{k}: exactly one custom domain is required for capture")
    domains[k] = {"hostname": cds[0].get("name"), "certificateName": (cds[0].get("certificateId") or "").rsplit("/", 1)[-1]}
keys = {cicd: "cicd", verify_exec: "verifyExec"}
assignments, c1, c3 = [], False, False
for line in open(f"{d}/assignments.jsonl"):
    scope = json.loads(line)
    for r in scope["rows"]:
        if (r.get("scope") or "").rsplit("/", 1)[-1] != scope["scopeName"]:
            continue  # inherited from a permanent scope; not part of the ephemeral set
        key = keys.get(r.get("principalId"))
        if key is None:
            raise SystemExit("E-9: an unexpected principal holds an assignment at an ephemeral scope")
        role = r.get("roleDefinitionName") or ""
        c1 = c1 or role == "Noetva CICD Environment Join"
        c3 = c3 or role == "Noetva CICD Secret Reference Read"
        assignments.append({"principalKey": key, "roleName": role, "scopeType": scope["scopeType"], "scopeName": scope["scopeName"],
                            "principalId": r["principalId"], "roleDefinitionId": r["roleDefinitionId"]})
print(json.dumps({"subscriptionId": sub, "backend": app["backend"], "frontend": app["frontend"], "migrate": rd("migrate"),
                  "goldenRestore": rd("golden"), "dbVerify": rd("dbverify"), "environment": rd("env"), "customDomains": domains,
                  "accessRestoration": {"c1Join": c1, "c3SecRef": c3,
                                        "assignments": sorted(assignments, key=lambda a: (a["scopeName"], a["roleName"]))}}))
PYEOF
}

i3_capture_observe_alert() {  # <env> <rg> <observed-file>  (HIBERNATION login; read-only)
  local enabled
  enabled=$(az monitor metrics alert show --resource-group "$2" --name "noetva-$1-eus2-alert-migration-job-failed" --query enabled --output tsv) || return 1
  case "$enabled" in true|false) ;; *) return 1 ;; esac
  jq -c --argjson e "$enabled" '. + {migrationAlert: {enabled: $e}}' "$3" > "$3.tmp" && mv "$3.tmp" "$3"
}

# ---- E-10 persistent inventory (CDD-097 s.8; erratum E97-2 s.4.2-s.4.6; read-only) ----
# Every read below is READ-only (C-1). A failed, throttled, partial or unparsable read
# fails the function (refusal), never an omission. Outputs are allowlisted rows written
# to $RUNNER_TEMP files; nothing is printed (no identifier reaches the log).

# Follows nextLink to exhaustion over one ARM list (az rest GET only); every raw page is
# piped straight into the allowlist filter and never stored or printed (E97-2 s.4.3).
_i3_arm_list() {  # <kind> <first-url>  -> prints the allowlisted rows as one JSON array
  local kind="$1" url="$2" rows='[]' page pages=0
  while [ -n "$url" ]; do
    pages=$((pages + 1)); [ "$pages" -le 100 ] || { echo "::error::E10-INCOMPLETE: more than 100 pages" >&2; return 1; }
    page=$(az rest --method get --url "$url" --output json | lc_cli inventory-page --kind "$kind") \
      || { echo "::error::E10-UNREADABLE or E10-KV-VALUE-PRESENT on a $kind page (nothing printed)" >&2; return 1; }
    rows=$(jq -c --argjson r "$rows" '$r + .rows' <<<"$page") || return 1
    url=$(jq -r '.nextLink // ""' <<<"$page") || return 1
  done
  echo "$rows"
}

i3_inventory_observe_lifecycle() {  # <env> <rg> <out-file>  (LIFECYCLE login)
  local env="$1" rg="$2" out="$3" p="noetva-$1-eus2" sub rgdoc listing subnet link secrets ids name idoc assignments policy budgets
  sub=$(lifecycle_subscription_id) || return 1
  [ -n "${GITHUB_ACTIONS:-}" ] && echo "::add-mask::$sub"
  rgdoc=$(az group show --name "$rg" --query "{id: id, provisioningState: properties.provisioningState}" --output json) || return 1
  listing=$(az resource list --resource-group "$rg" --query "[].{id: id, type: type, provisioningState: provisioningState}" --output json) || return 1
  subnet=$(az network vnet subnet show --resource-group "$rg" --vnet-name "$p-vnet" --name snet-postgres \
    --query "{id: id, provisioningState: provisioningState, delegations: delegations[].serviceName, addressPrefix: addressPrefix}" --output json) || return 1
  link=$(az network private-dns link vnet show --resource-group "$rg" --zone-name "$p.postgres.database.azure.com" --name "$p-pg-dns-link" \
    --query "{id: id, provisioningState: provisioningState, virtualNetwork: virtualNetwork.id, registrationEnabled: registrationEnabled}" --output json) || return 1
  secrets=$(_i3_arm_list kv-secrets "https://management.azure.com/subscriptions/$sub/resourceGroups/$rg/providers/Microsoft.KeyVault/vaults/$p-kv/secrets?api-version=2023-07-01") || return 1
  ids='{}'
  for name in $(lc_cli targets --environment "$env" | jq -r '.inventoryIdentities[]'); do
    idoc=$(az identity show --resource-group "$rg" --name "$name" --query "{id: id, principalId: principalId}" --output json) || return 1
    ids=$(jq -c --arg n "$name" --argjson d "$idoc" '. + {($n): $d}' <<<"$ids") || return 1
  done
  assignments=$(_i3_arm_list role-assignments "https://management.azure.com/subscriptions/$sub/resourceGroups/$rg/providers/Microsoft.Authorization/roleAssignments?api-version=2022-04-01") || return 1
  policy=$(az policy assignment show --name "azco-db-verify-$env" --resource-group "$rg" \
    --query "{id: id, policyDefinitionId: policyDefinitionId, enforcementMode: enforcementMode}" --output json) || return 1
  budgets=$(_i3_arm_list budgets "https://management.azure.com/subscriptions/$sub/resourceGroups/$rg/providers/Microsoft.Consumption/budgets?api-version=2023-11-01") || return 1
  jq -cn --argjson rg "$rgdoc" --argjson l "$listing" --argjson s "$subnet" --argjson k "$link" --argjson sec "$secrets" \
    --argjson i "$ids" --argjson a "$assignments" --argjson pol "$policy" --argjson b "$budgets" \
    '{resourceGroup: $rg, listing: $l, subnetPostgres: $s, dnsLink: $k, secrets: $sec, identities: $i, roleAssignments: $a, policyAssignment: $pol, budgets: $b}' > "$out"
}

i3_inventory_observe_hibernation() {  # <env> <rg> <out-file>  (HIBERNATION login)
  local env="$1" rg="$2" out="$3" p="noetva-$1-eus2" sub subnet kvdiag acrdiag
  sub=$(lifecycle_subscription_id) || return 1
  [ -n "${GITHUB_ACTIONS:-}" ] && echo "::add-mask::$sub"
  subnet=$(az network vnet subnet show --resource-group "$rg" --vnet-name "$p-vnet" --name snet-container-apps \
    --query "{id: id, provisioningState: provisioningState, delegations: delegations[].serviceName, addressPrefix: addressPrefix}" --output json) || return 1
  kvdiag=$(az monitor diagnostic-settings show --name diag-to-log-analytics \
    --resource "/subscriptions/$sub/resourceGroups/$rg/providers/Microsoft.KeyVault/vaults/$p-kv" --query "{id: id, workspaceId: workspaceId}" --output json) || return 1
  acrdiag=$(az monitor diagnostic-settings show --name diag-to-log-analytics \
    --resource "/subscriptions/$sub/resourceGroups/$rg/providers/Microsoft.ContainerRegistry/registries/noetva${env}eus2acr" --query "{id: id, workspaceId: workspaceId}" --output json) || return 1
  jq -cn --argjson s "$subnet" --argjson k "$kvdiag" --argjson a "$acrdiag" \
    '{subnetContainerApps: $s, diagnosticSettings: {keyVault: $k, registry: $a}}' > "$out"
}

# R14 at Resume entry (HIBERNATION login): the lock attributes of every manifest digest.
i3_acr_locks_observe() {  # <env> <manifest-file> <out-file>
  local repo digest attrs doc='{}'
  while IFS=$'\t' read -r repo digest; do
    attrs=$(az acr repository show --name "noetva$1eus2acr" --image "$repo@$digest" \
      --query "{deleteEnabled: changeableAttributes.deleteEnabled, writeEnabled: changeableAttributes.writeEnabled}" --output json) || return 1
    doc=$(jq -c --arg k "$repo@$digest" --argjson v "$attrs" '. + {($k): $v}' <<<"$doc") || return 1
  done < <(jq -r '.acrLocks[] | [.repository, .digest] | @tsv' "$2")
  echo "$doc" > "$3"
}

# Resume entry (E97-2 s.4.6): recompute E-10 from fresh reads and require equality with
# the captured manifest digests, and every digest still locked (R14). LIFECYCLE login;
# the HIBERNATION part and lock observation were written by the preceding steps.
i3_inventory_recompute() {  # <env> <manifest-file>
  lc_cli inventory-recompute --environment "$1" --manifest-file "$2" --lifecycle-file "$RUNNER_TEMP/inventory-lifecycle.json" \
    --hibernation-file "$RUNNER_TEMP/inventory-hibernation.json" >/dev/null || { echo "::error::E-10 recompute refused (no deployment)" >&2; return 1; }
  lc_cli acr-locks-check --manifest-file "$2" --observed-file "$RUNNER_TEMP/acr-locks.json" >/dev/null \
    || { echo "::error::E-7/R14: a manifest digest is no longer locked (no deployment)" >&2; return 1; }
}

# E97-2 s.4.4 (P-7) at RESUME_VERIFYING, LIFECYCLE login: PostgreSQL freshly observed Ready,
# both governed parameters equal the frozen contract; then the protected record that the
# verify_job_start guard requires. Values are compared, never printed.
i3_pg_config_verify() {  # <env> <rg>
  local env="$1" rg="$2" server="noetva-$1-eus2-pg" obs='{}' name value
  [ "$(postgres_state "$rg" "$server" 2>/dev/null || echo UNREADABLE)" = Ready ] \
    || { echo "::error::PG_CONFIG_UNREADABLE: PostgreSQL is not observed Ready" >&2; return 1; }
  for name in require_secure_transport azure.extensions; do
    value=$(az postgres flexible-server parameter show --resource-group "$rg" --server-name "$server" --name "$name" --query value --output tsv) \
      || { echo "::error::PG_CONFIG_UNREADABLE: $name" >&2; return 1; }
    obs=$(jq -c --arg n "$name" --arg v "$value" '. + {($n): $v}' <<<"$obs") || return 1
  done
  echo "$obs" > "$RUNNER_TEMP/pg-config.json"
  lc_cli pg-config-check --observed-file "$RUNNER_TEMP/pg-config.json" >/dev/null \
    || { echo "::error::$(lc_cli pg-config-check --observed-file "$RUNNER_TEMP/pg-config.json" | jq -r .error)" >&2; return 1; }
  i3_record "$env" pgConfigVerified "$(jq -c '{observed: .}' "$RUNNER_TEMP/pg-config.json")"
}

# One guarded unit, step 1 (LIFECYCLE login): advance to the unit's state by one
# validated transition if needed, compute the exact target and arguments into the DATA
# file $RUNNER_TEMP/unit.json (read back field by field by i3_unit_load; never sourced
# or executed, E97-2 s.3.1 rule 1), and write the protected intent. Prints SKIP when the
# observed state already equals the intended effect (nothing to issue) and DONE for the
# non-mutating P-7 check unit (E97-2 s.4.4).
i3_unit_prepare() {  # <env> <hibernate|resume> <kind> <state> <slot>
  local env="$1" wf="$2" kind="$3" want="$4" slot="$5" rg="rg-noetva-$1" p="noetva-$1-eus2"
  local out="$RUNNER_TEMP/unit.json" manifest="$RUNNER_TEMP/manifest.json" cur sub target="" host cert status m unit='{}'
  cur=$(lifecycle_state_of "$env") || return 1
  if [ "$cur" != "$want" ]; then lifecycle_transition "$env" "$want" || return 1; fi
  sub=$(lifecycle_subscription_id) || return 1
  [ -n "${GITHUB_ACTIONS:-}" ] && echo "::add-mask::$sub"
  i3_manifest_fetch "$env" "$manifest" || return 1
  m=$(cat "$manifest")
  case "$wf:$kind:$slot" in
    hibernate:i3_acr_lock:[0-9]*)
      unit=$(jq -c --arg acr "noetva${env}eus2acr" --argjson i "$slot" '.acrLocks[$i] | {ACR: $acr, REPO: .repository, DIGEST: .digest}' "$manifest") || return 1
      target="acr:$(jq -r '.REPO + "@" + .DIGEST' <<<"$unit")" ;;
    hibernate:i3_alert_set:disable)
      unit='{"ENABLED":"false"}'; target="/subscriptions/$sub/resourceGroups/$rg/providers/Microsoft.Insights/metricAlerts/$p-alert-migration-job-failed" ;;
    resume:i3_alert_set:restore)
      unit=$(jq -cn --arg e "$(lc_json "$m" "str(d['migrationAlert']['priorEnabled']).lower()")" '{ENABLED: $e}')
      target="/subscriptions/$sub/resourceGroups/$rg/providers/Microsoft.Insights/metricAlerts/$p-alert-migration-job-failed" ;;
    hibernate:i3_delete:app:*|hibernate:i3_delete:job:*|hibernate:i3_delete:env:*)
      local what="${slot%%:*}" name="${slot#*:}" type
      case "$what" in app) type=Microsoft.App/containerApps ;; job) type=Microsoft.App/jobs ;; env) type=Microsoft.App/managedEnvironments ;; esac
      [ "$(_i3_resource_state "$rg" "$what" "$name")" = "absent" ] && { echo SKIP; return 0; }
      unit=$(jq -cn --arg w "$what" --arg n "$name" --arg t "$type" '{WHAT: $w, NAME: $n, RTYPE: $t}')
      target="/subscriptions/$sub/resourceGroups/$rg/providers/$type/$name" ;;
    hibernate:i3_cert_delete:frontend|hibernate:i3_cert_delete:backend|resume:i3_cert_delete:frontend|resume:i3_cert_delete:backend|resume:i3_cert_create:frontend|resume:i3_cert_create:backend)
      cert=$(lc_json "$m" "d['customDomains']['$slot']['certificateName']"); host=$(lc_json "$m" "d['customDomains']['$slot']['hostname']")
      [ "$kind" = i3_cert_create ] && { i3_record "$env" certificateAttempt "{\"app\":\"$slot\"}" || return 1; }
      unit=$(jq -cn --arg c "$p-cae" --arg r "$cert" --arg h "$host" '{CAE: $c, CERT: $r, HOST: $h}')
      target="/subscriptions/$sub/resourceGroups/$rg/providers/Microsoft.App/managedEnvironments/$p-cae/managedCertificates/$cert" ;;
    resume:i3_hostname_add:frontend|resume:i3_hostname_add:backend)
      host=$(lc_json "$m" "d['customDomains']['$slot']['hostname']")
      unit=$(jq -cn --arg a "$p-$slot" --arg h "$host" '{APP: $a, HOST: $h}')
      target="/subscriptions/$sub/resourceGroups/$rg/providers/Microsoft.App/containerApps/$p-$slot/hostname/$host" ;;
    resume:i3_deploy:None|resume:i3_deploy:SniEnabled)
      local generation deployment
      generation=$(lc_json "$m" "d['generation']")
      lc_cli resume-parameters --manifest-file "$manifest" --stage "$slot" --revision-suffix "azco-$generation" --out-file "$RUNNER_TEMP/resume-parameters.json" >/dev/null || return 1
      deployment="azco-resume-$env-g$generation-$(echo "$slot" | tr 'A-Z' 'a-z')"
      unit=$(jq -cn --arg d "$deployment" --arg p "$RUNNER_TEMP/resume-parameters.json" --arg m "$manifest" --arg s "$slot" \
        '{DEPLOYMENT: $d, PARAMS: $p, MANIFEST: $m, STAGE: $s}')
      target="$deployment" ;;
    resume:app_stop:frontend|resume:app_stop:backend|resume:app_start:frontend|resume:app_start:backend)
      status=$(containerapp_running_status "$rg" "$p-$slot" 2>/dev/null || echo UNREADABLE)
      [ "$kind" = app_stop ] && [ "$status" = Stopped ] && { echo SKIP; return 0; }
      [ "$kind" = app_start ] && [ "$status" = Running ] && { echo SKIP; return 0; }
      unit=$(jq -cn --arg a "$p-$slot" '{APP: $a}'); target="$p-$slot" ;;
    resume:pg_start:database)
      status=$(postgres_state "$rg" "$p-pg" 2>/dev/null || echo UNREADABLE)
      if [ "$status" = Ready ]; then
        # R-ISO-2 still holds when nothing is issued: apps must be observed Stopped.
        [ "$(containerapp_running_status "$rg" "$p-frontend" 2>/dev/null)" = Stopped ] && [ "$(containerapp_running_status "$rg" "$p-backend" 2>/dev/null)" = Stopped ] \
          && { echo SKIP; return 0; }
        echo "::error::R-ISO-2: PostgreSQL is Ready while an app is not Stopped" >&2; return 1
      fi
      unit=$(jq -cn --arg s "$p-pg" '{SERVER: $s}'); target="$p-pg" ;;
    resume:pg_config_check:database)
      # E97-2 s.4.4 (P-7): read-only; no protected intent (nothing is mutated).
      i3_pg_config_verify "$env" "$rg" >&2 || return 1
      echo DONE; return 0 ;;
    resume:verify_job_start:database)
      target="$p-db-verify" ;;
    *) echo "::error::unit $wf:$kind:$slot is not authorized" >&2; return 1 ;;
  esac
  jq -c --arg t "$target" '. + {TARGET: $t}' <<<"$unit" > "$out" || return 1
  i3_protect_intent "$env" "$kind" "$target" "$(jq -r '.ENABLED // ""' "$out")" || return 1
  echo READY
}

# Reads the unit DATA file back into a closed set of shell variables (no evaluation of
# its content; an unknown or missing key is simply empty).
I3_UNIT_KEYS="ACR REPO DIGEST ENABLED WHAT NAME RTYPE CAE CERT HOST APP DEPLOYMENT PARAMS MANIFEST STAGE SERVER TARGET"
i3_unit_load() {
  local k v
  for k in $I3_UNIT_KEYS; do
    v=$(jq -r --arg k "$k" '.[$k] // ""' "$RUNNER_TEMP/unit.json") || return 1
    printf -v "$k" '%s' "$v"
    export "${k?}"
  done
}

# ---- governed reconciliation of an I3 intent (CDD-097 s.7.3) -----------------------

i3_pending_intent() {  # <env>: prints {kind, target, mutationId, source} or {}
  local own row
  own=$(lifecycle_row_read "$1" ownership) || return 1
  row=$(lifecycle_row_read "$1" state) || return 1
  python3 -I -c 'import json,sys
o, r = json.loads(sys.argv[1] or "{}"), json.loads(sys.argv[2] or "{}")
p = json.loads(r.get("protectedPendingMutation") or "{}")
if o.get("pendingMutationId"):
    print(json.dumps({"kind": o["pendingMutationKind"], "target": o["pendingMutationTarget"], "mutationId": o["pendingMutationId"], "source": "ownership"}))
elif p:
    print(json.dumps({"kind": p["kind"], "target": p["targetResourceId"], "mutationId": p["mutationId"], "source": "protected"}))
else:
    print("{}")' "$own" "$row"
}

# Observation step (run under the login that can read the target; read-only).
i3_reconcile_observe_pair() {  # <env> <out-file>
  local env="$1" out="$2" intent kind target first second t1 t2
  intent=$(i3_pending_intent "$env") || return 1
  kind=$(lc_json "$intent" "d.get('kind') or ''"); target=$(lc_json "$intent" "d.get('target') or ''")
  [ -n "$kind" ] || { echo "::error::no pending I3 intent to reconcile" >&2; return 1; }
  first=$(i3_reconcile_observe "$env" "$kind" "$target"); t1=$(lifecycle_utc_now)
  lifecycle_sleep "${NOETVA_RECONCILE_GAP_SECONDS:-330}"
  second=$(i3_reconcile_observe "$env" "$kind" "$target"); t2=$(lifecycle_utc_now)
  jq -cn --argjson f "$first" --argjson s "$second" --arg t1 "$t1" --arg t2 "$t2" '{first:$f, firstAt:$t1, second:$s, secondAt:$t2}' > "$out"
}

# Commit step (LIFECYCLE login): evidence (a)-(d), protected record FIRST (clears the
# protected intent), then the ownership clear, then the interrupted operation fails.
i3_reconcile_commit() {  # <env> <rg> <observations-file> <operation-kind>
  local env="$1" rg="$2" obs="$3" opkind="$4" intent own row run_ev rid ops nt evidence result source op
  intent=$(i3_pending_intent "$env") || return 1
  source=$(lc_json "$intent" "d.get('source') or ''")
  [ -n "$source" ] || { echo "::error::no pending intent" >&2; return 1; }
  own=$(lifecycle_row_read "$env" ownership) || return 1
  row=$(lifecycle_row_read "$env" state) || return 1
  run_ev=$(_takeover_evidence_json "$own")
  rid=$(lc_json "$intent" "d['target'] if d['target'].startswith('/subscriptions/') else ''")
  ops=$([ -n "$rid" ] && az monitor activity-log list --resource-id "${rid%%/hostname/*}" --offset 1d --output json 2>/dev/null || echo "[]")
  nt=$(python3 -I -c 'import json,sys
by={}
for e in json.loads(sys.argv[1] or "[]"):
    by.setdefault(e.get("correlationId"), set()).add((e.get("status") or {}).get("value", ""))
print(sum(1 for s in by.values() if not s & {"Succeeded","Failed","Canceled"}))' "$ops")
  evidence=$(jq -c --argjson run "$run_ev" --argjson nt "$nt" '. + {priorRunCompleted: $run.priorRunCompleted, priorRunCompletedAt: $run.priorRunCompletedAt, activityNonTerminalOps: $nt, activityStartEvents: 0}' "$obs")
  if [ "$source" = ownership ]; then
    result=$(lc_cli ownership reconcile --ownership-row-json "$own" --evidence-json "$evidence") \
      || { echo "::error::outcome remains UNKNOWN: $(lc_json "$result" "d.get('error')")" >&2; return 1; }
  else
    result=$(lc_cli i3-reconcile-verdict --environment "$env" --current-row-json "$row" --evidence-json "$evidence") \
      || { echo "::error::outcome remains UNKNOWN: $(lc_json "$result" "d.get('error')")" >&2; return 1; }
  fi
  lifecycle_metadata "$env" --reconciliation-json "$(jq -cn --arg k "$(lc_json "$intent" "d['kind']")" --arg t "$(lc_json "$intent" "d['target']")" \
      --arg m "$(lc_json "$intent" "d['mutationId']")" --arg v "$(lc_json "$result" "d['verdict']")" --arg d "$(lc_json "$result" "d['detail']")" \
      '{kind:$k, target:$t, mutationId:$m, verdict:$v, detail:$d}')" >/dev/null || return 1
  if [ "$source" = ownership ]; then
    lifecycle_row_write "$env" ownership "$(echo "$result" | jq -c .entity)" "$(lc_json "$own" "d['etag']")" || return 1
    ownership_acquire "$env" RECONCILE_MUTATION || return 1
  else
    op=$(lc_json "$own" "d.get('ownerOperationId') or ''")
    ownership_continue "$env" "$op" || return 1
  fi
  i3_fence_write "$env" || return 1
  lifecycle_fail_current_operation "$env" "interrupted $opkind reconciled: $(lc_json "$result" "d['verdict']")" || return 1
  ownership_release "$env"
  echo "::notice::$(lc_json "$intent" "d['kind']") reconciled: $(lc_json "$result" "d['verdict']"). Nothing was re-issued."
}

# ---- DNS observation (read-only; no Cloudflare credential exists anywhere) ----------

_dig_short() {  # <server> <name> <type>: one answer per line, or exit 1 on a failed query
  dig +short +time=5 +tries=2 "@$1" "$2" "$3" | sed 's/^"//; s/"$//'
}

# Builds the observation document for lc_cli dns-check. Every failed query becomes
# JSON null (absence unproven, a refusal), never an empty answer.
i3_dns_observe() {  # <env> <detach|attach> <out-file> <asuid-verification-id> [targets-json]
  local env="$1" mode="$2" out="$3" asuid="$4" targets="${5:-}" ns host ans ttl=0 t soa sources
  local -a nss=()
  [ -n "$targets" ] || targets='{}'
  while IFS= read -r ns; do [ -n "$ns" ] && nss+=("${ns%.}"); done < <(dig +short NS noetva.ai | sort)
  sources=("${nss[@]}")
  [ "$mode" = attach ] && sources+=(1.1.1.1 8.8.8.8 9.9.9.9)
  local doc
  doc=$(jq -cn --argjson t "$targets" --arg a "$asuid" '{nameservers: [], cname: {}, asuid: {}, targets: $t, asuidExpected: {}}')
  for ns in "${nss[@]}"; do doc=$(jq -c --arg n "$ns" '.nameservers += [$n]' <<<"$doc"); done
  for ns in "${sources[@]}"; do
    for host in $(lc_cli targets --environment "$env" | jq -r '.hostnames[]'); do
      doc=$(jq -c --arg a "$asuid" --arg h "$host" '.asuidExpected[$h] = $a' <<<"$doc")
      if ans=$(_dig_short "$ns" "$host" CNAME); then
        doc=$(jq -c --arg s "$ns" --arg h "$host" --arg v "$ans" '.cname[$s][$h] = ($v | split("\n") | map(select(length > 0)))' <<<"$doc")
      else
        doc=$(jq -c --arg s "$ns" --arg h "$host" '.cname[$s][$h] = null' <<<"$doc")
      fi
      case " ${nss[*]} " in *" $ns "*)
        if ans=$(_dig_short "$ns" "asuid.$host" TXT); then
          doc=$(jq -c --arg s "$ns" --arg h "$host" --arg v "$(head -1 <<<"$ans")" '.asuid[$s][$h] = (if $v == "" then null else $v end)' <<<"$doc")
        fi
        t=$(dig +noall +answer "@$ns" "$host" CNAME | awk '$2 ~ /^[0-9]+$/ {print $2}' | sort -n | tail -1)
        [ -n "$t" ] && [ "$t" -gt "$ttl" ] && ttl="$t" ;;
      esac
    done
  done
  soa=$(dig +short "@${nss[0]}" noetva.ai SOA | awk '{print $7}')
  jq -c --arg ttl "$ttl" --arg soa "$soa" '.observedTtlSeconds = (if $ttl == "0" then null else ($ttl|tonumber) end)
    | .negativeTtlSeconds = (if ($soa|test("^[0-9]+$")) then ($soa|tonumber) else null end)' <<<"$doc" > "$out"
}

# ---- workflow helpers (no Azure writes) ------------------------------------------

# CDD-097 s.11.2: an optional UUIDv4 correlation ID, validated before any login.
i3_validate_correlation() {  # <correlation-id-or-empty>
  [ -z "${1:-}" ] && return 0
  [[ "$1" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$ ]] && return 0
  echo "::error::correlation_id must be a lowercase UUIDv4" >&2
  return 1
}

# CDD-097 s.12.2: verify the read-back bytes against the signer workflow on main;
# then bind subject digest + predicate to the protected row (replay defence).
i3_attestation_verify() {  # <env> <read-back-file>
  local out="$RUNNER_TEMP/attestation-verify.json"
  gh attestation verify "$2" --repo manoj96-alt/CTEC \
    --signer-workflow manoj96-alt/CTEC/.github/workflows/azure-lifecycle-hibernate.yml --source-ref refs/heads/main \
    --cert-oidc-issuer https://token.actions.githubusercontent.com --deny-self-hosted-runners \
    --predicate-type https://noetva.ai/azco/manifest/v1 --format json > "$out" 2>/dev/null \
    || { echo "::error::ATTESTATION_UNAVAILABLE: no verifiable attestation (fail-closed; no waiver)" >&2; return 1; }
  lc_cli attestation-check --environment "$1" --current-row-json "$(lifecycle_row_read "$1" state)" --manifest-file "$2" \
    --verify-output-file "$out" >/dev/null || { echo "::error::ATTESTATION_MISMATCH (fail-closed)" >&2; return 1; }
}

# DNS-3: valid HTTPS on a custom hostname (trusted chain, CN/SAN match, notAfter > now + 30 d).
i3_https_valid() {  # <hostname>
  local host="$1" end
  curl -s -o /dev/null -m 20 "https://$host/" || return 1
  end=$(echo | openssl s_client -servername "$host" -connect "$host:443" -verify_return_error 2>/dev/null \
    | openssl x509 -noout -checkend 2592000 -checkhost "$host" 2>/dev/null) || return 1
  case "$end" in *"does match certificate"*) ;; *) return 1 ;; esac
  case "$end" in *"will not expire"*) return 0 ;; *) return 1 ;; esac
}

i3_operation_generation() { lc_json "$(lifecycle_row_read "$1" state)" "d.get('hibernationGeneration') or ''"; }

# ---- live target checks (read-only) ------------------------------------------------

# CDD-095 s.10.5 immediately before a delete (HIBERNATION login): the live document
# must pass the string-equal ID / subscription hash / tags / location / membership guard.
i3_guard_live_target() {  # <env> <rg> <app|job|env> <name> <resource-type>
  local live
  case "$3" in
    app) live=$(az containerapp show --resource-group "$2" --name "$4" --output json 2>/dev/null || echo ERROR) ;;
    job) live=$(az containerapp job show --resource-group "$2" --name "$4" --output json 2>/dev/null || echo ERROR) ;;
    env) live=$(az containerapp env show --resource-group "$2" --name "$4" --output json 2>/dev/null || echo ERROR) ;;
    *) return 1 ;;
  esac
  lc_cli target-guard --environment "$1" --resource-type "$5" --name "$4" --live-json "$live" --workflow-environment "${ENV_NAME:-}" >/dev/null \
    || { echo "::error::target guard refused $4 (not deleted)" >&2; return 1; }
}

# Returns 0 when the certificate exists AND passes the allowlist predicate, 1 when it is
# absent (ensure-absent: nothing to issue), and fails the step when it exists but violates it.
i3_guard_live_certificate() {  # <env> <rg> <cae> <certificate-name>
  local live
  live=$(az containerapp env certificate list --resource-group "$2" --name "$3" --managed-certificates-only \
    --query "[?name=='$4'] | [0]" --output json 2>/dev/null) || { echo "::error::certificates could not be listed" >&2; exit 1; }
  [ -z "$live" ] || [ "$live" = "null" ] && return 1
  lc_cli target-guard --environment "$1" --resource-type Microsoft.App/managedEnvironments/managedCertificates --name "$4" \
    --live-json "$live" --workflow-environment "${ENV_NAME:-}" >/dev/null || { echo "::error::certificate predicate refused $4" >&2; exit 1; }
}

i3_tier_all_present() {  # <env> <rg>: prints true|false (every allowlisted ephemeral resource exists)
  local type name what st ok=true
  while IFS=$'\t' read -r type name; do
    case "$type" in */containerApps) what=app ;; */jobs) what=job ;; *) what=env ;; esac
    st=$(_i3_resource_state "$2" "$what" "$name")
    case "$st" in present:*) ;; *) ok=false ;; esac
  done < <(lc_cli targets --environment "$1" | jq -r '.targets[] | [.type, .name] | @tsv')
  echo "$ok"
}

i3_require_tier_absent() {  # <env> <rg>
  local type name what
  while IFS=$'\t' read -r type name; do
    case "$type" in */containerApps) what=app ;; */jobs) what=job ;; *) what=env ;; esac
    [ "$(_i3_resource_state "$2" "$what" "$name")" = "absent" ] || { echo "::error::$name is not observed absent" >&2; return 1; }
  done < <(lc_cli targets --environment "$1" | jq -r '.targets[] | [.type, .name] | @tsv')
}

# Ordered guarded units of one phase (JSON array; PUBLIC-SAFE slot names only). Units
# whose state precedes the current state are omitted (a retry never goes backwards).
i3_plan_units() {  # <env> <delete|bind> <current-state> [retry-certificate-app]
  python3 -I - "$1" "$2" "$3" "${4:-}" <<'PYEOF'
import json, sys
env, phase, current, retry = sys.argv[1:]
p = f"noetva-{env}-eus2"
if phase == "delete":
    tier, cae = "HIBERNATE_DELETING_APPLICATION_TIER", "HIBERNATE_DELETING_ENVIRONMENT"
    order = [tier, cae]
    jobs = ["migrate", "db-verify"] + (["golden-restore"] if env == "demo" else [])
    u = [{"kind": "i3_alert_set", "state": tier, "slot": "disable", "login": "HIBERNATION"}]
    u += [{"kind": "i3_delete", "state": tier, "slot": f"app:{p}-{a}", "login": "HIBERNATION"} for a in ("frontend", "backend")]
    u += [{"kind": "i3_delete", "state": tier, "slot": f"job:{p}-{j}", "login": "HIBERNATION"} for j in jobs]
    u += [{"kind": "i3_cert_delete", "state": tier, "slot": a, "login": "HIBERNATION"} for a in ("frontend", "backend")]
    u += [{"kind": "i3_delete", "state": cae, "slot": f"env:{p}-cae", "login": "HIBERNATION"}]
elif phase == "bind":
    order = ["RESUME_BINDING_HOSTNAMES", "RESUME_ISSUING_CERTIFICATES", "RESUME_BINDING_CERTIFICATES",
             "RESUME_STARTING_DATABASE", "RESUME_VERIFYING"]
    u = [{"kind": "i3_hostname_add", "state": order[0], "slot": a, "login": "HIBERNATION"} for a in ("frontend", "backend")]
    for a in ("frontend", "backend"):
        if retry == a:
            u.append({"kind": "i3_cert_delete", "state": order[1], "slot": a, "login": "HIBERNATION"})
        u.append({"kind": "i3_cert_create", "state": order[1], "slot": a, "login": "HIBERNATION"})
    u.append({"kind": "i3_deploy", "state": order[2], "slot": "SniEnabled", "login": "HIBERNATION"})
    u += [{"kind": "app_stop", "state": order[3], "slot": a, "login": "LIFECYCLE"} for a in ("frontend", "backend")]
    u.append({"kind": "pg_start", "state": order[3], "slot": "database", "login": "LIFECYCLE"})
    # E97-2 s.4.4 (P-7): the governed PostgreSQL configuration, read-only, after PostgreSQL is
    # Ready and before db-verify (the verify_job_start guard requires its protected record).
    u.append({"kind": "pg_config_check", "state": order[4], "slot": "database", "login": "LIFECYCLE"})
    u.append({"kind": "verify_job_start", "state": order[4], "slot": "database", "login": "VERIFY_EXEC"})
    u += [{"kind": "app_start", "state": order[4], "slot": a, "login": "LIFECYCLE"} for a in ("backend", "frontend")]
    u.append({"kind": "i3_alert_set", "state": order[4], "slot": "restore", "login": "HIBERNATION"})
else:
    raise SystemExit(f"unknown phase {phase}")
if current not in order:
    raise SystemExit(f"phase {phase} is not permitted from {current}")
print(json.dumps([x for x in u if order.index(x["state"]) >= order.index(current)]))
PYEOF
}

# ---- Resume checkpoints (LIFECYCLE login unless noted; read-only except state writes) ----

# RESUME_RECREATING_APPLICATION_TIER: every workload reconciles (AM-R1 + E-8 digests and
# identities), and the recreated environment's verification ID equals the manifest AND
# the protected authoritative asuid TXT on every Cloudflare nameserver (s.15.1 step 2).
i3_verify_recreated() {  # <env> <rg> <manifest-file>
  local env="$1" rg="$2" manifest="$3" p="noetva-$1-eus2" app live revs job jd want got vid ns
  for app in backend frontend; do
    live=$(az containerapp show --resource-group "$rg" --name "$p-$app" --output json) || return 1
    revs=$(az containerapp revision list --resource-group "$rg" --name "$p-$app" --all --output json) || return 1
    lc_cli revision-check --manifest-file "$manifest" --app "$app" --stage None --phase post --live-app-json "$live" --revisions-json "$revs" >/dev/null \
      || { echo "::error::$app does not reconcile with the approved configuration" >&2; return 1; }
  done
  for job in migrate golden-restore; do
    [ "$job" = golden-restore ] && [ "$env" != demo ] && continue
    jd=$(az containerapp job show --resource-group "$rg" --name "$p-$job" --output json) || return 1
    python3 -I -c 'import json,sys
job, m, env, which = json.loads(sys.argv[1]), json.load(open(sys.argv[2])), sys.argv[3], sys.argv[4]
key, ident = ("migrate", "migration") if which == "migrate" else ("goldenRestore", "goldenRestore")
want = f"noetva{env}eus2acr.azurecr.io/noetva/backend@" + m["images"][key]
cs = ((job.get("properties") or {}).get("template") or {}).get("containers") or []
ids = [k.lower() for k in ((job.get("identity") or {}).get("userAssignedIdentities") or {})]
raise SystemExit(0 if len(cs) == 1 and cs[0].get("image") == want and ids == [m["identities"][ident].lower()] else 1)' "$jd" "$manifest" "$env" "$job" \
      || { echo "::error::$job does not run exactly its manifest digest under its recorded identity (E-8)" >&2; return 1; }
  done
  vid=$(az containerapp env show --resource-group "$rg" --name "$p-cae" --query "properties.customDomainConfiguration.customDomainVerificationId" --output tsv) || return 1
  [ "$vid" = "$(lc_json "$(cat "$manifest")" "d['customDomainVerificationId']")" ] || { echo "::error::VERIFICATION_ID_CHANGED" >&2; return 1; }
  for ns in $(dig +short NS noetva.ai); do
    for host in $(lc_cli targets --environment "$env" | jq -r '.hostnames[]'); do
      [ "$(_dig_short "${ns%.}" "asuid.$host" TXT | head -1)" = "$vid" ] || { echo "::error::asuid.$host differs at ${ns%.} (VERIFICATION_ID_CHANGED)" >&2; return 1; }
    done
  done
}

# CDD-097 s.10.2(a): assignments listed at EXACTLY each ephemeral scope.
i3_access_observe() {  # <env> <rg> <out-file>
  local sub type name scope
  sub=$(lifecycle_subscription_id) || return 1
  [ -n "${GITHUB_ACTIONS:-}" ] && echo "::add-mask::$sub"
  echo '{}' > "$3"
  while IFS=$'\t' read -r type name; do
    scope="/subscriptions/$sub/resourceGroups/$2/providers/$type/$name"
    az role assignment list --scope "$scope" --output json \
      | jq -c --arg n "$name" --slurpfile acc "$3" '$acc[0] + {($n): [.[] | {principalId, roleDefinitionId, principalType, scope}]}' > "$3.tmp" || return 1
    mv "$3.tmp" "$3"
  done < <(lc_cli targets --environment "$1" | jq -r '.targets[] | [.type, .name] | @tsv')
  jq -c '{assignments: ., otherEnvironmentPrincipals: []}' "$3" > "$3.tmp" && mv "$3.tmp" "$3"
}

# CDD-097 s.10.2(d): the probe run is the CDD-096 probe workflow on main, for this
# environment, created after the recreation and completed; its VERDICT is acceptable.
i3_probe_check() {  # <env> <run-id> <recreated-at>
  local meta log="$RUNNER_TEMP/probe.log" u
  [[ "$2" =~ ^[0-9]{1,20}$ ]] || { echo "::error::probe_run_id must be a numeric run ID" >&2; return 1; }
  meta=$(gh api "repos/manoj96-alt/CTEC/actions/runs/$2" --jq '{path, head_branch, status, created_at}') || return 1
  python3 -I -c 'import json,sys,datetime as d
m=json.loads(sys.argv[1]); t=lambda s: d.datetime.fromisoformat(s.replace("Z","+00:00"))
ok = m.get("path")==".github/workflows/azure-cicd-permission-probe.yml" and m.get("head_branch")=="main" and m.get("status")=="completed" and t(m["created_at"]) > t(sys.argv[2])
raise SystemExit(0 if ok else 1)' "$meta" "$3" || { echo "::error::the probe run is not a completed main-branch probe created after the recreation" >&2; return 1; }
  # E97-2 O-5: bound to the environment through the deployments API (statuses of the
  # run's head-SHA deployments), AND the log binding below (both must hold).
  local sha env deps="$RUNNER_TEMP/probe-deployments.json" doc='{}' urls
  sha=$(gh api "repos/manoj96-alt/CTEC/actions/runs/$2" --jq .head_sha) || return 1
  [[ "$sha" =~ ^[0-9a-f]{40}$ ]] || { echo "::error::the probe run head SHA could not be read" >&2; return 1; }
  for env in dev demo; do
    urls=$(gh api "repos/manoj96-alt/CTEC/deployments?environment=$env&sha=$sha&per_page=100" --jq '[.[].statuses_url]' 2>/dev/null) || return 1
    doc=$(jq -c --arg e "$env" '. + {($e): []}' <<<"$doc")
    for u in $(jq -r '.[]' <<<"$urls"); do
      doc=$(jq -c --arg e "$env" --argjson s "$(gh api "${u#https://api.github.com/}?per_page=100" --jq '[.[] | .log_url, .target_url]')" '.[$e] += $s' <<<"$doc") || return 1
    done
  done
  echo "$doc" > "$deps"
  lc_cli probe-deployment-check --environment "$1" --run-id "$2" --deployments-file "$deps" >/dev/null \
    || { echo "::error::the probe run is not bound to $1 (deployments API)" >&2; return 1; }
  gh run view "$2" --repo manoj96-alt/CTEC --log > "$log" || return 1
  grep -q "ENV_NAME: $1\$" "$log" && ! grep -q "ENV_NAME: $([ "$1" = dev ] && echo demo || echo dev)\$" "$log" \
    || { echo "::error::the probe run is not for $1" >&2; return 1; }
  lc_cli probe-verdict-check --environment "$1" --log-file "$log" >/dev/null || { echo "::error::probe verdict not acceptable" >&2; return 1; }
}

# s.10.2(e): the verify executor can read the redeployed db-verify job (VERIFY_EXEC login).
i3_verify_exec_can_read() { az containerapp job show --resource-group "$2" --name "noetva-$1-eus2-db-verify" --query id --output tsv >/dev/null; }

# CDD-095 s.15.1 failure containment for an ended Resume (FAILED_RESUME, ownership
# released): CONTAINMENT stops the apps and PostgreSQL; the environment is retained.
i3_resume_contain() {  # <env> <rg>
  ownership_acquire "$1" CONTAINMENT || return 1
  i3_fence_write "$1" || return 1
  lifecycle_contain "$1" "$2" || return 1
  lifecycle_metadata "$1" --pg-restopped --pg-monitor-state "" || return 1
  ownership_release "$1"
}

i3_print_cname_targets() {  # <env> <rg>: the exact records the operator creates (PUBLIC-SAFE targets)
  local app fqdn host
  for app in frontend backend; do
    fqdn=$(az containerapp show --resource-group "$2" --name "noetva-$1-eus2-$app" --query properties.configuration.ingress.fqdn --output tsv) || return 1
    host=$(lc_cli targets --environment "$1" | jq -r ".hostnames.$app")
    echo "::notice::CNAME $host -> $fqdn (DNS-only; never proxied)"
  done
}

# AM-R1 pre-deploy check (HIBERNATION login; read-only): an existing app must already be
# exactly the approved revision and configuration, otherwise REVISION_CONFLICT /
# APP_CONFIG_CONFLICT and NOTHING is deployed. No fallback suffix exists.
i3_revision_precheck() {  # <env> <rg> <manifest-file> <stage>
  local app name live revs
  for app in backend frontend; do
    name="noetva-$1-eus2-$app"
    case "$(_i3_resource_state "$2" app "$name")" in
      absent) continue ;;
      present:*) ;;
      *) echo "::error::$name could not be read" >&2; return 1 ;;
    esac
    live=$(az containerapp show --resource-group "$2" --name "$name" --output json) || return 1
    revs=$(az containerapp revision list --resource-group "$2" --name "$name" --all --output json) || return 1
    lc_cli revision-check --manifest-file "$3" --app "$app" --stage "$4" --phase pre --live-app-json "$live" --revisions-json "$revs" >/dev/null \
      || { echo "::error::$name: REVISION_CONFLICT or APP_CONFIG_CONFLICT (nothing deployed)" >&2; return 1; }
  done
}

# 0 = issued (Succeeded, subject = host); 1 = absent; a FAILED or other certificate stops
# the step: its retry needs bind with retry_certificate (second and last attempt).
i3_certificate_ready() {  # <rg> <cae> <certificate-name> <hostname>
  local got
  got=$(az containerapp env certificate list --resource-group "$1" --name "$2" --managed-certificates-only \
    --query "[?name=='$3'] | [0].[properties.provisioningState, properties.subjectName]" --output tsv 2>/dev/null) \
    || { echo "::error::certificates could not be listed" >&2; exit 1; }
  [ -z "$got" ] && return 1
  [ "$got" = "$(printf 'Succeeded\t%s' "$4")" ] && return 0
  echo "::error::certificate $3 is not usable ($got): rerun bind with retry_certificate (CDD-095 s.15.1: at most 2 attempts)" >&2
  exit 1
}

i3_recreated_targets() {  # <env> <rg>: {"<G-1 hostname>": "<recreated app default FQDN>"} for the attach gate
  local fe be
  fe=$(az containerapp show --resource-group "$2" --name "noetva-$1-eus2-frontend" --query properties.configuration.ingress.fqdn --output tsv) || return 1
  be=$(az containerapp show --resource-group "$2" --name "noetva-$1-eus2-backend" --query properties.configuration.ingress.fqdn --output tsv) || return 1
  lc_cli targets --environment "$1" | jq -c --arg fe "$fe" --arg be "$be" '{(.hostnames.frontend): $fe, (.hostnames.backend): $be}'
}

i3_reconcile_is_i3() {  # <env>: 0 when the pending intent belongs to the I3 reconciliation path
  local intent state
  intent=$(i3_pending_intent "$1") || return 0
  state=$(lifecycle_state_of "$1") || return 0
  case "$(lc_json "$intent" "d.get('kind') or ''")" in i3_*) return 0 ;; esac
  [ "$(lc_json "$intent" "d.get('source') or ''")" = protected ] && return 0
  [ -n "$(lc_json "$(lifecycle_row_read "$1" state)" "d.get('protectedPendingMutation') or ''")" ] && return 0
  case "$state" in HIBERNATE_*|RESUME_*|HIBERNATED|FAILED_HIBERNATE|FAILED_RESUME) return 0 ;; esac
  return 1
}
