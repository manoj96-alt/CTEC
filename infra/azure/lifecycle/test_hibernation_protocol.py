"""LOCAL protocol tests for the AZCO-I3 CLI decisions (CDD-097 s.5-s.12; E97-1
s.5/s.9; E97-2 s.4.4/s.4.6, O-3, O-5). Each test drives lifecycle_cli.py exactly as
az_lifecycle_ops.sh does (state row + ownership row in, entity out). No Azure, no
network: decision logic only, never runtime behaviour (V5/V6)."""

import json
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import lifecycle_cli as cli
import ownership as own
from lifecycle_controller import LifecycleRow, LifecycleState, TransitionRefused

S = LifecycleState
OP = "0f1e2d3c-4b5a-4968-8776-a5b4c3d2e1f0"
VI = "noetvadeveus2acr.azurecr.io/noetva/db-verify@sha256:" + "d" * 64
HERE = Path(__file__).parent


def now():
    return datetime.now(timezone.utc)


def run(*argv):
    args = cli.build_parser().parse_args([str(a) for a in argv])
    return args.func(args)


def owner(kind="HIBERNATE", op=OP):
    return own.acquire(own.Ownership(), operation_id=op, kind=own.OwnerKind(kind), actor="t", run_id="1", run_attempt="1", now=now())


def oj(o):
    return json.dumps(dict(own.to_entity(o), etag='W/"7"'))


def rj(row):
    return json.dumps(dict(cli.row_to_entity(row), etag='W/"3"'))


def trusted_dormant(o, env="dev", **kw):
    t = now()
    base = dict(environment=env, state=S.DORMANT, etag='W/"3"', content_fingerprint="a" * 64, schema_fingerprint="b" * 64,
                fingerprint_spec_version="1", fingerprint_at=t - timedelta(days=1), last_transition_at=t - timedelta(hours=20),
                baseline_origin="STOP", fingerprint_runtime_metadata_sha256="c" * 64, fingerprint_verify_image=VI,
                last_operation_kind="STOP", protected_fence_token=str(o.fencing_token))
    base.update(kw)
    return LifecycleRow(**base)


def transition(row, o, target, kind="HIBERNATE", *extra):
    out = run("apply-transition", "--environment", row.environment, "--current-row-json", rj(row), "--ownership-row-json", oj(o),
              "--target", target, "--actor", "t", "--operation-id", OP, "--fencing-token", o.fencing_token,
              "--operation-kind", kind, *extra)
    return cli.row_from_entity(row.environment, dict(out["entity"], etag='W/"4"'))


def enter_hibernate(o, bootstrap="absent", **kw):
    return transition(trusted_dormant(o, **kw), o, "HIBERNATE_REQUESTED", "HIBERNATE", "--verify-image", VI,
                      "--i3-evidence-json", json.dumps({"bootstrapJob": bootstrap}))


# ---- E-1 / E-11 / H-13 / bootstrap at Hibernate entry ---------------------------------

def test_hibernate_entry_from_a_trusted_dormant_row_starts_generation_one():
    o = owner()
    row = enter_hibernate(o)
    assert row.state is S.HIBERNATE_REQUESTED and row.hibernation_generation == "1" and row.operation_id == OP


@pytest.mark.parametrize("over, needle", [
    ({"data_verified_operation_id": "op-x"}, "dataVerifiedOperationId must be NULL"),       # E-11 negative (E97-1(c))
    ({"content_fingerprint": None}, "contentFingerprint"),
    ({"fingerprint_verify_image": "other@sha256:" + "e" * 64}, "another verify image"),
    ({"baseline_origin": "UNTRUSTED"}, "baselineOrigin"),
    ({"fingerprint_at": now() + timedelta(days=1)}, "later than"),
    ({"integrity_failure_at": now(), "integrity_failure_verdict": "CONTENT_MISMATCH"}, "unresolved"),
    ({"fundraising_window_until": now() + timedelta(days=3)}, "H-13"),
    ({"last_operation_kind": "ADOPT", "adoption_evidence_sha256": None}, "not adopted"),
])
def test_hibernate_entry_refusals(over, needle):
    o = owner()
    with pytest.raises(TransitionRefused, match=needle):
        enter_hibernate(o, **over)


@pytest.mark.parametrize("bootstrap", ["present", "unknown", ""])
def test_bootstrap_job_present_or_unknown_refuses(bootstrap):
    with pytest.raises(TransitionRefused, match="BOOTSTRAP_JOB_PRESENT"):
        enter_hibernate(owner(), bootstrap=bootstrap)


def test_a_passed_fundraising_window_does_not_block():
    assert enter_hibernate(owner(), fundraising_window_until=now() - timedelta(minutes=1)).state is S.HIBERNATE_REQUESTED


def test_ready_never_hibernates_and_start_owner_cannot_enter():
    o = owner()
    with pytest.raises(TransitionRefused):
        transition(trusted_dormant(o, state=S.READY), o, "HIBERNATE_REQUESTED", "HIBERNATE", "--verify-image", VI,
                   "--i3-evidence-json", '{"bootstrapJob":"absent"}')
    s = owner("START")
    with pytest.raises(TransitionRefused, match="requires HIBERNATE ownership"):
        transition(trusted_dormant(s), s, "HIBERNATE_REQUESTED", "START", "--verify-image", VI, "--i3-evidence-json", '{"bootstrapJob":"absent"}')


def test_a_stale_or_forged_owner_is_fenced_out():
    o = owner()
    with pytest.raises(TransitionRefused, match="protected fence"):
        transition(trusted_dormant(o, protected_fence_token=str(o.fencing_token + 1)), o, "HIBERNATE_REQUESTED", "HIBERNATE",
                   "--verify-image", VI, "--i3-evidence-json", '{"bootstrapJob":"absent"}')


def test_generation_exhaustion_refuses():
    o = owner()
    with pytest.raises(TransitionRefused, match="GENERATION_EXHAUSTED"):
        enter_hibernate(o, hibernation_generation="999999")


# ---- E-5 / E-12 / E-13 gates ---------------------------------------------------------------

def hib(o, state, **kw):
    return replace(trusted_dormant(o), state=state, operation_id=OP, last_operation_kind="HIBERNATE", hibernation_generation="4", **kw)


def test_manifest_verified_requires_read_back_and_attestation():
    o = owner()
    with pytest.raises(TransitionRefused, match="E-5"):
        transition(hib(o, S.HIBERNATE_CAPTURING_MANIFEST), o, "HIBERNATE_MANIFEST_VERIFIED")
    ok = hib(o, S.HIBERNATE_CAPTURING_MANIFEST, manifest_sha256="f" * 64, manifest_verified_at=now(), manifest_attestation_verified_at=now())
    assert transition(ok, o, "HIBERNATE_MANIFEST_VERIFIED").state is S.HIBERNATE_MANIFEST_VERIFIED


def test_deletion_requires_the_dns_drain_and_the_exact_confirm():
    o = owner()
    early = hib(o, S.HIBERNATE_DNS_DRAINING, detach_verified_at=now() - timedelta(seconds=600), dns_observed_ttl_seconds="300")
    with pytest.raises(TransitionRefused, match="DNS-1"):
        transition(early, o, "HIBERNATE_DELETING_APPLICATION_TIER", "HIBERNATE", "--confirm", "HIBERNATE-dev-g4")
    drained = replace(early, detach_verified_at=now() - timedelta(seconds=901))
    with pytest.raises(TransitionRefused, match="E-13"):
        transition(drained, o, "HIBERNATE_DELETING_APPLICATION_TIER", "HIBERNATE", "--confirm", "HIBERNATE-dev-g3")
    assert transition(drained, o, "HIBERNATE_DELETING_APPLICATION_TIER", "HIBERNATE", "--confirm", "HIBERNATE-dev-g4").state \
        is S.HIBERNATE_DELETING_APPLICATION_TIER


def test_checkpoints_keep_a_name_and_appear_in_status():
    o = owner()
    row = transition(hib(o, S.HIBERNATE_MANIFEST_VERIFIED), o, "HIBERNATE_AWAITING_DNS_DETACH")
    assert row.checkpoint_name == "HIBERNATE_AWAITING_DNS_DETACH"
    line = run("status-report", "--environment", "dev", "--current-row-json", rj(row), "--ownership-row-json", oj(o))["line"]
    doc = json.loads(line.split(" ", 1)[1])
    assert doc["checkpoint"]["nextAction"] == "DELETE_APPLICATION_CNAMES_THEN_RUN_DNS_GATE" and doc["ownership"]["held"]


# ---- protected fencing and the guard (CDD-097 s.7.2; E97-1 s.5) ------------------------------

def i3(cmd, row, o, *extra):
    return run(cmd, "--environment", "dev", "--current-row-json", rj(row), "--ownership-row-json", oj(o), "--operation-id", OP,
               "--fencing-token", o.fencing_token, *extra)


def test_fence_is_monotonic():
    o = owner()
    row = hib(o, S.HIBERNATE_CAPTURING_MANIFEST, protected_fence_token=str(o.fencing_token + 5))
    with pytest.raises(TransitionRefused, match="lower"):
        i3("i3-fence", row, o)


def test_protect_intent_guard_and_clear_round_trip():
    o = owner()
    row = hib(o, S.HIBERNATE_DELETING_APPLICATION_TIER)
    out = i3("i3-protect-intent", row, o, "--mutation-kind", "i3_delete", "--target", "/t/app")
    row = cli.row_from_entity("dev", dict(out["entity"], etag='W/"4"'))
    g = i3("i3-guard", row, o, "--mutation-kind", "i3_delete", "--target", "/t/app")
    assert g == {"required": True, "mutationId": out["mutationId"]}
    for kind, target in (("i3_delete", "/t/other"), ("i3_cert_delete", "/t/app")):
        with pytest.raises(TransitionRefused):
            i3("i3-guard", row, o, "--mutation-kind", kind, "--target", target)
    with pytest.raises(TransitionRefused, match="already pending"):
        i3("i3-protect-intent", row, o, "--mutation-kind", "i3_delete", "--target", "/t/app2")
    pending = replace(o, pending=own.PendingMutation(out["mutationId"], "i3_delete", "/t/app", now()))
    with pytest.raises(TransitionRefused, match="outcome is not recorded"):
        i3("i3-protect-clear", row, pending, "--mutation-id", out["mutationId"])
    cleared = cli.row_from_entity("dev", dict(i3("i3-protect-clear", row, o, "--mutation-id", out["mutationId"])["entity"], etag="x"))
    assert cleared.protected_pending_mutation is None


def test_alert_intent_records_and_binds_its_intended_value():
    o = owner()
    row = hib(o, S.HIBERNATE_DELETING_APPLICATION_TIER)
    with pytest.raises(TransitionRefused, match="intended enabled value"):
        i3("i3-protect-intent", row, o, "--mutation-kind", "i3_alert_set", "--target", "/t/alert")
    out = i3("i3-protect-intent", row, o, "--mutation-kind", "i3_alert_set", "--target", "/t/alert", "--expected", "false")
    row = cli.row_from_entity("dev", dict(out["entity"], etag='W/"4"'))
    assert json.loads(row.protected_pending_mutation)["expected"] == "false"
    with pytest.raises(TransitionRefused, match="intended value"):
        i3("i3-guard", row, o, "--mutation-kind", "i3_alert_set", "--target", "/t/alert", "--expected", "true")
    assert i3("i3-guard", row, o, "--mutation-kind", "i3_alert_set", "--target", "/t/alert", "--expected", "false")["required"]


def test_i3_kind_under_an_i1_owner_and_i1_owner_guard_inactive():
    s = owner("START")
    row = replace(trusted_dormant(s), state=S.STARTING_DATABASE, operation_id=OP, last_operation_kind="START")
    with pytest.raises(TransitionRefused, match="only under a HIBERNATE or RESUME owner"):
        i3("i3-guard", row, s, "--mutation-kind", "i3_delete", "--target", "/t")
    assert i3("i3-guard", row, s, "--mutation-kind", "pg_start", "--target", "/t") == {"required": False}


# ---- Resume isolation R-ISO-1/2/3 and the P-7 gate (E97-1 s.9.1; E97-2 s.4.4) ------------------

def res(o, state, **kw):
    return replace(trusted_dormant(o), state=state, operation_id=OP, last_operation_kind="RESUME", hibernation_generation="4", **kw)


def facts(**kw):
    return json.dumps(kw)


def test_r_iso_1_deploy_requires_postgres_stopped():
    o = owner("RESUME")
    row = res(o, S.RESUME_RECREATING_ENVIRONMENT)
    with pytest.raises(TransitionRefused, match="R-ISO-1"):
        i3("i3-protect-intent", row, o, "--mutation-kind", "i3_deploy", "--target", "d", "--facts-json", facts(postgresState="Ready"))
    assert i3("i3-protect-intent", row, o, "--mutation-kind", "i3_deploy", "--target", "d", "--facts-json", facts(postgresState="Stopped"))


def test_r_iso_2_postgres_starts_only_with_apps_stopped_and_no_job_running():
    o = owner("RESUME")
    row = res(o, S.RESUME_STARTING_DATABASE)
    for f in (facts(frontendRunningStatus="Running", backendRunningStatus="Stopped", jobExecutionsNonTerminal=0),
              facts(frontendRunningStatus="Stopped", backendRunningStatus="Stopped", jobExecutionsNonTerminal=1),
              facts(frontendRunningStatus="Stopped", backendRunningStatus="Stopped", jobExecutionsNonTerminal=None)):
        with pytest.raises(TransitionRefused, match="R-ISO-2"):
            i3("i3-protect-intent", row, o, "--mutation-kind", "pg_start", "--target", "pg", "--facts-json", f)


def test_r_iso_3_apps_start_only_after_this_resume_verified():
    o = owner("RESUME")
    with pytest.raises(TransitionRefused, match="R-ISO-3"):
        i3("i3-protect-intent", res(o, S.RESUME_VERIFYING, pg_config_verified_operation_id=OP), o, "--mutation-kind", "app_start", "--target", "a")
    assert i3("i3-protect-intent", res(o, S.RESUME_VERIFYING, data_verified_operation_id=OP), o, "--mutation-kind", "app_start", "--target", "a")


def test_p7_db_verify_starts_only_after_the_configuration_check():
    o = owner("RESUME")
    with pytest.raises(TransitionRefused, match="E97-2 s.4.4"):
        i3("i3-protect-intent", res(o, S.RESUME_VERIFYING), o, "--mutation-kind", "verify_job_start", "--target", "v")
    with pytest.raises(TransitionRefused, match="E97-2 s.4.4"):
        i3("i3-protect-intent", res(o, S.RESUME_VERIFYING, pg_config_verified_operation_id="older-op"), o,
           "--mutation-kind", "verify_job_start", "--target", "v")
    assert i3("i3-protect-intent", res(o, S.RESUME_VERIFYING, pg_config_verified_operation_id=OP), o,
              "--mutation-kind", "verify_job_start", "--target", "v")


@pytest.mark.parametrize("observed, ok", [
    ({"require_secure_transport": "on", "azure.extensions": "pgcrypto"}, True),
    ({"require_secure_transport": "off", "azure.extensions": "pgcrypto"}, False),
    ({"azure.extensions": "pgcrypto"}, False),
])
def test_p7_record_only_on_pass_and_only_in_resume_verifying(observed, ok):
    o = owner("RESUME")
    value = json.dumps({"observed": observed})
    if ok:
        out = i3("i3-record", res(o, S.RESUME_VERIFYING), o, "--field", "pgConfigVerified", "--value-json", value)
        assert out["entity"]["pgConfigVerifiedOperationId"] == OP
    else:
        with pytest.raises(TransitionRefused):
            i3("i3-record", res(o, S.RESUME_VERIFYING), o, "--field", "pgConfigVerified", "--value-json", value)
    with pytest.raises(TransitionRefused, match="may not be recorded"):
        i3("i3-record", res(o, S.RESUME_STARTING_DATABASE), o, "--field", "pgConfigVerified", "--value-json", value)


def test_resume_entry_resets_the_operation_scoped_evidence():
    o = owner("RESUME")
    row = replace(trusted_dormant(o), state=S.HIBERNATED, hibernation_generation="4", manifest_sha256="f" * 64, manifest_blob_version_id="v",
                  manifest_verified_at=now(), pg_config_verified_operation_id="old", certificate_attempts='{"frontend": 2}')
    out = transition(row, o, "RESUME_REQUESTED", "RESUME")
    assert out.pg_config_verified_operation_id is None and out.certificate_attempts is None


def test_resume_refused_without_a_verified_manifest():
    o = owner("RESUME")
    with pytest.raises(TransitionRefused, match="verified manifest"):
        transition(replace(trusted_dormant(o), state=S.HIBERNATED, hibernation_generation="4"), o, "RESUME_REQUESTED", "RESUME")


# ---- single integrity writer (E97-1 s.9.2) --------------------------------------------------------

def verification(row, o, fp):
    ev = json.dumps({"status": "PASS", "contentFingerprint": fp, "schemaFingerprint": "b" * 64, "specVersion": "1",
                     "runtimeMetadata": {}, "executionName": "x1"})
    return run("record-start-verification", "--environment", "dev", "--current-row-json", rj(row), "--ownership-row-json", oj(o),
               "--evidence-json", ev, "--verify-image", VI, "--actor", "t", "--operation-id", OP, "--fencing-token", o.fencing_token)


def test_resume_verification_pass_and_mismatch_use_the_one_writer():
    o = owner("RESUME")
    row = res(o, S.RESUME_VERIFYING, fingerprint_server_version_num=None)
    out = verification(row, o, "a" * 64)
    assert out["verdict"] == "PASS" and out["entity"]["dataVerifiedOperationId"] == OP
    out = verification(row, o, "9" * 64)
    e = out["entity"]
    assert e["state"] == "FAILED_RESUME" and e["integrityFailureVerdict"] and e["contentFingerprint"] == "a" * 64
    with pytest.raises(TransitionRefused):
        verification(res(o, S.RESUME_BINDING_CERTIFICATES), o, "a" * 64)


# ---- H-13 fundraising window (E97-2 O-3) ----------------------------------------------------------

def fundraising(row, value):
    return run("persist-metadata", "--environment", row.environment, "--current-row-json", rj(row), "--actor", "t",
               "--fundraising-window-until", value)


def test_fundraising_window_is_demo_only_steady_only_and_future_only():
    o = owner()
    demo = trusted_dormant(o, env="demo")
    until = (now() + timedelta(days=7)).replace(microsecond=0).isoformat()
    assert fundraising(demo, until)["entity"]["fundraisingWindowUntil"] == until
    assert fundraising(replace(demo, fundraising_window_until=now() + timedelta(days=1)), "")["entity"]["fundraisingWindowUntil"] is None
    with pytest.raises(TransitionRefused, match="demo only"):
        fundraising(trusted_dormant(o), until)
    with pytest.raises(TransitionRefused, match="steady state"):
        fundraising(replace(demo, state=S.HIBERNATE_CAPTURING_MANIFEST), until)
    with pytest.raises(TransitionRefused, match="future"):
        fundraising(demo, (now() - timedelta(hours=1)).isoformat())


# ---- checkpoints: deadline, abandon -----------------------------------------------------------------

def test_checkpoint_deadline_detects_an_expired_i3_owner():
    o = replace(owner("RESUME"), operation_deadline_at=now() - timedelta(minutes=1))
    row = res(o, S.RESUME_AWAITING_DNS_ATTACH)
    assert run("checkpoint-deadline", "--environment", "dev", "--current-row-json", rj(row), "--ownership-row-json", oj(o))["exceeded"]


def test_abandon_requires_live_proof_and_no_deletion():
    o = owner()
    row = hib(o, S.FAILED_HIBERNATE)
    with pytest.raises(TransitionRefused, match="live proof"):
        transition(row, o, "DORMANT", "HIBERNATE", "--i3-evidence-json", '{"ephemeralAllPresent": false}')
    with pytest.raises(TransitionRefused, match="deletion was started"):
        transition(replace(row, deletion_started_at=now()), o, "DORMANT", "HIBERNATE", "--i3-evidence-json", '{"ephemeralAllPresent": true}')


# ---- protected-only reconciliation of an alert intent -----------------------------------------------

@pytest.mark.parametrize("enabled, verdict", [(False, "APPLIED"), (True, "NOT_APPLIED")])
def test_protected_alert_intent_reconciles_from_its_recorded_value(enabled, verdict):
    o = owner()
    t0 = now() - timedelta(hours=1)
    pending = {"mutationId": "m1", "kind": "i3_alert_set", "targetResourceId": "/t/alert", "step": "HIBERNATE_DELETING_APPLICATION_TIER",
               "generation": "4", "issuedAt": t0.isoformat(), "expected": "false"}
    row = hib(o, S.HIBERNATE_DELETING_APPLICATION_TIER, protected_pending_mutation=json.dumps(pending))
    ev = {"priorRunCompleted": True, "priorRunCompletedAt": (t0 + timedelta(minutes=1)).isoformat(), "firstAt": (t0 + timedelta(minutes=20)).isoformat(),
          "first": {"enabled": enabled}, "secondAt": (t0 + timedelta(minutes=26)).isoformat(), "second": {"enabled": enabled},
          "activityNonTerminalOps": 0, "activityStartEvents": 0}
    out = run("i3-reconcile-verdict", "--environment", "dev", "--current-row-json", rj(row), "--evidence-json", json.dumps(ev))
    assert out["verdict"] == verdict


# ---- probe binding (CDD-097 s.10.2(d); E97-2 O-5) -----------------------------------------------------

def test_probe_run_binding_through_the_deployments_api(tmp_path):
    f = tmp_path / "d.json"
    run_url = "https://github.com/manoj96-alt/CTEC/actions/runs/123/job/9"
    for doc, ok in (({"dev": [run_url], "demo": []}, True), ({"dev": [], "demo": [run_url]}, False),
                    ({"dev": [run_url], "demo": [run_url]}, False), ({"dev": ["https://github.com/x/actions/runs/1234"], "demo": []}, False),
                    ({"dev": [run_url]}, False)):
        f.write_text(json.dumps(doc))
        if ok:
            assert run("probe-deployment-check", "--environment", "dev", "--run-id", "123", "--deployments-file", f)["bound"] == "dev"
        else:
            with pytest.raises(TransitionRefused):
                run("probe-deployment-check", "--environment", "dev", "--run-id", "123", "--deployments-file", f)


@pytest.mark.parametrize("log, ok", [
    ("VERDICT PASS\n", True), ("DEFER P7-x\nVERDICT INCOMPLETE\n", True), ("DEFER P3\nVERDICT INCOMPLETE\n", False),
    ("VERDICT PASS\nVERDICT PASS\n", False), ("FAIL P2 x\nVERDICT FAIL\n", False), ("", False),
])
def test_probe_verdict(tmp_path, log, ok):
    f = tmp_path / "l"
    f.write_text(log)
    if ok:
        run("probe-verdict-check", "--environment", "dev", "--log-file", f)
    else:
        with pytest.raises(TransitionRefused):
            run("probe-verdict-check", "--environment", "dev", "--log-file", f)


def test_whatif_only_the_ephemeral_tier():
    def doc(changes):
        return json.dumps({"status": "Succeeded", "changes": changes})
    ok = [{"resourceId": "/subscriptions/x/resourceGroups/rg-noetva-dev/providers/Microsoft.App/containerApps/a", "changeType": "Create"}]
    bad = [{"resourceId": "/subscriptions/x/resourceGroups/rg-noetva-dev/providers/Microsoft.DBforPostgreSQL/flexibleServers/p", "changeType": "Modify"}]
    delete = [dict(ok[0], changeType="Delete")]
    other = [{"resourceId": "/subscriptions/x/resourceGroups/rg-noetva-demo/providers/Microsoft.App/containerApps/a", "changeType": "Create"}]
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
        path = fh.name
    for changes, good in ((ok, True), (bad, False), (delete, False), (other, False), ([], False)):
        Path(path).write_text(doc(changes))
        if good:
            run("whatif-check", "--environment", "dev", "--whatif-file", path)
        else:
            with pytest.raises(TransitionRefused):
                run("whatif-check", "--environment", "dev", "--whatif-file", path)


# ---- E-10 / R14 / P-7 CLI commands (E97-2 s.4) ---------------------------------------------------------

def test_inventory_page_reads_stdin_and_refuses_a_value_without_output():
    page = {"value": [{"id": "/x/secrets/s", "properties": {"attributes": {"enabled": True, "updated": 1}, "value": "SECRET"}}]}
    proc = subprocess.run([sys.executable, str(HERE / "lifecycle_cli.py"), "inventory-page", "--kind", "kv-secrets"],
                          input=json.dumps(page), capture_output=True, text=True)
    assert proc.returncode == 1 and "SECRET" not in proc.stdout + proc.stderr and "E10-KV-VALUE-PRESENT" in proc.stdout


def test_acr_locks_check(tmp_path):
    m = tmp_path / "m.json"
    m.write_text(json.dumps({"acrLocks": [{"repository": "noetva/backend", "digest": "sha256:" + "a" * 64}]}))
    obs = tmp_path / "o.json"
    key = "noetva/backend@sha256:" + "a" * 64
    obs.write_text(json.dumps({key: {"deleteEnabled": False, "writeEnabled": False}}))
    assert run("acr-locks-check", "--manifest-file", m, "--observed-file", obs) == {"locked": 1}
    for bad in ({key: {"deleteEnabled": True, "writeEnabled": False}}, {}, {key: {"deleteEnabled": False, "writeEnabled": False}, "x@y": {}}):
        obs.write_text(json.dumps(bad))
        with pytest.raises(TransitionRefused, match="E-7"):
            run("acr-locks-check", "--manifest-file", m, "--observed-file", obs)


def test_pg_config_check_cli_never_prints_values(tmp_path):
    f = tmp_path / "p.json"
    f.write_text(json.dumps({"require_secure_transport": "off", "azure.extensions": "pgcrypto,plpython3u"}))
    proc = subprocess.run([sys.executable, str(HERE / "lifecycle_cli.py"), "pg-config-check", "--observed-file", str(f)],
                          capture_output=True, text=True)
    assert proc.returncode == 1 and "PG_CONFIG_MISMATCH" in proc.stdout and "plpython3u" not in proc.stdout and "off" not in proc.stdout.split(":", 1)[1].replace("PG_CONFIG", "")


def test_at_most_two_certificate_attempts_per_app_per_resume():
    o = owner("RESUME")
    row = res(o, S.RESUME_ISSUING_CERTIFICATES)
    for n in (1, 2):
        out = i3("i3-record", row, o, "--field", "certificateAttempt", "--value-json", '{"app": "frontend"}')
        row = cli.row_from_entity("dev", dict(out["entity"], etag="x"))
        assert json.loads(row.certificate_attempts)["frontend"] == n
    with pytest.raises(TransitionRefused, match="exhausted"):
        i3("i3-record", row, o, "--field", "certificateAttempt", "--value-json", '{"app": "frontend"}')


def test_capture_once_refuses_a_different_manifest_for_the_generation():
    o = owner()
    row = hib(o, S.HIBERNATE_CAPTURING_MANIFEST, manifest_sha256="f" * 64, manifest_blob_name="manifest-dev-g4.json", manifest_blob_version_id="v1")
    same = json.dumps({"blobName": "manifest-dev-g4.json", "versionId": "v1", "sha256": "f" * 64})
    assert i3("i3-record", row, o, "--field", "manifest", "--value-json", same)
    with pytest.raises(TransitionRefused, match="capture-once"):
        i3("i3-record", row, o, "--field", "manifest", "--value-json", same.replace("v1", "v2"))
