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


@pytest.mark.parametrize("state", [S.READY, S.IN_USE])
def test_abandoned_operation_on_an_active_environment_only_alerts(state):
    assert abandoned_operation_action(state, deadline_passed=True, intent_unresolved=False) is AbandonedAction.ALERT_STEADY_ENVIRONMENT


def test_abandoned_ownership_on_dormant_is_released_so_restart_monitoring_continues():
    # residual F5: the operation reached DORMANT; only its release was lost
    assert abandoned_operation_action(S.DORMANT, deadline_passed=True, intent_unresolved=False) is AbandonedAction.RELEASE_AND_MONITOR
    assert abandoned_operation_action(S.DORMANT, deadline_passed=True, intent_unresolved=True) is AbandonedAction.ALERT_UNRESOLVED_INTENT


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


# ---- F9: trusted fingerprint protection (CDD-095 s.13 "no waiver") ------------------

import json  # noqa: E402
from dataclasses import replace as _replace  # noqa: E402

import lifecycle_cli  # noqa: E402
import ownership as own  # noqa: E402
from lifecycle_controller import StopMode, guard_fingerprint_transition, integrity_unresolved, stop_mode  # noqa: E402

FP_A, FP_B = "a" * 64, "b" * 64


def trusted(state=S.DORMANT, **kw):
    return LifecycleRow(environment="dev", state=state, etag='W/"1"', content_fingerprint=FP_A, schema_fingerprint="s1",
                        fingerprint_spec_version="1", fingerprint_server_version_num="170004", fingerprint_verify_image="vi", **kw)


HELD = dict(integrity_failure_at=datetime(2026, 12, 2, tzinfo=timezone.utc), integrity_failure_verdict="DATA_FINGERPRINT_MISMATCH",
            integrity_failure_operation_id="op1", integrity_observed_content_fingerprint=FP_B)


@pytest.mark.parametrize("target", [S.START_REQUESTED, S.BASELINE_REQUESTED, S.READY, S.DRAIN_REQUESTED, S.STARTING_APPLICATION])
def test_unresolved_integrity_failure_blocks_every_path_to_trust(target):
    row = trusted(S.FAILED_START, **HELD)
    with pytest.raises(TransitionRefused):
        guard_fingerprint_transition(row, target, operation_id="op1", records_fingerprint=False, baseline_origin=None)


@pytest.mark.parametrize("state", list(S))
def test_no_fingerprint_is_ever_recorded_over_an_integrity_failure(state):
    with pytest.raises(TransitionRefused):
        guard_fingerprint_transition(trusted(state, data_verified_operation_id="op1", **HELD), S.DORMANT, operation_id="op1",
                                     records_fingerprint=True, baseline_origin=None)


@pytest.mark.parametrize("state", [s for s in S if s not in (S.STOPPING_DATABASE, S.BASELINE_VERIFYING_DATA)])
def test_fingerprints_are_written_only_by_the_stop_checkpoint_and_the_baseline(state):
    with pytest.raises(TransitionRefused):
        guard_fingerprint_transition(trusted(state, data_verified_operation_id="op1"), S.DORMANT, operation_id="op1",
                                     records_fingerprint=True, baseline_origin=None)


def test_stop_checkpoint_requires_a_verified_chain_and_baseline_requires_no_trusted_fingerprint():
    ok = trusted(S.STOPPING_DATABASE, data_verified_operation_id="op1")
    guard_fingerprint_transition(ok, S.DORMANT, operation_id="op2", records_fingerprint=True, baseline_origin=None)
    with pytest.raises(TransitionRefused):  # unverified chain cannot checkpoint
        guard_fingerprint_transition(trusted(S.STOPPING_DATABASE), S.DORMANT, operation_id="op2", records_fingerprint=True, baseline_origin=None)
    with pytest.raises(TransitionRefused):  # a verified chain must checkpoint
        guard_fingerprint_transition(ok, S.DORMANT, operation_id="op2", records_fingerprint=False, baseline_origin=None)
    guard_fingerprint_transition(trusted(S.STOPPING_DATABASE), S.DORMANT, operation_id="op2", records_fingerprint=False, baseline_origin=None)
    adopted = LifecycleRow(environment="dev", state=S.BASELINE_VERIFYING_DATA, etag="e")
    guard_fingerprint_transition(adopted, S.DORMANT, operation_id="b", records_fingerprint=True, baseline_origin="ADOPTED_MANUAL")
    with pytest.raises(TransitionRefused):  # Baseline cannot replace a trusted fingerprint
        guard_fingerprint_transition(trusted(S.BASELINE_VERIFYING_DATA), S.DORMANT, operation_id="b", records_fingerprint=True,
                                     baseline_origin="ADOPTED_MANUAL")
    assert not baseline_allowed(trusted()) and not baseline_allowed(_replace(LifecycleRow("dev", S.DORMANT, "e"), **HELD))
    assert baseline_allowed(LifecycleRow("dev", S.DORMANT, "e"))


def test_apps_and_ready_require_this_operations_verified_chain():
    for target in (S.STARTING_APPLICATION, S.READY):
        with pytest.raises(TransitionRefused):
            guard_fingerprint_transition(trusted(data_verified_operation_id="op-old"), target, operation_id="op-new",
                                         records_fingerprint=False, baseline_origin=None)
        guard_fingerprint_transition(trusted(data_verified_operation_id="op-new"), target, operation_id="op-new",
                                     records_fingerprint=False, baseline_origin=None)


def test_stop_modes():
    assert stop_mode(trusted(S.READY, data_verified_operation_id="op1")) is StopMode.CHECKPOINT
    assert stop_mode(trusted(S.FAILED_START)) is StopMode.NO_CHECKPOINT
    assert stop_mode(trusted(S.FAILED_START, **HELD)) is StopMode.INTEGRITY_SHUTDOWN
    assert integrity_unresolved(trusted(**HELD)) and not integrity_unresolved(trusted())


def _cli(argv, capsys):
    rc = lifecycle_cli.main(argv)
    return rc, json.loads(capsys.readouterr().out)


def _owned_start():
    now = datetime.now(timezone.utc)
    row = own.acquire(own.Ownership(), operation_id="op1", kind=own.OwnerKind.START, actor="a", run_id="1", run_attempt="1", now=now)
    return json.dumps(own.to_entity(row) | {"etag": 'W/"1"'})


def _evidence(fp, server="170004"):
    return json.dumps({"status": "PASS", "contentFingerprint": fp, "schemaFingerprint": "s1", "specVersion": "1",
                       "runtimeMetadata": {"serverVersionNum": server}, "executionName": "exec-x"})


def _verify(row, evidence, capsys):
    entity = lifecycle_cli.row_to_entity(row) | {"etag": row.etag}
    return _cli(["record-start-verification", "--environment", "dev", "--current-row-json", json.dumps(entity),
                 "--ownership-row-json", _owned_start(), "--evidence-json", evidence, "--verify-image", "vi",
                 "--actor", "a", "--operation-id", "op1", "--fencing-token", "1"], capsys)


@pytest.mark.parametrize("evidence,verdict", [(_evidence(FP_B), "DATA_FINGERPRINT_MISMATCH"),
                                              (_evidence(FP_A, server="180001"), "STOP_FOR_GOVERNED_RECONCILIATION")])
def test_start_verification_failure_preserves_trust_and_records_evidence(evidence, verdict, capsys):
    rc, out = _verify(trusted(S.STARTING_VERIFYING_DATA, operation_id="op1"), evidence, capsys)
    e = out["entity"]
    assert rc == 0 and out["verdict"] == verdict and e["state"] == "FAILED_START"
    assert e["contentFingerprint"] == FP_A and e["integrityFailureVerdict"] == verdict and e["integrityFailureAt"]
    assert e["dataVerifiedOperationId"] is None and e["integrityObservedExecutionName"] == "exec-x"
    assert not any(k for k, v in e.items() if isinstance(v, str) and "SENTINEL" in v)


def test_start_verification_pass_marks_only_this_operation_verified(capsys):
    rc, out = _verify(trusted(S.STARTING_VERIFYING_DATA, operation_id="op1"), _evidence(FP_A), capsys)
    assert rc == 0 and out["verdict"] == "PASS" and out["entity"]["dataVerifiedOperationId"] == "op1"
    assert out["entity"]["state"] == "STARTING_VERIFYING_DATA" and out["entity"]["contentFingerprint"] == FP_A


@pytest.mark.parametrize("row", [trusted(S.STARTING_VERIFYING_DATA, operation_id="other"), trusted(S.FAILED_START, operation_id="op1"),
                                 trusted(S.STARTING_VERIFYING_DATA, operation_id="op1", **HELD)])
def test_start_verification_is_refused_outside_its_owning_step_or_over_a_failure(row, capsys):
    rc, out = _verify(row, _evidence(FP_A), capsys)
    assert rc == 1 and "error" in out


def test_persisted_failure_survives_every_transition_and_metadata_write(capsys):
    row = trusted(S.FAILED_START, **HELD)
    entity = lifecycle_cli.row_to_entity(row) | {"etag": row.etag}
    rc, out = _cli(["persist-metadata", "--environment", "dev", "--current-row-json", json.dumps(entity), "--actor", "m",
                    "--pg-restopped", "--pg-monitor-state", ""], capsys)
    assert rc == 0 and out["entity"]["integrityFailureAt"] and out["entity"]["contentFingerprint"] == FP_A
    back = lifecycle_cli.row_from_entity("dev", out["entity"] | {"etag": "x"})
    assert integrity_unresolved(back) and back.integrity_observed_content_fingerprint == FP_B


def test_contract_digest_excludes_only_image_and_revision_suffix(capsys):
    def digest(image, env, suffix):
        res = {"properties": {"provisioningState": "Succeeded", "template": {"revisionSuffix": suffix,
               "containers": [{"name": "main", "image": image, "env": env}]}}}
        return _cli(["contract-digest", "--resource-json", json.dumps(res)], capsys)[1]
    a, b, c = digest("i1", [], "r1"), digest("i2", [], "r2"), digest("i1", [{"name": "X"}], "r1")
    assert a["image"] == "i1" and b["image"] == "i2" and a["templateSha256"] == b["templateSha256"]
    assert a["templateSha256"] != c["templateSha256"]


def test_a_verified_failed_start_must_checkpoint_before_a_new_start():
    with pytest.raises(TransitionRefused):
        guard_fingerprint_transition(trusted(S.FAILED_START, data_verified_operation_id="op1"), S.START_REQUESTED,
                                     operation_id="op2", records_fingerprint=False, baseline_origin=None)
    guard_fingerprint_transition(trusted(S.FAILED_START), S.START_REQUESTED, operation_id="op2", records_fingerprint=False,
                                 baseline_origin=None)


def test_baseline_retry_after_failed_baseline_only_without_trust_or_failure():
    assert baseline_allowed(LifecycleRow("dev", S.FAILED_BASELINE, "e"))
    assert not baseline_allowed(_replace(trusted(), state=S.FAILED_BASELINE))
    assert not baseline_allowed(_replace(LifecycleRow("dev", S.FAILED_BASELINE, "e"), **HELD))
    assert not baseline_allowed(LifecycleRow("dev", S.FAILED_START, "e"))


# ---- CDD-096 s.9.3: protected reconciliation record (state row) --------------------------

def _persist(row, record, capsys):
    entity = lifecycle_cli.row_to_entity(row) | {"etag": row.etag}
    rc = lifecycle_cli.main(["persist-metadata", "--environment", "dev", "--current-row-json", json.dumps(entity), "--actor", "a",
                             "--reconciliation-json", json.dumps(record)])
    return rc, json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("verdict", ["APPLIED", "NOT_APPLIED"])
def test_reconciliation_record_is_written_to_the_state_row(verdict, capsys):
    rc, out = _persist(trusted(S.READY), {"kind": "app_update", "target": "noetva-dev-eus2-backend", "mutationId": "m1",
                                          "verdict": verdict, "detail": "x" * 600}, capsys)
    e = out["entity"]
    assert rc == 0 and e["lastReconciliationVerdict"] == verdict and e["lastReconciliationKind"] == "app_update"
    assert e["lastReconciliationMutationId"] == "m1" and e["lastReconciliationAt"] and len(e["lastReconciliationDetail"]) == 512
    assert e["contentFingerprint"] == FP_A and e["state"] == "READY"      # nothing else changes


@pytest.mark.parametrize("record", [{"kind": "app_update", "target": "t", "verdict": "AMBIGUOUS"}, {"target": "t", "verdict": "APPLIED"},
                                    {"kind": "k", "verdict": "APPLIED"}, {"kind": "k", "target": "t"}])
def test_reconciliation_record_requires_a_definite_verdict(record, capsys):
    rc, out = _persist(trusted(S.READY), record, capsys)
    assert rc == 1 and "error" in out


def test_reconciliation_record_round_trips_and_never_touches_integrity(capsys):
    rc, out = _persist(trusted(S.FAILED_START, **HELD), {"kind": "pg_stop", "target": "pg", "verdict": "APPLIED"}, capsys)
    back = lifecycle_cli.row_from_entity("dev", out["entity"] | {"etag": "x"})
    assert rc == 0 and integrity_unresolved(back) and back.last_reconciliation_verdict == "APPLIED"
    assert back.content_fingerprint == FP_A and back.integrity_observed_content_fingerprint == FP_B


# ===== AZCO-I3 (CDD-097 s.5, s.7, s.8, s.10.3; E97-1 s.5, s.9; E97-1(c); E97-2 s.4.4) =====

from lifecycle_controller import (  # noqa: E402  (appended I3 section)
    CHECKPOINT_STATES,
    HIBERNATE_CHAIN,
    I3_MUTATION_STATES,
    RESUME_CHAIN,
    STOPPED_EXPECTED_STATES,
    dns_drain_complete,
    dns_propagation_complete,
    evaluate_dns_attach,
    evaluate_dns_detach,
    evaluate_hibernate_trust,
    evaluate_i3_mutation,
    i3_failed_state,
    i3_guard_required,
    next_hibernation_generation,
)

I3_VI = "noetvadeveus2acr.azurecr.io/noetva/db-verify@sha256:" + "d" * 64


def i3_trusted(**kw):
    base = dict(content_fingerprint="a" * 64, schema_fingerprint="b" * 64, fingerprint_spec_version="1",
                fingerprint_at=NOW - timedelta(days=1), last_transition_at=NOW - timedelta(hours=20), baseline_origin="STOP",
                fingerprint_runtime_metadata_sha256="c" * 64, fingerprint_verify_image=I3_VI)
    base.update(kw)
    return row(S.DORMANT, **base)


def test_i3_chains_are_linear_with_a_failure_edge_each():
    for chain, failed, last in ((HIBERNATE_CHAIN, S.FAILED_HIBERNATE, S.HIBERNATED), (RESUME_CHAIN, S.FAILED_RESUME, S.READY)):
        for i, st in enumerate(chain):
            nxt = chain[i + 1] if i + 1 < len(chain) else last
            assert _ALLOWED_TRANSITIONS[st] == {nxt, failed}


def test_ready_and_in_use_never_enter_hibernate_directly():
    for st in (S.READY, S.IN_USE, S.START_REQUESTED):
        with pytest.raises(TransitionRefused):
            validate_transition(st, S.HIBERNATE_REQUESTED)
    validate_transition(S.DORMANT, S.HIBERNATE_REQUESTED)
    validate_transition(S.HIBERNATED, S.RESUME_REQUESTED)


def test_i1_transitions_are_unchanged_by_i3():
    assert _ALLOWED_TRANSITIONS[S.DORMANT] == {S.START_REQUESTED, S.BASELINE_REQUESTED, S.HIBERNATE_REQUESTED}
    assert _ALLOWED_TRANSITIONS[S.READY] == _ALLOWED_TRANSITIONS[S.READY] - {S.HIBERNATE_REQUESTED}
    assert S.HIBERNATE_REQUESTED not in _ALLOWED_TRANSITIONS[S.FAILED_START]


def test_checkpoint_states_are_the_five_human_checkpoints():
    assert CHECKPOINT_STATES == {S.START_AWAITING_AUTH_ATTESTATION, S.HIBERNATE_AWAITING_DNS_DETACH, S.RESUME_AWAITING_ACCESS_RESTORATION,
                                 S.RESUME_AWAITING_DNS_ATTACH, S.RESUME_AWAITING_AUTH_ATTESTATION}


def test_postgres_is_expected_stopped_until_the_late_resume_start():
    assert S.HIBERNATED in STOPPED_EXPECTED_STATES and S.RESUME_BINDING_CERTIFICATES in STOPPED_EXPECTED_STATES
    assert not {S.RESUME_STARTING_DATABASE, S.RESUME_VERIFYING, S.RESUME_AWAITING_AUTH_ATTESTATION} & STOPPED_EXPECTED_STATES


# ---- E-11 trust, positive and negative (E97-1(c)) ----

def test_e11_positive_trusted_dormant_row():
    assert evaluate_hibernate_trust(i3_trusted(), now=NOW, verify_image=I3_VI) == []


@pytest.mark.parametrize("over, needle", [
    ({"data_verified_operation_id": "op"}, "must be NULL"),
    ({"content_fingerprint": "x"}, "contentFingerprint"),
    ({"schema_fingerprint": None}, "schemaFingerprint"),
    ({"fingerprint_spec_version": None}, "fingerprintSpecVersion"),
    ({"fingerprint_at": None}, "fingerprintAt missing"),
    ({"fingerprint_at": NOW - timedelta(hours=1)}, "later than"),
    ({"baseline_origin": "BASELINE_UNVERIFIED"}, "baselineOrigin"),
    ({"fingerprint_runtime_metadata_sha256": None}, "runtime metadata"),
    ({"fingerprint_verify_image": "verify:latest"}, "digest-pinned"),
    ({"integrity_failure_at": NOW, "integrity_failure_verdict": "CONTENT_MISMATCH"}, "unresolved"),
])
def test_e11_negative(over, needle):
    assert any(needle in r for r in evaluate_hibernate_trust(i3_trusted(**over), now=NOW, verify_image=I3_VI))


def test_e11_other_verify_image_is_refused_not_assumed():
    assert evaluate_hibernate_trust(i3_trusted(), now=NOW, verify_image="other@sha256:" + "e" * 64)


def test_integrity_failure_blocks_hibernate_and_resume_entry():
    failed = row(S.FAILED_START, integrity_failure_at=NOW, integrity_failure_verdict="CONTENT_MISMATCH", content_fingerprint="a" * 64)
    for target in (S.HIBERNATE_REQUESTED, S.RESUME_REQUESTED):
        with pytest.raises(TransitionRefused):
            guard_fingerprint_transition(failed, target, operation_id="op", records_fingerprint=False, baseline_origin=None)


# ---- generations (AM-R1 bounds) ----

def test_generation_progression_and_retry_reuse():
    assert next_hibernation_generation(row(S.DORMANT)) == 1
    assert next_hibernation_generation(row(S.DORMANT, hibernation_generation="7")) == 8
    assert next_hibernation_generation(row(S.FAILED_HIBERNATE, hibernation_generation="7")) == 7
    assert next_hibernation_generation(row(S.FAILED_RESUME, hibernation_generation="7")) == 7
    with pytest.raises(TransitionRefused, match="GENERATION_EXHAUSTED"):
        next_hibernation_generation(row(S.DORMANT, hibernation_generation="999999"))
    with pytest.raises(TransitionRefused):
        next_hibernation_generation(row(S.FAILED_HIBERNATE))


# ---- the I3 mutation-kind/state binding (E97-1 s.4-s.5; E97-2 s.4.4) ----

def i3row(state, kind, **kw):
    return row(state, operation_id="op", last_operation_kind=kind, **kw)


def test_every_authorized_i3_mutation_is_bound_to_its_states_only():
    for (owner, kind), states in I3_MUTATION_STATES.items():
        for st in list(HIBERNATE_CHAIN) + list(RESUME_CHAIN):
            extra = {"data_verified_operation_id": "op", "pg_config_verified_operation_id": "op"}
            facts = {"postgresState": "Stopped", "frontendRunningStatus": "Stopped", "backendRunningStatus": "Stopped",
                     "jobExecutionsNonTerminal": 0}
            reasons = evaluate_i3_mutation(i3row(st, owner, **extra), owner_kind=owner, mutation_kind=kind, operation_id="op", facts=facts)
            assert (reasons == []) is (st in states), (owner, kind, st, reasons)


def test_unlisted_kinds_and_i3_kinds_under_i1_owners_are_refused():
    assert evaluate_i3_mutation(i3row(S.HIBERNATE_DELETING_APPLICATION_TIER, "HIBERNATE"), owner_kind="HIBERNATE",
                                mutation_kind="app_update", operation_id="op")
    assert evaluate_i3_mutation(i3row(S.STARTING_DATABASE, "START"), owner_kind="START", mutation_kind="i3_delete", operation_id="op")
    assert evaluate_i3_mutation(i3row(S.HIBERNATE_DELETING_APPLICATION_TIER, "HIBERNATE"), owner_kind="HIBERNATE",
                                mutation_kind="i3_deploy", operation_id="op")
    assert i3_guard_required("RESUME", "pg_start") and i3_guard_required("START", "i3_alert_set") and not i3_guard_required("START", "pg_start")


def test_another_operations_row_is_refused():
    assert evaluate_i3_mutation(row(S.HIBERNATE_DELETING_APPLICATION_TIER, operation_id="other", last_operation_kind="HIBERNATE"),
                                owner_kind="HIBERNATE", mutation_kind="i3_delete", operation_id="op")


def test_failed_state_mapping():
    assert i3_failed_state(S.HIBERNATE_DNS_DRAINING) is S.FAILED_HIBERNATE
    assert i3_failed_state(S.RESUME_VERIFYING) is S.FAILED_RESUME
    assert i3_failed_state(S.READY) is None


# ---- DNS gates (CDD-095 DNS-1/DNS-2; CDD-097 s.10.3) ----

NSS = ["ns1.cf.example", "ns2.cf.example"]
HOSTS = ["app.noetva.ai", "api-dev.noetva.ai"]
ASUID = {h: "VID" for h in HOSTS}


def detach_obs(**over):
    obs = {"nameservers": NSS, "cname": {ns: {h: [] for h in HOSTS} for ns in NSS}, "asuid": {ns: dict(ASUID) for ns in NSS}}
    obs.update(over)
    return obs


def test_dns_detach_requires_authoritative_absence_and_unchanged_asuid():
    assert evaluate_dns_detach(detach_obs(), hostnames=HOSTS, asuid_expected=ASUID) == []
    still = detach_obs()
    still["cname"][NSS[1]][HOSTS[0]] = ["x.azurecontainerapps.io."]
    failed = detach_obs()
    failed["cname"][NSS[0]][HOSTS[1]] = None
    asuid = detach_obs()
    asuid["asuid"][NSS[0]][HOSTS[0]] = "OTHER"
    for obs in (still, failed, asuid, detach_obs(nameservers=NSS[:1])):
        assert evaluate_dns_detach(obs, hostnames=HOSTS, asuid_expected=ASUID)


def test_dns_attach_requires_every_resolver_to_return_exactly_the_target():
    targets = {h: f"{h}.target.example" for h in HOSTS}
    sources = NSS + ["1.1.1.1", "8.8.8.8", "9.9.9.9"]
    obs = {"nameservers": NSS, "cname": {s: {h: [t + "."] for h, t in targets.items()} for s in sources},
           "asuid": {ns: dict(ASUID) for ns in NSS}}
    assert evaluate_dns_attach(obs, targets=targets, asuid_expected=ASUID) == []
    obs["cname"]["9.9.9.9"][HOSTS[0]] = ["stale.example."]
    assert evaluate_dns_attach(obs, targets=targets, asuid_expected=ASUID)


def test_dns_waits_are_never_shortened():
    t = NOW
    assert not dns_drain_complete(t, observed_ttl_seconds=60, now=t + timedelta(seconds=899))
    assert dns_drain_complete(t, observed_ttl_seconds=60, now=t + timedelta(seconds=900))
    assert not dns_drain_complete(t, observed_ttl_seconds=3600, now=t + timedelta(seconds=4199))
    assert not dns_drain_complete(None, observed_ttl_seconds=300, now=t) and not dns_drain_complete(t, observed_ttl_seconds=None, now=t)
    assert not dns_propagation_complete(t, negative_ttl_seconds=1800, now=t + timedelta(seconds=1919))
    assert dns_propagation_complete(t, negative_ttl_seconds=1800, now=t + timedelta(seconds=1920))
