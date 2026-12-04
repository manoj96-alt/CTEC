"""Noetva Azure environment lifecycle -- pure control-plane decisions
(CDD-095 sections 8, 11, 13.8, 13.9; AZCO-I1).

This module contains ONLY decision logic: the state graph, TTL/HOLD bounds,
stop/start preconditions, the READY contract, restart-monitor
classification, reconciliation/adoption predicates and fingerprint
comparison. It performs no Azure, network, subprocess or clock I/O -- every
fact is supplied by the caller (az_lifecycle_ops.sh via lifecycle_cli.py),
and every unknown fact is a refusal, never an assumed-safe default.

Mutation ownership and fencing live in ownership.py (CDD-095 section 12).
AZCO-I3 adds the Hibernate/Resume families (CDD-095 s.11 as amended by
CDD-097 s.5), the I3 mutation-kind/state binding used by the protected
fencing guard (CDD-097 s.7, E97-1 s.5), the E-11 trust predicate (E97-1(c))
and the Resume application-isolation rules (E97-1 s.9.1).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum


class LifecycleState(str, Enum):
    DORMANT = "DORMANT"
    START_REQUESTED = "START_REQUESTED"
    STARTING_DATABASE = "STARTING_DATABASE"
    STARTING_VERIFYING_DATA = "STARTING_VERIFYING_DATA"
    STARTING_APPLICATION = "STARTING_APPLICATION"
    VERIFYING = "VERIFYING"
    START_AWAITING_AUTH_ATTESTATION = "START_AWAITING_AUTH_ATTESTATION"
    READY = "READY"
    IN_USE = "IN_USE"
    DRAIN_REQUESTED = "DRAIN_REQUESTED"
    STOPPING_APPLICATION = "STOPPING_APPLICATION"
    STOPPING_VERIFYING_DATA = "STOPPING_VERIFYING_DATA"
    STOPPING_DATABASE = "STOPPING_DATABASE"
    BASELINE_REQUESTED = "BASELINE_REQUESTED"
    BASELINE_VERIFYING_DATA = "BASELINE_VERIFYING_DATA"
    FAILED_START = "FAILED_START"
    FAILED_STOP = "FAILED_STOP"
    FAILED_BASELINE = "FAILED_BASELINE"
    # ---- AZCO-I3 (CDD-095 s.11.1; CDD-097 s.5) ----
    HIBERNATE_REQUESTED = "HIBERNATE_REQUESTED"
    HIBERNATE_CAPTURING_MANIFEST = "HIBERNATE_CAPTURING_MANIFEST"
    HIBERNATE_MANIFEST_VERIFIED = "HIBERNATE_MANIFEST_VERIFIED"
    HIBERNATE_AWAITING_DNS_DETACH = "HIBERNATE_AWAITING_DNS_DETACH"
    HIBERNATE_DNS_DRAINING = "HIBERNATE_DNS_DRAINING"
    HIBERNATE_DELETING_APPLICATION_TIER = "HIBERNATE_DELETING_APPLICATION_TIER"
    HIBERNATE_DELETING_ENVIRONMENT = "HIBERNATE_DELETING_ENVIRONMENT"
    HIBERNATED = "HIBERNATED"
    RESUME_REQUESTED = "RESUME_REQUESTED"
    RESUME_RECREATING_ENVIRONMENT = "RESUME_RECREATING_ENVIRONMENT"
    RESUME_RECREATING_APPLICATION_TIER = "RESUME_RECREATING_APPLICATION_TIER"
    RESUME_AWAITING_ACCESS_RESTORATION = "RESUME_AWAITING_ACCESS_RESTORATION"
    RESUME_AWAITING_DNS_ATTACH = "RESUME_AWAITING_DNS_ATTACH"
    RESUME_DNS_PROPAGATING = "RESUME_DNS_PROPAGATING"
    RESUME_BINDING_HOSTNAMES = "RESUME_BINDING_HOSTNAMES"
    RESUME_ISSUING_CERTIFICATES = "RESUME_ISSUING_CERTIFICATES"
    RESUME_BINDING_CERTIFICATES = "RESUME_BINDING_CERTIFICATES"
    RESUME_STARTING_DATABASE = "RESUME_STARTING_DATABASE"
    RESUME_VERIFYING = "RESUME_VERIFYING"
    RESUME_AWAITING_AUTH_ATTESTATION = "RESUME_AWAITING_AUTH_ATTESTATION"
    FAILED_HIBERNATE = "FAILED_HIBERNATE"
    FAILED_RESUME = "FAILED_RESUME"


# CDD-095 H-10: AZCO authority covers dev and demo only. Staging keeps its
# configuration but is excluded from execution; production is never
# representable.
LIFECYCLE_MANAGED_ENVIRONMENTS = frozenset({"dev", "demo"})

STEADY_STATES = frozenset({LifecycleState.DORMANT, LifecycleState.READY, LifecycleState.IN_USE, LifecycleState.HIBERNATED})
FAILED_STATES = frozenset({LifecycleState.FAILED_START, LifecycleState.FAILED_STOP, LifecycleState.FAILED_BASELINE,
                           LifecycleState.FAILED_HIBERNATE, LifecycleState.FAILED_RESUME})

_S = LifecycleState
HIBERNATE_CHAIN = (_S.HIBERNATE_REQUESTED, _S.HIBERNATE_CAPTURING_MANIFEST, _S.HIBERNATE_MANIFEST_VERIFIED,
                   _S.HIBERNATE_AWAITING_DNS_DETACH, _S.HIBERNATE_DNS_DRAINING, _S.HIBERNATE_DELETING_APPLICATION_TIER,
                   _S.HIBERNATE_DELETING_ENVIRONMENT)
RESUME_CHAIN = (_S.RESUME_REQUESTED, _S.RESUME_RECREATING_ENVIRONMENT, _S.RESUME_RECREATING_APPLICATION_TIER,
                _S.RESUME_AWAITING_ACCESS_RESTORATION, _S.RESUME_AWAITING_DNS_ATTACH, _S.RESUME_DNS_PROPAGATING,
                _S.RESUME_BINDING_HOSTNAMES, _S.RESUME_ISSUING_CERTIFICATES, _S.RESUME_BINDING_CERTIFICATES,
                _S.RESUME_STARTING_DATABASE, _S.RESUME_VERIFYING, _S.RESUME_AWAITING_AUTH_ATTESTATION)
HIBERNATE_FAMILY = frozenset(HIBERNATE_CHAIN)
RESUME_FAMILY = frozenset(RESUME_CHAIN)
# Human checkpoints (CDD-097 s.5, s.10.1): ownership stays HELD, never released.
CHECKPOINT_STATES = frozenset({_S.START_AWAITING_AUTH_ATTESTATION, _S.HIBERNATE_AWAITING_DNS_DETACH,
                               _S.RESUME_AWAITING_ACCESS_RESTORATION, _S.RESUME_AWAITING_DNS_ATTACH,
                               _S.RESUME_AWAITING_AUTH_ATTESTATION})


def _chain(states: tuple, failed: LifecycleState, last: LifecycleState) -> dict:
    out = {}
    for i, st in enumerate(states):
        nxt = states[i + 1] if i + 1 < len(states) else last
        out[st] = frozenset({nxt, failed})
    return out

TTL_MIN_HOURS = 1
TTL_MAX_HOURS = 12
TTL_DEFAULT_HOURS = 4
PG_AUTO_RESTART_AFTER = timedelta(days=7)
PG_RESTART_FIRST_SIGHTING_WINDOW = timedelta(hours=12)

_ALLOWED_TRANSITIONS: dict[LifecycleState, frozenset[LifecycleState]] = {
    LifecycleState.DORMANT: frozenset({LifecycleState.START_REQUESTED, LifecycleState.BASELINE_REQUESTED}),
    LifecycleState.START_REQUESTED: frozenset({LifecycleState.STARTING_DATABASE, LifecycleState.FAILED_START}),
    LifecycleState.STARTING_DATABASE: frozenset({LifecycleState.STARTING_VERIFYING_DATA, LifecycleState.FAILED_START}),
    LifecycleState.STARTING_VERIFYING_DATA: frozenset({LifecycleState.STARTING_APPLICATION, LifecycleState.FAILED_START}),
    LifecycleState.STARTING_APPLICATION: frozenset({LifecycleState.VERIFYING, LifecycleState.FAILED_START}),
    LifecycleState.VERIFYING: frozenset({LifecycleState.START_AWAITING_AUTH_ATTESTATION, LifecycleState.FAILED_START}),
    LifecycleState.START_AWAITING_AUTH_ATTESTATION: frozenset({LifecycleState.READY, LifecycleState.FAILED_START}),
    LifecycleState.READY: frozenset({LifecycleState.IN_USE, LifecycleState.DRAIN_REQUESTED}),
    LifecycleState.IN_USE: frozenset({LifecycleState.DRAIN_REQUESTED}),
    LifecycleState.DRAIN_REQUESTED: frozenset({LifecycleState.STOPPING_APPLICATION, LifecycleState.FAILED_STOP}),
    LifecycleState.STOPPING_APPLICATION: frozenset({LifecycleState.STOPPING_VERIFYING_DATA, LifecycleState.FAILED_STOP}),
    LifecycleState.STOPPING_VERIFYING_DATA: frozenset({LifecycleState.STOPPING_DATABASE, LifecycleState.FAILED_STOP}),
    LifecycleState.STOPPING_DATABASE: frozenset({LifecycleState.DORMANT, LifecycleState.FAILED_STOP}),
    LifecycleState.BASELINE_REQUESTED: frozenset({LifecycleState.BASELINE_VERIFYING_DATA, LifecycleState.FAILED_BASELINE}),
    LifecycleState.BASELINE_VERIFYING_DATA: frozenset({LifecycleState.DORMANT, LifecycleState.FAILED_BASELINE}),
    # Failure states never self-heal; re-entry is an explicit operator action.
    LifecycleState.FAILED_START: frozenset({LifecycleState.START_REQUESTED, LifecycleState.DRAIN_REQUESTED}),
    LifecycleState.FAILED_STOP: frozenset({LifecycleState.DRAIN_REQUESTED}),
    LifecycleState.FAILED_BASELINE: frozenset({LifecycleState.BASELINE_REQUESTED}),
    # ---- AZCO-I3 (CDD-095 s.11.2 + CDD-097 s.5) ----
    **_chain(HIBERNATE_CHAIN, _S.FAILED_HIBERNATE, _S.HIBERNATED),
    _S.HIBERNATED: frozenset({_S.RESUME_REQUESTED}),
    **_chain(RESUME_CHAIN, _S.FAILED_RESUME, _S.READY),
    # Retry (same generation) | Resume (manifest verified only) | abandon (live proof only); guarded below.
    _S.FAILED_HIBERNATE: frozenset({_S.HIBERNATE_REQUESTED, _S.RESUME_REQUESTED, _S.DORMANT}),
    # Retry | rollback (reuses the manifest; skips capture).
    _S.FAILED_RESUME: frozenset({_S.RESUME_REQUESTED, _S.HIBERNATE_REQUESTED}),
}
_ALLOWED_TRANSITIONS[_S.DORMANT] = frozenset({_S.START_REQUESTED, _S.BASELINE_REQUESTED, _S.HIBERNATE_REQUESTED})


class TransitionRefused(Exception):
    pass


class LockConflict(Exception):
    """The caller's ETag no longer matches; another writer changed the row."""


class Uninitialized(Exception):
    """No lifecycle row exists. Only reconcile/adopt may act (CDD-095 A-05);
    an absent row is NEVER interpreted as DORMANT."""


@dataclass(frozen=True, slots=True)
class LifecycleRow:
    environment: str
    state: LifecycleState
    etag: str
    ttl_expires_at: datetime | None = None
    hold_until: datetime | None = None
    last_actor: str | None = None
    last_transition_at: datetime | None = None
    last_workflow_run_id: str | None = None
    last_error: str | None = None
    last_operation_kind: str | None = None
    operation_id: str | None = None
    pg_stopped_at: datetime | None = None
    db_auto_restart_risk_at: datetime | None = None
    pg_monitor_state: str | None = None
    pg_monitor_observed_at: datetime | None = None
    pg_contained_at: datetime | None = None
    content_fingerprint: str | None = None
    schema_fingerprint: str | None = None
    fingerprint_spec_version: str | None = None
    fingerprint_runtime_metadata_sha256: str | None = None
    fingerprint_server_version_num: str | None = None
    fingerprint_verify_image: str | None = None
    fingerprint_at: datetime | None = None
    baseline_origin: str | None = None
    verify_execution_name: str | None = None
    adoption_evidence_sha256: str | None = None
    # F9 trusted-fingerprint protection (CDD-095 s.13, "no waiver"). The
    # content/schema fingerprint fields above are the LAST TRUSTED values.
    # data_verified_operation_id: the Start operation whose db-verify evidence
    # EQUALLED the trusted fingerprint; only such a verified chain (apps ran
    # legitimately afterwards) may checkpoint a new trusted fingerprint at Stop.
    data_verified_operation_id: str | None = None
    # An unresolved integrity failure (DATA_FINGERPRINT_MISMATCH or
    # STOP_FOR_GOVERNED_RECONCILIATION). Never cleared by any I1 path: it
    # survives retries, transitions, recovery and restarts, and is resolved
    # only by a separately authorized governed reconciliation.
    integrity_failure_at: datetime | None = None
    integrity_failure_verdict: str | None = None
    integrity_failure_operation_id: str | None = None
    integrity_observed_content_fingerprint: str | None = None
    integrity_observed_schema_fingerprint: str | None = None
    integrity_observed_execution_name: str | None = None
    # CDD-096 s.9.3: protected record of the last reconciliation verdict,
    # written by id-lifecycle into the state row BEFORE the ownership clear.
    last_reconciliation_at: datetime | None = None
    last_reconciliation_kind: str | None = None
    last_reconciliation_target: str | None = None
    last_reconciliation_mutation_id: str | None = None
    last_reconciliation_verdict: str | None = None
    last_reconciliation_detail: str | None = None
    # ---- AZCO-I3 protected fields (CDD-095 s.11.3; CDD-097 s.5). Written only
    # by id-lifecycle (CDD-096 s.9.1); none is secret.
    hibernation_generation: str | None = None
    manifest_blob_name: str | None = None
    manifest_blob_version_id: str | None = None
    manifest_sha256: str | None = None
    manifest_verified_at: datetime | None = None
    manifest_attestation_verified_at: datetime | None = None
    protected_fence_token: str | None = None
    protected_pending_mutation: str | None = None  # JSON {mutationId, kind, targetResourceId, step, generation, issuedAt}
    app_tier_recreated_at: datetime | None = None
    access_restoration: str | None = None  # JSON {verifiedAt, evidenceSha256, probeRunId, operator}
    checkpoint_name: str | None = None
    checkpoint_entered_at: datetime | None = None
    detach_verified_at: datetime | None = None
    attach_verified_at: datetime | None = None
    deletion_started_at: datetime | None = None
    fundraising_window_until: datetime | None = None
    dns_observed_ttl_seconds: str | None = None  # max application-CNAME TTL observed before detach (DNS-1)
    dns_negative_ttl_seconds: str | None = None  # zone negative TTL observed at attach (DNS-2 wait)
    certificate_attempts: str | None = None  # JSON {frontend: n, backend: n}; at most 2 each (CDD-095 s.15.1)
    # E97-2 s.4.4: the Resume operation whose PostgreSQL configuration (P-7) was verified
    # at RESUME_VERIFYING; db-verify may start only for that operation.
    pg_config_verified_operation_id: str | None = None


def validate_environment(environment: str) -> None:
    if environment not in LIFECYCLE_MANAGED_ENVIRONMENTS:
        raise TransitionRefused(f"environment {environment!r} is outside AZCO lifecycle authority")


def validate_transition(current: LifecycleState, target: LifecycleState) -> None:
    if target not in _ALLOWED_TRANSITIONS.get(current, frozenset()):
        raise TransitionRefused(f"{current.value} -> {target.value} is not an allowed transition")


def apply_transition(row: LifecycleRow, target: LifecycleState, *, expected_etag: str, new_etag: str, actor: str,
                     now: datetime, workflow_run_id: str | None = None, error: str | None = None) -> LifecycleRow:
    validate_environment(row.environment)
    if not expected_etag or expected_etag == "*":
        # CDD-095 L-19: az CLI treats an empty or '*' If-Match as an
        # unconditional overwrite; an existing row must always carry its ETag.
        raise LockConflict("refusing a state write without a concrete ETag")
    if row.etag != expected_etag:
        raise LockConflict(f"expected etag {expected_etag!r}, row is at {row.etag!r}")
    validate_transition(row.state, target)
    return replace(row, state=target, etag=new_etag, last_actor=actor, last_transition_at=now,
                   last_workflow_run_id=workflow_run_id or row.last_workflow_run_id, last_error=error)


# ---- TTL and HOLD (L-11) ----------------------------------------------------

def compute_ttl_expiry(now: datetime, ttl_hours: int) -> datetime:
    if not (TTL_MIN_HOURS <= ttl_hours <= TTL_MAX_HOURS):
        raise ValueError(f"ttl_hours must be between {TTL_MIN_HOURS} and {TTL_MAX_HOURS}, got {ttl_hours}")
    return now + timedelta(hours=ttl_hours)


def is_ttl_expired(row: LifecycleRow, now: datetime) -> bool:
    return row.ttl_expires_at is not None and now >= row.ttl_expires_at


def parse_timestamp(value: str) -> datetime:
    """Strict ISO-8601 WITH timezone. Anything else raises (L-11: an
    unparseable HOLD is a refusal, never an inactive hold)."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must carry an explicit timezone")
    return parsed


def is_hold_active(row: LifecycleRow, now: datetime) -> bool:
    return row.hold_until is not None and now < row.hold_until


def compute_hold_until(now: datetime, hold_hours: float) -> datetime:
    if hold_hours <= 0:
        raise ValueError("hold_hours must be a positive, bounded duration -- permanent holds are not supported")
    return now + timedelta(hours=hold_hours)


def validate_hold_until(hold_until: datetime, now: datetime) -> None:
    if hold_until <= now:
        raise ValueError("hold must expire in the future")
    if hold_until - now > timedelta(days=30):
        raise ValueError("hold longer than 30 days is not supported (no permanent holds)")


def extend_ttl(current_expiry: datetime | None, additional_hours: float, now: datetime) -> datetime:
    if not (TTL_MIN_HOURS <= additional_hours <= TTL_MAX_HOURS):
        raise ValueError(f"additional_hours must be between {TTL_MIN_HOURS} and {TTL_MAX_HOURS}")
    base = current_expiry if (current_expiry is not None and current_expiry > now) else now
    return base + timedelta(hours=additional_hours)


def can_extend(row: LifecycleRow) -> bool:
    return row.state in (LifecycleState.READY, LifecycleState.IN_USE)


# ---- external-fact evaluation: every unknown is a refusal --------------------

TERMINAL_EXECUTION_STATES = frozenset({"Succeeded", "Failed", "Stopped", "Degraded"})


def migration_job_running(executions: list[dict] | None) -> bool:
    """L-09: `executions` is the FULL list (any order). None = query failed,
    which is treated as running. Any execution whose status is missing,
    unknown or non-terminal counts as running."""
    if executions is None:
        return True
    return any((e.get("status") or "") not in TERMINAL_EXECUTION_STATES for e in executions)


def deployment_in_progress(runs: list[dict] | None, environment: str) -> bool:
    """L-08: runs of azure-deploy.yml in queued/in_progress/waiting/pending.
    None = API error -> treated as in progress. Matches the exact
    environment token in the run-name 'Azure Deploy <env> <sha>'."""
    if runs is None:
        return True
    for r in runs:
        title = (r.get("displayTitle") or "").split()
        if r.get("status") in ("queued", "in_progress", "waiting", "pending", "requested") and environment in title:
            return True
    return False


@dataclass(frozen=True, slots=True)
class StopPreconditions:
    migration_job_running: bool | None
    deployment_in_progress: bool | None
    hold_active: bool | None


def evaluate_stop_preconditions(pre: StopPreconditions) -> list[str]:
    """Empty list = the stop may proceed. A None fact is a refusal. Live
    database sessions are checked later by db-verify evidence (L-10)."""
    reasons = []
    if pre.migration_job_running is not False:
        reasons.append("migration Job is running or its state could not be determined")
    if pre.deployment_in_progress is not False:
        reasons.append("a deployment is in progress or deployment state could not be determined")
    if pre.hold_active is not False:
        reasons.append("an active HOLD (or unreadable HOLD) prevents shutdown")
    return reasons


# ---- READY contract (L-12, CDD-095 section 13.8) -----------------------------

@dataclass(frozen=True, slots=True)
class ReadyEvidence:
    db_verify_passed: bool | None
    fingerprint_matches_recorded: bool | None
    backend_health_ok: bool | None
    frontend_ok: bool | None
    unauthenticated_request_rejected: bool | None
    operator_attested_authentication: bool | None
    ownership_valid: bool | None


def evaluate_ready(e: ReadyEvidence) -> list[str]:
    """Empty list = READY may be persisted. Every input must be observed True;
    nothing is fabricated or defaulted."""
    return [name for name, value in (
        ("db-verify PASS (coverage, privileges, sessions)", e.db_verify_passed),
        ("content+schema fingerprint equal to the recorded value", e.fingerprint_matches_recorded),
        ("backend /health 200", e.backend_health_ok),
        ("frontend 200", e.frontend_ok),
        ("unauthenticated OQI request rejected with 401", e.unauthenticated_request_rejected),
        ("operator authentication attestation (H-3)", e.operator_attested_authentication),
        ("valid ownership lease", e.ownership_valid),
    ) if value is not True]


# ---- fingerprint comparison (F-02: no waiver) ------------------------------

class FingerprintVerdict(str, Enum):
    PASS = "PASS"
    MISMATCH = "DATA_FINGERPRINT_MISMATCH"
    RECONCILIATION_REQUIRED = "STOP_FOR_GOVERNED_RECONCILIATION"
    NO_BASELINE = "NO_RECORDED_FINGERPRINT"


def _major(server_version_num: object) -> str | None:
    text = str(server_version_num or "")
    return text[:-4] or None  # 170004 -> '17'


def compare_fingerprints(recorded: dict | None, observed: dict) -> FingerprintVerdict:
    """`recorded`/`observed`: {contentFingerprint, schemaFingerprint,
    specVersion, serverVersionNum, verifyImage}. A major-version, spec or
    image change cannot be adjudicated automatically. A content or schema
    difference is a mismatch regardless of any metadata change."""
    if not recorded or not recorded.get("contentFingerprint"):
        return FingerprintVerdict.NO_BASELINE
    if observed.get("contentFingerprint") is None:
        return FingerprintVerdict.MISMATCH
    if (recorded.get("specVersion") != observed.get("specVersion")
            or _major(recorded.get("serverVersionNum")) != _major(observed.get("serverVersionNum"))
            or (recorded.get("verifyImage") and recorded.get("verifyImage") != observed.get("verifyImage"))):
        return FingerprintVerdict.RECONCILIATION_REQUIRED
    if (recorded["contentFingerprint"] != observed["contentFingerprint"]
            or recorded.get("schemaFingerprint") != observed.get("schemaFingerprint")):
        return FingerprintVerdict.MISMATCH
    return FingerprintVerdict.PASS


# ---- reconciliation and adoption (A-05) --------------------------------------

@dataclass(frozen=True, slots=True)
class AdoptionEvidence:
    row_absent: bool | None
    postgres_state: str | None
    frontend_running_status: str | None
    backend_running_status: str | None
    job_executions_nonterminal: int | None
    managed_environment_present: bool | None


def evaluate_adoption(e: AdoptionEvidence) -> list[str]:
    """Empty list = DORMANT may be inserted. Never infers from incomplete
    evidence: every field must be observed and satisfy the predicate."""
    reasons = []
    if e.row_absent is not True:
        reasons.append("a lifecycle row already exists (or its absence is unproven)")
    if e.postgres_state != "Stopped":
        reasons.append(f"PostgreSQL is not observed Stopped ({e.postgres_state!r})")
    for app, status in (("frontend", e.frontend_running_status), ("backend", e.backend_running_status)):
        if status != "Stopped":
            reasons.append(f"{app} is not observed Stopped ({status!r})")
    if e.job_executions_nonterminal != 0:
        reasons.append("job executions are non-terminal or unknown")
    if e.managed_environment_present is not True:
        reasons.append("managed environment not observed present")
    return reasons


def baseline_allowed(row: LifecycleRow) -> bool:
    """First fingerprint of an adopted environment (or its retry after
    FAILED_BASELINE); never over a trusted fingerprint or an integrity failure."""
    return (row.state in (LifecycleState.DORMANT, LifecycleState.FAILED_BASELINE)
            and not row.content_fingerprint and not integrity_unresolved(row))


# ---- F9: trusted fingerprint protection (CDD-095 s.13 / s.13.9) ------------------

INTEGRITY_FAILURE_VERDICTS = frozenset({"DATA_FINGERPRINT_MISMATCH", "STOP_FOR_GOVERNED_RECONCILIATION"})


def integrity_unresolved(row: LifecycleRow) -> bool:
    return row.integrity_failure_at is not None


class StopMode(str, Enum):
    # Verified chain (READY/IN_USE, or a FAILED_* after a verified Start):
    # fingerprint the live database and record it as the new trusted value.
    CHECKPOINT = "CHECKPOINT"
    # Unverified chain (a Start failed before its data was verified): stop
    # safely, keep the last trusted fingerprint, never re-fingerprint.
    NO_CHECKPOINT = "NO_CHECKPOINT"
    # Unresolved integrity failure: cost-safe shutdown only (apps and
    # PostgreSQL stopped), the FAILED_* state and all evidence preserved.
    INTEGRITY_SHUTDOWN = "INTEGRITY_SHUTDOWN"


def stop_mode(row: LifecycleRow) -> StopMode:
    if integrity_unresolved(row):
        return StopMode.INTEGRITY_SHUTDOWN
    return StopMode.CHECKPOINT if row.data_verified_operation_id else StopMode.NO_CHECKPOINT


def guard_fingerprint_transition(row: LifecycleRow, target: LifecycleState, *, operation_id: str | None,
                                 records_fingerprint: bool, baseline_origin: str | None) -> None:
    """The ONLY rules under which a trusted fingerprint may be written, and
    the transitions an unresolved integrity failure blocks. Raises on refusal."""
    held = integrity_unresolved(row)
    if held and target in (LifecycleState.START_REQUESTED, LifecycleState.BASELINE_REQUESTED, LifecycleState.READY,
                           LifecycleState.DRAIN_REQUESTED, LifecycleState.STARTING_APPLICATION,
                           LifecycleState.HIBERNATE_REQUESTED, LifecycleState.RESUME_REQUESTED):
        raise TransitionRefused(f"unresolved {row.integrity_failure_verdict}: {target.value} refused until governed reconciliation")
    if target == LifecycleState.START_REQUESTED and row.data_verified_operation_id:
        # Apps ran after a verified Start: their legitimate changes must be
        # checkpointed by a Stop first, or the next Start would compare them
        # with the older trusted fingerprint (a false integrity failure).
        raise TransitionRefused("a verified data chain must be checkpointed by Stop before a new Start")
    if target == LifecycleState.BASELINE_REQUESTED and not baseline_allowed(row):
        raise TransitionRefused("BASELINE only from DORMANT or FAILED_BASELINE with no trusted fingerprint and no integrity failure")
    if target == LifecycleState.STARTING_APPLICATION and (not operation_id or row.data_verified_operation_id != operation_id):
        raise TransitionRefused("apps may start only after THIS operation's data verification equalled the trusted fingerprint")
    if target == LifecycleState.READY and (not operation_id or row.data_verified_operation_id != operation_id):
        raise TransitionRefused("READY requires THIS operation's verified data chain")
    if records_fingerprint:
        if held:
            raise TransitionRefused("refusing to record a fingerprint over an unresolved integrity failure")
        if target != LifecycleState.DORMANT:
            raise TransitionRefused("a fingerprint is recorded only on the transition to DORMANT")
        if row.state == LifecycleState.BASELINE_VERIFYING_DATA:
            if row.content_fingerprint or baseline_origin != "ADOPTED_MANUAL":
                raise TransitionRefused("a baseline is recorded only for an adopted environment with no trusted fingerprint")
        elif row.state == LifecycleState.STOPPING_DATABASE:
            if not row.data_verified_operation_id or baseline_origin not in (None, "STOP"):
                raise TransitionRefused("a Stop checkpoint requires a verified data chain")
        else:
            raise TransitionRefused(f"no fingerprint may be recorded from {row.state.value}")
    elif target == LifecycleState.DORMANT and row.state == LifecycleState.STOPPING_DATABASE and row.data_verified_operation_id:
        raise TransitionRefused("a verified data chain must record its Stop checkpoint")
    elif target == LifecycleState.DORMANT and row.state == LifecycleState.BASELINE_VERIFYING_DATA:
        raise TransitionRefused("a baseline must record its fingerprint")


# ---- nightly sweep (L-14) -----------------------------------------------------

class SweepAction(str, Enum):
    NONE = "NONE"
    STOP = "STOP"
    ALERT_FAILED_STATE = "ALERT_FAILED_STATE"
    ALERT_UNINITIALIZED = "ALERT_UNINITIALIZED"


def sweep_decision(row: LifecycleRow | None, *, now: datetime, deployment_running: bool | None) -> SweepAction:
    if row is None:
        return SweepAction.ALERT_UNINITIALIZED
    if row.state in FAILED_STATES:
        return SweepAction.ALERT_FAILED_STATE
    if row.state not in (LifecycleState.READY, LifecycleState.IN_USE):
        return SweepAction.NONE
    if is_hold_active(row, now) or deployment_running is not False:
        return SweepAction.NONE
    if row.ttl_expires_at is None or is_ttl_expired(row, now):
        return SweepAction.STOP
    return SweepAction.NONE


# ---- PostgreSQL restart monitor (L-15) ---------------------------------------

def compute_db_auto_restart_risk_at(stopped_at: datetime) -> datetime:
    return stopped_at + PG_AUTO_RESTART_AFTER


class MonitorVerdict(str, Enum):
    OK = "OK"
    RESTOP = "RESTOP"
    SUSPECTED = "TRANSIENT_MAINTENANCE_SUSPECTED"
    UNKNOWN = "STATE_UNKNOWN"


# PostgreSQL is expected Stopped while DORMANT/HIBERNATED, in every failure state and
# in the I3 states before the late Resume start (CDD-095 s.15.1 step 8).
STOPPED_EXPECTED_STATES = (frozenset({LifecycleState.DORMANT, LifecycleState.HIBERNATED}) | FAILED_STATES
                           | HIBERNATE_FAMILY | (RESUME_FAMILY - {LifecycleState.RESUME_VERIFYING,
                                                                 LifecycleState.RESUME_AWAITING_AUTH_ATTESTATION,
                                                                 LifecycleState.RESUME_STARTING_DATABASE}))


def classify_postgres(row: LifecycleRow, postgres_state: str | None, now: datetime) -> MonitorVerdict:
    """L-15. Re-stop on the FIRST sighting once within 12 h of the 7-day
    auto-restart risk; otherwise require a second sighting (the bounded
    maintenance recheck). FAILED_* states with PostgreSQL running are
    re-stopped too (cost containment). An unreadable state is UNKNOWN."""
    if postgres_state is None:
        return MonitorVerdict.UNKNOWN
    if row.state not in STOPPED_EXPECTED_STATES or postgres_state != "Ready":
        return MonitorVerdict.OK
    if row.state in FAILED_STATES:
        return MonitorVerdict.RESTOP
    risk = row.db_auto_restart_risk_at
    if risk is None or now >= risk - PG_RESTART_FIRST_SIGHTING_WINDOW:
        return MonitorVerdict.RESTOP
    if row.pg_monitor_state == MonitorVerdict.SUSPECTED.value:
        return MonitorVerdict.RESTOP
    return MonitorVerdict.SUSPECTED


# ---- abandoned operations (A-04, F5) -----------------------------------------

class AbandonedAction(str, Enum):
    NONE = "NONE"
    CONTAIN = "CONTAIN"
    RELEASE_AND_MONITOR = "RELEASE_AND_MONITOR"
    ALERT_UNRESOLVED_INTENT = "ALERT_UNRESOLVED_INTENT"
    ALERT_STEADY_ENVIRONMENT = "ALERT_STEADY_ENVIRONMENT"
    ALERT_STOP_RECOVERY = "ALERT_STOP_RECOVERY"


STOP_FAMILY = frozenset({LifecycleState.DRAIN_REQUESTED, LifecycleState.STOPPING_APPLICATION,
                         LifecycleState.STOPPING_VERIFYING_DATA, LifecycleState.STOPPING_DATABASE})


def abandoned_operation_action(state: LifecycleState, *, deadline_passed: bool, intent_unresolved: bool) -> AbandonedAction:
    """F5: an abandoned operation is contained ONLY when the environment is in
    a non-steady Start/Baseline/failed state. A READY/IN_USE environment is
    never stopped because a deployment (or any operation) was abandoned --
    that only raises an alert for governed release. An abandoned Stop is
    recovered by the Stop workflow's governed recovery path, not by
    containment. An unresolved intent always needs reconciliation first."""
    if not deadline_passed:
        return AbandonedAction.NONE
    if intent_unresolved:
        return AbandonedAction.ALERT_UNRESOLVED_INTENT
    if state == LifecycleState.DORMANT:
        # The operation reached DORMANT; only its release was lost. Releasing
        # it (run proven completed, no intent) changes no resource and keeps
        # the PostgreSQL auto-restart protection working.
        return AbandonedAction.RELEASE_AND_MONITOR
    if state in STEADY_STATES:
        return AbandonedAction.ALERT_STEADY_ENVIRONMENT
    if state in STOP_FAMILY:
        return AbandonedAction.ALERT_STOP_RECOVERY
    return AbandonedAction.CONTAIN


# ---- AZCO-I3: protected mutation binding (CDD-097 s.7; E97-1 s.4-s.5) ----------

I3_OWNER_KINDS = frozenset({"HIBERNATE", "RESUME"})
I3_MUTATION_KINDS = frozenset({"i3_delete", "i3_deploy", "i3_cert_create", "i3_cert_delete", "i3_hostname_add",
                               "i3_acr_lock", "i3_alert_set"})

# (owner kind, mutation kind) -> the ONLY states in which that mutation may be
# issued. Under an I3 owner every other mutation kind is refused; an i3_* kind
# under any other owner is refused (E97-1 s.5).
I3_MUTATION_STATES: dict[tuple[str, str], frozenset[LifecycleState]] = {
    ("HIBERNATE", "i3_acr_lock"): frozenset({_S.HIBERNATE_CAPTURING_MANIFEST}),
    ("HIBERNATE", "i3_alert_set"): frozenset({_S.HIBERNATE_DELETING_APPLICATION_TIER}),
    ("HIBERNATE", "i3_cert_delete"): frozenset({_S.HIBERNATE_DELETING_APPLICATION_TIER}),
    ("HIBERNATE", "i3_delete"): frozenset({_S.HIBERNATE_DELETING_APPLICATION_TIER, _S.HIBERNATE_DELETING_ENVIRONMENT}),
    ("RESUME", "i3_deploy"): frozenset({_S.RESUME_RECREATING_ENVIRONMENT, _S.RESUME_RECREATING_APPLICATION_TIER,
                                        _S.RESUME_BINDING_CERTIFICATES}),
    ("RESUME", "i3_hostname_add"): frozenset({_S.RESUME_BINDING_HOSTNAMES}),
    ("RESUME", "i3_cert_create"): frozenset({_S.RESUME_ISSUING_CERTIFICATES}),
    ("RESUME", "i3_cert_delete"): frozenset({_S.RESUME_ISSUING_CERTIFICATES}),
    ("RESUME", "app_stop"): frozenset({_S.RESUME_STARTING_DATABASE}),
    ("RESUME", "pg_start"): frozenset({_S.RESUME_STARTING_DATABASE}),
    ("RESUME", "verify_job_start"): frozenset({_S.RESUME_VERIFYING}),
    ("RESUME", "app_start"): frozenset({_S.RESUME_VERIFYING}),
    ("RESUME", "i3_alert_set"): frozenset({_S.RESUME_VERIFYING}),
}
# E97-1 s.9.1 R-ISO-1: these Resume mutations require PostgreSQL freshly observed Stopped.
RESUME_REQUIRES_DATABASE_STOPPED = frozenset({"i3_deploy", "i3_hostname_add", "i3_cert_create", "i3_cert_delete"})


def i3_guard_required(owner_kind: str | None, mutation_kind: str) -> bool:
    return owner_kind in I3_OWNER_KINDS or mutation_kind in I3_MUTATION_KINDS


def evaluate_i3_mutation(row: LifecycleRow, *, owner_kind: str | None, mutation_kind: str, operation_id: str,
                         facts: dict | None = None) -> list[str]:
    """Empty list = the protected state allows this mutation now. `facts` are
    fresh observations (postgresState, frontendRunningStatus,
    backendRunningStatus, jobExecutionsNonTerminal); a missing fact refuses."""
    facts = facts or {}
    reasons = []
    if mutation_kind in I3_MUTATION_KINDS and owner_kind not in I3_OWNER_KINDS:
        return [f"{mutation_kind} is permitted only under a HIBERNATE or RESUME owner, not {owner_kind}"]
    allowed = I3_MUTATION_STATES.get((owner_kind or "", mutation_kind))
    if allowed is None:
        return [f"{mutation_kind} is not an authorized mutation of a {owner_kind} operation"]
    if row.state not in allowed:
        reasons.append(f"{mutation_kind} is not permitted in {row.state.value}")
    if row.operation_id != operation_id or row.last_operation_kind != owner_kind:
        reasons.append("the protected state row is not this operation's")
    if integrity_unresolved(row):
        reasons.append(f"unresolved {row.integrity_failure_verdict}")
    if owner_kind == "RESUME":
        if mutation_kind in RESUME_REQUIRES_DATABASE_STOPPED and facts.get("postgresState") != "Stopped":
            reasons.append(f"R-ISO-1: PostgreSQL must be observed Stopped before {mutation_kind} ({facts.get('postgresState')!r})")
        if mutation_kind == "pg_start":
            for app in ("frontend", "backend"):
                if facts.get(f"{app}RunningStatus") != "Stopped":
                    reasons.append(f"R-ISO-2: {app} must be observed Stopped before PostgreSQL starts")
            if facts.get("jobExecutionsNonTerminal") != 0:
                reasons.append("R-ISO-2: job executions are non-terminal or unknown")
        if mutation_kind == "app_start" and (not operation_id or row.data_verified_operation_id != operation_id):
            reasons.append("R-ISO-3: apps start only after THIS Resume's data verification equalled the trusted fingerprint")
        if mutation_kind == "verify_job_start" and (not operation_id or row.pg_config_verified_operation_id != operation_id):
            reasons.append("E97-2 s.4.4: db-verify starts only after THIS Resume verified the governed PostgreSQL configuration")
    return reasons


# ---- AZCO-I3: Hibernate entry, E-11 trust (E97-1(c)) and generations -------------

GENERATION_MAX = 999_999
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_DIGEST_IMAGE = re.compile(r"^[^\s@]+@sha256:[0-9a-f]{64}$")
TRUSTED_BASELINE_ORIGINS = frozenset({"STOP", "ADOPTED_MANUAL"})


def evaluate_hibernate_trust(row: LifecycleRow, *, now: datetime, verify_image: str | None) -> list[str]:
    """CDD-097 s.8 E-11 as clarified by E97-1(c): the trusted fingerprint fields
    are present and well-formed, dataVerifiedOperationId is NULL (a DORMANT row
    never carries it), and no integrity failure is unresolved. Evidence that the
    frozen trust contract cannot adjudicate (another verify image, a timestamp
    after the DORMANT transition that recorded it) is refused, never assumed."""
    reasons = []
    if not row.content_fingerprint or not _HEX64.match(row.content_fingerprint):
        reasons.append("E-11: trusted contentFingerprint missing or malformed")
    if not row.schema_fingerprint or not _HEX64.match(row.schema_fingerprint):
        reasons.append("E-11: trusted schemaFingerprint missing or malformed")
    if not row.fingerprint_spec_version:
        reasons.append("E-11: fingerprintSpecVersion missing")
    if row.fingerprint_at is None:
        reasons.append("E-11: fingerprintAt missing")
    elif row.fingerprint_at > now or (row.last_transition_at is not None and row.fingerprint_at > row.last_transition_at):
        reasons.append("E-11: fingerprintAt is later than the transition that recorded it (stale or forged evidence)")
    if row.baseline_origin not in TRUSTED_BASELINE_ORIGINS:
        reasons.append(f"E-11: baselineOrigin {row.baseline_origin!r} is not a trusted origin")
    if not row.fingerprint_runtime_metadata_sha256 or not _HEX64.match(row.fingerprint_runtime_metadata_sha256):
        reasons.append("E-11: fingerprint runtime metadata hash missing or malformed")
    if not row.fingerprint_verify_image or not _DIGEST_IMAGE.match(row.fingerprint_verify_image):
        reasons.append("E-11: the recorded verify image is not digest-pinned")
    elif not verify_image or row.fingerprint_verify_image != verify_image:
        reasons.append("E-11: the trusted fingerprint was taken with another verify image (governed reconciliation first)")
    if row.data_verified_operation_id is not None:
        reasons.append("E-11: dataVerifiedOperationId must be NULL at DORMANT (inconsistent row)")
    if integrity_unresolved(row):
        reasons.append(f"E-11: unresolved {row.integrity_failure_verdict}")
    return reasons


def next_hibernation_generation(row: LifecycleRow) -> int:
    """A new capture from DORMANT takes previous + 1; a FAILED_HIBERNATE retry or a
    FAILED_RESUME rollback keeps its generation (capture-once). Exhaustion refuses."""
    current = int(row.hibernation_generation or 0)
    if row.state in (_S.FAILED_HIBERNATE, _S.FAILED_RESUME):
        if current < 1:
            raise TransitionRefused("no generation to retry or roll back")
        return current
    if current >= GENERATION_MAX:
        raise TransitionRefused("GENERATION_EXHAUSTED: a governance amendment is required (CDD-097 s.6.2)")
    return current + 1


def evaluate_hibernate_entry(row: LifecycleRow, *, now: datetime, verify_image: str | None,
                             bootstrap_job: str | None) -> list[str]:
    """E-1 + E-11 for HIBERNATE_REQUESTED. `bootstrap_job` is the observed presence
    ('absent' | 'present' | anything else = unknown)."""
    reasons = []
    if row.state == _S.DORMANT:
        reasons += evaluate_hibernate_trust(row, now=now, verify_image=verify_image)
        if not (row.adoption_evidence_sha256 or row.last_operation_kind in ("STOP", "BASELINE")):
            reasons.append("E-1: the DORMANT row is not adopted")
    elif row.state == _S.FAILED_HIBERNATE:
        if integrity_unresolved(row):
            reasons.append(f"unresolved {row.integrity_failure_verdict}")
    elif row.state == _S.FAILED_RESUME:
        if not (row.manifest_sha256 and row.manifest_verified_at):
            reasons.append("a rollback reuses a verified manifest; none is recorded")
        if integrity_unresolved(row):
            reasons.append(f"unresolved {row.integrity_failure_verdict}")
    else:
        reasons.append(f"Hibernate is not permitted from {row.state.value} (READY/IN_USE never hibernate directly)")
    if row.fundraising_window_until is not None and now < row.fundraising_window_until:
        reasons.append("H-13: the fundraising window is active (Demo stays DORMANT)")
    if bootstrap_job != "absent":
        reasons.append(f"BOOTSTRAP_JOB_PRESENT: the bootstrap job is {bootstrap_job or 'unknown'} (G-4 retirement first)")
    try:
        next_hibernation_generation(row)
    except TransitionRefused as exc:
        reasons.append(str(exc))
    return reasons


def evaluate_resume_entry(row: LifecycleRow) -> list[str]:
    reasons = []
    if row.state not in (_S.HIBERNATED, _S.FAILED_RESUME, _S.FAILED_HIBERNATE):
        reasons.append(f"Resume is not permitted from {row.state.value}")
    if not (row.manifest_sha256 and row.manifest_blob_version_id and row.manifest_verified_at and row.hibernation_generation):
        reasons.append("no verified manifest is recorded for this environment")
    if row.state == _S.FAILED_HIBERNATE and not row.manifest_attestation_verified_at:
        reasons.append("FAILED_HIBERNATE -> RESUME requires an attested, verified manifest")
    if integrity_unresolved(row):
        reasons.append(f"unresolved {row.integrity_failure_verdict}")
    return reasons


def evaluate_hibernate_abandon(row: LifecycleRow, *, ephemeral_all_present: bool | None) -> list[str]:
    """FAILED_HIBERNATE -> DORMANT only with live proof that no deletion occurred."""
    reasons = []
    if row.state != _S.FAILED_HIBERNATE:
        reasons.append("abandon applies to FAILED_HIBERNATE only")
    if row.deletion_started_at is not None:
        reasons.append("a deletion was started; abandon is impossible (retry or Resume)")
    if ephemeral_all_present is not True:
        reasons.append("live proof that every ephemeral resource exists is missing")
    return reasons


def i3_failed_state(state: LifecycleState) -> LifecycleState | None:
    if state in HIBERNATE_FAMILY:
        return _S.FAILED_HIBERNATE
    if state in RESUME_FAMILY:
        return _S.FAILED_RESUME
    return None


# ---- AZCO-I3: DNS gates (CDD-095 s.15 DNS-1/DNS-2; CDD-097 s.10.3) ------------

DNS_MIN_TTL = timedelta(seconds=300)
DNS_DRAIN_MARGIN = timedelta(seconds=600)
DNS_NEGATIVE_MARGIN = timedelta(seconds=120)
PUBLIC_RESOLVERS = ("1.1.1.1", "8.8.8.8", "9.9.9.9")


def evaluate_dns_detach(obs: dict, *, hostnames: list[str], asuid_expected: dict) -> list[str]:
    """Authoritative absence of every application CNAME on EVERY Cloudflare
    nameserver, and byte-equal protected asuid.* TXT records. `obs`:
    {"nameservers": [ns...], "cname": {ns: {host: [answers]}}, "asuid": {ns: {host: [txt]}}};
    a missing answer set (query failure) is a refusal, never 'absent'."""
    reasons = []
    nss = obs.get("nameservers") or []
    if len(nss) < 2:
        reasons.append("fewer than two authoritative nameservers were queried")
    for ns in nss:
        for host in hostnames:
            answers = ((obs.get("cname") or {}).get(ns) or {}).get(host)
            if answers is None:
                reasons.append(f"{host}@{ns}: the query failed (absence unproven)")
            elif answers:
                reasons.append(f"{host}@{ns}: a CNAME is still published")
            txt = ((obs.get("asuid") or {}).get(ns) or {}).get(host)
            if txt != asuid_expected.get(host):
                reasons.append(f"asuid.{host}@{ns}: the protected TXT record changed or is unreadable")
    return reasons


def dns_drain_complete(detach_verified_at: datetime | None, *, observed_ttl_seconds: int | None, now: datetime) -> bool:
    if detach_verified_at is None or observed_ttl_seconds is None:
        return False
    return now >= detach_verified_at + max(timedelta(seconds=observed_ttl_seconds), DNS_MIN_TTL) + DNS_DRAIN_MARGIN


def evaluate_dns_attach(obs: dict, *, targets: dict, asuid_expected: dict) -> list[str]:
    """Every authoritative nameserver AND the three public resolvers return
    exactly the recreated app's default FQDN for each hostname (DNS-2)."""
    reasons = []
    nss = obs.get("nameservers") or []
    if len(nss) < 2:
        reasons.append("fewer than two authoritative nameservers were queried")
    for source in list(nss) + list(PUBLIC_RESOLVERS):
        for host, target in targets.items():
            answers = ((obs.get("cname") or {}).get(source) or {}).get(host)
            if answers != [target.rstrip(".") + "."] and answers != [target.rstrip(".")]:
                reasons.append(f"{host}@{source}: does not resolve to exactly the recreated target")
    for ns in nss:
        for host in targets:
            if ((obs.get("asuid") or {}).get(ns) or {}).get(host) != asuid_expected.get(host):
                reasons.append(f"asuid.{host}@{ns}: the protected TXT record changed or is unreadable")
    return reasons


def dns_propagation_complete(attach_verified_at: datetime | None, *, negative_ttl_seconds: int | None, now: datetime) -> bool:
    if attach_verified_at is None or negative_ttl_seconds is None:
        return False
    return now >= attach_verified_at + timedelta(seconds=negative_ttl_seconds) + DNS_NEGATIVE_MARGIN
