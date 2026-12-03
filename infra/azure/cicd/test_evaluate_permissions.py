"""LOCAL tests for the CDD-096 effective-authorization evaluator. No Azure,
no network: every Azure call goes through a fake runner, the registry token
endpoint through a fake HTTP function."""

import base64
import json
from pathlib import Path

import pytest

import evaluate_permissions as ev

MATRIX = json.loads(Path(__file__).with_name("cicd_permission_matrix.json").read_text())
SUB = "00000000-0000-0000-0000-00000000c0de"


# ---- outcome classification (fail-closed) -------------------------------------------

@pytest.mark.parametrize("rc,stderr,outcome", [
    (0, "", ev.ALLOWED),
    (1, "(AuthorizationFailed) The client does not have authorization to perform action", ev.DENIED),
    (1, "(LinkedAuthorizationFailed) ... Microsoft.ManagedIdentity/userAssignedIdentities/assign/action", ev.DENIED),
    (1, "AuthorizationPermissionMismatch: This request is not authorized", ev.DENIED),
    (1, "(ForbiddenByRbac) Caller is not authorized", ev.DENIED),
    (1, "Bad Request({\"error\":{\"code\":\"InvalidRequestContent\"}})", ev.AUTHORIZED_NO_MUTATION),
    (1, "(ResourceNotFound) The Resource was not found", ev.NOT_FOUND),
    (1, "connection reset by peer", ev.UNKNOWN),
    (1, "", ev.UNKNOWN),
])
def test_classify(rc, stderr, outcome):
    assert ev.classify(rc, stderr) == outcome


def test_expectations_are_strict():
    assert ev.satisfies("denied", ev.DENIED) and not ev.satisfies("denied", ev.UNKNOWN)
    assert not ev.satisfies("denied", ev.NOT_FOUND)                       # an absent resource is not a denial
    assert ev.satisfies("authorized-no-mutation", ev.AUTHORIZED_NO_MUTATION)
    assert not ev.satisfies("authorized-no-mutation", ev.ALLOWED)         # an invalid probe must never succeed
    assert not ev.satisfies("authorized-no-mutation", ev.DENIED)
    assert ev.satisfies("allowed", ev.ALLOWED) and not ev.satisfies("allowed", ev.NOT_FOUND)
    assert not ev.satisfies("whatever", ev.ALLOWED)


def test_missing_actions_are_extracted_for_conditional_grant_decisions():
    err = "(LinkedAuthorizationFailed) ... permission to perform action 'Microsoft.App/managedEnvironments/join/action' over scope"
    assert ev.missing_actions(err) == ["Microsoft.App/managedEnvironments/join/action"]


# ---- permission listings: ARM semantics, NotActions never a deny ---------------------

def test_not_actions_only_subtract_within_the_same_entry():
    contributor = [{"actions": ["*"], "notActions": ["Microsoft.Authorization/*/Write"]}]
    assert ev.action_permitted(contributor, "Microsoft.App/jobs/write")
    assert not ev.action_permitted(contributor, "Microsoft.Authorization/roleAssignments/write")
    # a second grant is NOT removed by the first entry's notActions
    assert ev.action_permitted(contributor + [{"actions": ["Microsoft.Authorization/roleAssignments/write"]}],
                               "Microsoft.Authorization/roleAssignments/write")


def test_listing_evaluation_detects_contributor_and_wildcards():
    contributor = [{"actions": ["*"], "notActions": ["Microsoft.Authorization/*/Write"]}]
    findings = ev.evaluate_listing(contributor, MATRIX["permissions"]["rg"]["allow"], MATRIX["permissions"]["rg"]["deny"])
    assert "wildcard action present" in findings
    assert "expected denied: Microsoft.App/jobs/write" in findings


def test_least_privilege_listing_passes():
    reader = [{"actions": ["Microsoft.Resources/subscriptions/resourceGroups/read", "Microsoft.App/containerApps/read",
                           "Microsoft.App/jobs/read", "Microsoft.App/jobs/executions/read"]}]
    assert ev.evaluate_listing(reader, MATRIX["permissions"]["rg"]["allow"], MATRIX["permissions"]["rg"]["deny"]) == []
    job = reader + [{"actions": ["Microsoft.App/jobs/write", "Microsoft.App/jobs/start/action"]}]
    spec = MATRIX["permissions"]["migrate"]
    assert ev.evaluate_listing(job, spec["allow"], spec["deny"]) == []
    # the same grant observed at the db-verify scope is a finding
    spec = MATRIX["permissions"]["dbverify"]
    assert ev.evaluate_listing(job, spec["allow"], spec["deny"])


# ---- effective assignments (N16) ------------------------------------------------------

RG = "/subscriptions/s/resourceGroups/rg-noetva-dev"


def asg(role, scope):
    return {"roleDefinitionName": role, "scope": scope}


def test_assignment_evaluation():
    good = [asg("Noetva CICD Reader", RG), asg("Noetva CICD App Deployer", RG + "/providers/Microsoft.App/containerApps/x"),
            asg("AcrPush", RG + "/providers/Microsoft.ContainerRegistry/registries/noetvadeveus2acr")]
    kw = dict(environment="dev", forbidden=MATRIX["forbiddenRoles"], allowed=MATRIX["allowedRoles"])
    assert ev.evaluate_assignments(good, **kw) == []
    assert "forbidden role Contributor" in ev.evaluate_assignments(good + [asg("Contributor", RG)], **kw)
    assert "unexpected role Reader" in ev.evaluate_assignments([asg("Reader", RG)], **kw)
    table = "/subscriptions/s/resourceGroups/rg-noetva-lifecycle/providers/Microsoft.Storage/storageAccounts/a/tableServices/default/tables/"
    assert ev.evaluate_assignments([asg("Noetva AZCO Lifecycle Table Writer", table + "noetvaownershipdev")], **kw) == []
    assert any("cross-environment" in f for f in ev.evaluate_assignments([asg("Noetva AZCO Lifecycle Table Reader", table + "noetvalifecycledemo")], **kw))
    assert any("cross-environment" in f for f in ev.evaluate_assignments(
        [asg("Noetva CICD Reader", "/subscriptions/s/resourceGroups/rg-noetva-demo")], **kw))
    assert any("subscription-or-wider" in f for f in ev.evaluate_assignments([asg("Noetva CICD Reader", "/subscriptions/s")], **kw))
    assert any("resource-group-scope grant" in f for f in ev.evaluate_assignments([asg("Noetva CICD Job Runner", RG)], **kw))


# ---- probe rendering and execution -----------------------------------------------------

def ctx(env="dev"):
    return ev.Context(env, SUB, "noetvaacct")


def test_every_mutating_probe_is_malformed_absent_or_isolated():
    with pytest.raises(json.JSONDecodeError):
        json.loads(MATRIX["invalidBody"])                                   # can never be parsed, so never applied
    for probe in MATRIX["probes"]:
        if probe.get("kind", "arm") != "arm" or probe["method"] == "get" or probe.get("readOnly"):
            continue
        argv = ev.probe_argv(probe, ctx(), MATRIX)
        if probe["method"] == "delete":
            assert probe.get("onlyIfAbsent") or "absent" in probe["path"], probe["id"]
        elif probe.get("realStart"):
            assert probe.get("requiresIsolated") and "cdd096-probe-job" in probe["path"], probe["id"]
        else:
            assert argv[argv.index("--body") + 1] == MATRIX["invalidBody"], probe["id"]


def test_no_live_probe_starts_an_existing_job():
    for probe in MATRIX["probes"]:
        if probe.get("kind", "arm") == "arm" and probe["path"].endswith("/start"):
            assert probe.get("onlyIfAbsent") or probe.get("requiresIsolated") or "absent" in probe["path"], probe["id"]


def test_isolated_probes_run_only_when_the_operator_says_so():
    iso = [p for p in MATRIX["probes"] if p.get("requiresIsolated")]
    runner = fake_runner([(lambda a: True, (1, "", "(AuthorizationFailed)"))])
    res = ev.run_probes({**MATRIX, "probes": iso}, ctx(), runner)
    assert {r["outcome"] for r in res} == {"NOT_RUN_NO_ISOLATED_JOB"} and not runner.calls
    res = ev.run_probes({**MATRIX, "probes": iso}, ctx(), runner, isolated=True)
    assert all(r["pass"] for r in res) and len(runner.calls) == len(iso)
    attach = ev.probe_argv(next(p for p in iso if p.get("kind") == "attach-identity"), ctx(), MATRIX)
    assert "noetva-dev-eus2-cdd096-probe-job" in attach and attach[-3].endswith("/noetva-dev-eus2-db-bootstrap-identity")


def test_permission_specs_are_environment_specific(capsys):
    listings = {k: [{"actions": spec["allow"]}] for k, spec in MATRIX["permissions"].items()}
    assert ev.main(["listing", "--environment", "dev", "--listings-json", json.dumps(listings)]) == 0
    assert "goldenRestore" not in capsys.readouterr().out
    assert ev.main(["listing", "--environment", "demo", "--listings-json", json.dumps(listings)]) == 0
    assert "PASS goldenRestore" in capsys.readouterr().out


def test_table_probes_use_invalid_keys_and_never_the_state_row_for_writes():
    for probe in (p for p in MATRIX["probes"] if p.get("kind") == "table-insert"):
        argv = ev.probe_argv(probe, ctx(), MATRIX)
        assert "PartitionKey=cdd096#probe" in argv and "RowKey=state" not in " ".join(argv)


def test_context_fills_environment_and_other_environment():
    c = ctx("dev")
    assert c.fill("rg-noetva-{other}/{po}-backend/{p}-migrate/{acr}") == "rg-noetva-demo/noetva-demo-eus2-backend/noetva-dev-eus2-migrate/noetvadeveus2acr"
    assert ctx("demo").fill("{other}") == "dev"


def fake_runner(responses):
    calls = []

    def run(argv):
        calls.append(argv)
        for needle, result in responses:
            if needle(argv):
                return result
        return (1, "", "unexpected call")
    run.calls = calls
    return run


def test_run_probes_marks_unexpected_success_of_an_invalid_probe_as_failure():
    probe = next(p for p in MATRIX["probes"] if p["id"] == "P3-backend-write")
    runner = fake_runner([(lambda a: True, (0, "", ""))])
    res = ev.run_probes({**MATRIX, "probes": [probe]}, ctx(), runner)
    assert res[0]["outcome"] == ev.ALLOWED and res[0]["pass"] is False


def test_demo_only_probes_are_skipped_in_dev_and_only_if_absent_skips_present_resources():
    demo_only = {"id": "X-demo", "expect": "allowed", "envs": ["demo"], "method": "get", "api": "app", "path": "/x"}
    delete = next(p for p in MATRIX["probes"] if p["id"] == "N1-dbverify-delete")
    runner = fake_runner([(lambda a: "get" in a, (0, "", ""))])          # db-verify exists
    res = ev.run_probes({**MATRIX, "probes": [demo_only, delete]}, ctx("dev"), runner)
    assert [r["id"] for r in res] == ["N1-dbverify-delete"] and res[0]["outcome"] == "SKIPPED_PRESENT"
    assert not any(a[3] == "delete" for a in runner.calls)               # never deletes an existing db-verify


def jwt(claims):
    enc = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"h.{enc}.s"


@pytest.mark.parametrize("actions,ok", [(["push", "pull"], True), (["pull"], False), (["push", "pull", "delete"], False),
                                         (["push", "pull", "metadata_write"], False)])
def test_registry_push_probe_requires_push_and_forbids_delete_and_unlock(actions, ok):
    runner = fake_runner([(lambda a: a[:3] == ["az", "acr", "login"], (0, json.dumps({"accessToken": "refresh"}), ""))])
    http = lambda url, form: {"access_token": jwt({"access": [{"type": "repository", "name": "cdd096-probe", "actions": actions}]})}  # noqa: E731
    assert ev.registry_push_probe(ctx(), runner, http)["pass"] is ok


def test_same_image_probe_reapplies_the_current_image_and_reports_missing_linked_actions():
    denied = "(LinkedAuthorizationFailed) does not have permission to perform action 'Microsoft.ManagedIdentity/userAssignedIdentities/assign/action'"
    runner = fake_runner([(lambda a: "show" in a, (0, "img@sha256:abc\n", "")),
                          (lambda a: "update" in a and "noetva-dev-eus2-backend" in a, (1, "", denied)),
                          (lambda a: "update" in a, (0, "", ""))])
    res = {r["id"]: r for r in ev.same_image_probe(ctx(), runner)}
    assert res["P7-same-image-noetva-dev-eus2-frontend"]["pass"] is True
    assert res["P7-same-image-noetva-dev-eus2-backend"]["missingActions"] == ["Microsoft.ManagedIdentity/userAssignedIdentities/assign/action"]
    assert all("img@sha256:abc" in " ".join(a) for a in runner.calls if "update" in a)


def test_oidc_foreign_logins_must_fail_and_summary_is_fail_closed():
    assert ev.evaluate_oidc({"lifecycle": "failure"})[0]["pass"] is True
    assert ev.evaluate_oidc({"lifecycle": "success"})[0]["pass"] is False
    assert ev.evaluate_oidc({"lifecycle": "skipped"})[0]["pass"] is None
    assert ev.summarize([]) == (False, [])
    ok, _ = ev.summarize([{"id": "x", "expect": "denied", "outcome": "DENIED", "pass": True},
                          {"id": "y", "expect": "denied", "outcome": "SKIPPED_PRESENT", "pass": None}])
    assert ok


def test_main_refuses_without_subscription_and_same_image_needs_exact_confirm(capsys):
    assert ev.main(["run", "--environment", "dev"], runner=fake_runner([])) == 1
    runner = fake_runner([(lambda a: a[:3] == ["az", "account", "show"], (0, SUB, "")), (lambda a: True, (1, "", "AuthorizationFailed"))])
    assert ev.main(["run", "--environment", "dev", "--same-image-confirm", "PROBE-SAME-IMAGE-demo"], runner=runner) == 1
    out = capsys.readouterr().out
    assert SUB not in out                                                   # the subscription is never printed
