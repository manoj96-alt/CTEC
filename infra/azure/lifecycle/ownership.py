"""Mutation ownership, fencing and unknown-outcome reconciliation
(CDD-095 section 12; B-04, F-03).

Pure decision logic only -- no Azure, no network, no clock reads. Callers
pass `now` and plain data; az_lifecycle_ops.sh persists the returned row
with an ETag-conditional write (an empty or '*' ETag is refused there).

Invariants enforced here:
* Every Azure mutation is preceded by a durably written intent
  (`pendingMutation`). Its outcome must be recorded before ownership can be
  released.
* An unresolved intent, or condition OUTCOME_UNKNOWN, blocks every
  conflicting mutation by anyone -- including monitors and containment.
* A cancelled run or an expired lease never transfers authority while an
  intent is unresolved. Lease expiry alone only permits a RECONCILE_MUTATION
  takeover, and even that requires the section 12.3 prerequisites.
* Fencing tokens are monotonic and never reused.

Azure itself does not fence PostgreSQL start/stop or Container Apps
operations; this protocol cannot make it do so (section 12.5).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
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


class Condition(str, Enum):
    CLEAR = "CLEAR"
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"


SKEW = timedelta(seconds=120)
LEASE = timedelta(minutes=15)
# Engineering constants (CDD-095 fixes only the Resume/Hibernate 24 h
# deadlines, which arrive with AZCO-I3). START includes the operator
# authentication attestation wait (H-3).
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
}
# Owners whose authority survives lease expiry until their operation deadline
# (section 12.4): a stalled-but-alive actor gets its full deadline.
DEADLINE_PROTECTED = frozenset({OwnerKind.START, OwnerKind.BASELINE, OwnerKind.DEPLOY})
RECONCILE_SETTLE = timedelta(minutes=10)
RECONCILE_STABLE_GAP = timedelta(minutes=5)
UNKNOWN_ALERT_AFTER = timedelta(hours=2)


class OwnershipRefused(Exception):
    """Every refusal is fail-closed; the caller must not mutate Azure."""


@dataclass(frozen=True)
class PendingMutation:
    mutation_id: str
    kind: str
    target: str
    issued_at: datetime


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


def _blocked_by_uncertainty(row: Ownership) -> str | None:
    if row.condition is Condition.OUTCOME_UNKNOWN:
        return "ownership condition is OUTCOME_UNKNOWN: run RECONCILE_MUTATION first"
    if row.pending is not None:
        return f"unresolved mutation intent {row.pending.mutation_id} ({row.pending.kind} on {row.pending.target})"
    return None


def can_takeover(row: Ownership, requested: OwnerKind, now: datetime) -> tuple[bool, str]:
    """Section 12.4. Never true while an intent is unresolved."""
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
        if requested not in (OwnerKind.CONTAINMENT, OwnerKind.STOP, OwnerKind.RECONCILE_MUTATION):
            return False, "only CONTAINMENT, manual STOP or reconciliation may take over after the deadline"
        return True, "deadline passed"
    if row.owner_kind is OwnerKind.STOP and requested not in (OwnerKind.STOP, OwnerKind.RECONCILE_MUTATION):
        return False, "an expired STOP may only be retried by STOP or reconciled"
    return True, "lease expired"


def acquire(row: Ownership, *, operation_id: str, kind: OwnerKind, actor: str, run_id: str, run_attempt: str, now: datetime) -> Ownership:
    """Section 12.2 step 1. The caller persists the result ETag-conditionally;
    a 412/409 on that write is an abort, never a retry."""
    allowed, reason = can_takeover(row, kind, now)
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


def record_intent(row: Ownership, *, operation_id: str, fencing_token: int, mutation_id: str, kind: str, target: str, now: datetime) -> Ownership:
    """Section 12.2 step 2 (write-ahead). If persisting this fails, the
    mutation MUST NOT be issued."""
    validate(row, operation_id=operation_id, fencing_token=fencing_token, now=now)
    if row.pending is not None:
        raise OwnershipRefused("an intent is already pending")
    return replace(row, pending=PendingMutation(mutation_id, kind, target, now))


def record_outcome(row: Ownership, *, operation_id: str, fencing_token: int, mutation_id: str) -> Ownership:
    if row.owner_operation_id != operation_id or row.fencing_token != fencing_token:
        raise OwnershipRefused("outcome refused: fenced out (leave the intent for reconciliation)")
    if row.pending is None or row.pending.mutation_id != mutation_id:
        raise OwnershipRefused("outcome refused: no matching pending intent")
    return replace(row, pending=None)


def mark_unknown(row: Ownership, *, now: datetime) -> Ownership:
    """Section 12.2 step 3: any step after the intent write whose outcome
    cannot be established. Never clears the intent."""
    return replace(row, condition=Condition.OUTCOME_UNKNOWN, unknown_since=row.unknown_since or now)


def release(row: Ownership, *, operation_id: str, fencing_token: int, now: datetime) -> Ownership:
    """Section 12.2 step 4: only with no unresolved intent. A cancelled run
    with a pending intent does NOT release."""
    blocked = _blocked_by_uncertainty(row)
    if blocked:
        raise OwnershipRefused(f"release refused: {blocked}")
    if row.owner_operation_id != operation_id or row.fencing_token != fencing_token:
        raise OwnershipRefused("release refused: not the current owner/token")
    return replace(row, released_at=now)


@dataclass(frozen=True)
class ReconcileEvidence:
    prior_run_completed: bool | None  # None = GitHub API error -> refuse
    prior_run_completed_at: datetime | None
    target_state_first: str | None
    target_state_first_at: datetime | None
    target_state_second: str | None
    target_state_second_at: datetime | None
    activity_log_nonterminal_ops: int | None  # None = query error -> refuse


TRANSITIONAL_STATES = frozenset({
    "Starting", "Stopping", "Updating", "Restarting", "InProgress", "Deleting", "Creating",
    "Accepted", "Provisioning", "Running"})  # "Running" here is a job-execution/ARM op status


def evaluate_reconcile(evidence: ReconcileEvidence, now: datetime) -> list[str]:
    """Section 12.3 prerequisites (a)-(d). Empty list = outcome may be
    recorded. Every unknown input is a refusal."""
    reasons: list[str] = []
    if evidence.prior_run_completed is not True:
        reasons.append("(a) prior owner's GitHub run not proven completed")
    elif evidence.prior_run_completed_at is None or now < evidence.prior_run_completed_at + RECONCILE_SETTLE:
        reasons.append("(b) 10-minute settle period after run completion not elapsed")
    s1, s2 = evidence.target_state_first, evidence.target_state_second
    if not s1 or not s2 or s1 != s2 or s1 in TRANSITIONAL_STATES:
        reasons.append("(c) target not in the same terminal state on two reads")
    elif (evidence.target_state_first_at is None or evidence.target_state_second_at is None
          or evidence.target_state_second_at - evidence.target_state_first_at < RECONCILE_STABLE_GAP):
        reasons.append("(c) the two terminal-state reads are less than 5 minutes apart")
    if evidence.activity_log_nonterminal_ops is None or evidence.activity_log_nonterminal_ops != 0:
        reasons.append("(d) activity log not proven free of non-terminal operations on the target")
    return reasons


def resolve_unknown(row: Ownership, *, evidence: ReconcileEvidence, observed_outcome: str, now: datetime) -> Ownership:
    reasons = evaluate_reconcile(evidence, now)
    if reasons:
        raise OwnershipRefused("; ".join(reasons))
    return replace(row, pending=None, condition=Condition.CLEAR, unknown_since=None, released_at=now,
                   takeover_from=f"RECONCILED:{observed_outcome}")


def unknown_alert_due(row: Ownership, now: datetime) -> bool:
    return row.condition is Condition.OUTCOME_UNKNOWN and row.unknown_since is not None and now - row.unknown_since > UNKNOWN_ALERT_AFTER


# ---- entity <-> row (Azure Table property names; all PUBLIC-SAFE) ---------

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
                                  _dt(data["pendingMutationIssuedAt"]))  # type: ignore[arg-type]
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


__all__ = [name for name in dir() if not name.startswith("_")] + ["asdict"]
