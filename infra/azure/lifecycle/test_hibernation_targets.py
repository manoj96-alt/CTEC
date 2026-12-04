"""LOCAL tests for hibernation_targets.py (CDD-095 s.10.5; CDD-097 s.8, s.10.2;
E97-1 s.6/C-6; E97-2 s.4.3). Pure data and predicates: no Azure, no network.
They prove the allowlist and classification logic, never Azure behaviour (V5)."""

import hashlib

import pytest

import hibernation_targets as tg

SUB = "00000000-0000-0000-0000-00000000c0de"
SUB_SHA = hashlib.sha256(SUB.encode()).hexdigest()


@pytest.fixture
def pinned(monkeypatch):
    monkeypatch.setattr(tg, "SUBSCRIPTION_ID_SHA256", SUB_SHA)


def live(env, rtype, name, **over):
    p = tg.prefix(env)
    doc = {"id": tg.expected_resource_id(SUB, env, rtype, name), "location": "East US 2",
           "tags": {"environment": env, "application": "noetva", "managed-by": "bicep", "cost-center": f"noetva-{env}"},
           "properties": {"managedEnvironmentId": tg.environment_id(SUB, env)}}
    if rtype == tg.ENV_TYPE:
        doc["properties"] = {}
    doc.update(over)
    assert p
    return doc


# ---- authority and the exact allowlist --------------------------------------

@pytest.mark.parametrize("env", ["prod", "staging", "production", ""])
def test_only_dev_and_demo_are_representable(env):
    with pytest.raises(tg.TargetRefused):
        tg.prefix(env)
    assert tg.guard_target(env, tg.APP_TYPE, "x", {}, workflow_environment=env)


def test_deletion_targets_are_exactly_the_ephemeral_tier_in_order():
    assert tg.deletion_targets("dev") == [
        (tg.APP_TYPE, "noetva-dev-eus2-frontend"), (tg.APP_TYPE, "noetva-dev-eus2-backend"),
        (tg.JOB_TYPE, "noetva-dev-eus2-migrate"), (tg.JOB_TYPE, "noetva-dev-eus2-db-verify"),
        (tg.ENV_TYPE, "noetva-dev-eus2-cae")]
    demo = tg.deletion_targets("demo")
    assert (tg.JOB_TYPE, "noetva-demo-eus2-golden-restore") in demo and demo[-1] == (tg.ENV_TYPE, "noetva-demo-eus2-cae")


@pytest.mark.parametrize("env", ["dev", "demo"])
def test_the_bootstrap_job_is_never_a_target(env, pinned):
    excluded = tg.EXCLUDED[env][0]
    assert excluded not in tg.deletion_targets(env)
    assert tg.is_excluded(env, *excluded)
    reasons = tg.guard_target(env, excluded[0], excluded[1], live(env, *excluded), workflow_environment=env)
    assert any("EXCLUDED" in r for r in reasons)


def test_subscription_hash_unset_refuses_every_destructive_guard_fail_closed():
    assert tg.SUBSCRIPTION_ID_SHA256 is None  # O-4: set only by a governed change before I3-RT
    reasons = tg.guard_target("dev", tg.APP_TYPE, "noetva-dev-eus2-backend", live("dev", tg.APP_TYPE, "noetva-dev-eus2-backend"),
                              workflow_environment="dev")
    assert any("SUBSCRIPTION_HASH_UNSET" in r for r in reasons)
    cert = {"id": tg.environment_id(SUB, "dev") + "/managedCertificates/c1", "properties": {"subjectName": "app.noetva.ai"}}
    assert any("SUBSCRIPTION_HASH_UNSET" in r for r in tg.guard_certificate("dev", cert, workflow_environment="dev"))


def test_guard_target_passes_only_for_the_exact_live_resource(pinned):
    name = "noetva-dev-eus2-backend"
    assert tg.guard_target("dev", tg.APP_TYPE, name, live("dev", tg.APP_TYPE, name), workflow_environment="dev") == []
    assert tg.guard_target("dev", tg.ENV_TYPE, "noetva-dev-eus2-cae", live("dev", tg.ENV_TYPE, "noetva-dev-eus2-cae"),
                           workflow_environment="dev") == []


@pytest.mark.parametrize("mutate, needle", [
    (lambda d: d.update(id=d["id"].replace(SUB, "11111111-1111-1111-1111-111111111111")), "another subscription"),
    (lambda d: d.update(id=d["id"] + "x"), "string-equal"),
    (lambda d: d.update(location="westus"), "location"),
    (lambda d: d["tags"].update(environment="demo"), "live tag"),
    (lambda d: d["properties"].update(managedEnvironmentId="/subscriptions/x/other"), "member"),
])
def test_guard_target_refuses_any_deviation(pinned, mutate, needle):
    name = "noetva-dev-eus2-backend"
    doc = live("dev", tg.APP_TYPE, name)
    mutate(doc)
    assert any(needle in r for r in tg.guard_target("dev", tg.APP_TYPE, name, doc, workflow_environment="dev"))


def test_guard_target_refuses_cross_environment_and_unlisted(pinned):
    name = "noetva-dev-eus2-backend"
    assert tg.guard_target("dev", tg.APP_TYPE, name, live("dev", tg.APP_TYPE, name), workflow_environment="demo")
    assert tg.guard_target("dev", tg.APP_TYPE, "noetva-dev-eus2-pg", live("dev", tg.APP_TYPE, "noetva-dev-eus2-pg"),
                           workflow_environment="dev")
    assert tg.guard_target("dev", tg.APP_TYPE, name, None, workflow_environment="dev")


def test_certificate_predicate(pinned):
    good = {"id": tg.environment_id(SUB, "dev") + "/managedCertificates/c1", "properties": {"subjectName": "api-dev.noetva.ai"}}
    assert tg.guard_certificate("dev", good, workflow_environment="dev") == []
    assert tg.guard_certificate("dev", dict(good, properties={"subjectName": "demo.noetva.ai"}), workflow_environment="dev")
    assert tg.guard_certificate("dev", dict(good, id=good["id"] + "/nested"), workflow_environment="dev")
    assert tg.guard_certificate("dev", dict(good, id=tg.environment_id(SUB, "demo") + "/managedCertificates/c1"), workflow_environment="dev")


def test_access_restoration_contract_is_exact():
    base = tg.access_restoration_contract("dev", c1_join=False, c3_secref=False)
    assert len(base) == 4 and all(k in ("cicd", "verifyExec") for k, *_ in base)
    assert len(tg.access_restoration_contract("demo", c1_join=True, c3_secref=True)) == 8


# ---- E-10 classification (E97-2 s.4.3/s.4.6) ----------------------------------

@pytest.mark.parametrize("env", ["dev", "demo"])
def test_permanent_expected_names_follow_the_frozen_templates(env):
    p = tg.prefix(env)
    names = {n for _, _, n in tg.permanent_expected(env)}
    for n in (f"{p}-pg", f"{p}-vnet", f"{p}.postgres.database.azure.com", f"{p}-nat", f"{p}-pip-nat", f"{p}-kv", f"noetva{env}eus2acr",
              f"{p}-log", f"{p}-ag-oncall", f"{p}-availability-suppression", f"{p}-alert-pg-storage", f"{p}-alert-pg-connections",
              f"{p}-alert-migration-job-failed", f"{p}-id-frontend", f"{p}-id-backend", f"{p}-id-migration", f"{p}-id-cicd",
              f"{p}-id-dbverify"):
        assert n in names
    assert tg.bootstrap_identity_name(env) in names and tg.bootstrap_identity_name(env).endswith("-identity")
    assert len(names) == 19


def test_no_permanent_resource_is_ever_a_deletion_target():
    for env in ("dev", "demo"):
        targets = set(tg.deletion_targets(env))
        assert not {(t, n) for _, t, n in tg.permanent_expected(env)} & targets


@pytest.mark.parametrize("rtype, name, cls", [
    ("Microsoft.App/containerApps", "noetva-dev-eus2-backend", "EPHEMERAL"),
    ("microsoft.app/managedenvironments", "noetva-dev-eus2-cae", "EPHEMERAL"),
    ("microsoft.app/managedenvironments/managedcertificates", "noetva-dev-eus2-cae/mc-x", "EPHEMERAL"),
    ("microsoft.app/jobs", "noetva-dev-eus2-db-bootstrap", "CONDITIONAL"),
    ("microsoft.keyvault/vaults", "noetva-dev-eus2-kv", "PERMANENT"),
    ("microsoft.managedidentity/userassignedidentities", "noetva-dev-eus2-db-bootstrap-identity", "PERMANENT"),
    ("microsoft.network/privatednszones/virtualnetworklinks", "noetva-dev-eus2.postgres.database.azure.com/noetva-dev-eus2-pg-dns-link",
     "PERMANENT_CHILD"),
    ("microsoft.keyvault/vaults", "noetva-dev-eus2-kv2", "UNCLASSIFIED"),
    ("microsoft.storage/storageaccounts", "anything", "UNCLASSIFIED"),
    ("microsoft.keyvault/vaults", "noetva-demo-eus2-kv", "UNCLASSIFIED"),
    ("microsoft.app/jobs", "noetva-dev-eus2-golden-restore", "UNCLASSIFIED"),
])
def test_listing_classification(rtype, name, cls):
    assert tg.classify_listed("dev", rtype, name) == cls


def test_names_are_case_sensitive_types_are_not():
    assert tg.classify_listed("dev", "MICROSOFT.KEYVAULT/VAULTS", "noetva-dev-eus2-kv") == "PERMANENT"
    assert tg.classify_listed("dev", "microsoft.keyvault/vaults", "NOETVA-DEV-EUS2-KV") == "UNCLASSIFIED"


def test_inventory_reads_cover_the_direct_rows():
    r = tg.inventory_reads("demo")
    assert r["subnetPostgres"] == "snet-postgres" and r["dnsLink"] == "noetva-demo-eus2-pg-dns-link"
    assert r["policyAssignment"] == "azco-db-verify-demo" and len(r["identities"]) == 6
