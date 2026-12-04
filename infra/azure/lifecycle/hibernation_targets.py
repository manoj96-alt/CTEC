"""Exact Hibernate/Resume target allowlist (CDD-095 s.10.5; CDD-097 s.8, s.10.2;
E97-1 s.6, C-6). Pure data and predicates: no Azure, network, subprocess or
clock I/O.

Every delete is checked against a string-equal full resource ID built from the
fixed naming convention. There is no regex or prefix matching of targets, and
prod/staging are unrepresentable. The subscription ID is never committed; only its
SHA-256 is (OPERATIONALLY-SENSITIVE ID, PUBLIC-SAFE hash). The bootstrap job is an
EXCLUDED resource: no function here can return it as a target.
"""

from __future__ import annotations

import hashlib

# CDD-095 s.10.5. Set by a governed source change before I3-RT; while it is None
# every destructive guard refuses (SUBSCRIPTION_HASH_UNSET), fail-closed.
SUBSCRIPTION_ID_SHA256: str | None = None

ENVIRONMENTS = ("dev", "demo")
LOCATION = "eastus2"
APP_TYPE = "Microsoft.App/containerApps"
JOB_TYPE = "Microsoft.App/jobs"
ENV_TYPE = "Microsoft.App/managedEnvironments"
CERT_TYPE = "Microsoft.App/managedEnvironments/managedCertificates"

# G-1 stable hostnames (equal to app-tier-resume.bicep; static-checked).
STABLE_HOSTNAMES = {
    "dev": {"frontend": "app.noetva.ai", "backend": "api-dev.noetva.ai"},
    "demo": {"frontend": "demo.noetva.ai", "backend": "api-demo.noetva.ai"},
}

# Tags every ephemeral resource carries (resources.bicep / app-tier-resume.bicep).
REQUIRED_TAGS = ("environment", "application", "managed-by", "cost-center")


class TargetRefused(Exception):
    pass


def _require_env(env: str) -> None:
    if env not in ENVIRONMENTS:
        raise TargetRefused(f"environment {env!r} is outside AZCO authority")


def prefix(env: str) -> str:
    _require_env(env)
    return f"noetva-{env}-eus2"


def resource_group(env: str) -> str:
    _require_env(env)
    return f"rg-noetva-{env}"


# The ONLY deletion targets, in the CDD-097 s.8 order (certificates are matched by
# predicate, step 4). Apps, then jobs, then the managed environment.
def deletion_targets(env: str) -> list[tuple[str, str]]:
    p = prefix(env)
    jobs = [f"{p}-migrate", f"{p}-db-verify"] + ([f"{p}-golden-restore"] if env == "demo" else [])
    return ([(APP_TYPE, f"{p}-frontend"), (APP_TYPE, f"{p}-backend")]
            + [(JOB_TYPE, j) for j in jobs]
            + [(ENV_TYPE, f"{p}-cae")])


# Excluded, never a target (CDD-095 s.9 CONDITIONAL; CDD-097 s.9.1; E97-1 C-6).
EXCLUDED = {
    "dev": ((JOB_TYPE, "noetva-dev-eus2-db-bootstrap"),),
    "demo": ((JOB_TYPE, "noetva-demo-eus2-db-bootstrap"),),
}


def is_excluded(env: str, rtype: str, name: str) -> bool:
    return (rtype, name) in EXCLUDED.get(env, ()) or "bootstrap" in name


def expected_resource_id(subscription_id: str, env: str, rtype: str, name: str) -> str:
    return f"/subscriptions/{subscription_id}/resourceGroups/{resource_group(env)}/providers/{rtype}/{name}"


def environment_id(subscription_id: str, env: str) -> str:
    return expected_resource_id(subscription_id, env, ENV_TYPE, f"{prefix(env)}-cae")


def _subscription_of(resource_id: str) -> str | None:
    parts = resource_id.split("/")
    return parts[2] if len(parts) > 2 and parts[1] == "subscriptions" else None


def _norm_location(value: str | None) -> str:
    return (value or "").replace(" ", "").lower()


def guard_target(env: str, rtype: str, name: str, live: dict | None, *, workflow_environment: str,
                 required_tag_values: dict | None = None) -> list[str]:
    """CDD-095 s.10.5 before every delete: string-equal full ID, subscription hash,
    live tags, location, managedEnvironmentId membership, workflow-bound
    environment. `live` is the resource's own `show` document (None = unreadable)."""
    try:
        _require_env(env)
    except TargetRefused as exc:
        return [str(exc)]
    reasons = []
    if workflow_environment != env:
        reasons.append("the workflow-bound environment differs from the target environment")
    if is_excluded(env, rtype, name):
        return reasons + [f"{name} is an EXCLUDED resource and is never a target"]
    if rtype == CERT_TYPE:
        allowed = False
    else:
        allowed = (rtype, name) in deletion_targets(env)
    if not allowed:
        reasons.append(f"({rtype}, {name}) is not on the {env} allowlist")
    if SUBSCRIPTION_ID_SHA256 is None:
        reasons.append("SUBSCRIPTION_HASH_UNSET: the committed subscription hash is not set (fail-closed)")
    if not isinstance(live, dict) or not live.get("id"):
        return reasons + ["the live resource could not be read"]
    sub = _subscription_of(live["id"])
    if sub is None or (SUBSCRIPTION_ID_SHA256 and hashlib.sha256(sub.encode()).hexdigest() != SUBSCRIPTION_ID_SHA256):
        reasons.append("the live resource is in another subscription")
    if sub is not None and live["id"] != expected_resource_id(sub, env, rtype, name):
        reasons.append("the live resource ID is not string-equal to the allowlisted ID")
    if _norm_location(live.get("location")) != LOCATION:
        reasons.append(f"location {live.get('location')!r} is not {LOCATION}")
    tags = live.get("tags") or {}
    expected_tags = {"environment": env, "application": "noetva", "managed-by": "bicep", "cost-center": f"noetva-{env}"}
    expected_tags.update(required_tag_values or {})
    for tag in REQUIRED_TAGS:
        if tags.get(tag) != expected_tags[tag]:
            reasons.append(f"live tag {tag!r} does not equal {expected_tags[tag]!r}")
    if rtype in (APP_TYPE, JOB_TYPE) and sub is not None:
        props = live.get("properties") or {}
        member = props.get("managedEnvironmentId") or props.get("environmentId")
        if member != environment_id(sub, env):
            reasons.append("the resource is not a member of this environment's managed environment")
    return reasons


def guard_certificate(env: str, live: dict | None, *, workflow_environment: str) -> list[str]:
    """Allowlist predicate for a managed certificate: a child of THIS
    environment's managed environment whose subjectName is a G-1 hostname."""
    try:
        _require_env(env)
    except TargetRefused as exc:
        return [str(exc)]
    reasons = []
    if workflow_environment != env:
        reasons.append("the workflow-bound environment differs from the target environment")
    if SUBSCRIPTION_ID_SHA256 is None:
        reasons.append("SUBSCRIPTION_HASH_UNSET: the committed subscription hash is not set (fail-closed)")
    if not isinstance(live, dict) or not live.get("id"):
        return reasons + ["the certificate could not be read"]
    sub = _subscription_of(live["id"])
    if sub is None or (SUBSCRIPTION_ID_SHA256 and hashlib.sha256(sub.encode()).hexdigest() != SUBSCRIPTION_ID_SHA256):
        reasons.append("the certificate is in another subscription")
    parent = environment_id(sub or "", env) + "/managedCertificates/"
    if not live["id"].startswith(parent) or "/" in live["id"][len(parent):]:
        reasons.append("the certificate is not a direct child of this environment's managed environment")
    subject = ((live.get("properties") or {}).get("subjectName") or "")
    if subject not in STABLE_HOSTNAMES[env].values():
        reasons.append(f"subjectName {subject!r} is not a {env} G-1 hostname")
    return reasons


MIGRATION_ALERT = "{prefix}-alert-migration-job-failed"


def migration_alert_name(env: str) -> str:
    return MIGRATION_ALERT.format(prefix=prefix(env))


def acr_name(env: str) -> str:
    _require_env(env)
    return f"noetva{env}eus2acr"


# CDD-097 s.10.2 / E-9: ephemeral-scope assignments re-applied at the access checkpoint.
# (principal key, role NAME, scope type, scope name). Role IDs and principal IDs are
# resolved at runtime (OPERATIONALLY-SENSITIVE; never committed).
def access_restoration_contract(env: str, *, c1_join: bool, c3_secref: bool) -> list[tuple[str, str, str, str]]:
    p = prefix(env)
    out = [
        ("cicd", "Noetva CICD App Deployer", APP_TYPE, f"{p}-backend"),
        ("cicd", "Noetva CICD App Deployer", APP_TYPE, f"{p}-frontend"),
        ("cicd", "Noetva CICD Job Runner", JOB_TYPE, f"{p}-migrate"),
        ("verifyExec", "Noetva AZCO Verify Executor", JOB_TYPE, f"{p}-db-verify"),
    ]
    if env == "demo":
        out.append(("cicd", "Noetva CICD Job Starter", JOB_TYPE, f"{p}-golden-restore"))
    if c1_join:
        out.append(("cicd", "Noetva CICD Environment Join", ENV_TYPE, f"{p}-cae"))
    if c3_secref:
        out += [("cicd", "Noetva CICD Secret Reference Read", APP_TYPE, f"{p}-backend"),
                ("cicd", "Noetva CICD Secret Reference Read", JOB_TYPE, f"{p}-migrate")]
    return sorted(out)


def ephemeral_scopes(env: str) -> list[tuple[str, str]]:
    """Every ephemeral scope whose assignments must equal the contract exactly."""
    return [t for t in deletion_targets(env)]


# ---- E-10 persistent-inventory classification (CDD-097 s.8; erratum E97-2 s.4.3/s.4.6) ----
# The expected PERMANENT set of rg-noetva-<env>, from the frozen templates (names per
# network/keyvault/acr/monitoring/postgresql/managed-identities/dbverify-identity/
# lifecycle-alert-suppression .bicep). This is READ-ONLY classification data: none of
# these is ever a mutation target (deletion_targets() above is the only target source).

PERMANENT_TOP_LEVEL_TYPES = {
    "R2": "Microsoft.DBforPostgreSQL/flexibleServers",
    "R5": "Microsoft.Network/virtualNetworks",
    "R8": "Microsoft.Network/privateDnsZones",
    "R10a": "Microsoft.Network/natGateways",
    "R10b": "Microsoft.Network/publicIPAddresses",
    "R11": "Microsoft.KeyVault/vaults",
    "R13": "Microsoft.ContainerRegistry/registries",
    "R16": "Microsoft.ManagedIdentity/userAssignedIdentities",
    "R19": "Microsoft.OperationalInsights/workspaces",
    "R20": "Microsoft.Insights/actionGroups",
    "R21": "Microsoft.Insights/metricAlerts",
    "R22": "Microsoft.AlertsManagement/actionRules",
}


def bootstrap_identity_name(env: str) -> str:
    """The bootstrap job's own identity is PERMANENT (CDD-095 s.9; retained at G-4
    retirement, CDD-097 s.9.6). Derived from the EXCLUDED job name so that name stays
    the only place that names the bootstrap job (E97-1 C-6)."""
    _require_env(env)
    return f"{EXCLUDED[env][0][1]}-identity"


def permanent_expected(env: str) -> list[tuple[str, str, str]]:
    """(row class, resource type, name) of every REQUIRED top-level PERMANENT resource
    that the P-1 resource-group listing must return."""
    p = prefix(env)
    t = PERMANENT_TOP_LEVEL_TYPES
    out = [("R2", t["R2"], f"{p}-pg"), ("R5", t["R5"], f"{p}-vnet"), ("R8", t["R8"], f"{p}.postgres.database.azure.com"),
           ("R10", t["R10a"], f"{p}-nat"), ("R10", t["R10b"], f"{p}-pip-nat"), ("R11", t["R11"], f"{p}-kv"),
           ("R13", t["R13"], acr_name(env)), ("R19", t["R19"], f"{p}-log"), ("R20", t["R20"], f"{p}-ag-oncall"),
           ("R22", t["R22"], f"{p}-availability-suppression")]
    out += [("R21", t["R21"], f"{p}-alert-{a}") for a in ("pg-storage", "pg-connections", "migration-job-failed")]
    out += [("R16", t["R16"], f"{p}-id-{i}") for i in ("frontend", "backend", "migration", "cicd", "dbverify")]
    out.append(("R16", t["R16"], bootstrap_identity_name(env)))
    return sorted(out)


# Child resource types the P-1 listing MAY return (their required presence is proven by a
# direct read: R9 via P-3; managed certificates are EPHEMERAL children of the environment).
PERMANENT_CHILD_TYPES = {"Microsoft.Network/privateDnsZones/virtualNetworkLinks": "R9"}
EPHEMERAL_CHILD_TYPES = ("Microsoft.App/managedEnvironments/managedCertificates",)


def classify_listed(env: str, rtype: str, name: str) -> str:
    """Class of one P-1 listing item: PERMANENT | EPHEMERAL | CONDITIONAL |
    PERMANENT_CHILD | UNCLASSIFIED (an unclassified item is an E-10 refusal)."""
    _require_env(env)
    lower = rtype.lower()
    if any(lower == r.lower() and name == n for r, n in deletion_targets(env)):
        return "EPHEMERAL"
    if any(lower == c.lower() for c in EPHEMERAL_CHILD_TYPES) and name.startswith(f"{prefix(env)}-cae/"):
        return "EPHEMERAL"
    if any(lower == r.lower() and name == n for r, n in EXCLUDED[env]):
        return "CONDITIONAL"
    if any(lower == r.lower() and name == n for _, r, n in permanent_expected(env)):
        return "PERMANENT"
    if lower in {c.lower() for c in PERMANENT_CHILD_TYPES} and name == f"{prefix(env)}.postgres.database.azure.com/{prefix(env)}-pg-dns-link":
        return "PERMANENT_CHILD"
    return "UNCLASSIFIED"


def inventory_reads(env: str) -> dict:
    """Names of the direct (non-listing) E-10 reads (E97-2 s.4.5 rows R6, R7, R9, R15, R18)."""
    p = prefix(env)
    return {"vnet": f"{p}-vnet", "subnetContainerApps": "snet-container-apps", "subnetPostgres": "snet-postgres",
            "dnsZone": f"{p}.postgres.database.azure.com", "dnsLink": f"{p}-pg-dns-link", "keyVault": f"{p}-kv",
            "registry": acr_name(env), "workspace": f"{p}-log", "diagnosticSetting": "diag-to-log-analytics",
            "policyAssignment": f"azco-db-verify-{env}", "postgresServer": f"{p}-pg",
            "identities": [n for _, r, n in permanent_expected(env) if r == PERMANENT_TOP_LEVEL_TYPES["R16"]]}
