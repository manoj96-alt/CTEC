"""LOCAL control-logic tests for lifecycle_controller.py (CDD-095 V0).
In-process only: no Azure, no network. They prove decision logic, never
Azure runtime behaviour (V4)."""

from datetime import datetime, timedelta, timezone

import pytest

from lifecycle_controller import (
    LIFECYCLE_MANAGED_ENVIRONMENTS,
    AdoptionEvidence,
    FingerprintVerdict,
    LifecycleRow,
    LifecycleState,
    LockConflict,
    MonitorVerdict,
    ReadyEvidence,
    StopPreconditions,
    SweepAction,
    TransitionRefused,
    _ALLOWED_TRANSITIONS,
    apply_transition,
    baseline_allowed,
    can_extend,
    classify_postgres,
    compare_fingerprints,
    compute_db_auto_restart_risk_at,
    compute_hold_until,
    compute_ttl_expiry,
    deployment_in_progress,
    evaluate_adoption,
    evaluate_ready,
    evaluate_stop_preconditions,
    extend_ttl,
    is_hold_active,
    migration_job_running,
    parse_timestamp,
    sweep_decision,
    validate_hold_until,
    validate_transition,
)

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
S = LifecycleState


def row(state: LifecycleState, **kw) -> LifecycleRow:
    base = dict(environment="dev", state=state, etag='W/"1"')
    base.update(kw)
    return LifecycleRow(**base)


# ---- authority (H-10) ------------------------------------------------------

def test_only_dev_and_demo_are_lifecycle_managed():
    assert LIFECYCLE_MANAGED_ENVIRONMENTS == {"dev", "demo"}


@pytest.mark.parametrize("env", ["prod", "production", "staging", ""])
def test_transitions_refused_outside_authority(env):
    with pytest.raises(TransitionRefused):
        apply_transition(row(S.DORMANT, environment=env), S.START_REQUESTED, expected_etag='W/"1"', new_etag="x", actor="a", now=NOW)


# ---- state graph -------------------------------------------------------------

START_PATH = [S.START_REQUESTED, S.STARTING_DATABASE, S.STARTING_VERIFYING_DATA, S.STARTING_APPLICATION,
              S.VERIFYING, S.START_AWAITING_AUTH_ATTESTATION, S.READY]
STOP_PATH = [S.DRAIN_REQUESTED, S.STOPPING_APPLICATION, S.STOPPING_VERIFYING_DATA, S.STOPPING_DATABASE, S.DORMANT]


def walk(start: LifecycleRow, path):
    r = start
    for i, target in enumerate(path):
        r = apply_transition(r, target, expected_etag=r.etag, new_etag=f'W/"{i + 2}"', actor="ci", now=NOW)
        assert r.state == target
    return r


def test_start_path_requires_data_verification_and_attestation():
    assert walk(row(S.DORMANT), START_PATH).state == S.READY
    with pytest.raises(TransitionRefused):
        validate_transition(S.VERIFYING, S.READY)
    with pytest.raises(TransitionRefused):
        validate_transition(S.STARTING_DATABASE, S.STARTING_APPLICATION)


def test_stop_path_requires_data_verification_before_database_stop():
    walk(row(S.READY), STOP_PATH)
    with pytest.raises(TransitionRefused):
        validate_transition(S.STOPPING_APPLICATION, S.STOPPING_DATABASE)


def test_baseline_path():
    walk(row(S.DORMANT), [S.BASELINE_REQUESTED, S.BASELINE_VERIFYING_DATA, S.DORMANT])
    assert baseline_allowed(row(S.DORMANT))
    assert not baseline_allowed(row(S.DORMANT, content_fingerprint="ab"))
    assert not baseline_allowed(row(S.READY))


def test_every_state_has_an_entry_and_failed_states_never_self_heal():
    assert set(_ALLOWED_TRANSITIONS) == set(S)
    assert S.DORMANT not in _ALLOWED_TRANSITIONS[S.FAILED_START]
    assert _ALLOWED_TRANSITIONS[S.FAILED_STOP] == {S.DRAIN_REQUESTED}


def test_exhaustive_illegal_transitions_refused():
    for current in S:
        for target in S:
            if target in _ALLOWED_TRANSITIONS[current]:
                validate_transition(current, target)
            else:
                with pytest.raises(TransitionRefused):
                    validate_transition(current, target)


# ---- ETag (L-19) ---------------------------------------------------------------

@pytest.mark.parametrize("etag", ["", "*"])
def test_empty_or_wildcard_etag_refused(etag):
    with pytest.raises(LockConflict):
        apply_transition(row(S.DORMANT, etag=etag), S.START_REQUESTED, expected_etag=etag, new_etag="x", actor="a", now=NOW)


def test_stale_etag_refused():
    with pytest.raises(LockConflict):
        apply_transition(row(S.DORMANT), S.START_REQUESTED, expected_etag='W/"0"', new_etag="x", actor="a", now=NOW)


# ---- TTL / HOLD (L-11) -----------------------------------------------------

def test_ttl_and_extend_bounds():
    assert compute_ttl_expiry(NOW, 4) == NOW + timedelta(hours=4)
    for bad in (0, 13):
        with pytest.raises(ValueError):
            compute_ttl_expiry(NOW, bad)
    assert extend_ttl(NOW + timedelta(hours=1), 2, NOW) == NOW + timedelta(hours=3)
    assert extend_ttl(NOW - timedelta(hours=1), 2, NOW) == NOW + timedelta(hours=2)
    with pytest.raises(ValueError):
        extend_ttl(None, 0, NOW)
    assert can_extend(row(S.READY)) and not can_extend(row(S.DORMANT))


@pytest.mark.parametrize("value", ["not-a-date", "2026-12-10T10:00:00", "", "tomorrow"])
def test_hold_parse_is_strict(value):
    with pytest.raises(ValueError):
        parse_timestamp(value)


def test_hold_bounds_and_activity():
    validate_hold_until(NOW + timedelta(days=1), NOW)
    for bad in (NOW, NOW - timedelta(seconds=1), NOW + timedelta(days=31)):
        with pytest.raises(ValueError):
            validate_hold_until(bad, NOW)
    assert is_hold_active(row(S.READY, hold_until=NOW + timedelta(hours=1)), NOW)
    assert parse_timestamp("2026-12-10T10:00:00Z").tzinfo is not None
    with pytest.raises(ValueError):
        compute_hold_until(NOW, 0)


# ---- external facts fail closed (L-08, L-09) ---------------------------------------

def test_migration_running_is_order_independent_and_fail_closed():
    assert migration_job_running(None)
    assert migration_job_running([{"status": "Succeeded"}, {"status": "Running"}])
    assert migration_job_running([{"status": None}])
    assert migration_job_running([{"status": "SomethingNew"}])
    assert not migration_job_running([{"status": "Succeeded"}, {"status": "Failed"}])
    assert not migration_job_running([])


def test_deployment_in_progress_matches_exact_environment_token_and_fails_closed():
    assert deployment_in_progress(None, "dev")
    assert deployment_in_progress([{"displayTitle": "Azure Deploy dev abc", "status": "queued"}], "dev")
    assert not deployment_in_progress([{"displayTitle": "Azure Deploy demo abc", "status": "in_progress"}], "dev")
    assert not deployment_in_progress([{"displayTitle": "Azure Deploy devx abc", "status": "in_progress"}], "dev")
    assert not deployment_in_progress([{"displayTitle": "Azure Deploy dev abc", "status": "completed"}], "dev")


def test_stop_preconditions_refuse_unknown_facts():
    assert evaluate_stop_preconditions(StopPreconditions(False, False, False)) == []
    assert len(evaluate_stop_preconditions(StopPreconditions(None, None, None))) == 3
    assert evaluate_stop_preconditions(StopPreconditions(True, False, False))


# ---- READY contract (L-12) ----------------------------------------------------------

def test_ready_requires_every_observation():
    assert evaluate_ready(ReadyEvidence(True, True, True, True, True, True, True)) == []
    for i in range(7):
        for bad in (None, False):
            values = [True] * 7
            values[i] = bad
            assert evaluate_ready(ReadyEvidence(*values))


# ---- fingerprint comparison (F-02) ------------------------------------------------

BASE_FP = {"contentFingerprint": "c1", "schemaFingerprint": "s1", "specVersion": "v1", "serverVersionNum": "170004", "verifyImage": "img@sha256:aa"}


def test_fingerprint_exact_match_passes_and_minor_version_change_is_recorded_only():
    assert compare_fingerprints(BASE_FP, dict(BASE_FP)) is FingerprintVerdict.PASS
    assert compare_fingerprints(BASE_FP, dict(BASE_FP, serverVersionNum="170006")) is FingerprintVerdict.PASS


def test_content_or_schema_change_is_a_mismatch_even_with_version_change():
    assert compare_fingerprints(BASE_FP, dict(BASE_FP, contentFingerprint="c2")) is FingerprintVerdict.MISMATCH
    assert compare_fingerprints(BASE_FP, dict(BASE_FP, schemaFingerprint="s2")) is FingerprintVerdict.MISMATCH
    assert compare_fingerprints(BASE_FP, dict(BASE_FP, contentFingerprint="c2", serverVersionNum="170006")) is FingerprintVerdict.MISMATCH
    assert compare_fingerprints(BASE_FP, dict(BASE_FP, contentFingerprint=None)) is FingerprintVerdict.MISMATCH


def test_major_version_spec_or_image_change_requires_governed_reconciliation():
    for change in ({"serverVersionNum": "180001"}, {"specVersion": "v2"}, {"verifyImage": "img@sha256:bb"}):
        assert compare_fingerprints(BASE_FP, dict(BASE_FP, **change)) is FingerprintVerdict.RECONCILIATION_REQUIRED
    assert compare_fingerprints(None, BASE_FP) is FingerprintVerdict.NO_BASELINE


# ---- adoption (A-05) --------------------------------------------------------------------

def test_adoption_requires_complete_evidence():
    assert evaluate_adoption(AdoptionEvidence(True, "Stopped", "Stopped", "Stopped", 0, True)) == []
    for bad in (
        AdoptionEvidence(None, "Stopped", "Stopped", "Stopped", 0, True),
        AdoptionEvidence(False, "Stopped", "Stopped", "Stopped", 0, True),
        AdoptionEvidence(True, None, "Stopped", "Stopped", 0, True),
        AdoptionEvidence(True, "Ready", "Stopped", "Stopped", 0, True),
        AdoptionEvidence(True, "Stopped", "Running", "Stopped", 0, True),
        AdoptionEvidence(True, "Stopped", "Stopped", None, 0, True),
        AdoptionEvidence(True, "Stopped", "Stopped", "Stopped", None, True),
        AdoptionEvidence(True, "Stopped", "Stopped", "Stopped", 1, True),
        AdoptionEvidence(True, "Stopped", "Stopped", "Stopped", 0, None),
    ):
        assert evaluate_adoption(bad), bad


# ---- sweep (L-14) ------------------------------------------------------------------------

def test_sweep_decisions():
    expired, future = NOW - timedelta(minutes=1), NOW + timedelta(hours=1)
    assert sweep_decision(None, now=NOW, deployment_running=False) is SweepAction.ALERT_UNINITIALIZED
    assert sweep_decision(row(S.FAILED_START), now=NOW, deployment_running=False) is SweepAction.ALERT_FAILED_STATE
    assert sweep_decision(row(S.DORMANT), now=NOW, deployment_running=False) is SweepAction.NONE
    assert sweep_decision(row(S.READY, ttl_expires_at=expired), now=NOW, deployment_running=False) is SweepAction.STOP
    assert sweep_decision(row(S.READY, ttl_expires_at=future), now=NOW, deployment_running=False) is SweepAction.NONE
    assert sweep_decision(row(S.READY), now=NOW, deployment_running=False) is SweepAction.STOP
    assert sweep_decision(row(S.READY, ttl_expires_at=expired, hold_until=future), now=NOW, deployment_running=False) is SweepAction.NONE
    assert sweep_decision(row(S.READY, ttl_expires_at=expired), now=NOW, deployment_running=None) is SweepAction.NONE


# ---- restart monitor (L-15) --------------------------------------------------------------

def test_monitor_first_sighting_restop_near_risk_window():
    stopped = NOW - timedelta(days=6, hours=13)
    r = row(S.DORMANT, db_auto_restart_risk_at=compute_db_auto_restart_risk_at(stopped))
    assert classify_postgres(r, "Ready", NOW) is MonitorVerdict.RESTOP


def test_monitor_early_sighting_requires_second_observation():
    r = row(S.DORMANT, db_auto_restart_risk_at=NOW + timedelta(days=3))
    assert classify_postgres(r, "Ready", NOW) is MonitorVerdict.SUSPECTED
    r2 = row(S.DORMANT, db_auto_restart_risk_at=NOW + timedelta(days=3), pg_monitor_state="TRANSIENT_MAINTENANCE_SUSPECTED")
    assert classify_postgres(r2, "Ready", NOW) is MonitorVerdict.RESTOP


def test_monitor_failed_states_unknown_state_and_ok_paths():
    assert classify_postgres(row(S.FAILED_START), "Ready", NOW) is MonitorVerdict.RESTOP
    assert classify_postgres(row(S.DORMANT), None, NOW) is MonitorVerdict.UNKNOWN
    assert classify_postgres(row(S.DORMANT), "Stopped", NOW) is MonitorVerdict.OK
    assert classify_postgres(row(S.READY), "Ready", NOW) is MonitorVerdict.OK
    assert classify_postgres(row(S.DORMANT, db_auto_restart_risk_at=None), "Ready", NOW) is MonitorVerdict.RESTOP


# ---- F5: abandoned operations never stop an active environment ------------------

from lifecycle_controller import AbandonedAction, abandoned_operation_action  # noqa: E402


@pytest.mark.parametrize("state", [S.READY, S.IN_USE, S.DORMANT])
def test_abandoned_operation_on_a_steady_environment_only_alerts(state):
    assert abandoned_operation_action(state, deadline_passed=True, intent_unresolved=False) is AbandonedAction.ALERT_STEADY_ENVIRONMENT


@pytest.mark.parametrize("state", [S.DRAIN_REQUESTED, S.STOPPING_APPLICATION, S.STOPPING_VERIFYING_DATA, S.STOPPING_DATABASE])
def test_abandoned_stop_is_routed_to_governed_stop_recovery(state):
    assert abandoned_operation_action(state, deadline_passed=True, intent_unresolved=False) is AbandonedAction.ALERT_STOP_RECOVERY


@pytest.mark.parametrize("state", [S.START_REQUESTED, S.STARTING_DATABASE, S.STARTING_VERIFYING_DATA, S.STARTING_APPLICATION,
                                   S.VERIFYING, S.START_AWAITING_AUTH_ATTESTATION, S.BASELINE_REQUESTED, S.BASELINE_VERIFYING_DATA,
                                   S.FAILED_START, S.FAILED_STOP, S.FAILED_BASELINE])
def test_only_non_steady_abandoned_operations_are_contained(state):
    assert abandoned_operation_action(state, deadline_passed=True, intent_unresolved=False) is AbandonedAction.CONTAIN
    assert abandoned_operation_action(state, deadline_passed=True, intent_unresolved=True) is AbandonedAction.ALERT_UNRESOLVED_INTENT
    assert abandoned_operation_action(state, deadline_passed=False, intent_unresolved=False) is AbandonedAction.NONE


# ---- F7: execution-specific start-caller evidence ----------------------------------

from lifecycle_cli import evaluate_start_correlation  # noqa: E402

JOB = "/subscriptions/s/resourceGroups/rg-noetva-dev/providers/Microsoft.App/jobs/noetva-dev-eus2-db-verify"
EXEC = "exec-principal"


def start_event(corr, status="Succeeded", caller=EXEC, resource=JOB):
    return {"operationName": {"value": "Microsoft.App/jobs/start/action"}, "resourceId": resource,
            "correlationId": corr, "status": {"value": status}, "caller": caller}


def test_start_correlation_accepts_only_this_executions_correlated_executor_start():
    ok = [start_event("c1", "Started"), start_event("c1", "Succeeded")]
    assert evaluate_start_correlation(ok, job_id=JOB, correlation_id="c1", executor_principal_id=EXEC) == []


@pytest.mark.parametrize("activity,corr", [
    ([], "c1"),                                                            # missing (not ingested / not preserved)
    ([start_event("c1")], ""),                                             # no recorded correlation
    ([start_event("c2")], "c1"),                                           # only someone else's start
    ([start_event("c1", caller="id-cicd-principal")], "c1"),               # wrong caller
    ([start_event("c1"), start_event("c1", caller="other")], "c1"),        # ambiguous callers
    ([start_event("c1"), start_event("c2", caller="id-cicd-principal")], "c1"),  # conflicting second start
    ([start_event("c1", "Failed")], "c1"),                                 # start not successful
    ([start_event("c1", resource=JOB + "x")], "c1"),                       # a different job
])
def test_start_correlation_rejects_missing_ambiguous_or_conflicting_evidence(activity, corr):
    assert evaluate_start_correlation(activity, job_id=JOB, correlation_id=corr, executor_principal_id=EXEC)
