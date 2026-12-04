"""LOCAL / MODEL tests for the mutation-ownership protocol (CDD-095 section
12; V0 and the V2 interleaving suite). Pure in-process model with an
ETag/compare-and-swap store; never Azure. Real Azure behaviour (and the
absence of Azure-side fencing) is a V4 runtime obligation."""

import itertools
import json
from datetime import datetime, timedelta, timezone

import pytest

from ownership import (
    LEASE,
    OPERATION_DEADLINE,
    RECONCILE_SETTLE,
    SKEW,
    Condition,
    Ownership,
    OwnerKind,
    OwnershipRefused,
    PendingMutation,
    ReconcileEvidence,
    TakeoverEvidence,
    Verdict,
    acquire,
    can_takeover,
    continue_operation,
    from_entity,
    mark_unknown,
    reconcile_outcome,
    record_detail,
    record_intent,
    record_outcome,
    release,
    renew,
    resolve_unknown,
    to_entity,
    unknown_alert_due,
    validate,
)

T0 = datetime(2026, 12, 3, 8, 0, tzinfo=timezone.utc)


def owned(kind=OwnerKind.START, now=T0, op="op-start") -> Ownership:
    return acquire(Ownership(), operation_id=op, kind=kind, actor="a", run_id="1", run_attempt="1", now=now)


# ---- acquisition and fencing ------------------------------------------------

def test_acquire_increments_fencing_token_monotonically():
    row = owned()
    assert row.fencing_token == 1
    row = release(row, operation_id="op-start", fencing_token=1, now=T0)
    row2 = acquire(row, operation_id="op-2", kind=OwnerKind.STOP, actor="b", run_id="2", run_attempt="1", now=T0)
    assert row2.fencing_token == 2


def test_active_lease_blocks_any_other_acquire():
    row = owned()
    for kind in OwnerKind:
        with pytest.raises(OwnershipRefused):
            acquire(row, operation_id="x", kind=kind, actor="m", run_id="9", run_attempt="1", now=T0 + timedelta(minutes=1))


def test_lease_expiry_alone_does_not_let_containment_take_a_start_before_its_deadline():
    row = owned(OwnerKind.START)
    after_lease = T0 + LEASE + SKEW + timedelta(seconds=1)
    assert after_lease < T0 + OPERATION_DEADLINE[OwnerKind.START]
    ok, reason = can_takeover(row, OwnerKind.CONTAINMENT, after_lease)
    assert not ok and "protected until its deadline" in reason


def done(at):  # evidence that the previous owner's run completed at `at`
    return TakeoverEvidence(True, at)


def test_containment_may_take_a_start_only_after_its_deadline_with_completed_run_evidence_and_no_intent():
    row = owned(OwnerKind.START)
    late = T0 + OPERATION_DEADLINE[OwnerKind.START] + timedelta(seconds=1)
    assert can_takeover(row, OwnerKind.CONTAINMENT, late, done(T0))[0]
    with_intent = record_intent(row, operation_id="op-start", fencing_token=1, mutation_id="m1", kind="pg_start", target="pg", now=T0)
    ok, reason = can_takeover(with_intent, OwnerKind.CONTAINMENT, late + timedelta(days=30), done(T0))
    assert not ok and "unresolved mutation intent" in reason


# ---- F4/F5: expiry alone never transfers authority -------------------------

@pytest.mark.parametrize("kind", [OwnerKind.START, OwnerKind.STOP, OwnerKind.DEPLOY, OwnerKind.CONTAINMENT, OwnerKind.BASELINE])
def test_takeover_of_an_expired_owner_requires_completed_and_settled_run_evidence(kind):
    row = owned(kind)
    far = T0 + timedelta(days=3)
    taker = OwnerKind.STOP if kind in (OwnerKind.STOP,) else OwnerKind.CONTAINMENT
    for evidence in (None, TakeoverEvidence(None, None), TakeoverEvidence(False, T0), TakeoverEvidence(True, None),
                     TakeoverEvidence(True, far - RECONCILE_SETTLE + timedelta(seconds=1))):
        ok, reason = can_takeover(row, taker, far, evidence)
        assert not ok and "takeover refused" in reason, (kind, evidence)
    assert can_takeover(row, taker, far, done(T0))[0]


def test_completed_run_evidence_does_not_bypass_an_active_lease_or_deadline():
    row = owned(OwnerKind.START)
    assert not can_takeover(row, OwnerKind.CONTAINMENT, T0 + timedelta(minutes=1), done(T0 - timedelta(hours=1)))[0]
    before_deadline = T0 + LEASE + SKEW + timedelta(minutes=5)
    assert not can_takeover(row, OwnerKind.CONTAINMENT, before_deadline, done(T0 - timedelta(hours=1)))[0]


def test_abandoned_stop_can_only_be_recovered_by_stop_with_evidence():
    row = owned(OwnerKind.STOP)
    late = T0 + OPERATION_DEADLINE[OwnerKind.STOP] + LEASE
    assert not can_takeover(row, OwnerKind.CONTAINMENT, late, done(T0))[0]
    assert not can_takeover(row, OwnerKind.STOP, late, None)[0]
    assert can_takeover(row, OwnerKind.STOP, late, done(T0))[0]


def test_stale_owner_is_fenced_out_after_takeover():
    row = owned(OwnerKind.CONTAINMENT)
    late = T0 + OPERATION_DEADLINE[OwnerKind.CONTAINMENT] + LEASE
    taken = acquire(row, operation_id="op-new", kind=OwnerKind.STOP, actor="b", run_id="2", run_attempt="1", now=late,
                    takeover_evidence=done(T0))
    with pytest.raises(OwnershipRefused):
        validate(taken, operation_id="op-start", fencing_token=1, now=late)
    with pytest.raises(OwnershipRefused):
        record_outcome(taken, operation_id="op-start", fencing_token=1, mutation_id="m1")


def test_validate_requires_lease_margin():
    row = owned()
    with pytest.raises(OwnershipRefused):
        validate(row, operation_id="op-start", fencing_token=1, now=T0 + LEASE - SKEW + timedelta(seconds=1))
    renewed = renew(row, operation_id="op-start", fencing_token=1, now=T0 + timedelta(minutes=10))
    validate(renewed, operation_id="op-start", fencing_token=1, now=T0 + timedelta(minutes=14))


def test_renew_never_passes_the_operation_deadline():
    row = owned(OwnerKind.CONTAINMENT)
    near = T0 + OPERATION_DEADLINE[OwnerKind.CONTAINMENT] - timedelta(minutes=1)
    row = renew(row, operation_id="op-start", fencing_token=1, now=T0 + timedelta(minutes=14))
    row = renew(row, operation_id="op-start", fencing_token=1, now=near)
    assert row.lease_expires_at == row.operation_deadline_at


# ---- write-ahead intent, unknown outcome, release ---------------------------

def test_release_refused_while_intent_pending_and_after_unknown():
    row = record_intent(owned(), operation_id="op-start", fencing_token=1, mutation_id="m1", kind="pg_start", target="pg", now=T0)
    with pytest.raises(OwnershipRefused):
        release(row, operation_id="op-start", fencing_token=1, now=T0)
    unknown = mark_unknown(row, now=T0)
    assert unknown.condition is Condition.OUTCOME_UNKNOWN and unknown.pending is not None
    with pytest.raises(OwnershipRefused):
        release(unknown, operation_id="op-start", fencing_token=1, now=T0)


def test_outcome_unknown_blocks_every_acquire_forever_until_reconciled():
    row = mark_unknown(record_intent(owned(), operation_id="op-start", fencing_token=1, mutation_id="m1", kind="pg_stop", target="pg", now=T0), now=T0)
    for kind in OwnerKind:
        with pytest.raises(OwnershipRefused):
            acquire(row, operation_id="x", kind=kind, actor="m", run_id="9", run_attempt="1", now=T0 + timedelta(days=365))
    assert unknown_alert_due(row, T0 + timedelta(hours=2, minutes=1))
    assert not unknown_alert_due(row, T0 + timedelta(hours=1))


def test_second_intent_refused_while_one_pending():
    row = record_intent(owned(), operation_id="op-start", fencing_token=1, mutation_id="m1", kind="a", target="t", now=T0)
    with pytest.raises(OwnershipRefused):
        record_intent(row, operation_id="op-start", fencing_token=1, mutation_id="m2", kind="b", target="t", now=T0)


# ---- F2/F3: kind-specific reconciliation ------------------------------------

DONE = T0 - timedelta(hours=1)
NOW = T0 + timedelta(minutes=20)


def ev(first, second=None, *, completed=True, completed_at=DONE, gap=timedelta(minutes=6), nonterminal=0, starts=None):
    second = first if second is None else second
    return ReconcileEvidence(completed, completed_at, T0, first, T0 + gap, second, nonterminal, starts)


def pend(kind, **kw):
    return PendingMutation("m1", kind, "target", T0 - timedelta(minutes=30), **kw)


@pytest.mark.parametrize("kind,obs,verdict", [
    ("pg_start", {"state": "Ready"}, Verdict.APPLIED),
    ("pg_start", {"state": "Stopped"}, Verdict.NOT_APPLIED),
    ("pg_start", {"state": "Starting"}, Verdict.AMBIGUOUS),
    ("pg_stop", {"state": "Stopped"}, Verdict.APPLIED),
    ("pg_stop", {"state": "Ready"}, Verdict.NOT_APPLIED),
    ("pg_stop", {"state": "Stopping"}, Verdict.AMBIGUOUS),
    ("app_start", {"runningStatus": "Running"}, Verdict.APPLIED),   # F2: Running is the terminal success of a start
    ("app_start", {"runningStatus": "Stopped"}, Verdict.NOT_APPLIED),
    ("app_start", {"runningStatus": "Progressing"}, Verdict.AMBIGUOUS),
    ("app_stop", {"runningStatus": "Stopped"}, Verdict.APPLIED),
    ("app_stop", {"runningStatus": "Running"}, Verdict.NOT_APPLIED),
    ("unknown_kind", {"state": "Ready"}, Verdict.AMBIGUOUS),
])
def test_state_kinds_are_operation_specific(kind, obs, verdict):
    assert reconcile_outcome(pend(kind), ev(obs), NOW)[0] is verdict


@pytest.mark.parametrize("kind", ["app_update", "job_update"])
def test_update_reconciliation_compares_the_complete_contract(kind):
    exp = json.dumps({"image": "img@sha256:new", "templateSha256": "t1"})
    pri = json.dumps({"image": "img@sha256:old", "templateSha256": "t1"})
    p = pend(kind, expected=exp, prior=pri)

    def obs(image, state, template="t1"):
        return ev({"image": image, "provisioningState": state, "templateSha256": template})
    assert reconcile_outcome(p, obs("img@sha256:new", "Succeeded"), NOW)[0] is Verdict.APPLIED
    assert reconcile_outcome(p, obs("img@sha256:old", "Succeeded"), NOW)[0] is Verdict.NOT_APPLIED
    assert reconcile_outcome(p, obs("img@sha256:old", "Failed"), NOW)[0] is Verdict.NOT_APPLIED
    # terminal provisioning alone is insufficient
    assert reconcile_outcome(p, obs("img@sha256:other", "Succeeded"), NOW)[0] is Verdict.AMBIGUOUS
    assert reconcile_outcome(p, obs("img@sha256:new", "Updating"), NOW)[0] is Verdict.AMBIGUOUS
    assert reconcile_outcome(p, obs("img@sha256:new", "Failed"), NOW)[0] is Verdict.AMBIGUOUS
    # residual F3: ANY other configuration change keeps the outcome unknown, for either image
    assert reconcile_outcome(p, obs("img@sha256:new", "Succeeded", "t2"), NOW)[0] is Verdict.AMBIGUOUS
    assert reconcile_outcome(p, obs("img@sha256:old", "Succeeded", "t2"), NOW)[0] is Verdict.AMBIGUOUS
    assert reconcile_outcome(p, obs("img@sha256:new", "Succeeded", None), NOW)[0] is Verdict.AMBIGUOUS
    # incomplete or inconsistent contracts are never adjudicated
    for e2, p2 in ((None, None), ("img@sha256:new", "img@sha256:old"), (exp, json.dumps({"image": "img@sha256:old", "templateSha256": "t9"})),
                   (json.dumps({"image": "img@sha256:new"}), pri)):
        assert reconcile_outcome(pend(kind, expected=e2, prior=p2), obs("img@sha256:new", "Succeeded"), NOW)[0] is Verdict.AMBIGUOUS


def ex(name, status, minutes_after_intent):
    return {"name": name, "status": status, "startTime": (T0 - timedelta(minutes=30) + timedelta(minutes=minutes_after_intent)).isoformat()}


@pytest.mark.parametrize("kind", ["verify_job_start", "migration_job_start", "golden_restore_start"])
def test_job_start_reconciliation_is_execution_specific(kind):
    old = ex("old", "Succeeded", -60)
    assert reconcile_outcome(pend(kind, execution="e1"), ev({"executions": [old, ex("e1", "Failed", 1)]}), NOW) == (Verdict.APPLIED, "execution e1 ended Failed")
    assert reconcile_outcome(pend(kind, execution="e1"), ev({"executions": [ex("e1", "Running", 1)]}), NOW)[0] is Verdict.AMBIGUOUS
    assert reconcile_outcome(pend(kind, execution="e1"), ev({"executions": [ex("e2", "Succeeded", 1)]}), NOW)[0] is Verdict.AMBIGUOUS
    assert reconcile_outcome(pend(kind), ev({"executions": [old, ex("e9", "Succeeded", 2)]}), NOW)[0] is Verdict.APPLIED
    assert reconcile_outcome(pend(kind), ev({"executions": [ex("a", "Succeeded", 1), ex("b", "Succeeded", 2)]}), NOW)[0] is Verdict.AMBIGUOUS
    assert reconcile_outcome(pend(kind), ev({"executions": [old]}, starts=0), NOW)[0] is Verdict.NOT_APPLIED
    assert reconcile_outcome(pend(kind), ev({"executions": [old]}, starts=None), NOW)[0] is Verdict.AMBIGUOUS
    assert reconcile_outcome(pend(kind), ev({"executions": [old]}, starts=1), NOW)[0] is Verdict.AMBIGUOUS
    assert reconcile_outcome(pend(kind), ev(None), NOW)[0] is Verdict.AMBIGUOUS


def test_common_reconcile_prerequisites_fail_closed():
    good = {"state": "Stopped"}
    for e in (ev(good, completed=None), ev(good, completed=False), ev(good, completed_at=NOW - timedelta(minutes=5)),
              ev(good, gap=timedelta(minutes=4)), ev(good, {"state": "Ready"}), ev(good, nonterminal=None), ev(good, nonterminal=1),
              ReconcileEvidence(True, DONE, T0, None, T0 + timedelta(minutes=6), good, 0)):
        assert reconcile_outcome(pend("pg_stop"), e, NOW)[0] is Verdict.AMBIGUOUS, e


def test_resolve_unknown_clears_only_on_a_definite_verdict_and_never_reissues():
    row = mark_unknown(record_intent(owned(), operation_id="op-start", fencing_token=1, mutation_id="m1", kind="pg_stop", target="pg", now=T0), now=T0)
    with pytest.raises(OwnershipRefused):
        resolve_unknown(row, evidence=ev({"state": "Stopping"}), now=NOW)
    cleared, verdict, _ = resolve_unknown(row, evidence=ev({"state": "Stopped"}), now=NOW)
    assert verdict is Verdict.APPLIED and cleared.condition is Condition.CLEAR and cleared.pending is None and not cleared.held
    assert cleared.takeover_from == "RECONCILED:pg_stop:APPLIED"
    with pytest.raises(OwnershipRefused):
        resolve_unknown(owned(), evidence=ev({"state": "Stopped"}), now=NOW)


def test_update_intents_must_record_expected_and_prior_configuration():
    with pytest.raises(OwnershipRefused):
        record_intent(owned(), operation_id="op-start", fencing_token=1, mutation_id="m", kind="app_update", target="a", now=T0)
    row = record_intent(owned(), operation_id="op-start", fencing_token=1, mutation_id="m", kind="app_update", target="a", now=T0,
                        expected="new", prior="old")
    assert row.pending.expected == "new" and row.pending.prior == "old"


def test_execution_and_correlation_detail_bound_to_the_pending_intent():
    row = record_intent(owned(), operation_id="op-start", fencing_token=1, mutation_id="m", kind="verify_job_start", target="j", now=T0)
    row = record_detail(row, operation_id="op-start", fencing_token=1, mutation_id="m", correlation="c-1")
    row = record_detail(row, operation_id="op-start", fencing_token=1, mutation_id="m", execution="e-1")
    assert (row.pending.correlation, row.pending.execution) == ("c-1", "e-1")
    with pytest.raises(OwnershipRefused):
        record_detail(row, operation_id="op-start", fencing_token=1, mutation_id="other", execution="x")
    assert from_entity(to_entity(row)) == row


def test_continuation_requires_same_operation_and_bumps_token():
    row = owned()
    cont = continue_operation(row, operation_id="op-start", actor="op", run_id="2", run_attempt="1", now=T0 + timedelta(hours=1))
    assert cont.fencing_token == 2
    with pytest.raises(OwnershipRefused):
        validate(cont, operation_id="op-start", fencing_token=1, now=T0 + timedelta(hours=1))
    with pytest.raises(OwnershipRefused):
        continue_operation(row, operation_id="other", actor="op", run_id="2", run_attempt="1", now=T0)
    with pytest.raises(OwnershipRefused):
        continue_operation(row, operation_id="op-start", actor="op", run_id="2", run_attempt="1", now=T0 + timedelta(hours=5))


def test_entity_round_trip_and_fail_closed_parsing():
    row = record_intent(owned(), operation_id="op-start", fencing_token=1, mutation_id="m1", kind="pg_start", target="pg", now=T0)
    assert from_entity(to_entity(row)) == row
    assert from_entity({}) == Ownership()
    with pytest.raises(ValueError):
        from_entity({"ownerOperationId": "x", "ownerKind": "START", "fencingToken": "1", "acquiredAt": "2026-12-03T08:00:00"})


# ---- V2 interleaving suite ----------------------------------------------------

class Store:
    """Compare-and-swap store standing in for one ETag-guarded table row."""

    def __init__(self):
        self.row = Ownership()
        self.version = 0

    def cas(self, expected_version, new_row):
        if expected_version != self.version:
            return False
        self.row, self.version = new_row, self.version + 1
        return True


def actor_program(kind, op, mutation, cancel_after_intent=False):
    """Each logical step is split into READ then WRITE so other actors can
    interleave between them. 'issue' is the Azure mutation itself."""
    steps = [("read", "acquire"), ("write", "acquire"), ("read", "intent"), ("write", "intent"), ("issue", mutation)]
    if cancel_after_intent:
        return steps  # run is cancelled/killed right after issuing; nothing more
    return steps + [("read", "outcome"), ("write", "outcome"), ("read", "release"), ("write", "release")]


def simulate(order, programs, clock):
    store = Store()
    state = {name: {"pc": 0, "snapshot": None, "token": None, "aborted": False, "op": op, "kind": kind}
             for name, (kind, op, _) in programs.items()}
    issued = []
    for name in order:
        st = state[name]
        prog = programs[name][2]
        if st["aborted"] or st["pc"] >= len(prog):
            continue
        phase, what = prog[st["pc"]]
        st["pc"] += 1
        now = clock(name, st["pc"])
        try:
            if phase == "read":
                st["snapshot"] = (store.version, store.row)
                continue
            if phase == "issue":
                # PROPERTY P1: an Azure mutation is only ever issued while the
                # store durably holds THIS actor's intent under THIS token.
                pend = store.row.pending
                assert pend is not None and pend.mutation_id == f"{st['op']}:{what}", "mutation issued without our durable intent"
                assert store.row.owner_operation_id == st["op"] and store.row.fencing_token == st["token"], "mutation issued by a fenced-out actor"
                issued.append((name, what, store.row.fencing_token))
                continue
            version, snap = st["snapshot"]
            if what == "acquire":
                new = acquire(snap, operation_id=st["op"], kind=st["kind"], actor=name, run_id=name, run_attempt="1", now=now)
                st["token"] = new.fencing_token
            elif what == "intent":
                nxt = prog[st["pc"]][1]
                new = record_intent(snap, operation_id=st["op"], fencing_token=st["token"], mutation_id=f"{st['op']}:{nxt}", kind=nxt, target="pg", now=now)
            elif what == "outcome":
                new = record_outcome(snap, operation_id=st["op"], fencing_token=st["token"], mutation_id=snap.pending.mutation_id if snap.pending else "none")
            else:
                new = release(snap, operation_id=st["op"], fencing_token=st["token"], now=now)
            if not store.cas(version, new):
                st["aborted"] = True  # 412: abort, never retry
        except OwnershipRefused:
            st["aborted"] = True
    return issued, store


CLOCKS = {
    "within-lease": lambda name, pc: T0 + timedelta(minutes=1),
    "start-lease-expired-before-deadline": lambda name, pc: T0 + (timedelta(minutes=1) if name == "start" else LEASE + SKEW + timedelta(minutes=5)),
    "start-deadline-passed": lambda name, pc: T0 + (timedelta(minutes=1) if name == "start" else OPERATION_DEADLINE[OwnerKind.START] + timedelta(minutes=1)),
}


@pytest.mark.parametrize("clock_name", sorted(CLOCKS))
@pytest.mark.parametrize("cancelled", [False, True])
def test_interleavings_monitor_never_mutates_against_an_active_start(clock_name, cancelled):
    programs = {
        "start": (OwnerKind.START, "op-start", actor_program(OwnerKind.START, "op-start", "pg_start", cancel_after_intent=cancelled)),
        "monitor": (OwnerKind.CONTAINMENT, "op-mon", actor_program(OwnerKind.CONTAINMENT, "op-mon", "pg_stop")),
    }
    n_start, n_mon = len(programs["start"][2]), len(programs["monitor"][2])
    clock = CLOCKS[clock_name]
    explored = 0
    for positions in itertools.combinations(range(n_start + n_mon), n_mon):
        order = ["start"] * (n_start + n_mon)
        for p in positions:
            order[p] = "monitor"
        issued, store = simulate(order, programs, clock)
        explored += 1
        names = [i[0] for i in issued]
        tokens = [i[2] for i in issued]
        # P2: mutations never overlap -- each is issued under a strictly newer
        # fencing token, i.e. only after the previous owner released.
        assert tokens == sorted(set(tokens))
        if cancelled and "start" in names:
            # P3: a cancelled START leaves its intent pending, so NOTHING may
            # mutate after it (no lease expiry or deadline unblocks that).
            assert names[-1] == "start"
            assert store.row.pending is not None
        if "monitor" in names and "start" in names and names.index("start") < names.index("monitor"):
            # P4: the monitor mutated after an active START only because START
            # completed and released first (never a cancelled START).
            assert not cancelled
    assert explored == len(list(itertools.combinations(range(n_start + n_mon), n_mon)))


def test_interleavings_two_manual_operations_are_mutually_exclusive():
    programs = {
        "a": (OwnerKind.STOP, "op-a", actor_program(OwnerKind.STOP, "op-a", "pg_stop")),
        "b": (OwnerKind.START, "op-b", actor_program(OwnerKind.START, "op-b", "pg_start")),
    }
    n = len(programs["a"][2])
    for positions in itertools.combinations(range(2 * n), n):
        order = ["a"] * (2 * n)
        for p in positions:
            order[p] = "b"
        issued, _ = simulate(order, programs, lambda name, pc: T0)
        assert len(issued) <= 2
        if len(issued) == 2:
            assert issued[0][2] < issued[1][2]


# ===== AZCO-I3 ownership kinds (CDD-097 s.7.4) and I3 reconciliation (E97-1 s.4) =====

@pytest.mark.parametrize("kind", [OwnerKind.HIBERNATE, OwnerKind.RESUME])
def test_i3_operations_hold_24h_and_a_lapsed_lease_never_permits_takeover_before_the_deadline(kind):
    o = owned(kind, op="op-i3")
    assert o.operation_deadline_at == T0 + timedelta(hours=24)
    later = T0 + timedelta(hours=6)  # lease long lapsed at a human checkpoint
    done = TakeoverEvidence(True, T0 + timedelta(minutes=5))
    for requester in (OwnerKind.CONTAINMENT, OwnerKind.STOP, OwnerKind.RECONCILE_MUTATION, OwnerKind.HIBERNATE, OwnerKind.START):
        ok, _ = can_takeover(o, requester, later, done)
        assert not ok


@pytest.mark.parametrize("kind, permitted", [
    (OwnerKind.HIBERNATE, {OwnerKind.HIBERNATE, OwnerKind.CONTAINMENT, OwnerKind.RECONCILE_MUTATION}),
    (OwnerKind.RESUME, {OwnerKind.CONTAINMENT, OwnerKind.RECONCILE_MUTATION}),
])
def test_after_the_deadline_only_the_permitted_kinds_take_over(kind, permitted):
    o = owned(kind, op="op-i3")
    after = T0 + timedelta(hours=25)
    done = TakeoverEvidence(True, T0 + timedelta(hours=1))
    for requester in OwnerKind:
        ok, _ = can_takeover(o, requester, after, done)
        assert ok is (requester in permitted), requester
    assert not can_takeover(o, OwnerKind.CONTAINMENT, after, TakeoverEvidence(False, None))[0]


def i3_evidence(first, second):
    return ReconcileEvidence(True, T0 + timedelta(minutes=1), T0 + timedelta(minutes=20), first, T0 + timedelta(minutes=26), second, 0, 0)


@pytest.mark.parametrize("kind, obs, verdict", [
    ("i3_delete", {"present": False}, Verdict.APPLIED),
    ("i3_delete", {"present": True, "provisioningState": "Succeeded"}, Verdict.NOT_APPLIED),
    ("i3_delete", {"present": True, "provisioningState": "Deleting"}, Verdict.AMBIGUOUS),
    ("i3_cert_delete", {"present": False}, Verdict.APPLIED),
    ("i3_hostname_add", {"present": True}, Verdict.APPLIED),
    ("i3_hostname_add", {"present": False}, Verdict.NOT_APPLIED),
    ("i3_acr_lock", {"locked": True}, Verdict.APPLIED),
    ("i3_acr_lock", {"locked": False}, Verdict.NOT_APPLIED),
    ("i3_cert_create", {"present": True, "provisioningState": "Succeeded"}, Verdict.APPLIED),
    ("i3_cert_create", {"present": True, "provisioningState": "Pending"}, Verdict.AMBIGUOUS),
    ("i3_cert_create", {"present": False}, Verdict.NOT_APPLIED),
    ("i3_deploy", {"present": True, "provisioningState": "Succeeded", "reconciled": False}, Verdict.NOT_APPLIED),
    ("i3_deploy", {"present": True, "provisioningState": "Succeeded", "reconciled": True}, Verdict.APPLIED),
    ("i3_delete", {}, Verdict.AMBIGUOUS),
])
def test_i3_reconciliation_is_observation_based_and_never_reissues(kind, obs, verdict):
    pending = PendingMutation("m", kind, "/t", T0)
    assert reconcile_outcome(pending, i3_evidence(obs, obs), T0 + timedelta(hours=1))[0] is verdict


@pytest.mark.parametrize("expected, observed, verdict", [
    ("false", False, Verdict.APPLIED), ("false", True, Verdict.NOT_APPLIED), ("true", True, Verdict.APPLIED), (None, True, Verdict.AMBIGUOUS),
])
def test_alert_reconciliation_needs_the_recorded_intended_value(expected, observed, verdict):
    pending = PendingMutation("m", "i3_alert_set", "/t", T0, expected=expected)
    obs = {"enabled": observed}
    assert reconcile_outcome(pending, i3_evidence(obs, obs), T0 + timedelta(hours=1))[0] is verdict


def test_unstable_or_failed_observations_stay_ambiguous():
    pending = PendingMutation("m", "i3_delete", "/t", T0)
    assert reconcile_outcome(pending, i3_evidence({"present": False}, {"present": True}), T0 + timedelta(hours=1))[0] is Verdict.AMBIGUOUS
    assert reconcile_outcome(pending, i3_evidence(None, {"present": False}), T0 + timedelta(hours=1))[0] is Verdict.AMBIGUOUS
