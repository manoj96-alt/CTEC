"""LOCAL / MODEL tests for the mutation-ownership protocol (CDD-095 section
12; V0 and the V2 interleaving suite). Pure in-process model with an
ETag/compare-and-swap store; never Azure. Real Azure behaviour (and the
absence of Azure-side fencing) is a V4 runtime obligation."""

import itertools
from datetime import datetime, timedelta, timezone

import pytest

from ownership import (
    LEASE,
    OPERATION_DEADLINE,
    SKEW,
    Condition,
    Ownership,
    OwnerKind,
    OwnershipRefused,
    ReconcileEvidence,
    acquire,
    can_takeover,
    continue_operation,
    evaluate_reconcile,
    from_entity,
    mark_unknown,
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


def test_containment_may_take_a_start_only_after_its_deadline_and_with_no_pending_intent():
    row = owned(OwnerKind.START)
    late = T0 + OPERATION_DEADLINE[OwnerKind.START] + timedelta(seconds=1)
    assert can_takeover(row, OwnerKind.CONTAINMENT, late)[0]
    with_intent = record_intent(row, operation_id="op-start", fencing_token=1, mutation_id="m1", kind="pg_start", target="pg", now=T0)
    ok, reason = can_takeover(with_intent, OwnerKind.CONTAINMENT, late + timedelta(days=30))
    assert not ok and "unresolved mutation intent" in reason


def test_stale_owner_is_fenced_out_after_takeover():
    row = owned(OwnerKind.CONTAINMENT)
    late = T0 + OPERATION_DEADLINE[OwnerKind.CONTAINMENT] + LEASE
    taken = acquire(row, operation_id="op-new", kind=OwnerKind.STOP, actor="b", run_id="2", run_attempt="1", now=late)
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


def test_reconcile_prerequisites_fail_closed_on_every_unknown_input():
    good = ReconcileEvidence(True, T0, "Stopped", T0 + timedelta(minutes=11), "Stopped", T0 + timedelta(minutes=17), 0)
    now = T0 + timedelta(minutes=20)
    assert evaluate_reconcile(good, now) == []
    variants = [
        good.__class__(None, *list(good.__dict__.values())[1:]),
        good.__class__(False, *list(good.__dict__.values())[1:]),
        good.__class__(True, T0 + timedelta(minutes=15), *list(good.__dict__.values())[2:]),
        good.__class__(True, T0, "Stopping", good.target_state_first_at, "Stopping", good.target_state_second_at, 0),
        good.__class__(True, T0, "Stopped", good.target_state_first_at, "Ready", good.target_state_second_at, 0),
        good.__class__(True, T0, "Stopped", T0 + timedelta(minutes=11), "Stopped", T0 + timedelta(minutes=12), 0),
        good.__class__(True, T0, "Stopped", good.target_state_first_at, "Stopped", good.target_state_second_at, None),
        good.__class__(True, T0, "Stopped", good.target_state_first_at, "Stopped", good.target_state_second_at, 1),
    ]
    for v in variants:
        assert evaluate_reconcile(v, now), v


def test_resolve_unknown_clears_only_with_full_evidence():
    row = mark_unknown(record_intent(owned(), operation_id="op-start", fencing_token=1, mutation_id="m1", kind="pg_stop", target="pg", now=T0), now=T0)
    bad = ReconcileEvidence(True, T0, "Stopping", T0, "Stopping", T0, 0)
    with pytest.raises(OwnershipRefused):
        resolve_unknown(row, evidence=bad, observed_outcome="Stopped", now=T0 + timedelta(hours=1))
    good = ReconcileEvidence(True, T0, "Stopped", T0 + timedelta(minutes=11), "Stopped", T0 + timedelta(minutes=17), 0)
    cleared = resolve_unknown(row, evidence=good, observed_outcome="Stopped", now=T0 + timedelta(minutes=20))
    assert cleared.condition is Condition.CLEAR and cleared.pending is None and not cleared.held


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
