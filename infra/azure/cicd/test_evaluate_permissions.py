"""LOCAL tests for the CDD-096 effective-authorization evaluator. No Azure,
no network: every Azure call goes through a fake runner, the registry token
endpoint through a fake HTTP function."""

import base64
import json
import re
from pathlib import Path

import pytest

import evaluate_permissions as ev

MATRIX = json.loads(Path(__file__).with_name("cicd_permission_matrix.json").read_text())
SUB = "00000000-0000-0000-0000-00000000c0de"


# ---- outcome classification (structured codes only; fail-closed) --------------------

ARM_403 = 'Forbidden({"error":{"code":"AuthorizationFailed","message":"The client does not have authorization"}})'
KV_RBAC = '(Forbidden) Caller is not authorized.\nCode: Forbidden\nInner error: {\n  "code": "ForbiddenByRbac"\n}'
KV_FIREWALL = '(Forbidden) Client address is not authorized.\nCode: Forbidden\nInner error: {\n  "code": "ForbiddenByFirewall"\n}'


@pytest.mark.parametrize("rc,stderr,outcome", [
    (0, "", ev.ALLOWED),
    (1, ARM_403, ev.DENIED),
    (1, "(AuthorizationFailed) The client does not have authorization to perform action", ev.DENIED),
    (1, "(LinkedAuthorizationFailed) ... Microsoft.ManagedIdentity/userAssignedIdentities/assign/action", ev.DENIED),
    (1, "This request is not authorized to perform this operation using this permission.\nErrorCode:AuthorizationPermissionMismatch", ev.DENIED),
    (1, KV_RBAC, ev.DENIED),
    (1, 'Bad Request({"error":{"code":"InvalidRequestContent"}})', ev.INVALID_REQUEST),
    (1, "(ResourceNotFound) The Resource was not found", ev.NOT_FOUND),
    (1, "(SecretNotFound) A secret with (name/id) cdd096-absent-secret was not found", ev.NOT_FOUND),
    # never evidence of an RBAC denial (P1-V02)
    (1, "ERROR: Operation returned an invalid status 'Forbidden' (403)", ev.UNKNOWN),
    (1, "HTTP 403", ev.UNKNOWN),
    (1, "HTTP 400 Bad Request", ev.UNKNOWN),
    (1, "HTTP 404", ev.UNKNOWN),
    (1, KV_FIREWALL, ev.NETWORK_DENIED),
    (1, "This request is not authorized to perform this operation.\nErrorCode:AuthorizationFailure", ev.NETWORK_DENIED),
    (1, '{"error":{"code":"RequestDisallowedByPolicy"}}', ev.POLICY_DENIED),
    (1, '{"error":{"code":"ExpiredAuthenticationToken"}}', ev.AUTHN_FAILED),
    (1, "AADSTS700213: No matching federated identity record found", ev.AUTHN_FAILED),
    (1, "Please run 'az login' to setup account.", ev.AUTHN_FAILED),
    (124, "", ev.UNKNOWN),
    (124, ev.TIMEOUT_MARKER, ev.TIMEOUT),
    (1, '(AuthorizationFailed) ... {"code":"InvalidRequestContent"}', ev.UNKNOWN),          # conflicting codes
    (1, "connection reset by peer", ev.UNKNOWN),
    (1, "{not json", ev.UNKNOWN),
    (1, "", ev.UNKNOWN),
])
def test_classify(rc, stderr, outcome):
    assert ev.classify(rc, stderr) == outcome


@pytest.mark.parametrize("outcome", [ev.INVALID_REQUEST, ev.NOT_FOUND, ev.TIMEOUT, ev.UNKNOWN, ev.AUTHN_FAILED,
                                     ev.POLICY_DENIED, ev.NETWORK_DENIED, ev.ALLOWED])
def test_only_a_structured_rbac_denial_proves_denial(outcome):
    assert ev.satisfies("denied", outcome) is False
    assert ev.satisfies("denied", ev.DENIED) is True


def test_expectations_are_strict():
    assert ev.satisfies("allowed", ev.ALLOWED) is True and ev.satisfies("allowed", ev.NOT_FOUND) is False
    # a 400 is never proof of authorization: consistent at best (deferred), never PASS
    assert ev.satisfies("authorized-supporting", ev.INVALID_REQUEST) is None
    assert ev.satisfies("authorized-supporting", ev.ALLOWED) is False          # a malformed probe must never succeed
    assert ev.satisfies("authorized-supporting", ev.DENIED) is False
    assert ev.satisfies("authorized-supporting", ev.UNKNOWN) is False
    assert ev.satisfies("whatever", ev.ALLOWED) is False


def test_subprocess_timeout_is_classified_not_raised(monkeypatch):
    def boom(*a, **k):
        raise ev.subprocess.TimeoutExpired(cmd="az", timeout=1)
    monkeypatch.setattr(ev.subprocess, "run", boom)
    rc, _, err = ev.subprocess_runner(["az", "rest"])
    assert ev.classify(rc, err) == ev.TIMEOUT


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


def _contract(env="dev", c=()):
    p, sub = f"noetva-{env}-eus2", "/subscriptions/s"
    rg = f"{sub}/resourceGroups/rg-noetva-{env}"
    tables = f"{sub}/resourceGroups/rg-noetva-lifecycle/providers/Microsoft.Storage/storageAccounts/acct/tableServices/default/tables/"
    out = [asg("Noetva CICD Reader", rg),
           asg("Noetva CICD App Deployer", f"{rg}/providers/Microsoft.App/containerApps/{p}-backend"),
           asg("Noetva CICD App Deployer", f"{rg}/providers/Microsoft.App/containerApps/{p}-frontend"),
           asg("Noetva CICD Job Runner", f"{rg}/providers/Microsoft.App/jobs/{p}-migrate"),
           asg("AcrPush", f"{rg}/providers/Microsoft.ContainerRegistry/registries/noetva{env}eus2acr"),
           asg("Noetva AZCO Lifecycle Table Reader", tables + f"noetvalifecycle{env}"),
           asg("Noetva AZCO Lifecycle Table Writer", tables + f"noetvaownership{env}")]
    if env == "demo":
        out.append(asg("Noetva CICD Job Starter", f"{rg}/providers/Microsoft.App/jobs/noetva-demo-eus2-golden-restore"))
    if "C-1" in c:
        out.append(asg("Noetva CICD Environment Join", f"{rg}/providers/Microsoft.App/managedEnvironments/{p}-cae"))
    return out


@pytest.mark.parametrize("env", ["dev", "demo"])
def test_exact_assignment_contract(env):
    exp = MATRIX["expectedAssignments"]
    assert ev.evaluate_expected_assignments(_contract(env), exp, environment=env) == []
    assert ev.evaluate_expected_assignments(_contract(env, c=("C-1",)), exp, environment=env) == []   # pre-authorized C-*
    rg = f"/subscriptions/s/resourceGroups/rg-noetva-{env}/providers/"
    for role, scope in [("Noetva CICD Job Runner", f"Microsoft.App/jobs/noetva-{env}-eus2-db-verify"),
                        ("Noetva CICD Job Starter", f"Microsoft.App/jobs/noetva-{env}-eus2-db-bootstrap"),
                        ("Noetva CICD Identity Assign", f"Microsoft.ManagedIdentity/userAssignedIdentities/noetva-{env}-eus2-db-bootstrap-identity"),
                        ("Noetva CICD Secret Reference Read", f"Microsoft.App/jobs/noetva-{env}-eus2-db-bootstrap"),
                        ("Noetva AZCO Lifecycle Table Writer", f"Microsoft.Storage/storageAccounts/a/tableServices/default/tables/noetvalifecycle{env}")]:
        findings = ev.evaluate_expected_assignments(_contract(env) + [asg(role, rg + scope)], exp, environment=env)
        assert any(f.startswith("unexpected assignment") for f in findings), (role, scope)
    assert any(f.startswith("missing required") for f in ev.evaluate_expected_assignments(_contract(env)[1:], exp, environment=env))
    cond = _contract(env)
    cond[0] = {**cond[0], "condition": "@Resource[x] == 'y'"}
    assert any(f.startswith("conditional assignment") for f in ev.evaluate_expected_assignments(cond, exp, environment=env))
    if env == "dev":   # the demo-only golden starter is unexpected in dev
        extra = asg("Noetva CICD Job Starter", "/subscriptions/s/resourceGroups/rg-noetva-dev/providers/Microsoft.App/jobs/noetva-demo-eus2-golden-restore")
        assert ev.evaluate_expected_assignments(_contract(env) + [extra], exp, environment=env)


# ---- probe rendering and execution -----------------------------------------------------

def ctx(env="dev"):
    return ev.Context(env, SUB, "noetvaacct")


def test_existing_resources_are_only_ever_read():
    """P1-V01: every non-GET ARM probe targets a reserved cdd096 name (proven absent first)
    or the disposable probe job; every body is malformed JSON unless it is the isolated start."""
    with pytest.raises(json.JSONDecodeError):
        json.loads(MATRIX["invalidBody"])
    for probe in MATRIX["probes"]:
        if probe.get("kind", "arm") != "arm" or probe["method"] == "get":
            continue
        assert (probe.get("target") == "absent" and "cdd096" in probe["path"]) or \
            (probe.get("requiresIsolated") and "-cdd096-probe-job/" in probe["path"]), probe["id"]
        argv = ev.probe_argv(probe, ctx(), MATRIX)
        if probe.get("realStart"):
            assert probe.get("requiresIsolated"), probe["id"]
        elif probe["method"] in ("put", "patch", "post") and not probe.get("readOnly"):
            assert argv[argv.index("--body") + 1] == MATRIX["invalidBody"], probe["id"]


def test_no_probe_can_return_a_secret_value():
    for probe in MATRIX["probes"]:
        if probe.get("kind") == "secret-get":
            assert probe["secret"].startswith("cdd096-absent"), probe["id"]
        if probe.get("kind", "arm") == "arm" and re.search(r"/(listSecrets|listCredentials)$", probe["path"]):
            assert probe.get("target") == "absent" and "cdd096" in probe["path"], probe["id"]
    with pytest.raises(ValueError):
        ev.probe_argv({"id": "x", "kind": "secret-get", "vault": "{p}-kv", "secret": "postgres-admin-password"}, ctx(), MATRIX)
    meta = ev.probe_argv(next(p for p in MATRIX["probes"] if p.get("kind") == "secret-versions"), ctx(), MATRIX)
    assert "list-versions" in meta and "show" not in meta


def test_no_live_probe_starts_an_existing_job():
    for probe in MATRIX["probes"]:
        if probe.get("kind", "arm") == "arm" and probe["path"].endswith("/start"):
            assert probe.get("requiresIsolated") or (probe.get("target") == "absent" and "cdd096" in probe["path"]), probe["id"]


def test_absent_target_precheck_never_sends_the_request_when_the_target_exists():
    probes = [p for p in MATRIX["probes"] if p.get("target") == "absent"]
    runner = fake_runner([(lambda a: a[3] == "get", (0, "", ""))])        # every reserved name "exists"
    res = ev.run_probes({**MATRIX, "probes": probes}, ctx(), runner)
    assert {r["outcome"] for r in res} == {"PRECONDITION_TARGET_EXISTS"} and all(r["pass"] is False for r in res)
    assert all(a[3] == "get" for a in runner.calls)                        # nothing but the GET was sent
    for pre, sent in [("(ResourceNotFound)", True), (ARM_403, True), ("(InvalidRequestContent)", False), ("", False)]:
        runner = fake_runner([(lambda a: a[3] == "get", (1, "", pre)), (lambda a: True, (1, "", ARM_403))])
        res = ev.run_probes({**MATRIX, "probes": probes[:1]}, ctx(), runner)
        assert (len(runner.calls) == 2) is sent and (res[0]["pass"] is True) is sent, pre


def test_unreserved_absent_target_is_refused():
    probe = {"id": "X", "expect": "denied", "method": "put", "api": "app", "target": "absent",
             "path": "/subscriptions/{sub}/resourceGroups/rg-noetva-{env}/providers/Microsoft.App/jobs/{p}-db-verify"}
    runner = fake_runner([])
    res = ev.run_probes({**MATRIX, "probes": [probe]}, ctx(), runner)
    assert res[0]["outcome"] == "PRECONDITION_NOT_RESERVED" and not runner.calls


SAFE_JOB = {"name": "noetva-dev-eus2-cdd096-probe-job", "identity": {"type": "None"},
            "properties": {"configuration": {"triggerType": "Manual", "secrets": None, "registries": None},
                           "template": {"containers": [{"image": "mcr.microsoft.com/k8se/quickstart-jobs:latest", "env": []}]}}}


@pytest.mark.parametrize("mutate,reason", [
    (lambda j: j.update(name="noetva-dev-eus2-db-bootstrap"), "not the reserved"),
    (lambda j: j.update(identity={"type": "UserAssigned", "userAssignedIdentities": {"x": {}}}), "identity"),
    (lambda j: j["properties"]["configuration"].update(secrets=[{"name": "pg"}]), "secrets"),
    (lambda j: j["properties"]["configuration"].update(registries=[{"server": "x"}]), "registry"),
    (lambda j: j["properties"]["configuration"].update(triggerType="Schedule"), "Manual"),
    (lambda j: j["properties"]["template"]["containers"][0].update(env=[{"name": "P", "secretRef": "pg"}]), "secret"),
    (lambda j: j["properties"]["template"].update(volumes=[{"name": "v"}]), "volumes"),
])
def test_isolated_job_safety_check(mutate, reason):
    assert ev.isolated_job_safe(SAFE_JOB, ctx()) == []
    job = json.loads(json.dumps(SAFE_JOB))
    mutate(job)
    assert any(reason in r for r in ev.isolated_job_safe(job, ctx()))


def test_isolated_probes_run_only_when_the_operator_says_so_and_the_job_is_safe():
    iso = [p for p in MATRIX["probes"] if p.get("requiresIsolated")]
    runner = fake_runner([(lambda a: True, (1, "", "(AuthorizationFailed)"))])
    res = ev.run_probes({**MATRIX, "probes": iso}, ctx(), runner)
    assert {r["outcome"] for r in res} == {"NOT_RUN_NO_ISOLATED_JOB"} and not runner.calls
    runner = fake_runner([(lambda a: a[:4] == ["az", "containerapp", "job", "show"], (0, json.dumps(SAFE_JOB), "")),
                          (lambda a: True, (1, "", "(AuthorizationFailed)"))])
    res = ev.run_probes({**MATRIX, "probes": iso}, ctx(), runner, isolated=True)
    assert all(r["pass"] for r in res) and len(runner.calls) == len(iso) + 1
    unsafe = {**SAFE_JOB, "identity": {"type": "UserAssigned", "userAssignedIdentities": {"x": {}}}}
    runner = fake_runner([(lambda a: a[:4] == ["az", "containerapp", "job", "show"], (0, json.dumps(unsafe), ""))])
    res = ev.run_probes({**MATRIX, "probes": iso}, ctx(), runner, isolated=True)
    assert {r["outcome"] for r in res} == {"PRECONDITION_UNSAFE_PROBE_JOB"} and len(runner.calls) == 1   # never started
    runner = fake_runner([(lambda a: a[:4] == ["az", "containerapp", "job", "show"], (0, json.dumps(SAFE_JOB), "")),
                          (lambda a: True, (0, "", ""))])
    res = ev.run_probes({**MATRIX, "probes": iso}, ctx(), runner, isolated=True)
    assert all(r["pass"] is False and "DELETE" in r["action"] for r in res)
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
    read = ev.probe_argv(next(p for p in MATRIX["probes"] if p.get("kind") == "table-query"), ctx(), MATRIX)
    assert read[:4] == ["az", "storage", "entity", "query"]


def test_positive_table_write_is_never_reported_as_proven():
    probe = next(p for p in MATRIX["probes"] if p["id"] == "P6-ownership-write")
    res = ev.run_probes({**MATRIX, "probes": [probe]}, ctx(), fake_runner([(lambda a: True, (1, "", "ErrorCode:OutOfRangeInput"))]))
    assert res[0]["pass"] is None and res[0]["deferredTo"].startswith("P8")
    assert ev.summarize(res)[0] == ev.INCOMPLETE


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


def test_run_probes_marks_unexpected_success_of_a_malformed_probe_as_failure():
    probe = next(p for p in MATRIX["probes"] if p["id"] == "N1-N3-job-write")
    runner = fake_runner([(lambda a: a[3] == "get", (1, "", "(ResourceNotFound)")), (lambda a: True, (0, "", ""))])
    res = ev.run_probes({**MATRIX, "probes": [probe]}, ctx(), runner)
    assert res[0]["outcome"] == ev.ALLOWED and res[0]["pass"] is False


def test_demo_only_probes_are_skipped_in_dev():
    demo_only = {"id": "X-demo", "expect": "allowed", "envs": ["demo"], "method": "get", "api": "app", "path": "/x"}
    assert ev.run_probes({**MATRIX, "probes": [demo_only]}, ctx("dev"), fake_runner([])) == []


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
    assert ev.summarize([])[0] == ev.FAIL
    ok = {"id": "x", "expect": "denied", "outcome": "DENIED", "pass": True}
    assert ev.summarize([ok])[0] == ev.PASS
    assert ev.summarize([ok, {"id": "y", "expect": "denied", "outcome": "NOT_RUN", "pass": None}])[0] == ev.INCOMPLETE
    assert ev.summarize([ok, {"id": "z", "expect": "denied", "outcome": "UNKNOWN", "pass": False}])[0] == ev.FAIL


ACCOUNT = json.dumps({"id": SUB, "user": "11111111-2222-3333-4444-555555555555", "type": "servicePrincipal"})


def _acct(out):
    return (lambda a: a[:3] == ["az", "account", "show"], (0, out, ""))


def test_main_refuses_unless_the_active_principal_is_the_cicd_identity(capsys, monkeypatch):
    monkeypatch.setenv("NOETVA_PROBE_EXPECTED_CLIENT_ID", "11111111-2222-3333-4444-555555555555")
    assert ev.main(["run", "--environment", "dev"], runner=fake_runner([])) == 1
    foreign = json.dumps({"id": SUB, "user": "99999999-0000-0000-0000-000000000000", "type": "servicePrincipal"})
    runner = fake_runner([_acct(foreign)])
    assert ev.main(["run", "--environment", "dev"], runner=runner) == 1 and len(runner.calls) == 1   # nothing probed
    human = json.dumps({"id": SUB, "user": "11111111-2222-3333-4444-555555555555", "type": "user"})
    assert ev.main(["run", "--environment", "dev"], runner=fake_runner([_acct(human)])) == 1
    monkeypatch.delenv("NOETVA_PROBE_EXPECTED_CLIENT_ID")
    assert ev.main(["run", "--environment", "dev"], runner=fake_runner([_acct(ACCOUNT)])) == 1
    out = capsys.readouterr().out
    assert SUB not in out and "11111111" not in out and "99999999" not in out


def test_main_same_image_needs_exact_confirm_and_run_without_it_is_incomplete(capsys, monkeypatch):
    monkeypatch.setenv("NOETVA_PROBE_EXPECTED_CLIENT_ID", "11111111-2222-3333-4444-555555555555")
    runner = fake_runner([_acct(ACCOUNT)])
    assert ev.main(["run", "--environment", "dev", "--same-image-confirm", "PROBE-SAME-IMAGE-demo"], runner=runner) == 1
    assert not runner.calls                                                 # refused before anything was called
    assert ev.main(["run", "--environment", "dev"], runner=fake_runner([_acct(ACCOUNT), (lambda a: True, (1, "", ARM_403))])) == 1
    out = capsys.readouterr().out
    assert "VERDICT FAIL" in out and SUB not in out


def test_full_run_with_every_expectation_met_is_incomplete_without_p7_and_isolated(capsys, monkeypatch):
    monkeypatch.setenv("NOETVA_PROBE_EXPECTED_CLIENT_ID", "11111111-2222-3333-4444-555555555555")
    allowed_paths = [ctx().fill(p["path"]) + "?" for p in MATRIX["probes"] if p["expect"] == "allowed" and "path" in p]

    def runner(argv):
        if argv[:3] == ["az", "account", "show"]:
            return 0, ACCOUNT, ""
        if argv[:3] == ["az", "acr", "login"]:
            return 0, json.dumps({"accessToken": "refresh"}), ""
        if argv[:4] == ["az", "storage", "entity", "query"]:
            return 0, "", ""
        if argv[:4] == ["az", "storage", "entity", "insert"]:
            return (1, "", "ErrorCode:OutOfRangeInput") if "noetvaownershipdev" in argv else (1, "", "ErrorCode:AuthorizationPermissionMismatch")
        if argv[:3] == ["az", "keyvault", "secret"]:
            return 1, "", KV_RBAC
        url = argv[argv.index("--url") + 1] if "--url" in argv else ""
        if argv[3] == "get" and any(path in url for path in allowed_paths):
            return 0, "", ""
        if argv[3] == "get" and "rg-noetva-demo" not in url:
            return 1, "", "(ResourceNotFound)"                               # every reserved name is absent
        return 1, "", ARM_403
    http = lambda url, form: {"access_token": jwt({"access": [{"actions": ["push", "pull"]}]})}
    assert ev.main(["run", "--environment", "dev", "--storage-account", "acct", "--foreign-login", "lifecycle=failure",
                    "--foreign-login", "verify-exec=failure", "--foreign-login", "other-environment=failure"],
                   runner=runner, http=http) == 2
    out = capsys.readouterr().out
    assert "FAIL " not in out and "VERDICT INCOMPLETE" in out
    deferred = {line.split()[1] for line in out.splitlines() if line.startswith("DEFER")}
    assert deferred == {"P6-ownership-write", "P7-same-image", "N3-start-unassigned-job", "N4i-attach-protected-identity"}
