#!/usr/bin/env bash
# nonprod_lib.sh -- shared helper for the NonProd Operating Model scripts
# (CDD-097 Amendment E97-5). Sourced by start-dev.sh, start-demo.sh and stop-all.sh.
#
# Preconditions, state reads, waits, intent records, lock and logging only.
# The only az commands used are the closed set of E97-5 s.4, as corrected by
# Erratum E97-6 s.2 (Container Apps start/stop via az resource invoke-action). Nothing here creates,
# deletes or reconfigures an Azure resource. Never prints subscription, tenant,
# principal, client or resource IDs. Compatible with macOS /bin/bash 3.2 and bash 5.

set -euo pipefail
set +x
umask 077

NPOM_SUBSCRIPTION_NAME="Noetva NonProd"
NPOM_LIFECYCLE_RG="rg-noetva-lifecycle"
NPOM_STATE_DIR="${NOETVA_NONPROD_STATE_DIR:-$HOME/Library/Application Support/Noetva/azure-nonprod}"
NPOM_POLL_SECONDS="${NOETVA_NONPROD_POLL_SECONDS:-15}"
NPOM_PG_TIMEOUT="${NOETVA_NONPROD_PG_TIMEOUT:-1200}"
NPOM_APP_TIMEOUT="${NOETVA_NONPROD_APP_TIMEOUT:-600}"
NPOM_HTTP_TIMEOUT="${NOETVA_NONPROD_HTTP_TIMEOUT:-300}"
NPOM_CMD_TIMEOUT="${NOETVA_NONPROD_CMD_TIMEOUT:-900}"
NPOM_NOTIFY="${NOETVA_NONPROD_NOTIFY:-1}"
NPOM_GUARD_MIN_AGE=518400 # 6 days (E97-5 s.8); intentionally not configurable
NPOM_GUARD_MAX_AGE=7689600 # 89 days: older stop records exceed activity-log retention (90 days)
NPOM_GUARD_CONFIRM=1800    # a suspected automatic restart is acted on only when first seen >= 30 min earlier
NPOM_ACTIVITY_MAX=5000     # --max-events; a result reaching it may be truncated
NPOM_APP_API_VERSION="2025-07-01" # Erratum E97-6 s.2; fixed
NPOM_SCRIPT="${NPOM_SCRIPT:-nonprod}"

NPOM_EXIT_OK=0
NPOM_EXIT_FAIL=1
NPOM_EXIT_PARTIAL=2
NPOM_EXIT_ATTENTION=3
NPOM_EXIT_TIMEOUT=4
NPOM_EXIT_INTERRUPTED=130

NPOM_REASON=""
NPOM_LAST_STATE=""
NPOM_LOCK_OWNED=0
NPOM_INTERRUPTED=0
NPOM_INFLIGHT_PID=""
NPOM_RUN=""
NPOM_LAST_REQ="ok"

for _npom_v in "$NPOM_POLL_SECONDS" "$NPOM_PG_TIMEOUT" "$NPOM_APP_TIMEOUT" "$NPOM_HTTP_TIMEOUT" "$NPOM_CMD_TIMEOUT"; do
    case "$_npom_v" in
        '' | *[!0-9]*)
            printf 'Refused: NOETVA_NONPROD_* timing overrides must be whole seconds.\n' >&2
            exit "$NPOM_EXIT_FAIL"
            ;;
    esac
done
unset _npom_v

# ---------------------------------------------------------------- basics

npom_now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
npom_epoch() { date -u +%s; }
npom_say() { printf '%s\n' "$*"; }
npom_err() { printf '%s\n' "$*" >&2; }

npom_env_valid() {
    case "${1:-}" in
        dev | demo) return 0 ;;
        *) return 1 ;;
    esac
}

npom_rg() { printf 'rg-noetva-%s' "$1"; }
npom_pg_name() { printf 'noetva-%s-eus2-pg' "$1"; }
npom_app_name() { printf 'noetva-%s-eus2-%s' "$1" "$2"; }

npom_app_url() {
    case "$1" in
        dev) printf 'https://app.noetva.ai' ;;
        demo) printf 'https://demo.noetva.ai' ;;
    esac
}

npom_state_init() {
    mkdir -p "$NPOM_STATE_DIR"
    chmod 700 "$NPOM_STATE_DIR"
    if [ -z "$NPOM_RUN" ]; then
        NPOM_RUN="$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')"
    fi
}

# Local operations log: time, script, environment, event, result. Never IDs.
npom_log() {
    printf '%s %s %s %s %s\n' "$(npom_now)" "$NPOM_SCRIPT" "$1" "$2" "$3" \
        >>"$NPOM_STATE_DIR/ops.log" 2>/dev/null || true
}

npom_notify() {
    if [ "$NPOM_NOTIFY" = "1" ] && command -v osascript >/dev/null 2>&1; then
        osascript -e "display notification \"$1\" with title \"Noetva NonProd\"" >/dev/null 2>&1 || true
    fi
}

npom_sha256() {
    if command -v shasum >/dev/null 2>&1; then
        printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | shasum -a 256 | cut -d' ' -f1
    else
        printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | sha256sum | cut -d' ' -f1
    fi
}

# ---------------------------------------------------------------- identity (E97-5 s.5.1, s.7.3)

NPOM_ACCT_NAME=""
NPOM_ACCT_TYPE=""
_NPOM_ACCT_SUB=""
_NPOM_ACCT_TENANT=""

# Reads the signed-in account. IDs stay in private variables and are hashed, never printed.
npom_read_account() {
    local out nl rest
    _NPOM_ACCT_SUB=""
    _NPOM_ACCT_TENANT=""
    if ! out="$(az account show --query '[name, user.type, id, tenantId]' -o tsv 2>/dev/null)"; then
        NPOM_REASON="Azure CLI is not signed in (or the sign-in expired). Run: az login"
        return 1
    fi
    nl=$'\n'
    out="${out//$'\r'/}"
    NPOM_ACCT_NAME="${out%%"$nl"*}"
    rest="${out#*"$nl"}"
    NPOM_ACCT_TYPE="${rest%%"$nl"*}"
    rest="${rest#*"$nl"}"
    _NPOM_ACCT_SUB="${rest%%"$nl"*}"
    _NPOM_ACCT_TENANT="${rest#*"$nl"}"
    _NPOM_ACCT_TENANT="${_NPOM_ACCT_TENANT%%"$nl"*}"
    if [ -z "$NPOM_ACCT_NAME" ] || [ -z "$_NPOM_ACCT_SUB" ] || [ -z "$_NPOM_ACCT_TENANT" ]; then
        NPOM_REASON="Could not read the Azure CLI account."
        return 1
    fi
    return 0
}

npom_identity_file() { printf '%s/identity.sha256' "$NPOM_STATE_DIR"; }

npom_check_identity() {
    local f line key val want_sub="" want_tenant="" ok=1
    npom_read_account || return 1
    if [ "$NPOM_ACCT_NAME" != "$NPOM_SUBSCRIPTION_NAME" ]; then
        NPOM_REASON="Refused: the active subscription is not '$NPOM_SUBSCRIPTION_NAME'. Run: az account set --subscription \"$NPOM_SUBSCRIPTION_NAME\""
        ok=0
    elif [ "$NPOM_ACCT_TYPE" != "user" ]; then
        NPOM_REASON="Refused: the Azure CLI is signed in as a non-user identity. Sign in as yourself: az login"
        ok=0
    fi
    f="$(npom_identity_file)"
    if [ "$ok" = "1" ] && [ ! -f "$f" ]; then
        NPOM_REASON="Refused: no identity record. Run once: ./stop-all.sh --init-identity"
        ok=0
    fi
    if [ "$ok" = "1" ]; then
        while IFS= read -r line || [ -n "$line" ]; do
            key="${line%%=*}"
            val="${line#*=}"
            case "$val" in *[!0-9a-f]* | '') continue ;; esac
            [ "${#val}" -eq 64 ] || continue
            case "$key" in
                SUBSCRIPTION_SHA256) want_sub="$val" ;;
                TENANT_SHA256) want_tenant="$val" ;;
            esac
        done <"$f"
        if [ -z "$want_sub" ] || [ -z "$want_tenant" ]; then
            NPOM_REASON="Refused: the identity record is unreadable. Remove it and run ./stop-all.sh --init-identity"
            ok=0
        elif [ "$(npom_sha256 "$_NPOM_ACCT_SUB")" != "$want_sub" ] || [ "$(npom_sha256 "$_NPOM_ACCT_TENANT")" != "$want_tenant" ]; then
            NPOM_REASON="Refused: the signed-in subscription or tenant does not match the recorded Noetva NonProd identity."
            ok=0
        fi
    fi
    _NPOM_ACCT_SUB=""
    _NPOM_ACCT_TENANT=""
    [ "$ok" = "1" ]
}

npom_init_identity() {
    local confirm="${1:-}" f tmp sub_h tenant_h
    npom_state_init
    if ! npom_read_account; then
        npom_err "$NPOM_REASON"
        return "$NPOM_EXIT_FAIL"
    fi
    if [ "$NPOM_ACCT_TYPE" != "user" ]; then
        npom_err "Refused: sign in as yourself (az login), not as a service principal or managed identity."
        return "$NPOM_EXIT_FAIL"
    fi
    if [ "$NPOM_ACCT_NAME" != "$NPOM_SUBSCRIPTION_NAME" ]; then
        npom_err "Refused: the active subscription is '$NPOM_ACCT_NAME', not '$NPOM_SUBSCRIPTION_NAME'."
        return "$NPOM_EXIT_FAIL"
    fi
    npom_say "Active subscription: $NPOM_ACCT_NAME"
    if [ -z "$confirm" ] && [ -t 0 ]; then
        printf 'Type the subscription name to record it as the Noetva NonProd identity: '
        IFS= read -r confirm || confirm=""
    fi
    if [ "$confirm" != "$NPOM_SUBSCRIPTION_NAME" ]; then
        npom_err "Refused: confirmation did not match. Use: ./stop-all.sh --init-identity --confirm \"$NPOM_SUBSCRIPTION_NAME\""
        return "$NPOM_EXIT_FAIL"
    fi
    sub_h="$(npom_sha256 "$_NPOM_ACCT_SUB")"
    tenant_h="$(npom_sha256 "$_NPOM_ACCT_TENANT")"
    _NPOM_ACCT_SUB=""
    _NPOM_ACCT_TENANT=""
    f="$(npom_identity_file)"
    if [ -f "$f" ]; then
        if grep -qx "SUBSCRIPTION_SHA256=$sub_h" "$f" && grep -qx "TENANT_SHA256=$tenant_h" "$f"; then
            npom_say "Identity already recorded; nothing changed."
            return "$NPOM_EXIT_OK"
        fi
        npom_err "Refused: a different identity is already recorded. If you are sure the current sign-in is correct, delete this file and re-run: $f"
        return "$NPOM_EXIT_FAIL"
    fi
    tmp="$f.tmp.$$"
    printf 'SUBSCRIPTION_SHA256=%s\nTENANT_SHA256=%s\n' "$sub_h" "$tenant_h" >"$tmp"
    chmod 600 "$tmp"
    mv -f "$tmp" "$f"
    npom_log "-" init-identity ok
    npom_say "Identity recorded (SHA-256 digests only)."
    return "$NPOM_EXIT_OK"
}

# ---------------------------------------------------------------- adoption boundary (E97-5 s.10)

# 0 = unadopted; 1 = adopted (retired); 2 = the check could not be completed.
npom_check_unadopted() {
    local env="$1" exists n
    if ! exists="$(az group exists -n "$NPOM_LIFECYCLE_RG" -o tsv 2>/dev/null)"; then
        NPOM_REASON="Refused: the lifecycle adoption check could not be completed."
        return 2
    fi
    case "$exists" in
        false) return 0 ;;
        true) ;;
        *)
            NPOM_REASON="Refused: the lifecycle adoption check returned an unexpected result."
            return 2
            ;;
    esac
    if ! n="$(az resource list -g "$NPOM_LIFECYCLE_RG" --name "noetvalifecycle$env" --query 'length(@)' -o tsv 2>/dev/null)"; then
        NPOM_REASON="Refused: the lifecycle adoption check could not be completed."
        return 2
    fi
    case "$n" in
        0) return 0 ;;
        '' | *[!0-9]*)
            NPOM_REASON="Refused: the lifecycle adoption check returned an unexpected result."
            return 2
            ;;
    esac
    NPOM_REASON="Refused: $env is (or may be) adopted by the lifecycle system. These scripts are retired for $env; use guide Part 45a Step 0 and the governed workflows."
    return 1
}

# ---------------------------------------------------------------- state reads

npom_pg_state() {
    az postgres flexible-server show -g "$(npom_rg "$1")" -n "$(npom_pg_name "$1")" --query state -o tsv 2>/dev/null
}

npom_app_state() {
    az containerapp show -g "$(npom_rg "$1")" -n "$(npom_app_name "$1" "$2")" --query properties.runningStatus -o tsv 2>/dev/null
}

npom_backend_fqdn() {
    az containerapp show -g "$(npom_rg "$1")" -n "$(npom_app_name "$1" backend)" --query properties.configuration.ingress.fqdn -o tsv 2>/dev/null
}

# kind: pg | backend | frontend
npom_read_state() {
    case "$2" in
        pg) npom_pg_state "$1" ;;
        *) npom_app_state "$1" "$2" ;;
    esac
}

npom_label() {
    case "$1" in
        pg) printf 'PostgreSQL' ;;
        backend) printf 'Backend' ;;
        frontend) printf 'Frontend' ;;
    esac
}

# ---------------------------------------------------------------- mutations and waits

npom_err_file() { printf '%s/mutate.err' "$NPOM_STATE_DIR"; }

# Sanitized class of a failed mutation (never the raw CLI text): sets NPOM_LAST_REQ.
npom_classify() { # rc errfile
    local f="$2" c
    case "$1" in
        0) NPOM_LAST_REQ="ok"; return 0 ;;
        124) NPOM_LAST_REQ="TIMEOUT (outcome unknown)"; return 0 ;;
        130) NPOM_LAST_REQ="INTERRUPTED (outcome unknown)"; return 0 ;;
    esac
    if [ ! -f "$f" ]; then
        NPOM_LAST_REQ="AZURE-OPERATION-FAILURE (outcome unknown)"
    elif grep -q -i -E "misspelled|not recognized|unrecognized arguments|the following arguments are required" "$f"; then
        NPOM_LAST_REQ="CLI-COMMAND-REJECTED (not applied)"
    elif grep -q -i -E "AuthorizationFailed|does not have authorization|\(403\)" "$f"; then
        NPOM_LAST_REQ="AUTHORIZATION-FAILURE (not applied)"
    elif grep -q -i -E "az login|token.*expired|AADSTS" "$f"; then
        NPOM_LAST_REQ="SIGN-IN-REQUIRED (not applied)"
    elif grep -q -i -E "NoRegisteredProviderFound|InvalidApiVersion|InvalidResourceType" "$f"; then
        NPOM_LAST_REQ="API-VERSION-REJECTED (not applied)"
    elif grep -q -i -E "ResourceNotFound|ResourceGroupNotFound" "$f"; then
        NPOM_LAST_REQ="RESOURCE-NOT-FOUND (not applied)"
    elif grep -q -i -E "Conflict|\(409\)|another operation" "$f"; then
        NPOM_LAST_REQ="CONFLICTING-OPERATION (outcome unknown)"
    else
        c="$(grep -o -E '\([A-Za-z]+\)' "$f" 2>/dev/null | head -n 1 | tr -d '()' || true)"
        NPOM_LAST_REQ="AZURE-OPERATION-FAILURE${c:+ $c} (outcome unknown)"
    fi
}

# Runs one az mutation (E97-5 s.4 / E97-6 s.2) with a client-side timeout. 124 = timed out (outcome unknown).
# stdout is discarded; stderr goes to a private file that is only classified, never printed.
npom_mutate() {
    local ticks=0 rc=0 ef
    ef="$(npom_err_file)"
    rm -f "$ef"
    az "$@" >/dev/null 2>"$ef" &
    NPOM_INFLIGHT_PID=$!
    while kill -0 "$NPOM_INFLIGHT_PID" 2>/dev/null; do
        if [ "$NPOM_INTERRUPTED" = "1" ] || [ "$ticks" -ge $((NPOM_CMD_TIMEOUT * 5)) ]; then
            kill "$NPOM_INFLIGHT_PID" 2>/dev/null || true
            wait "$NPOM_INFLIGHT_PID" 2>/dev/null || true
            NPOM_INFLIGHT_PID=""
            rm -f "$ef"
            if [ "$NPOM_INTERRUPTED" = "1" ]; then rc=130; else rc=124; fi
            npom_classify "$rc" "$ef"
            return "$rc"
        fi
        sleep 0.2
        ticks=$((ticks + 1))
    done
    wait "$NPOM_INFLIGHT_PID" || rc=$?
    NPOM_INFLIGHT_PID=""
    npom_classify "$rc" "$ef"
    rm -f "$ef"
    return "$rc"
}

npom_issue() { # env kind action(start|stop)
    case "$3" in start | stop) ;; *) return 2 ;; esac
    case "$2" in
        pg) npom_mutate postgres flexible-server "$3" -g "$(npom_rg "$1")" -n "$(npom_pg_name "$1")" ;;
        backend | frontend)
            # Erratum E97-6 s.2: the exact closed form; there is no `az containerapp start|stop` for apps.
            npom_mutate resource invoke-action --action "$3" -g "$(npom_rg "$1")" -n "$(npom_app_name "$1" "$2")" \
                --resource-type Microsoft.App/containerApps --api-version "$NPOM_APP_API_VERSION" -o none
            ;;
        *) return 2 ;;
    esac
}

# Polls until the component reaches target. 0 ok, 1 unreadable, 4 timeout, 130 interrupted.
npom_wait() { # env kind target timeout
    local waited=0 s fails=0
    while :; do
        if s="$(npom_read_state "$1" "$2")" && [ -n "$s" ]; then
            fails=0
            NPOM_LAST_STATE="$s"
            if [ "$s" = "$3" ]; then return 0; fi
        else
            fails=$((fails + 1))
            if [ "$fails" -ge 3 ]; then
                NPOM_LAST_STATE="unreadable"
                return 1
            fi
        fi
        if [ "$NPOM_INTERRUPTED" = "1" ]; then return 130; fi
        if [ "$waited" -ge "$4" ]; then return 4; fi
        sleep "$NPOM_POLL_SECONDS"
        waited=$((waited + NPOM_POLL_SECONDS))
    done
}

npom_timeout_for() {
    if [ "$1" = "pg" ]; then printf '%s' "$NPOM_PG_TIMEOUT"; else printf '%s' "$NPOM_APP_TIMEOUT"; fi
}

# Issues start/stop and waits for the target state. Returns 0, 1, 4 or 130.
# On failure NPOM_LAST_STATE also carries the sanitized request class (NPOM_LAST_REQ).
npom_drive() { # env kind action target
    local env="$1" kind="$2" action="$3" target="$4" rc=0 s before
    before="$(npom_read_state "$env" "$kind")" || before=""
    NPOM_LAST_REQ="ok"
    npom_issue "$env" "$kind" "$action" || rc=$?
    if [ "$rc" = "130" ]; then
        NPOM_LAST_STATE="interrupted; request: $NPOM_LAST_REQ"
        return 130
    fi
    if [ "$rc" != "0" ] && [ "$rc" != "124" ]; then
        # The request failed. Only keep waiting if Azure shows the component changing.
        s="$(npom_read_state "$env" "$kind")" || s=""
        if [ "$s" = "$target" ]; then return 0; fi
        if [ -z "$s" ] || [ "$s" = "$before" ]; then
            NPOM_LAST_STATE="${s:-unreadable}; request: $NPOM_LAST_REQ"
            return 1
        fi
    fi
    rc=0
    npom_wait "$env" "$kind" "$target" "$(npom_timeout_for "$kind")" || rc=$?
    if [ "$rc" != "0" ] && [ "$NPOM_LAST_REQ" != "ok" ]; then
        NPOM_LAST_STATE="$NPOM_LAST_STATE; request: $NPOM_LAST_REQ"
    fi
    return "$rc"
}

# ---------------------------------------------------------------- HTTP checks (E97-5 s.5.2)

npom_http_code() {
    curl -sS -o /dev/null -w '%{http_code}' --max-time 20 "$1" 2>/dev/null || true
}

# 0 when the URL returns the expected status; 1 when it never does within the window; 130 interrupted.
npom_http_expect() { # url expected
    local waited=0 code
    while :; do
        code="$(npom_http_code "$1")"
        [ -n "$code" ] || code="000"
        NPOM_LAST_STATE="$code"
        if [ "$code" = "$2" ]; then return 0; fi
        if [ "$NPOM_INTERRUPTED" = "1" ]; then return 130; fi
        if [ "$waited" -ge "$NPOM_HTTP_TIMEOUT" ]; then return 1; fi
        sleep "$NPOM_POLL_SECONDS"
        waited=$((waited + NPOM_POLL_SECONDS))
    done
}

# ---------------------------------------------------------------- intent records (E97-5 s.7.1)

npom_intent_file() { printf '%s/%s.intent' "$NPOM_STATE_DIR" "$1"; }

npom_write_intent() { # env state [until_epoch]
    local f tmp
    f="$(npom_intent_file "$1")"
    tmp="$f.tmp.$$"
    {
        printf 'STATE=%s\n' "$2"
        printf 'SINCE=%s\n' "$(npom_now)"
        printf 'SINCE_EPOCH=%s\n' "$(npom_epoch)"
        printf 'BY=%s\n' "$NPOM_SCRIPT"
        printf 'RUN=%s\n' "$NPOM_RUN"
        if [ -n "${3:-}" ]; then printf 'UNTIL_EPOCH=%s\n' "$3"; fi
    } >"$tmp"
    chmod 600 "$tmp"
    mv -f "$tmp" "$f"
}

NPOM_I_STATE=""
NPOM_I_SINCE=""
NPOM_I_SINCE_EPOCH=""
NPOM_I_UNTIL_EPOCH=""
NPOM_I_NOTE=""

# Missing or unparseable records read as UNKNOWN.
npom_read_intent() {
    local f line
    f="$(npom_intent_file "$1")"
    NPOM_I_STATE=""
    NPOM_I_SINCE=""
    NPOM_I_SINCE_EPOCH=""
    NPOM_I_UNTIL_EPOCH=""
    NPOM_I_NOTE=""
    if [ ! -f "$f" ]; then
        NPOM_I_STATE="UNKNOWN"
        NPOM_I_NOTE="missing"
        return 0
    fi
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in
            STATE=*) NPOM_I_STATE="${line#STATE=}" ;;
            SINCE=*) NPOM_I_SINCE="${line#SINCE=}" ;;
            SINCE_EPOCH=*) NPOM_I_SINCE_EPOCH="${line#SINCE_EPOCH=}" ;;
            UNTIL_EPOCH=*) NPOM_I_UNTIL_EPOCH="${line#UNTIL_EPOCH=}" ;;
        esac
    done <"$f"
    case "$NPOM_I_STATE" in STOPPED | RUNNING | TRANSITION | UNKNOWN) ;; *) NPOM_I_NOTE="corrupt" ;; esac
    case "$NPOM_I_SINCE_EPOCH" in '' | *[!0-9]*) NPOM_I_NOTE="corrupt" ;; esac
    case "$NPOM_I_SINCE" in
        [0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-6][0-9]Z) ;;
        *) NPOM_I_NOTE="corrupt" ;;
    esac
    case "$NPOM_I_UNTIL_EPOCH" in *[!0-9]*) NPOM_I_NOTE="corrupt" ;; esac
    if [ "$NPOM_I_NOTE" = "corrupt" ]; then
        NPOM_I_STATE="UNKNOWN"
    fi
    return 0
}

npom_save_intent() { # env -> keeps a copy so containment can restore it
    local f
    f="$(npom_intent_file "$1")"
    rm -f "$f.prev"
    if [ -f "$f" ]; then cp -p "$f" "$f.prev"; fi
}

npom_restore_intent() {
    local f
    f="$(npom_intent_file "$1")"
    if [ -f "$f.prev" ]; then mv -f "$f.prev" "$f"; else rm -f "$f"; fi
}

npom_drop_saved_intent() { rm -f "$(npom_intent_file "$1").prev"; }

# ---------------------------------------------------------------- lock (E97-5 s.7.2)

npom_lock_dir() { printf '%s/lock' "$NPOM_STATE_DIR"; }

# 0 acquired; 1 held by a running Noetva script; 2 lock without an owner record.
npom_lock_acquire() {
    local d owner pid cmd attempt=0
    d="$(npom_lock_dir)"
    while [ "$attempt" -lt 2 ]; do
        attempt=$((attempt + 1))
        if mkdir "$d" 2>/dev/null; then
            printf '%s %s %s\n' "$$" "$(npom_epoch)" "$NPOM_SCRIPT" >"$d/owner"
            NPOM_LOCK_OWNED=1
            return 0
        fi
        owner=""
        if [ -f "$d/owner" ]; then owner="$(cat "$d/owner" 2>/dev/null || true)"; fi
        pid="${owner%% *}"
        case "$pid" in
            '' | *[!0-9]*)
                NPOM_REASON="A lock exists without an owner record. If no Noetva script is running, remove it with: rm -rf \"$d\""
                return 2
                ;;
        esac
        if kill -0 "$pid" 2>/dev/null; then
            if ! command -v ps >/dev/null 2>&1; then
                NPOM_REASON="Another Noetva NonProd script is running. Try again when it finishes."
                return 1
            fi
            cmd="$(ps -p "$pid" -o command= 2>/dev/null || true)"
            case "$cmd" in
                *start-dev.sh* | *start-demo.sh* | *stop-all.sh*)
                    NPOM_REASON="Another Noetva NonProd script is running. Try again when it finishes."
                    return 1
                    ;;
            esac
        fi
        npom_say "Removing a stale lock left by an earlier run that is no longer running."
        npom_log "-" stale-lock removed
        rm -rf "$d"
    done
    NPOM_REASON="Another Noetva NonProd script is running. Try again when it finishes."
    return 1
}

npom_lock_release() {
    if [ "$NPOM_LOCK_OWNED" = "1" ]; then
        rm -rf "$(npom_lock_dir)"
        NPOM_LOCK_OWNED=0
    fi
}

npom_on_exit() {
    if [ -n "$NPOM_INFLIGHT_PID" ]; then kill "$NPOM_INFLIGHT_PID" 2>/dev/null || true; fi
    rm -f "$(npom_err_file)" 2>/dev/null || true
    npom_lock_release
}

npom_on_interrupt() { NPOM_INTERRUPTED=1; }

# Common precondition path for mutating commands: identity, then lock.
npom_preflight() {
    npom_state_init
    if ! npom_check_identity; then
        npom_err "$NPOM_REASON"
        return 1
    fi
    if ! npom_lock_acquire; then
        npom_err "Refused: $NPOM_REASON"
        return 1
    fi
    return 0
}

# ---------------------------------------------------------------- start (E97-5 s.5.2)

npom_started_pg=0
npom_started_backend=0
npom_started_frontend=0
npom_s0_pg=""
npom_s0_backend=""
npom_s0_frontend=""

npom_set_s0() { # kind value
    case "$1" in
        pg) npom_s0_pg="$2" ;;
        backend) npom_s0_backend="$2" ;;
        frontend) npom_s0_frontend="$2" ;;
    esac
}

npom_get_s0() {
    case "$1" in
        pg) printf '%s' "$npom_s0_pg" ;;
        backend) printf '%s' "$npom_s0_backend" ;;
        frontend) printf '%s' "$npom_s0_frontend" ;;
    esac
}

npom_mark_started() {
    case "$1" in
        pg) npom_started_pg=1 ;;
        backend) npom_started_backend=1 ;;
        frontend) npom_started_frontend=1 ;;
    esac
}

npom_was_started() {
    case "$1" in
        pg) [ "$npom_started_pg" = "1" ] ;;
        backend) [ "$npom_started_backend" = "1" ] ;;
        frontend) [ "$npom_started_frontend" = "1" ] ;;
        *) return 1 ;;
    esac
}

npom_running_word() { if [ "$1" = "pg" ]; then printf 'Ready'; else printf 'Running'; fi; }

# Stops, in reverse order, only what this invocation started. 0 = back to the initial states.
npom_contain() {
    local env="$1" kind ok=0 rc s
    trap '' INT TERM
    NPOM_INTERRUPTED=0 # further interrupts are ignored until containment completes
    npom_say "[$env] Containment: stopping only what this run started (please wait)."
    for kind in frontend backend pg; do
        npom_was_started "$kind" || continue
        rc=0
        npom_drive "$env" "$kind" stop Stopped || rc=$?
        if [ "$rc" != "0" ] && [ "$kind" = "pg" ]; then
            # A server that is still starting cannot be stopped yet: let it settle, then retry once.
            rc=0
            npom_wait "$env" pg Ready "$NPOM_PG_TIMEOUT" || rc=$?
            if [ "$rc" = "0" ]; then
                rc=0
                npom_drive "$env" pg stop Stopped || rc=$?
            fi
        fi
        if [ "$rc" = "0" ]; then
            npom_say "[$env]   $(npom_label "$kind"): Stopped"
        else
            npom_say "[$env]   $(npom_label "$kind"): could not confirm Stopped (last state: $NPOM_LAST_STATE)"
            ok=1
        fi
    done
    for kind in pg backend frontend; do
        s="$(npom_read_state "$env" "$kind")" || s="unreadable"
        [ "$s" = "$(npom_get_s0 "$kind")" ] || ok=1
    done
    return "$ok"
}

npom_start_fail() { # env rc message
    local env="$1" rc="$2"
    npom_err "[$env] FAILED: $3"
    if npom_contain "$env"; then
        npom_restore_intent "$env"
        npom_say "[$env] Containment complete: everything is back to its state before this run."
        npom_log "$env" start "failed-contained"
    else
        npom_drop_saved_intent "$env"
        npom_write_intent "$env" UNKNOWN
        npom_err "[$env] UNKNOWN: the final state could not be confirmed."
        npom_err "[$env] Recovery: run ./stop-all.sh --check, then ./stop-all.sh (or guide Part 45a manual Stop)."
        npom_log "$env" start "failed-unknown"
    fi
    case "$rc" in
        4) return "$NPOM_EXIT_TIMEOUT" ;;
        130) return "$NPOM_EXIT_INTERRUPTED" ;;
        *) return "$NPOM_EXIT_FAIL" ;;
    esac
}

npom_start_env() { # env hours
    local env="$1" hours="$2" rc kind fqdn url s0 target t0
    npom_say "Noetva NonProd: start $env"
    npom_preflight || return "$NPOM_EXIT_FAIL"
    rc=0
    npom_check_unadopted "$env" || rc=$?
    if [ "$rc" != "0" ]; then
        npom_err "$NPOM_REASON"
        return "$NPOM_EXIT_FAIL"
    fi
    for kind in pg backend frontend; do
        if ! s0="$(npom_read_state "$env" "$kind")" || [ -z "$s0" ]; then
            npom_err "[$env] Refused: could not read the $(npom_label "$kind") state."
            return "$NPOM_EXIT_FAIL"
        fi
        case "$kind:$s0" in
            pg:Ready | pg:Stopped | backend:Running | backend:Stopped | frontend:Running | frontend:Stopped) ;;
            *)
                npom_err "[$env] Refused: $(npom_label "$kind") is '$s0' (in transition). Try again in a few minutes, or run ./stop-all.sh --check."
                return "$NPOM_EXIT_FAIL"
                ;;
        esac
        npom_set_s0 "$kind" "$s0"
    done
    if ! fqdn="$(npom_backend_fqdn "$env")" || [ -z "$fqdn" ]; then
        npom_err "[$env] Refused: could not read the backend address."
        return "$NPOM_EXIT_FAIL"
    fi
    url="$(npom_app_url "$env")"
    npom_say "[$env] Initial: PostgreSQL=$npom_s0_pg Backend=$npom_s0_backend Frontend=$npom_s0_frontend"
    npom_log "$env" start "begin pg=$npom_s0_pg backend=$npom_s0_backend frontend=$npom_s0_frontend"
    npom_save_intent "$env"
    npom_write_intent "$env" TRANSITION
    trap npom_on_interrupt INT TERM

    for kind in pg backend frontend; do
        target="$(npom_running_word "$kind")"
        s0="$(npom_get_s0 "$kind")"
        if [ "$s0" != "$target" ]; then
            npom_say "[$env] $(npom_label "$kind"): starting ..."
            npom_mark_started "$kind"
            t0="$(npom_epoch)"
            rc=0
            npom_drive "$env" "$kind" start "$target" || rc=$?
            if [ "$rc" != "0" ]; then
                npom_start_fail "$env" "$rc" "$(npom_label "$kind") did not reach $target (last state: $NPOM_LAST_STATE)." || return $?
            fi
            npom_say "[$env] $(npom_label "$kind"): $target ($(($(npom_epoch) - t0))s)"
        else
            npom_say "[$env] $(npom_label "$kind"): already $target"
        fi
        if [ "$NPOM_INTERRUPTED" = "1" ]; then
            npom_start_fail "$env" 130 "interrupted." || return $?
        fi
        rc=0
        case "$kind" in
            backend)
                npom_http_expect "https://$fqdn/health" 200 || rc=$?
                if [ "$rc" != "0" ]; then npom_start_fail "$env" "$rc" "backend /health returned $NPOM_LAST_STATE (expected 200)." || return $?; fi
                npom_say "[$env] Backend health: 200"
                ;;
            frontend)
                npom_http_expect "$url" 200 || rc=$?
                if [ "$rc" != "0" ]; then npom_start_fail "$env" "$rc" "frontend returned $NPOM_LAST_STATE (expected 200)." || return $?; fi
                npom_say "[$env] Frontend: 200"
                rc=0
                npom_http_expect "https://$fqdn/api/v1/oqi/command-center" 401 || rc=$?
                if [ "$rc" != "0" ]; then npom_start_fail "$env" "$rc" "unauthenticated API request returned $NPOM_LAST_STATE (expected 401)." || return $?; fi
                npom_say "[$env] Unauthenticated API request: 401 (authentication enforced)"
                ;;
        esac
    done

    trap - INT TERM
    npom_drop_saved_intent "$env"
    npom_write_intent "$env" RUNNING "$(($(npom_epoch) + hours * 3600))"
    npom_log "$env" start ok
    npom_say "[$env] READY: $url"
    npom_say "[$env] When you are finished: ./stop-all.sh"
    return "$NPOM_EXIT_OK"
}

npom_start_main() { # env args...
    local env="$1" hours=12
    shift
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --hours)
                hours="${2:-}"
                case "$hours" in '' | *[!0-9]* | 0) npom_err "Refused: --hours needs a whole number of hours (1 or more)."; return "$NPOM_EXIT_FAIL" ;; esac
                shift 2
                ;;
            -h | --help)
                npom_say "Usage: ./start-$env.sh [--hours N]   (N = planned hours of use, default 12; a reminder only)"
                return "$NPOM_EXIT_OK"
                ;;
            *)
                npom_err "Refused: unknown option '$1'. Use --help."
                return "$NPOM_EXIT_FAIL"
                ;;
        esac
    done
    if ! npom_env_valid "$env"; then
        npom_err "Refused: '$env' is not a NonProd environment (only dev and demo)."
        return "$NPOM_EXIT_FAIL"
    fi
    trap npom_on_exit EXIT
    npom_start_env "$env" "$hours"
}

# ---------------------------------------------------------------- stop (E97-5 s.5.3)

npom_stop_env() { # env -> 0 ok, 1 failed or refused, 130 interrupted
    local env="$1" rc kind s ok=0
    rc=0
    npom_check_unadopted "$env" || rc=$?
    if [ "$rc" != "0" ]; then
        npom_err "[$env] $NPOM_REASON"
        npom_log "$env" stop refused
        return 1
    fi
    for kind in pg backend frontend; do
        if ! s="$(npom_read_state "$env" "$kind")" || [ -z "$s" ]; then
            npom_err "[$env] Could not read the $(npom_label "$kind") state; nothing was changed."
            npom_log "$env" stop "failed-unreadable"
            return 1
        fi
    done
    npom_write_intent "$env" TRANSITION
    for kind in frontend backend pg; do
        s="$(npom_read_state "$env" "$kind")" || s=""
        if [ "$s" = "Stopped" ]; then
            npom_say "[$env] $(npom_label "$kind"): already Stopped"
            continue
        fi
        npom_say "[$env] $(npom_label "$kind"): stopping ..."
        rc=0
        if [ "$kind" = "pg" ] && [ "$s" = "Stopping" ]; then
            npom_wait "$env" pg Stopped "$NPOM_PG_TIMEOUT" || rc=$?
        else
            npom_drive "$env" "$kind" stop Stopped || rc=$?
            if [ "$rc" != "0" ] && [ "$rc" != "130" ] && [ "$kind" = "pg" ]; then
                rc=0
                npom_wait "$env" pg Ready "$NPOM_PG_TIMEOUT" || rc=$?
                if [ "$rc" = "0" ]; then npom_drive "$env" pg stop Stopped || rc=$?; else rc=1; fi
            fi
        fi
        if [ "$rc" = "130" ]; then
            npom_write_intent "$env" UNKNOWN
            npom_log "$env" stop interrupted
            return 130
        fi
        if [ "$rc" = "0" ]; then
            npom_say "[$env] $(npom_label "$kind"): Stopped"
        else
            npom_err "[$env] $(npom_label "$kind"): could not confirm Stopped (last state: $NPOM_LAST_STATE)"
            ok=1
        fi
    done
    for kind in pg backend frontend; do
        s="$(npom_read_state "$env" "$kind")" || s="unreadable"
        [ "$s" = "Stopped" ] || ok=1
    done
    if [ "$ok" = "0" ]; then
        npom_write_intent "$env" STOPPED
        npom_log "$env" stop ok
        return 0
    fi
    npom_write_intent "$env" UNKNOWN
    npom_log "$env" stop "failed-unknown"
    return 1
}

npom_stop_all() {
    local env r failures=0 dev_r="-" demo_r="-"
    npom_say "Noetva NonProd: stop all (Dev, then Demo)"
    npom_preflight || return "$NPOM_EXIT_FAIL"
    trap npom_on_interrupt INT TERM
    for env in dev demo; do
        r=0
        npom_stop_env "$env" || r=$?
        if [ "$r" = "130" ]; then
            npom_err "Interrupted. Run ./stop-all.sh again to finish."
            return "$NPOM_EXIT_INTERRUPTED"
        fi
        if [ "$r" = "0" ]; then r="STOPPED"; else r="FAILED"; failures=$((failures + 1)); fi
        if [ "$env" = "dev" ]; then dev_r="$r"; else demo_r="$r"; fi
    done
    trap - INT TERM
    npom_say ""
    npom_say "Summary: dev=$dev_r demo=$demo_r"
    case "$failures" in
        0) return "$NPOM_EXIT_OK" ;;
        1)
            npom_err "One environment did not stop cleanly. Run ./stop-all.sh --check, then ./stop-all.sh again (or guide Part 45a manual Stop)."
            return "$NPOM_EXIT_PARTIAL"
            ;;
        *)
            npom_err "Neither environment stopped cleanly. Run ./stop-all.sh --check, then ./stop-all.sh again (or guide Part 45a manual Stop)."
            return "$NPOM_EXIT_FAIL"
            ;;
    esac
}

# ---------------------------------------------------------------- check (E97-5 s.5.4; read-only)

npom_check() {
    local env rc pg be fe adopt attention=0 last f
    npom_say "Noetva NonProd: status (read-only)"
    if [ ! -d "$NPOM_STATE_DIR" ]; then
        npom_err "Refused: no local state yet. Run once: ./stop-all.sh --init-identity"
        return "$NPOM_EXIT_FAIL"
    fi
    if ! npom_check_identity; then
        npom_err "$NPOM_REASON"
        return "$NPOM_EXIT_FAIL"
    fi
    for env in dev demo; do
        rc=0
        npom_check_unadopted "$env" || rc=$?
        case "$rc" in
            0) adopt="unadopted" ;;
            1) adopt="ADOPTED (scripts retired)" ;;
            *) adopt="adoption check FAILED" ;;
        esac
        pg="$(npom_pg_state "$env")" || pg="unreadable"
        be="$(npom_app_state "$env" backend)" || be="unreadable"
        fe="$(npom_app_state "$env" frontend)" || fe="unreadable"
        npom_read_intent "$env"
        last="none"
        f="$NPOM_STATE_DIR/$env.guard"
        if [ -f "$f" ]; then last="$(tail -n 1 "$f" 2>/dev/null || printf 'unreadable')"; fi
        npom_say "[$env] PostgreSQL=$pg Backend=$be Frontend=$fe"
        npom_say "[$env] Intent=$NPOM_I_STATE${NPOM_I_NOTE:+ ($NPOM_I_NOTE)}${NPOM_I_SINCE:+ since $NPOM_I_SINCE} | $adopt | last guard: $last"
        if [ "$rc" != "0" ]; then
            attention=1
        elif [ "$NPOM_I_STATE" = "STOPPED" ] && [ "$pg" = "Stopped" ] && [ "$be" = "Stopped" ] && [ "$fe" = "Stopped" ]; then
            :
        elif [ "$NPOM_I_STATE" = "RUNNING" ] && [ "$pg" = "Ready" ] && [ "$be" = "Running" ] && [ "$fe" = "Running" ]; then
            :
        else
            npom_say "[$env] ATTENTION: state and intent disagree. If $env should be off, run ./stop-all.sh"
            attention=1
        fi
    done
    if [ "$attention" = "1" ]; then return "$NPOM_EXIT_ATTENTION"; fi
    npom_say "All consistent."
    return "$NPOM_EXIT_OK"
}

# ---------------------------------------------------------------- guard (E97-5 s.8)

NPOM_G_OUTCOME=""
NPOM_G_DETAIL=""

npom_suspect_file() { printf '%s/%s.restart-suspect' "$NPOM_STATE_DIR" "$1"; }

# Epoch at which an automatic restart was first suspected for env (empty if none or unreadable).
npom_suspect_since() {
    local f v=""
    f="$(npom_suspect_file "$1")"
    if [ -f "$f" ]; then IFS= read -r v <"$f" || true; fi
    case "$v" in '' | *[!0-9]*) v="" ;; esac
    printf '%s' "$v"
}

npom_guard_env() { # env -> sets NPOM_G_OUTCOME and NPOM_G_DETAIL
    local env="$1" rc pg be fe now age id n out total first nl
    NPOM_G_DETAIL=""
    # Any outcome other than a confirmed containment clears a pending restart suspicion.
    # (It is re-created below when the evidence still points to an automatic restart.)
    first="$(npom_suspect_since "$env")"
    rm -f "$(npom_suspect_file "$env")"
    rc=0
    npom_check_unadopted "$env" || rc=$?
    if [ "$rc" = "1" ]; then
        NPOM_G_OUTCOME="RETIRED"
        NPOM_G_DETAIL="environment is adopted; guard does not act"
        return 0
    elif [ "$rc" != "0" ]; then
        NPOM_G_OUTCOME="AMBIGUOUS"
        NPOM_G_DETAIL="adoption check failed"
        return 0
    fi
    npom_read_intent "$env"
    case "$NPOM_I_STATE" in
        STOPPED | RUNNING) ;;
        *)
            NPOM_G_OUTCOME="AMBIGUOUS"
            NPOM_G_DETAIL="intent is $NPOM_I_STATE${NPOM_I_NOTE:+ ($NPOM_I_NOTE)}"
            return 0
            ;;
    esac
    if ! pg="$(npom_pg_state "$env")" || [ -z "$pg" ] ||
        ! be="$(npom_app_state "$env" backend)" || [ -z "$be" ] ||
        ! fe="$(npom_app_state "$env" frontend)" || [ -z "$fe" ]; then
        NPOM_G_OUTCOME="AMBIGUOUS"
        NPOM_G_DETAIL="state could not be read"
        return 0
    fi
    now="$(npom_epoch)"
    if [ "$NPOM_I_STATE" = "RUNNING" ]; then
        if [ -n "$NPOM_I_UNTIL_EPOCH" ] && [ "$now" -gt "$NPOM_I_UNTIL_EPOCH" ]; then
            NPOM_G_OUTCOME="INTENTIONAL_PAST_PLAN"
            NPOM_G_DETAIL="started intentionally and still marked running past the planned time; run ./stop-all.sh when finished"
        else
            NPOM_G_OUTCOME="INTENTIONAL"
            NPOM_G_DETAIL="started intentionally; guard does not act"
        fi
        return 0
    fi
    if [ "$pg" = "Stopped" ]; then
        if [ "$be" = "Stopped" ] && [ "$fe" = "Stopped" ]; then
            NPOM_G_OUTCOME="OK"
        else
            NPOM_G_OUTCOME="AMBIGUOUS"
            NPOM_G_DETAIL="an application is not Stopped"
        fi
        return 0
    fi
    if [ "$pg" != "Ready" ]; then
        NPOM_G_OUTCOME="AMBIGUOUS"
        NPOM_G_DETAIL="PostgreSQL is $pg (in transition); will re-check next run"
        return 0
    fi
    if [ "$be" != "Stopped" ] || [ "$fe" != "Stopped" ]; then
        NPOM_G_OUTCOME="AMBIGUOUS"
        NPOM_G_DETAIL="PostgreSQL and an application are running; looks intentional"
        return 0
    fi
    age=$((now - NPOM_I_SINCE_EPOCH))
    if [ "$age" -lt "$NPOM_GUARD_MIN_AGE" ]; then
        NPOM_G_OUTCOME="AMBIGUOUS"
        NPOM_G_DETAIL="PostgreSQL is running less than 6 days after the recorded stop (unexpected)"
        return 0
    fi
    if [ "$age" -gt "$NPOM_GUARD_MAX_AGE" ]; then
        NPOM_G_OUTCOME="AMBIGUOUS"
        NPOM_G_DETAIL="the recorded stop is older than the activity-log retention; evidence incomplete. If $env should be off, run ./stop-all.sh"
        return 0
    fi
    if ! id="$(az postgres flexible-server show -g "$(npom_rg "$env")" -n "$(npom_pg_name "$env")" --query id -o tsv 2>/dev/null)" || [ -z "$id" ]; then
        NPOM_G_OUTCOME="AMBIGUOUS"
        NPOM_G_DETAIL="activity log could not be read"
        return 0
    fi
    # Explicit window [SINCE, now]: without --end-time the CLI covers only 6 hours (Erratum E97-6 D2).
    # Returns two lines: events in the window, and start requests among them.
    if ! out="$(az monitor activity-log list --resource-id "$id" --start-time "$NPOM_I_SINCE" --end-time "$(npom_now)" \
        --max-events "$NPOM_ACTIVITY_MAX" \
        --query "[length(@), length([?contains(operationName.value || '', 'lexibleServers/start') || contains(operationName.value || '', 'lexibleservers/start')])]" \
        -o tsv 2>/dev/null)"; then
        id=""
        NPOM_G_OUTCOME="AMBIGUOUS"
        NPOM_G_DETAIL="activity log could not be read"
        return 0
    fi
    id=""
    nl=$'\n'
    out="${out//$'\r'/}"
    total="${out%%"$nl"*}"
    n="${out#*"$nl"}"
    case "$out" in *"$nl"*) ;; *) n="" ;; esac
    n="${n%%"$nl"*}"
    case "$total:$n" in
        *[!0-9:]* | :* | *:)
            NPOM_G_OUTCOME="AMBIGUOUS"
            NPOM_G_DETAIL="activity log could not be read"
            return 0
            ;;
    esac
    if [ "$total" -ge "$NPOM_ACTIVITY_MAX" ]; then
        NPOM_G_OUTCOME="AMBIGUOUS"
        NPOM_G_DETAIL="activity log result may be truncated; evidence incomplete"
        return 0
    fi
    if [ "$n" != "0" ]; then
        NPOM_G_OUTCOME="AMBIGUOUS"
        NPOM_G_DETAIL="a start request is recorded since the stop; looks intentional"
        return 0
    fi
    # No start request is recorded, but a recent one may not be ingested yet. Act only when the
    # same evidence was already seen by a guard run at least 30 minutes earlier.
    if [ -z "$first" ] || [ $((now - first)) -lt "$NPOM_GUARD_CONFIRM" ]; then
        printf '%s\n' "${first:-$now}" >"$(npom_suspect_file "$env")"
        NPOM_G_OUTCOME="AMBIGUOUS"
        NPOM_G_DETAIL="possible automatic restart; the activity log may not be complete yet. Will act only if a run at least 30 minutes after first sighting confirms it"
        return 0
    fi
    rc=0
    npom_drive "$env" pg stop Stopped || rc=$?
    if [ "$rc" = "0" ]; then
        NPOM_G_OUTCOME="AUTO_RESTART_CONTAINED"
        NPOM_G_DETAIL="Azure restarted PostgreSQL automatically; stopped it again"
    else
        NPOM_G_OUTCOME="CONTAIN_FAILED"
        NPOM_G_DETAIL="could not stop PostgreSQL (last state: $NPOM_LAST_STATE); stop it manually (guide Part 45)"
    fi
    return 0
}

npom_guard() {
    local env rc attention=0 failed=0 line
    npom_state_init
    if ! npom_check_identity; then
        npom_err "$NPOM_REASON"
        npom_log "-" guard "refused-identity"
        npom_notify "Guard could not run: Azure sign-in or identity check failed."
        return "$NPOM_EXIT_FAIL"
    fi
    rc=0
    npom_lock_acquire || rc=$?
    if [ "$rc" = "1" ]; then
        npom_say "BUSY: another Noetva NonProd script is running; the guard did nothing."
        npom_log "-" guard busy
        return "$NPOM_EXIT_ATTENTION"
    elif [ "$rc" != "0" ]; then
        npom_err "$NPOM_REASON"
        npom_log "-" guard "lock-unowned"
        npom_notify "Guard could not run: a lock needs attention."
        return "$NPOM_EXIT_ATTENTION"
    fi
    trap 'NPOM_INTERRUPTED=1' INT TERM
    for env in dev demo; do
        npom_guard_env "$env"
        line="$(npom_now) $NPOM_G_OUTCOME${NPOM_G_DETAIL:+: $NPOM_G_DETAIL}"
        npom_say "[$env] $line"
        printf '%s\n' "$line" >"$NPOM_STATE_DIR/$env.guard.tmp.$$"
        mv -f "$NPOM_STATE_DIR/$env.guard.tmp.$$" "$NPOM_STATE_DIR/$env.guard"
        npom_log "$env" guard "$NPOM_G_OUTCOME"
        case "$NPOM_G_OUTCOME" in
            OK | INTENTIONAL) ;;
            CONTAIN_FAILED)
                failed=1
                npom_notify "$env: PostgreSQL restarted and could not be stopped. Stop it manually."
                ;;
            AUTO_RESTART_CONTAINED)
                attention=1
                npom_notify "$env: Azure restarted PostgreSQL automatically; the guard stopped it again."
                ;;
            *)
                attention=1
                npom_notify "$env: needs attention ($NPOM_G_OUTCOME). Run ./stop-all.sh --check"
                ;;
        esac
    done
    if [ "$failed" = "1" ]; then return "$NPOM_EXIT_FAIL"; fi
    if [ "$attention" = "1" ]; then return "$NPOM_EXIT_ATTENTION"; fi
    return "$NPOM_EXIT_OK"
}

npom_stop_main() {
    local mode="stop" confirm=""
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --check) mode="check"; shift ;;
            --guard) mode="guard"; shift ;;
            --init-identity) mode="init"; shift ;;
            --confirm)
                confirm="${2:-}"
                shift 2 || { npom_err "Refused: --confirm needs a value."; return "$NPOM_EXIT_FAIL"; }
                ;;
            -h | --help)
                npom_say "Usage: ./stop-all.sh                 stop Dev, then Demo"
                npom_say "       ./stop-all.sh --check         read-only status"
                npom_say "       ./stop-all.sh --guard         re-stop PostgreSQL after an Azure automatic restart (safe; reports when unsure)"
                npom_say "       ./stop-all.sh --init-identity [--confirm \"$NPOM_SUBSCRIPTION_NAME\"]   one-time setup"
                return "$NPOM_EXIT_OK"
                ;;
            *)
                npom_err "Refused: unknown option '$1'. Use --help."
                return "$NPOM_EXIT_FAIL"
                ;;
        esac
    done
    if [ -n "$confirm" ] && [ "$mode" != "init" ]; then
        npom_err "Refused: --confirm is only used with --init-identity."
        return "$NPOM_EXIT_FAIL"
    fi
    trap npom_on_exit EXIT
    case "$mode" in
        stop) npom_stop_all ;;
        check) npom_check ;;
        guard) npom_guard ;;
        init) npom_init_identity "$confirm" ;;
    esac
}
