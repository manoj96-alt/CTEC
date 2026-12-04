"""Mutation ownership, fencing and unknown-outcome reconciliation
(CDD-095 section 12; B-04, F-03).

Pure decision logic only -- no Azure, no network, no clock reads. Callers
pass `now` and plain data; az_lifecycle_ops.sh persists the returned row
with an ETag-conditional write (an empty or '*' ETag is refused there).

Invariants enforced here:
* Every Azure mutation is preceded by a durably written intent
  (`pendingMutation`) carrying what it is expected to produce and what it
  replaces. Only an observed terminal SUCCESS clears it directly; any failed
  or interrupted mutation is OUTCOME_UNKNOWN (a CLI exit code, timeout,
  polling or network failure is never evidence of non-mutation).
* An unresolved intent, or condition OUTCOME_UNKNOWN, blocks every
  conflicting mutation by anyone -- including monitors and containment.
* Taking over a HELD ownership requires evidence that the previous owner's
  run has COMPLETED and settled. Lease or deadline expiry alone never
  transfers authority.
* Reconciliation is kind-specific (APPLIED / NOT_APPLIED / AMBIGUOUS) and
  never re-issues a possibly completed mutation.
* Fencing tokens are monotonic and never reused.

Azure itself does not fence PostgreSQL start/stop, Container Apps or job
operations; this protocol cannot make it do so (section 12.5).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum


class OwnerKind(str, Enum):
    START = "START"
    STOP = "STOP"
    BASELINE = "BASELINE"
    DEPLOY = "DEPLOY"
    CONTAINMENT = "CONTAINMENT"
    ADOPT = "ADOPT"
    ATTEST = "ATTEST"
    VERIFY = "VERIFY"
    RECONCILE_MUTATION = "RECONCILE_MUTATION"
    HIBERNATE = "HIBERNATE"  # AZCO-I3 (CDD-097 s.7.4)
    RESUME = "RESUME"


class Condition(str, Enum):
    CLEAR = "CLEAR"
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"


SKEW = timedelta(seconds=120)
LEASE = timedelta(minutes=15)
# Engineering constants (CDD-095 fixes only the I3 Resume/Hibernate 24 h
# deadlines). START includes the operator authentication attestation wait.
OPERATION_DEADLINE = {
    OwnerKind.START: timedelta(hours=4),
    OwnerKind.STOP: timedelta(hours=1),
    OwnerKind.BASELINE: timedelta(hours=1),
    OwnerKind.DEPLOY: timedelta(hours=2),
    OwnerKind.CONTAINMENT: timedelta(minutes=30),
    OwnerKind.ADOPT: timedelta(minutes=15),
    OwnerKind.ATTEST: timedelta(minutes=15),
    OwnerKind.VERIFY: timedelta(minutes=30),
    OwnerKind.RECONCILE_MUTATION: timedelta(hours=1),
    # CDD-095 s.15.1: 24 h, to accommodate the human checkpoints.
    OwnerKind.HIBERNATE: timedelta(hours=24),
    OwnerKind.RESUME: timedelta(hours=24),
}
DEADLINE_PROTECTED = frozenset({OwnerKind.START, OwnerKind.BASELINE, OwnerKind.DEPLOY, OwnerKind.HIBERNATE, OwnerKind.RESUME})
# Who may take over a deadline-protected owner AFTER its deadline (CDD-097 s.7.4).
# A lapsed lease at a human checkpoint never permits takeover before the deadline.
_AFTER_DEADLINE = {
    OwnerKind.HIBERNATE: frozenset({OwnerKind.HIBERNATE, OwnerKind.CONTAINMENT, OwnerKind.RECONCILE_MUTATION}),
    OwnerKind.RESUME: frozenset({OwnerKind.CONTAINMENT, OwnerKind.RECONCILE_MUTATION}),
}
RECONCILE_SETTLE = timedelta(minutes=10)
RECONCILE_STABLE_GAP = timedelta(minutes=5)
UNKNOWN_ALERT_AFTER = timedelta(hours=2)
EXECUTION_START_SKEW = timedelta(minutes=2)


class OwnershipRefused(Exception):
    """Every refusal is fail-closed; the caller must not mutate Azure."""


@dataclass(frozen=True)
class PendingMutation:
    mutation_id: str
    kind: str
    target: str
    issued_at: datetime
    expected: str | None = None  # e.g. the image digest an update applies
    prior: str | None = None  # e.g. the image digest it replaces
    execution: str | None = None  # job execution name, once known
    correlation: str | None = None  # client-supplied ARM correlation ID


@dataclass(frozen=True)
class Ownership:
    owner_operation_id: str | None = None
    owner_kind: OwnerKind | None = None
    owner_actor: str | None = None
    owner_run_id: str | None = None
    owner_run_attempt: str | None = None
    fencing_token: int = 0
    acquired_at: datetime | None = None
    lease_expires_at: datetime | None = None
    operation_deadline_at: datetime | None = None
    released_at: datetime | None = None
    condition: Condition = Condition.CLEAR
    pending: PendingMutation | None = None
    unknown_since: datetime | None = None
    takeover_from: str | None = None

    @property
    def held(self) -> bool:
        return self.owner_operation_id is not None and self.released_at is None


@dataclass(frozen=True)
class TakeoverEvidence:
    """Proof that the previous owner can no longer mutate: its GitHub run is
    completed (runner gone, CLI processes dead) and has settled."""
    prior_run_completed: bool | None
    prior_run_completed_at: datetime | None


def _blocked_by_uncertainty(row: Ownership) -> str | None:
    if row.condition is Condition.OUTCOME_UNKNOWN:
        return "ownership condition is OUTCOME_UNKNOWN: run RECONCILE_MUTATION first"
    if row.pending is not None:
        return f"unresolved mutation intent {row.pending.mutation_id} ({row.pending.kind} on {row.pending.target})"
    return None


def _takeover_evidence_reasons(evidence: TakeoverEvidence | None, now: datetime) -> list[str]:
    if evidence is None or evidence.prior_run_completed is not True:
        return ["the previous owner's run is not proven completed"]
    if evidence.prior_run_completed_at is None or now < evidence.prior_run_completed_at + RECONCILE_SETTLE:
        return ["the previous owner's run completed less than 10 minutes ago"]
    return []


def can_takeover(row: Ownership, requested: OwnerKind, now: datetime, evidence: TakeoverEvidence | None = None) -> tuple[bool, str]:
    """Section 12.4, strengthened by F4/F5: a held ownership is taken over only
    after its lease (and, for protected kinds, its deadline) has passed AND the
    previous owner's run is proven completed and settled."""
    blocked = _blocked_by_uncertainty(row)
    if blocked:
        return False, blocked
    if not row.held:
        return True, "no active owner"
    assert row.lease_expires_at is not None
    if now <= row.lease_expires_at + SKEW:
        return False, f"lease held by {row.owner_kind.value if row.owner_kind else '?'} operation {row.owner_operation_id}"
    if row.owner_kind in DEADLINE_PROTECTED:
        if row.operation_deadline_at is None or now <= row.operation_deadline_at:
            return False, f"{row.owner_kind.value} operation is protected until its deadline {row.operation_deadline_at}"
        permitted = _AFTER_DEADLINE.get(row.owner_kind, frozenset({OwnerKind.CONTAINMENT, OwnerKind.STOP, OwnerKind.RECONCILE_MUTATION}))
        if requested not in permitted:
            return False, f"only {', '.join(sorted(k.value for k in permitted))} may take over an expired {row.owner_kind.value}"
    elif row.owner_kind is OwnerKind.STOP and requested not in (OwnerKind.STOP, OwnerKind.RECONCILE_MUTATION):
        return False, "an expired STOP may only be recovered by STOP or reconciled"
    reasons = _takeover_evidence_reasons(evidence, now)
    if reasons:
        return False, "takeover refused: " + "; ".join(reasons)
    return True, "previous owner expired and its run is proven completed"


def acquire(row: Ownership, *, operation_id: str, kind: OwnerKind, actor: str, run_id: str, run_attempt: str, now: datetime,
            takeover_evidence: TakeoverEvidence | None = None) -> Ownership:
    allowed, reason = can_takeover(row, kind, now, takeover_evidence)
    if not allowed:
        raise OwnershipRefused(reason)
    return Ownership(
        owner_operation_id=operation_id,
        owner_kind=kind,
        owner_actor=actor,
        owner_run_id=run_id,
        owner_run_attempt=run_attempt,
        fencing_token=row.fencing_token + 1,
        acquired_at=now,
        lease_expires_at=now + LEASE,
        operation_deadline_at=now + OPERATION_DEADLINE[kind],
        takeover_from=row.owner_operation_id if row.held else None,
    )


def continue_operation(row: Ownership, *, operation_id: str, actor: str, run_id: str, run_attempt: str, now: datetime) -> Ownership:
    """A continuation run of the SAME operation (e.g. after the H-3 operator
    attestation wait). Keeps the operation deadline; bumps the fencing token
    so the earlier run, if somehow still alive, is fenced out."""
    blocked = _blocked_by_uncertainty(row)
    if blocked:
        raise OwnershipRefused(blocked)
    if row.owner_operation_id != operation_id or row.released_at is not None:
        raise OwnershipRefused("continuation refused: operation is not the current owner")
    if row.operation_deadline_at is None or now > row.operation_deadline_at:
        raise OwnershipRefused("continuation refused: operation deadline has passed")
    return replace(row, owner_actor=actor, owner_run_id=run_id, owner_run_attempt=run_attempt,
                   fencing_token=row.fencing_token + 1, lease_expires_at=min(now + LEASE, row.operation_deadline_at))


def validate(row: Ownership, *, operation_id: str, fencing_token: int, now: datetime) -> None:
    if not row.held or row.owner_operation_id != operation_id:
        raise OwnershipRefused("not the owner")
    if row.fencing_token != fencing_token:
        raise OwnershipRefused(f"fenced out: token {fencing_token} superseded by {row.fencing_token}")
    if row.lease_expires_at is None or now + SKEW > row.lease_expires_at:
        raise OwnershipRefused("lease too close to expiry; renew before mutating")
    if row.condition is not Condition.CLEAR:
        raise OwnershipRefused("ownership condition is not CLEAR")


def renew(row: Ownership, *, operation_id: str, fencing_token: int, now: datetime) -> Ownership:
    if not row.held or row.owner_operation_id != operation_id or row.fencing_token != fencing_token:
        raise OwnershipRefused("renew refused: not the owner")
    if row.lease_expires_at is None or now > row.lease_expires_at:
        raise OwnershipRefused("renew refused: lease already expired")
    if row.operation_deadline_at is None or now >= row.operation_deadline_at:
        raise OwnershipRefused("renew refused: operation deadline reached")
    return replace(row, lease_expires_at=min(now + LEASE, row.operation_deadline_at))


def record_intent(row: Ownership, *, operation_id: str, fencing_token: int, mutation_id: str, kind: str, target: str, now: datetime,
                  expected: str | None = None, prior: str | None = None) -> Ownership:
    """Section 12.2 step 2 (write-ahead). If persisting this fails, the
    mutation MUST NOT be issued."""
    validate(row, operation_id=operation_id, fencing_token=fencing_token, now=now)
    if row.pending is not None:
        raise OwnershipRefused("an intent is already pending")
    if kind in UPDATE_KINDS and not (expected and prior):
        raise OwnershipRefused(f"{kind} intent must record the expected and prior configuration")
    return replace(row, pending=PendingMutation(mutation_id, kind, target, now, expected or None, prior or None))


def record_detail(row: Ownership, *, operation_id: str, fencing_token: int, mutation_id: str,
                  execution: str | None = None, correlation: str | None = None) -> Ownership:
    """Attach the execution name / correlation ID learned after issuing a
    job start, so reconciliation can establish an execution-specific outcome."""
    if row.owner_operation_id != operation_id or row.fencing_token != fencing_token:
        raise OwnershipRefused("detail refused: fenced out")
    if row.pending is None or row.pending.mutation_id != mutation_id:
        raise OwnershipRefused("detail refused: no matching pending intent")
    return replace(row, pending=replace(row.pending, execution=execution or row.pending.execution,
                                        correlation=correlation or row.pending.correlation))


def record_outcome(row: Ownership, *, operation_id: str, fencing_token: int, mutation_id: str) -> Ownership:
    """Only for an OBSERVED terminal success. Failures are never recorded here."""
    if row.owner_operation_id != operation_id or row.fencing_token != fencing_token:
        raise OwnershipRefused("outcome refused: fenced out (leave the intent for reconciliation)")
    if row.pending is None or row.pending.mutation_id != mutation_id:
        raise OwnershipRefused("outcome refused: no matching pending intent")
    return replace(row, pending=None)


def mark_unknown(row: Ownership, *, now: datetime) -> Ownership:
    """Any mutation that did not reach its observed terminal success. Never
    clears the intent."""
    return replace(row, condition=Condition.OUTCOME_UNKNOWN, unknown_since=row.unknown_since or now)


def release(row: Ownership, *, operation_id: str, fencing_token: int, now: datetime) -> Ownership:
    blocked = _blocked_by_uncertainty(row)
    if blocked:
        raise OwnershipRefused(f"release refused: {blocked}")
    if row.owner_operation_id != operation_id or row.fencing_token != fencing_token:
        raise OwnershipRefused("release refused: not the current owner/token")
    return replace(row, released_at=now)


# ---- reconciliation (F2/F3) --------------------------------------------------

class Verdict(str, Enum):
    APPLIED = "APPLIED"
    NOT_APPLIED = "NOT_APPLIED"
    AMBIGUOUS = "AMBIGUOUS"


# Kind -> (field observed, value meaning APPLIED, value meaning NOT_APPLIED).
STATE_KINDS = {
    "pg_start": ("state", {"Ready"}, {"Stopped"}),
    "pg_stop": ("state", {"Stopped"}, {"Ready"}),
    "app_start": ("runningStatus", {"Running"}, {"Stopped"}),
    "app_stop": ("runningStatus", {"Stopped"}, {"Running"}),
}
UPDATE_KINDS = frozenset({"app_update", "job_update"})
JOB_START_KINDS = frozenset({"verify_job_start", "migration_job_start", "golden_restore_start"})
# AZCO-I3 (E97-1 s.4): kind -> (observation field, APPLIED values, NOT_APPLIED values).
# Every I3 mutation is idempotent; a non-terminal observation is AMBIGUOUS.
I3_PRESENCE_KINDS = {
    "i3_delete": ("present", {False}, {True}),
    "i3_cert_delete": ("present", {False}, {True}),
    "i3_hostname_add": ("present", {True}, {False}),
    "i3_acr_lock": ("locked", {True}, {False}),
}
TERMINAL_EXECUTION = frozenset({"Succeeded", "Failed", "Stopped", "Degraded"})
TERMINAL_PROVISIONING = frozenset({"Succeeded", "Failed", "Canceled"})


@dataclass(frozen=True)
class ReconcileEvidence:
    prior_run_completed: bool | None  # None = GitHub API error -> refuse
    prior_run_completed_at: datetime | None
    first_at: datetime | None
    first: dict | None  # kind-specific observation; None = query error
    second_at: datetime | None
    second: dict | None
    activity_nonterminal_ops: int | None  # None = query error -> refuse
    activity_start_events: int | None = None  # job starts accepted since the intent; None = unknown


def _common_reasons(e: ReconcileEvidence, now: datetime) -> list[str]:
    reasons = []
    if e.prior_run_completed is not True:
        reasons.append("(a) prior owner's GitHub run not proven completed")
    elif e.prior_run_completed_at is None or now < e.prior_run_completed_at + RECONCILE_SETTLE:
        reasons.append("(b) 10-minute settle period after run completion not elapsed")
    if e.first is None or e.second is None or e.first_at is None or e.second_at is None:
        reasons.append("(c) the target could not be observed twice")
    elif e.second_at - e.first_at < RECONCILE_STABLE_GAP:
        reasons.append("(c) the two observations are less than 5 minutes apart")
    elif e.first != e.second:
        reasons.append("(c) the target changed between the two observations (not stable)")
    if e.activity_nonterminal_ops != 0:
        reasons.append("(d) activity log not proven free of non-terminal operations on the target")
    return reasons


def reconcile_outcome(pending: PendingMutation, e: ReconcileEvidence, now: datetime) -> tuple[Verdict, str]:
    """Kind-specific outcome of an unresolved intent. Any reason in the
    returned AMBIGUOUS detail means the unknown state must be retained."""
    reasons = _common_reasons(e, now)
    if reasons:
        return Verdict.AMBIGUOUS, "; ".join(reasons)
    obs = e.second or {}
    kind = pending.kind
    if kind in STATE_KINDS:
        field, applied, not_applied = STATE_KINDS[kind]
        value = obs.get(field)
        if value in applied:
            return Verdict.APPLIED, f"{field}={value}"
        if value in not_applied:
            return Verdict.NOT_APPLIED, f"{field}={value}"
        return Verdict.AMBIGUOUS, f"{field}={value!r} is neither the applied nor the prior terminal state"
    if kind in UPDATE_KINDS:
        # F3: the authorized contract is "template unchanged except the image".
        # expected/prior are {"image", "templateSha256"} recorded before issue.
        try:
            exp, pri = json.loads(pending.expected or ""), json.loads(pending.prior or "")
        except ValueError:
            return Verdict.AMBIGUOUS, "intent lacks a parseable expected/prior contract"
        if not (isinstance(exp, dict) and isinstance(pri, dict) and exp.get("image") and pri.get("image")
                and exp.get("templateSha256") and exp.get("templateSha256") == pri.get("templateSha256")):
            return Verdict.AMBIGUOUS, "intent lacks a complete expected/prior contract"
        state, image = obs.get("provisioningState"), obs.get("image")
        if state not in TERMINAL_PROVISIONING:
            return Verdict.AMBIGUOUS, f"provisioningState={state!r} is not terminal"
        if obs.get("templateSha256") != exp["templateSha256"]:
            return Verdict.AMBIGUOUS, "configuration other than the image differs from the recorded contract"
        if image == exp["image"] and state == "Succeeded":
            return Verdict.APPLIED, f"contract matches the intended configuration ({state})"
        if image == pri["image"]:
            return Verdict.NOT_APPLIED, f"contract still matches the prior configuration ({state})"
        return Verdict.AMBIGUOUS, "configuration matches neither the intended nor the prior contract"
    if kind in JOB_START_KINDS:
        executions = obs.get("executions")
        if not isinstance(executions, list):
            return Verdict.AMBIGUOUS, "executions could not be listed"
        cutoff = pending.issued_at - EXECUTION_START_SKEW
        relevant = [x for x in executions if x.get("startTime") and datetime.fromisoformat(str(x["startTime"]).replace("Z", "+00:00")) >= cutoff]
        if any(x.get("status") not in TERMINAL_EXECUTION for x in relevant):
            return Verdict.AMBIGUOUS, "an execution started since the intent is still active or unknown"
        if pending.execution:
            match = [x for x in relevant if x.get("name") == pending.execution]
            if len(match) != 1:
                return Verdict.AMBIGUOUS, f"recorded execution {pending.execution} not found exactly once"
            return Verdict.APPLIED, f"execution {pending.execution} ended {match[0].get('status')}"
        if len(relevant) == 1:
            return Verdict.APPLIED, f"single execution {relevant[0].get('name')} ended {relevant[0].get('status')}"
        if not relevant and e.activity_start_events == 0:
            return Verdict.NOT_APPLIED, "no execution and no accepted start since the intent"
        return Verdict.AMBIGUOUS, f"{len(relevant)} executions since the intent and the start cannot be attributed"
    if kind in I3_PRESENCE_KINDS:
        field, applied, not_applied = I3_PRESENCE_KINDS[kind]
        if obs.get("provisioningState") in ("Deleting", "InProgress", "Updating", "Creating", "Pending"):
            return Verdict.AMBIGUOUS, f"provisioningState={obs.get('provisioningState')!r} is not terminal"
        value = obs.get(field)
        if value in applied:
            return Verdict.APPLIED, f"{field}={value}"
        if value in not_applied:
            return Verdict.NOT_APPLIED, f"{field}={value}"
        return Verdict.AMBIGUOUS, f"{field}={value!r} could not be observed"
    if kind == "i3_alert_set":
        if pending.expected not in ("true", "false") or not isinstance(obs.get("enabled"), bool):
            return Verdict.AMBIGUOUS, "alert intent or observation incomplete"
        applied = obs["enabled"] == (pending.expected == "true")
        return (Verdict.APPLIED if applied else Verdict.NOT_APPLIED), f"enabled={obs['enabled']}"
    if kind in ("i3_deploy", "i3_cert_create"):
        state = obs.get("provisioningState")
        if obs.get("present") is False:
            return Verdict.NOT_APPLIED, "the deployment/certificate does not exist"
        if state not in TERMINAL_PROVISIONING:
            return Verdict.AMBIGUOUS, f"provisioningState={state!r} is not terminal"
        if state == "Succeeded" and (kind == "i3_cert_create" or obs.get("reconciled") is True):
            return Verdict.APPLIED, f"{state} and reconciled"
        # Failed/Canceled, or Succeeded without the AM-R1 reconciliation: the intended
        # configuration is not in place; the operation fails and a governed retry follows.
        return Verdict.NOT_APPLIED, f"{state}; reconciled={obs.get('reconciled')}"
    return Verdict.AMBIGUOUS, f"no reconciliation rule for {kind}"


def resolve_unknown(row: Ownership, *, evidence: ReconcileEvidence, now: datetime) -> tuple[Ownership, Verdict, str]:
    """Clears the intent and releases ONLY on an APPLIED/NOT_APPLIED verdict.
    The mutation is never re-issued here."""
    if row.pending is None:
        raise OwnershipRefused("no pending mutation to reconcile")
    verdict, detail = reconcile_outcome(row.pending, evidence, now)
    if verdict is Verdict.AMBIGUOUS:
        raise OwnershipRefused(f"outcome still ambiguous: {detail}")
    resolved = replace(row, pending=None, condition=Condition.CLEAR, unknown_since=None, released_at=now,
                       takeover_from=f"RECONCILED:{row.pending.kind}:{verdict.value}")
    return resolved, verdict, detail


def unknown_alert_due(row: Ownership, now: datetime) -> bool:
    return row.condition is Condition.OUTCOME_UNKNOWN and row.unknown_since is not None and now - row.unknown_since > UNKNOWN_ALERT_AFTER


# ---- entity <-> row (Azure Table property names) -------------------------

def _iso(v: datetime | None) -> str | None:
    return v.isoformat() if v else None


def _dt(v: str | None) -> datetime | None:
    if not v:
        return None
    parsed = datetime.fromisoformat(v)
    if parsed.tzinfo is None:
        raise ValueError("ownership timestamps must carry a timezone")
    return parsed


def to_entity(row: Ownership) -> dict:
    p = row.pending
    return {
        "ownerOperationId": row.owner_operation_id,
        "ownerKind": row.owner_kind.value if row.owner_kind else None,
        "ownerActor": row.owner_actor,
        "ownerRunId": row.owner_run_id,
        "ownerRunAttempt": row.owner_run_attempt,
        "fencingToken": str(row.fencing_token),
        "acquiredAt": _iso(row.acquired_at),
        "leaseExpiresAt": _iso(row.lease_expires_at),
        "operationDeadlineAt": _iso(row.operation_deadline_at),
        "releasedAt": _iso(row.released_at),
        "condition": row.condition.value,
        "pendingMutationId": p.mutation_id if p else None,
        "pendingMutationKind": p.kind if p else None,
        "pendingMutationTarget": p.target if p else None,
        "pendingMutationIssuedAt": _iso(p.issued_at) if p else None,
        "pendingMutationExpected": p.expected if p else None,
        "pendingMutationPrior": p.prior if p else None,
        "pendingMutationExecution": p.execution if p else None,
        "pendingMutationCorrelation": p.correlation if p else None,
        "unknownSince": _iso(row.unknown_since),
        "takeoverFrom": row.takeover_from,
    }


def from_entity(data: dict) -> Ownership:
    """`{}` (absent row) is a fresh, never-owned environment. Any other
    malformed content raises -- never guessed."""
    if not data:
        return Ownership()
    pending = None
    if data.get("pendingMutationId"):
        pending = PendingMutation(data["pendingMutationId"], data["pendingMutationKind"], data["pendingMutationTarget"],
                                  _dt(data["pendingMutationIssuedAt"]),  # type: ignore[arg-type]
                                  data.get("pendingMutationExpected") or None, data.get("pendingMutationPrior") or None,
                                  data.get("pendingMutationExecution") or None, data.get("pendingMutationCorrelation") or None)
    return Ownership(
        owner_operation_id=data.get("ownerOperationId") or None,
        owner_kind=OwnerKind(data["ownerKind"]) if data.get("ownerKind") else None,
        owner_actor=data.get("ownerActor"),
        owner_run_id=data.get("ownerRunId"),
        owner_run_attempt=data.get("ownerRunAttempt"),
        fencing_token=int(data.get("fencingToken", "0")),
        acquired_at=_dt(data.get("acquiredAt")),
        lease_expires_at=_dt(data.get("leaseExpiresAt")),
        operation_deadline_at=_dt(data.get("operationDeadlineAt")),
        released_at=_dt(data.get("releasedAt")),
        condition=Condition(data.get("condition", "CLEAR")),
        pending=pending,
        unknown_since=_dt(data.get("unknownSince")),
        takeover_from=data.get("takeoverFrom"),
    )
