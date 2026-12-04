"""LOCAL tests for manifest.py (CDD-095 s.14; CDD-097 s.6, s.8, s.10.2, s.12;
erratum E97-2 s.4) and the restricted lc_json evaluator (E97-2 s.3.1.3).
In-process only: no Azure, no network. They prove capture, validation, revision,
attestation, access-restoration, E-10 and P-7 logic, never Azure behaviour (V5)."""

import copy
import hashlib
import json
import random
import re
import subprocess
import sys
from pathlib import Path

import pytest

import hibernation_targets as tg
import lifecycle_cli as cli
import manifest as mf

SUB = "00000000-0000-0000-0000-00000000c0de"
SUB_SHA = hashlib.sha256(SUB.encode()).hexdigest()
def verify_image(env="dev"):
    return f"noetva{env}eus2acr.azurecr.io/noetva/db-verify@sha256:" + "d" * 64


VERIFY_IMAGE = verify_image()
CONTRACT = "c" * 64
HERE = Path(__file__).parent
PRINCIPAL_CICD = "00000000-0000-0000-0000-0000000000e1"


@pytest.fixture(autouse=True)
def pinned(monkeypatch):
    monkeypatch.setattr(tg, "SUBSCRIPTION_ID_SHA256", SUB_SHA)


def rid(env, rtype, name, sub=SUB):
    return f"/subscriptions/{sub}/resourceGroups/rg-noetva-{env}/providers/{rtype}/{name}"


def ident(env, n):
    return rid(env, "Microsoft.ManagedIdentity/userAssignedIdentities", f"noetva-{env}-eus2-{n}")


def kv_url(env, secret):
    return f"https://noetva-{env}-eus2-kv.vault.azure.net/secrets/{secret}"


def image(env, repo, ch):
    return f"noetva{env}eus2acr.azurecr.io/{repo}@sha256:" + ch * 64


def app_doc(env, app, *, ch):
    identity = ident(env, f"id-{app}")
    env_vars, secrets, command = [], [], None
    if app == "backend":
        env_vars = [{"name": "CTEC_ENVIRONMENT", "value": "development"}, {"name": "CTEC_LOG_LEVEL", "value": "INFO"},
                    {"name": "CTEC_CORS_ORIGINS", "value": json.dumps([f"https://{tg.STABLE_HOSTNAMES[env]['frontend']}"])},
                    {"name": "CTEC_OIDC_ISSUER", "value": "https://issuer.example/"}, {"name": "CTEC_OIDC_AUDIENCE", "value": "noetva-api"},
                    {"name": "CTEC_OIDC_JWKS_URL", "value": "https://issuer.example/keys"}, {"name": "CTEC_OIDC_SCOPE_CLAIM", "value": "scp"},
                    {"name": "CTEC_OIDC_TENANT_CLAIM", "value": "tid"}, {"name": "CTEC_RUNTIME_HANDOFF_KEY_ID", "value": "primary"},
                    {"name": "CTEC_DATABASE_URL", "secretRef": "ctec-database-url"},
                    {"name": "CTEC_RUNTIME_HANDOFF_KEY", "secretRef": "ctec-runtime-handoff-key"}]
        secrets = [{"name": "ctec-database-url", "keyVaultUrl": kv_url(env, "ctec-database-url"), "identity": identity},
                   {"name": "ctec-runtime-handoff-key", "keyVaultUrl": kv_url(env, "ctec-runtime-handoff-key"), "identity": identity}]
        command = mf.BACKEND_COMMAND
    host = tg.STABLE_HOSTNAMES[env][app]
    return {"id": rid(env, "Microsoft.App/containerApps", f"noetva-{env}-eus2-{app}"),
            "identity": {"userAssignedIdentities": {identity: {}}},
            "properties": {"template": {"containers": [{"name": f"noetva-{env}-eus2-{app}", "image": image(env, f"noetva/{app}", ch),
                                                         "command": command, "env": env_vars}],
                                        "scale": {"minReplicas": 0, "maxReplicas": 2}},
                           "configuration": {"secrets": secrets, "ingress": {"customDomains": [
                               {"name": host, "bindingType": "SniEnabled",
                                "certificateId": f"/x/managedCertificates/mc-{app}"}]}}}}


def job_doc(env, name, ident_name, secret_url, ch):
    identity = ident(env, ident_name)
    return {"id": rid(env, "Microsoft.App/jobs", f"noetva-{env}-eus2-{name}"),
            "identity": {"userAssignedIdentities": {identity: {}}},
            "properties": {"template": {"containers": [{"name": name, "image": image(env, "noetva/backend", ch),
                                                         "env": [{"name": "CTEC_DATABASE_URL", "secretRef": "ctec-database-url"}]}]},
                           "configuration": {"secrets": [{"name": "ctec-database-url", "keyVaultUrl": kv_url(env, secret_url),
                                                          "identity": identity}]}}}


def access_rows(env, *, c1=False, c3=False):
    roles = {"Noetva CICD App Deployer": "1", "Noetva CICD Job Runner": "2", "Noetva CICD Job Starter": "3",
             "Noetva CICD Environment Join": "4", "Noetva CICD Secret Reference Read": "5", "Noetva AZCO Verify Executor": "6"}
    principals = {"cicd": PRINCIPAL_CICD, "verifyExec": "00000000-0000-0000-0000-0000000000e2"}
    out = []
    for key, role, stype, sname in tg.access_restoration_contract(env, c1_join=c1, c3_secref=c3):
        out.append({"principalKey": key, "roleName": role, "scopeType": stype, "scopeName": sname, "principalId": principals[key],
                    "roleDefinitionId": f"/subscriptions/{SUB}/providers/Microsoft.Authorization/roleDefinitions/"
                                        + "00000000-0000-0000-0000-00000000000" + roles[role]})
    return {"c1Join": c1, "c3SecRef": c3, "assignments": sorted(out, key=lambda a: (a["scopeName"], a["roleName"]))}


def inventory_parts(env, sub=SUB):
    rg = f"/subscriptions/{sub}/resourceGroups/rg-noetva-{env}"
    listing = [{"id": rid(env, t, n, sub), "type": t, "provisioningState": "Succeeded"} for _, t, n in tg.permanent_expected(env)]
    listing += [{"id": rid(env, t, n, sub), "type": t, "provisioningState": "Succeeded"} for t, n in tg.deletion_targets(env)]
    p = tg.prefix(env)
    vnet = rid(env, "Microsoft.Network/virtualNetworks", f"{p}-vnet", sub)
    kv = rid(env, "Microsoft.KeyVault/vaults", f"{p}-kv", sub)
    secrets = [{"id": f"{kv}/secrets/{n}", "enabled": True, "updated": 1700000000}
               for n in ("ctec-database-url", "ctec-runtime-handoff-key", "ctec-migration-database-url", "ctec-verify-database-url",
                         "ctec-verify-fingerprint-key", "postgres-admin-password")]
    identities = {n: {"id": rid(env, "Microsoft.ManagedIdentity/userAssignedIdentities", n, sub), "principalId": "pid-" + n}
                  for n in tg.inventory_reads(env)["identities"]}
    assignments = [
        {"id": f"{rg}/providers/Microsoft.Authorization/roleAssignments/a1", "principalId": "pid-life", "roleDefinitionId": "/r/op", "scope": rg},
        {"id": f"{kv}/providers/Microsoft.Authorization/roleAssignments/a2", "principalId": "pid-backend", "roleDefinitionId": "/r/kvsu", "scope": kv},
        {"id": f"/subscriptions/{sub}/providers/Microsoft.Authorization/roleAssignments/a3", "principalId": "pid-owner",
         "roleDefinitionId": "/r/owner", "scope": f"/subscriptions/{sub}"},
        {"id": rid(env, "Microsoft.App/containerApps", f"{p}-backend", sub) + "/providers/Microsoft.Authorization/roleAssignments/a4",
         "principalId": "pid-cicd", "roleDefinitionId": "/r/app", "scope": rid(env, "Microsoft.App/containerApps", f"{p}-backend", sub)},
    ]
    lifecycle = {
        "resourceGroup": {"id": rg, "provisioningState": "Succeeded"}, "listing": listing,
        "subnetPostgres": {"id": f"{vnet}/subnets/snet-postgres", "provisioningState": "Succeeded",
                           "delegations": ["Microsoft.DBforPostgreSQL/flexibleServers"], "addressPrefix": "10.0.2.0/24"},
        "dnsLink": {"id": rid(env, "Microsoft.Network/privateDnsZones", f"{p}.postgres.database.azure.com", sub)
                    + f"/virtualNetworkLinks/{p}-pg-dns-link", "provisioningState": "Succeeded", "virtualNetwork": vnet,
                    "registrationEnabled": False},
        "secrets": secrets, "identities": identities, "roleAssignments": assignments,
        "policyAssignment": {"id": f"{rg}/providers/Microsoft.Authorization/policyAssignments/azco-db-verify-{env}",
                             "policyDefinitionId": f"/subscriptions/{sub}/providers/Microsoft.Authorization/policyDefinitions/azco-db-verify",
                             "enforcementMode": "Default"},
        "budgets": [{"id": f"{rg}/providers/Microsoft.Consumption/budgets/{p}-budget"}],
    }
    ws = rid(env, "Microsoft.OperationalInsights/workspaces", f"{p}-log", sub)
    hibernation = {
        "subnetContainerApps": {"id": f"{vnet}/subnets/snet-container-apps", "provisioningState": "Succeeded",
                                "delegations": ["Microsoft.App/environments"], "addressPrefix": "10.0.0.0/23"},
        "diagnosticSettings": {
            "keyVault": {"id": f"{kv}/providers/microsoft.insights/diagnosticSettings/diag-to-log-analytics", "workspaceId": ws},
            "registry": {"id": rid(env, "Microsoft.ContainerRegistry/registries", tg.acr_name(env), sub)
                         + "/providers/microsoft.insights/diagnosticSettings/diag-to-log-analytics", "workspaceId": ws}},
    }
    return lifecycle, hibernation


def observed(env):
    lifecycle, hibernation = inventory_parts(env)
    golden = job_doc(env, "golden-restore", "id-backend", "ctec-database-url", "e") if env == "demo" else None
    return {"subscriptionId": SUB, "backend": app_doc(env, "backend", ch="a"), "frontend": app_doc(env, "frontend", ch="b"),
            "migrate": job_doc(env, "migrate", "id-migration", "ctec-migration-database-url", "c"), "goldenRestore": golden,
            "dbVerify": {"properties": {"template": {"containers": [{"image": verify_image(env)}]}}},
            "environment": {"properties": {"customDomainConfiguration": {"customDomainVerificationId": "F" * 64}}},
            "customDomains": {a: {"hostname": tg.STABLE_HOSTNAMES[env][a], "certificateName": f"mc-{a}"} for a in ("frontend", "backend")},
            "migrationAlert": {"enabled": True}, "accessRestoration": access_rows(env),
            "inventory": {"LIFECYCLE": lifecycle, "HIBERNATION": hibernation}}


def build(env="dev", obs=None, generation=3):
    return mf.build_manifest(environment=env, generation=generation, operation_id="0f1e2d3c-4b5a-4968-8776-a5b4c3d2e1f0",
                             captured_at="2026-12-04T10:00:00+00:00", run_id="123", subscription_id=SUB, observed=obs or observed(env),
                             verify_image=verify_image(env), verify_contract_sha256=CONTRACT,
                             trusted_fingerprint={"contentFingerprint": "a" * 64, "schemaFingerprint": "b" * 64, "specVersion": "1",
                                                  "fingerprintAt": "2026-12-01T00:00:00+00:00"})


def validate(m, env="dev"):
    return mf.validate_manifest(m, environment=env, verify_image=verify_image(env), verify_contract_sha256=CONTRACT,
                                subscription_id_sha256=SUB_SHA)


# ---- schema and capture ------------------------------------------------------

def test_schema_uses_only_supported_keywords_and_is_closed():
    for name in ("manifest_schema.json", "status_schema_v1.json"):
        schema = json.loads((HERE / name).read_text())
        assert mf.unsupported_keywords(schema) == set()
        assert schema["additionalProperties"] is False


@pytest.mark.parametrize("env", ["dev", "demo"])
def test_capture_builds_a_valid_manifest(env):
    m = build(env)
    assert validate(m, env) == []
    assert mf.canonical_bytes(m) == mf.canonical_bytes(json.loads(mf.canonical_bytes(m)))


def test_manifest_carries_no_identifier_of_the_inventory():
    text = json.dumps(build()["persistentInventory"])
    assert "/subscriptions/" not in text and "pid-" not in text and "ctec-" not in text
    assert set(build()["persistentInventory"]) == {"schema", "sha256", "parts", "rowCount", "rowDigests"}


@pytest.mark.parametrize("mutate, needle", [
    (lambda m: m["backend"].update(corsOrigins="postgres://u:secret@host/db"), "secret-like"),
    (lambda m: m["backend"].update(oidcIssuer="https://noetva-demo-eus2-x/"), "cross-environment"),
    (lambda m: m.update(subscriptionIdSha256="0" * 64), "subscription hash"),
    (lambda m: m["images"].update(dbVerify="other@sha256:" + "e" * 64), "db-verify image|pattern"),
    (lambda m: m["identities"].update(backend=m["identities"]["frontend"]), "E-8"),
    (lambda m: m["secretRefs"]["backend"].pop(), "named-secret"),
    (lambda m: m["accessRestoration"]["assignments"].pop(), "E-9|items"),
    (lambda m: m["customDomains"]["frontend"].update(hostname="www.noetva.ai"), "G-1|allowed value"),
    (lambda m: m["backend"].update(corsOrigins='["*"]'), "CORS"),
    (lambda m: m.update(excluded=[]), "excluded"),
    (lambda m: m["persistentInventory"].update(sha256="x"), "pattern"),
])
def test_validation_refuses_tampering(mutate, needle):
    m = build()
    mutate(m)
    assert any(any(n in r for n in needle.split("|")) for r in validate(m)), validate(m)


def test_capture_refuses_inline_secret_and_unpinned_image():
    obs = observed("dev")
    obs["backend"]["properties"]["configuration"]["secrets"][0] = {"name": "x", "value": "y"}
    with pytest.raises(mf.ManifestRefused):
        build(obs=obs)
    obs = observed("dev")
    obs["frontend"]["properties"]["template"]["containers"][0]["image"] = "noetvadeveus2acr.azurecr.io/noetva/frontend:latest"
    with pytest.raises(mf.ManifestRefused):
        build(obs=obs)


def test_golden_restore_exists_exactly_in_demo():
    obs = observed("dev")
    obs["goldenRestore"] = job_doc("dev", "golden-restore", "id-backend", "ctec-database-url", "e")
    with pytest.raises(mf.ManifestRefused):
        build(obs=obs)


# ---- E-10 inventory (E97-2 s.4.5/s.4.6) ---------------------------------------

def parts():
    return inventory_parts("dev")


def digests(lc, hb):
    return mf.inventory_digests("dev", lc, hb)


def test_inventory_rows_cover_every_required_class_and_exclude_ephemeral_and_inherited():
    lc, hb = parts()
    rows = mf.inventory_rows("dev", lc, hb)
    classes = {r["class"] for r in rows}
    assert {"R1", "R2", "R5", "R6", "R7", "R8", "R9", "R10", "R11", "R12", "R13", "R15", "R16", "R17", "R18", "R19", "R20", "R21",
            "R22", "R23"} == classes
    ids = " ".join(r["fields"]["id"] for r in rows)
    assert "containerapps/noetva-dev-eus2-backend" not in ids and "roleassignments/a3" not in ids and "roleassignments/a4" not in ids
    assert all(set(r["fields"]) <= {"id", "type", "provisioningState", "principalId", "delegations", "addressPrefix", "virtualNetwork",
                                    "registrationEnabled", "enabled", "updated", "roleDefinitionId", "scope", "policyDefinitionId",
                                    "enforcementMode", "workspaceId"} for r in rows)


@pytest.mark.parametrize("mutate, code", [
    (lambda lc, hb: lc["listing"].pop(0), "E10-MISSING"),
    (lambda lc, hb: lc.update(listing=None), "E10-UNREADABLE"),
    (lambda lc, hb: lc["listing"].append({"id": rid("dev", "Microsoft.Storage/storageAccounts", "x"), "type": "x", "provisioningState": "Succeeded"}),
     "E10-UNCLASSIFIED"),
    (lambda lc, hb: lc["listing"][0].update(provisioningState=None), "E10-INCOMPLETE"),
    (lambda lc, hb: lc["listing"].append(dict(lc["listing"][0])), "E10-INCOMPLETE"),
    (lambda lc, hb: lc["listing"][0].update(id=lc["listing"][0]["id"].replace("rg-noetva-dev", "rg-noetva-demo")), "E10-SCOPE"),
    (lambda lc, hb: lc.update(subnetPostgres=None), "E10-UNREADABLE"),
    (lambda lc, hb: lc["subnetPostgres"].update(id=lc["subnetPostgres"]["id"].replace("snet-postgres", "snet-other")), "E10-MISSING"),
    (lambda lc, hb: lc["dnsLink"].update(virtualNetwork="/subscriptions/x/resourceGroups/y/providers/Microsoft.Network/virtualNetworks/z"),
     "E10-MISSING"),
    (lambda lc, hb: lc.update(secrets=None), "E10-UNREADABLE"),
    (lambda lc, hb: lc["identities"].pop("noetva-dev-eus2-id-cicd"), "E10-UNREADABLE"),
    (lambda lc, hb: lc.update(policyAssignment=None), "E10-UNREADABLE"),
    (lambda lc, hb: lc["policyAssignment"].update(id=lc["policyAssignment"]["id"].replace("azco-db-verify-dev", "other")), "E10-MISSING"),
    (lambda lc, hb: lc.update(budgets=None), "E10-UNREADABLE"),
    (lambda lc, hb: hb.update(subnetContainerApps=None), "E10-UNREADABLE"),
    (lambda lc, hb: hb["diagnosticSettings"]["keyVault"].update(workspaceId="/subscriptions/x/resourceGroups/y/providers/a/b/c"), "E10-MISSING"),
    (lambda lc, hb: lc["resourceGroup"].update(id="/subscriptions/x/resourceGroups/rg-noetva-demo"), "E10-INCOMPLETE"),
])
def test_inventory_refuses_missing_unreadable_incomplete_unclassified(mutate, code):
    lc, hb = parts()
    mutate(lc, hb)
    with pytest.raises(mf.InventoryRefused) as e:
        digests(lc, hb)
    assert str(e.value).startswith(code)


def test_inventory_refusals_never_echo_identifiers():
    lc, hb = parts()
    lc["listing"].append({"id": rid("dev", "Microsoft.Storage/storageAccounts", "secretname"), "type": "x", "provisioningState": "Succeeded"})
    with pytest.raises(mf.InventoryRefused) as e:
        digests(lc, hb)
    assert "secretname" not in str(e.value) and SUB not in str(e.value)


def test_inventory_digest_ignores_volatile_fields_and_ordering():
    lc, hb = parts()
    base = digests(lc, hb)
    lc2, hb2 = copy.deepcopy(lc), copy.deepcopy(hb)
    random.Random(7).shuffle(lc2["listing"])
    for item in lc2["listing"]:
        item.update(tags={"x": "y"}, changedTime="2030-01-01")
    lc2["listing"][0]["type"] = lc2["listing"][0]["type"].upper()
    assert digests(lc2, hb2)["sha256"] == base["sha256"]


@pytest.mark.parametrize("mutate", [
    lambda lc, hb: lc["secrets"][0].update(updated=1800000000),               # a new secret version
    lambda lc, hb: lc["secrets"].pop(),                                     # a secret deleted
    lambda lc, hb: lc["identities"]["noetva-dev-eus2-id-backend"].update(principalId="pid-recreated"),
    lambda lc, hb: lc["roleAssignments"].append(dict(lc["roleAssignments"][0], id=lc["roleAssignments"][0]["id"] + "x")),
    lambda lc, hb: lc["policyAssignment"].update(enforcementMode="DoNotEnforce"),
    lambda lc, hb: lc["budgets"].clear(),
    lambda lc, hb: hb["subnetContainerApps"].update(addressPrefix="10.9.0.0/23"),
    lambda lc, hb: lc["listing"][3].update(provisioningState="Failed"),
])
def test_recompute_detects_any_change_without_naming_it(mutate):
    lc, hb = parts()
    m = build()
    m["persistentInventory"] = digests(lc, hb)
    assert mf.inventory_recompute(m, "dev", lc, hb) == []
    mutate(lc, hb)
    reasons = mf.inventory_recompute(m, "dev", lc, hb)
    assert reasons and reasons[0].startswith("E10-RECOMPUTE-MISMATCH") and "/subscriptions/" not in reasons[0]


def test_referenced_secrets_must_be_captured_and_enabled():
    obs = observed("dev")
    obs["inventory"]["LIFECYCLE"]["secrets"][0]["enabled"] = False
    with pytest.raises(mf.ManifestRefused, match="E10-SECRET-REFERENCE"):
        build(obs=obs)


def test_key_vault_page_with_a_value_refuses_without_echo():
    page = {"value": [{"id": "/x/secrets/s1", "properties": {"attributes": {"enabled": True, "updated": 1}, "value": "TOPSECRET"}}]}
    with pytest.raises(mf.InventoryRefused) as e:
        mf.inventory_page_filter("kv-secrets", page)
    assert str(e.value).startswith("E10-KV-VALUE-PRESENT") and "TOPSECRET" not in str(e.value)


def test_page_filters_allowlist_fields_and_validate_next_link():
    page = {"value": [{"id": "/x/secrets/s1", "properties": {"attributes": {"enabled": True, "updated": 1, "created": 0, "exp": 9},
                                                              "contentType": "t", "secretUri": "https://v/secrets/s1"}, "tags": {"a": "b"}}],
            "nextLink": "https://management.azure.com/next"}
    out = mf.inventory_page_filter("kv-secrets", page)
    assert out == {"rows": [{"id": "/x/secrets/s1", "enabled": True, "updated": 1}], "nextLink": "https://management.azure.com/next"}
    with pytest.raises(mf.InventoryRefused):
        mf.inventory_page_filter("kv-secrets", dict(page, nextLink="https://evil.example/next"))
    budget = {"value": [{"id": "/b", "properties": {"amount": 100, "notifications": {"n": {"contactEmails": ["a@b"]}}}}]}
    assert mf.inventory_page_filter("budgets", budget)["rows"] == [{"id": "/b"}]
    with pytest.raises(mf.InventoryRefused):
        mf.inventory_page_filter("budgets", {"nope": []})


def test_canonical_id_lowercases_types_not_names():
    a = mf.canonical_id(f"/subscriptions/{SUB}/resourceGroups/rg-noetva-dev/providers/Microsoft.Network/privateDnsZones/Z/virtualNetworkLinks/L")
    assert a == f"/subscriptions/{SUB}/resourcegroups/rg-noetva-dev/providers/microsoft.network/privatednszones/Z/virtualnetworklinks/L"


# ---- P-7 PostgreSQL configuration (E97-2 s.4.4) ---------------------------------

def test_pg_contract_equals_the_bicep_declarations():
    src = (HERE.parent / "modules" / "postgresql.bicep").read_text()
    for name, value in mf.PG_GOVERNED_CONFIGURATION.items():
        assert re.search(rf"name: '{re.escape(name)}'\s*\n\s*properties: \{{\s*\n\s*value: '{re.escape(value)}'", src), name


@pytest.mark.parametrize("obs, ok", [
    ({"require_secure_transport": "on", "azure.extensions": "pgcrypto"}, True),
    ({"require_secure_transport": "ON", "azure.extensions": "PGCRYPTO"}, True),
    ({"require_secure_transport": "off", "azure.extensions": "pgcrypto"}, False),
    ({"require_secure_transport": "on", "azure.extensions": "pgcrypto,dblink"}, False),
    ({"require_secure_transport": "on", "azure.extensions": ""}, False),
    ({"require_secure_transport": "on"}, False),
    ({}, False),
])
def test_pg_configuration_contract(obs, ok):
    reasons = mf.evaluate_pg_configuration(obs)
    assert (reasons == []) is ok
    assert all("pgcrypto" not in r and "dblink" not in r for r in reasons)


# ---- Resume parameters and AM-R1 revision integrity ------------------------------

@pytest.mark.parametrize("suffix, ok", [("azco-3", True), ("azco-4", False), ("azco-03", False), ("azco-0", False), ("x-3", False)])
def test_revision_suffix_is_exactly_this_generation(suffix, ok):
    m = build()
    if ok:
        assert mf.resume_parameters(m, stage="None", revision_suffix=suffix)["parameters"]["revisionSuffix"]["value"] == suffix
    else:
        with pytest.raises(mf.ManifestRefused):
            mf.resume_parameters(m, stage="None", revision_suffix=suffix)


@pytest.mark.parametrize("g, ok", [(1, True), (999999, True), (1000000, False), (0, False)])
def test_suffix_regex_bounds(g, ok):
    assert bool(mf.SUFFIX.match(f"azco-{g}")) is ok


def live_app(m, app, stage):
    tmpl, _ = mf.expected_app(m, app, stage=stage)
    env, g = m["environment"], m["generation"]
    p = tg.prefix(env)
    name = f"{p}-{app}--azco-{g}"
    port = 8000 if app == "backend" else 3000
    containers = [{"name": c["name"], "image": c["image"], "command": c["command"], "args": None,
                   "env": [{"name": e[0], "value": e[1]} if e[1] is not None else {"name": e[0], "secretRef": e[2]} for e in c["env"]],
                   "resources": {"cpu": 0.5, "memory": "1Gi"},
                   "probes": [{"type": t, "httpGet": {"path": path, "port": prt}} for t, path, prt in c["probes"]]} for c in tmpl["containers"]]
    template = {"revisionSuffix": f"azco-{g}", "containers": containers,
                "scale": {"minReplicas": tmpl["scale"]["minReplicas"], "maxReplicas": tmpl["scale"]["maxReplicas"],
                          "rules": [{"name": "http-concurrency", "http": {"metadata": {"concurrentRequests": "50"}}}]}}
    identity = m["identities"][app]
    kv = f"https://{p}-kv.vault.azure.net/secrets/"
    secrets = [{"name": s, "keyVaultUrl": kv + s, "identity": identity} for s in (("ctec-database-url", "ctec-runtime-handoff-key")
                                                                                  if app == "backend" else ())]
    host = m["customDomains"][app]
    domains = [] if stage == "None" else [{"name": host["hostname"], "bindingType": "SniEnabled" if stage == "SniEnabled" else "Disabled",
                                           "certificateId": f"/y/managedCertificates/{host['certificateName']}" if stage == "SniEnabled" else None}]
    doc = {"identity": {"userAssignedIdentities": {identity: {}}},
           "properties": {"template": template, "workloadProfileName": "Consumption", "provisioningState": "Succeeded",
                          "latestRevisionName": name, "latestReadyRevisionName": name,
                          "configuration": {"activeRevisionsMode": "Single", "secrets": secrets,
                                            "registries": [{"server": f"{tg.acr_name(env)}.azurecr.io", "identity": identity}],
                                            "ingress": {"external": True, "targetPort": port, "transport": "Auto", "allowInsecure": False,
                                                        "customDomains": domains}}}}
    revs = [{"name": name, "properties": {"template": copy.deepcopy(template), "provisioningState": "Provisioned"}}]
    return doc, revs


@pytest.mark.parametrize("app", ["backend", "frontend"])
def test_revision_check_matrix(app):
    m = build()
    assert mf.revision_check(m, app, stage="None", live_app=None, live_revisions=None, phase="pre")[0] == "DEPLOY"
    doc, revs = live_app(m, app, "None")
    assert mf.revision_check(m, app, stage="None", live_app=doc, live_revisions=revs, phase="pre")[0] == "NOOP_REPUT"
    assert mf.revision_check(m, app, stage="None", live_app=doc, live_revisions=revs, phase="post")[0] == "RECONCILED"
    for mutate in (lambda t: t["containers"][0].update(image="x"), lambda t: t["containers"][0].update(command=["sh"]),
                   lambda t: t["containers"][0]["env"].append({"name": "X", "value": "1"}), lambda t: t["containers"][0].update(probes=[]),
                   lambda t: t["scale"].update(maxReplicas=9), lambda t: t.update(volumes=[{"name": "v"}])):
        d2, r2 = copy.deepcopy(doc), copy.deepcopy(revs)
        mutate(r2[0]["properties"]["template"])
        assert mf.revision_check(m, app, stage="None", live_app=d2, live_revisions=r2, phase="pre")[0] == "REVISION_CONFLICT"
    d2, r2 = copy.deepcopy(doc), copy.deepcopy(revs)
    r2.append(dict(r2[0], name="extra"))
    assert mf.revision_check(m, app, stage="None", live_app=d2, live_revisions=r2, phase="pre")[0] == "REVISION_CONFLICT"
    d2 = copy.deepcopy(doc)
    d2["properties"]["configuration"]["ingress"]["allowInsecure"] = True
    assert mf.revision_check(m, app, stage="None", live_app=d2, live_revisions=revs, phase="pre")[0] == "APP_CONFIG_CONFLICT"
    assert mf.revision_check(m, app, stage="SniEnabled", live_app=doc, live_revisions=revs, phase="post")[0] == "UNRECONCILED"


# ---- AM-R6 attestation ---------------------------------------------------------------

def attestation(m, sha, *, ptype=mf.PREDICATE_TYPE, **pred_over):
    pred = mf.attestation_predicate(m, blob_name="b", blob_version_id="v")
    pred.update(pred_over)
    return [{"verificationResult": {"statement": {"predicateType": ptype, "subject": [{"digest": {"sha256": sha}}], "predicate": pred}}}]


def test_attestation_policy():
    m = build()
    sha = "f" * 64
    expected = mf.attestation_predicate(m, blob_name="b", blob_version_id="v")
    assert mf.evaluate_attestation(attestation(m, sha), manifest_sha256=sha, expected_predicate=expected) == []
    for bad in (None, [], attestation(m, "0" * 64), attestation(m, sha, ptype="https://other"),
                attestation(m, sha, generation=2), attestation(m, sha, operationId="other")):
        assert mf.evaluate_attestation(bad, manifest_sha256=sha, expected_predicate=expected)


# ---- AM-R4 access restoration (CDD-097 s.10.2) -------------------------------------------

def observed_assignments(m):
    out = {n: [] for _, n in tg.ephemeral_scopes("dev")}
    for a in m["accessRestoration"]["assignments"]:
        out[a["scopeName"]].append({"principalId": a["principalId"], "roleDefinitionId": a["roleDefinitionId"],
                                    "principalType": "ServicePrincipal", "scope": rid("dev", a["scopeType"], a["scopeName"])})
    return out


def test_access_restoration_exact_set():
    m = build()
    obs = observed_assignments(m)
    assert mf.evaluate_access_restoration(m, obs, other_env_principals=[]) == []
    extra = copy.deepcopy(obs)
    extra["noetva-dev-eus2-backend"].append(dict(extra["noetva-dev-eus2-backend"][0], principalId="intruder"))
    missing = copy.deepcopy(obs)
    missing["noetva-dev-eus2-migrate"] = []
    cross = copy.deepcopy(obs)
    inherited = copy.deepcopy(obs)
    inherited["noetva-dev-eus2-cae"].append({"principalId": "p", "roleDefinitionId": "r", "principalType": "ServicePrincipal",
                                             "scope": f"/subscriptions/{SUB}/resourceGroups/rg-noetva-dev"})
    unread = copy.deepcopy(obs)
    del unread["noetva-dev-eus2-frontend"]
    assert mf.evaluate_access_restoration(m, extra, other_env_principals=[])
    assert mf.evaluate_access_restoration(m, missing, other_env_principals=[])
    assert mf.evaluate_access_restoration(m, cross, other_env_principals=[PRINCIPAL_CICD])
    assert mf.evaluate_access_restoration(m, inherited, other_env_principals=[])
    assert mf.evaluate_access_restoration(m, unread, other_env_principals=[])


# ---- status v1 (CDD-097 s.11.3) ------------------------------------------------------------

def test_status_report_conforms_and_schema_rejects_unknown_fields():
    from argparse import Namespace
    schema = json.loads((HERE / "status_schema_v1.json").read_text())
    line = cli.cmd_status_report(Namespace(environment="demo", current_row_json="{}", ownership_row_json="{}",
                                           correlation_id="0f1e2d3c-4b5a-4968-8776-a5b4c3d2e1f0", run_id="42", run_attempt="1"))["line"]
    assert line.startswith("AZCO-STATUS-V1 ")
    doc = json.loads(line.split(" ", 1)[1])
    assert mf.schema_violations(doc, schema) == []
    for mutate in (lambda d: d.update(extra=1), lambda d: d.update(environment="prod"), lambda d: d.update(state="NOPE"),
                   lambda d: d["ownership"].update(condition="MAYBE"), lambda d: d.update(correlationId="not-a-uuid")):
        bad = copy.deepcopy(doc)
        mutate(bad)
        assert mf.schema_violations(bad, schema)


# ---- G-3 restricted lc_json evaluator (E97-2 s.3.1.3) -----------------------------------------

def _i1_expressions():
    ops = (HERE / "az_lifecycle_ops.sh").read_text()
    try:
        ops = subprocess.run(["git", "show", "origin/main:infra/azure/lifecycle/az_lifecycle_ops.sh"], capture_output=True, text=True,
                             cwd=HERE, check=True).stdout
    except (subprocess.CalledProcessError, OSError):
        pass
    found = set(re.findall(r"lc_json\s+(?:\"(?:[^\"\\]|\\.|\$\((?:[^()]|\([^()]*\))*\))*\"|\S+)\s+\"((?:[^\"\\]|\\.)*)\"", ops))
    return sorted(re.sub(r"\$\{?[A-Za-z_0-9]+\}?", "x", e) for e in found)


I1_SAMPLE = ["d['state']", "d.get('error')", "d.get('ownerRunId') or ''", "d['contentFingerprint'][:8]", "','.join(d.get('reasons',[]))",
             "d['frontendRunningStatus']=='Stopped' and d['backendRunningStatus']=='Stopped' and d['jobExecutionsNonTerminal']==0",
             "sum(1 for e in d if (e.get('status') or '') not in ('Succeeded','Failed','Stopped','Degraded'))"]


def _reference(doc: str, expr: str):
    """The I1 contract, evaluated the I1 way (TEST REFERENCE ONLY; production never evaluates)."""
    try:
        d = json.loads(doc)
        r = eval(expr, {"__builtins__": __builtins__}, {"d": d})  # noqa: S307 - reference oracle in a test
    except Exception:
        return None
    return "" if r is None else (json.dumps(r) if isinstance(r, (dict, list)) else str(r))


def _docs(expr: str, seed: int):
    rnd = random.Random(seed)
    keys = set(re.findall(r"'([A-Za-z_]+)'", expr)) | {"x"}
    pool = [None, "", "x", "Stopped", "Running", "Succeeded", 0, 3, True, False, "a" * 64, ["r1", "r2"], {"k": 1}]
    if expr.startswith("sum("):
        return [json.dumps([{"status": rnd.choice(pool)} for _ in range(rnd.randint(0, 4))]) for _ in range(12)]
    return [json.dumps({k: rnd.choice(pool) for k in keys if rnd.random() > 0.15}) for _ in range(24)]


def test_every_i1_expression_is_byte_identical_under_the_restricted_evaluator():
    exprs = _i1_expressions() or I1_SAMPLE
    assert len(exprs) >= len(I1_SAMPLE)
    for i, expr in enumerate(exprs):
        cli.parse_expression(expr)
        for doc in _docs(expr, i):
            want = _reference(doc, expr)
            try:
                got = cli.json_eval(doc, expr)
                got = "" if got is None else (json.dumps(got) if isinstance(got, (dict, list)) else str(got))
            except Exception:
                got = None
            assert got == want, (expr, doc)


@pytest.mark.parametrize("expr", [
    "__import__('os').system('az containerapp delete')", "d.__class__", "().__class__.__bases__", "d['a'].__len__()",
    "(lambda: 1)()", "eval('1')", "exec('1')", "compile('1','x','eval')", "getattr(d, 'get')", "open('/etc/passwd')", "type(d)",
    "vars()", "[x for x in d.__dict__]", "d.pop('a')", "d.update(a=1)", "len(*d)", "sorted(d, key=len)", "f'{d}'",
    "(y := 1)", "d[len(d)]", "d['a'].format(x=1)", "{**d}", "range(3)", "_x", "d.get('a', 1, 2)", "b'x'",
])
def test_the_evaluator_refuses_everything_outside_the_grammar(expr):
    with pytest.raises(cli.ExpressionRefused):
        cli.parse_expression(expr)


def test_the_evaluator_cli_refuses_with_no_output_and_a_nonzero_exit():
    for expr in ("__import__('os')", "d.__class__", "(lambda: 1)()"):
        proc = subprocess.run([sys.executable, str(HERE / "lifecycle_cli.py"), "json-eval", "{}", expr], capture_output=True, text=True)
        assert proc.returncode == 2 and proc.stdout == ""
    proc = subprocess.run([sys.executable, str(HERE / "lifecycle_cli.py"), "json-eval", "{}", "d['missing']"], capture_output=True, text=True)
    assert proc.returncode == 1 and proc.stdout == ""
    proc = subprocess.run([sys.executable, str(HERE / "lifecycle_cli.py"), "json-eval", '{"a":[1,{"b":true}]}', "d['a']"],
                          capture_output=True, text=True)
    assert proc.returncode == 0 and proc.stdout == '[1, {"b": true}]\n'
