#!/usr/bin/env python3
"""CDD-096 P1-V1 -- STATIC rules for CI/CD least privilege and workload
identity hardening. Source-only: reads the repository, never Azure.

Every rule fails closed (a missing file or unparsable section is a failure).
Run: python3 infra/azure/validation/cicd_authorization_checks.py
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

INFRA = Path(__file__).resolve().parents[1]
REPO = INFRA.parent.parent
WORKFLOWS = REPO / ".github" / "workflows"
MODULES = INFRA / "modules"
OPS = INFRA / "lifecycle" / "az_lifecycle_ops.sh"

results: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, detail: str) -> None:
    results.append((name, bool(condition), detail))


def read(path: Path) -> str:
    return path.read_text()


# Built-in role definition IDs that must never be granted to a workload identity.
FORBIDDEN_ROLE_IDS = {
    "b24988ac-6180-42a0-ab88-20f7382dd24c": "Contributor",
    "8e3af657-a8ff-443c-a75c-2fe8c4bcb635": "Owner",
    "18d7d88d-d35e-4fb5-a5c3-7773c20a72d9": "User Access Administrator",
    "f58310d9-a9f6-439a-9e8d-f62e7b41a168": "Role Based Access Control Administrator",
    "c2f4ef07-c644-48eb-af81-4b1b4947fb11": "AcrDelete",
    "6cef56e8-d556-48e5-a04f-b8e64114680f": "AcrImageSigner",
}
ACR_PUSH = "8311e382-0749-4cb8-b61a-304f252e45ec"

EXPECTED_CICD_ACTIONS = {
    "reader": {"Microsoft.Resources/subscriptions/resourceGroups/read", "Microsoft.App/containerApps/read",
               "Microsoft.App/containerApps/revisions/read", "Microsoft.App/jobs/read", "Microsoft.App/jobs/executions/read",
               "Microsoft.App/managedEnvironments/read", "Microsoft.ContainerRegistry/registries/read"},
    "appDeployer": {"Microsoft.App/containerApps/write"},
    "jobRunner": {"Microsoft.App/jobs/write", "Microsoft.App/jobs/start/action"},
    "jobStarter": {"Microsoft.App/jobs/start/action"},
    "environmentJoin": {"Microsoft.App/managedEnvironments/join/action"},
    "identityAssign": {"Microsoft.ManagedIdentity/userAssignedIdentities/assign/action"},
    "secretReferenceRead": {"Microsoft.App/containerApps/listSecrets/action", "Microsoft.App/jobs/listSecrets/action"},
}
PROTECTED_NAMES = ("db-verify", "db-bootstrap", "id-dbverify", "verify-exec", "id-lifecycle", "hibernation")
STATE_WRITERS = ("lifecycle_transition", "lifecycle_metadata", "lifecycle_record_start_verification", "lifecycle_fail_current_operation",
                 "lifecycle_stop_begin", "lifecycle_stop_recover_begin", "lifecycle_stop_apps", "lifecycle_stop_database",
                 "lifecycle_stop_integrity_shutdown", "lifecycle_reconcile_pending", "lifecycle_row_write")


def all_bicep() -> list[Path]:
    return sorted(INFRA.rglob("*.bicep"))


# ---- roles and scopes -------------------------------------------------------------------

def check_no_forbidden_roles() -> None:
    hits = [f"{p.relative_to(INFRA)}: {name}" for p in all_bicep() for rid, name in FORBIDDEN_ROLE_IDS.items() if rid in read(p)]
    check("[STATIC] P1-no-contributor-owner-uaa-rbacadmin-acrdelete-in-bicep", not hits, "; ".join(hits) or "none")
    wild = [str(p.relative_to(INFRA)) for p in all_bicep() if re.search(r"actions:\s*\[\s*'\*'", read(p))]
    check("[STATIC] P1-no-wildcard-role-actions", not wild, ", ".join(wild) or "none")


def _roles_block(src: str) -> dict[str, set[str]]:
    block = src[src.index("var roles = {"):src.index("resource roleDefinitions")]
    roles: dict[str, set[str]] = {}
    for m in re.finditer(r"\n  (\w+): \{([\s\S]*?)\n  \}", block):  # one role per entry
        roles[m.group(1)] = set(re.findall(r"'(Microsoft\.[^']+)'", m.group(2)))
    return roles


def check_cicd_roles() -> None:
    src = read(INFRA / "cicd-authorization-main.bicep")
    roles = _roles_block(src)
    check("[STATIC] P1-cicd-role-actions-exact", roles == EXPECTED_CICD_ACTIONS,
          f"roles={sorted(roles)}" if roles != EXPECTED_CICD_ACTIONS else "exactly CDD-096 s.6")
    scopes = re.findall(r"'\$\{subscription\(\)\.id\}/resourceGroups/([^']+)'", src[src.index("var assignableScopes"):src.index("var roles")])
    check("[STATIC] P1-cicd-roles-assignable-only-in-dev-demo", sorted(scopes) == ["rg-noetva-demo", "rg-noetva-dev"], str(scopes))
    check("[STATIC] P1-cicd-roles-no-notactions-or-dataactions", "notActions: []" in src and "dataActions: []" in src
          and src.count("notActions:") == 1 and src.count("dataActions:") == 1, "single permission block, empty notActions/dataActions")
    flags = re.findall(r"param (enable\w+) bool = (\w+)", src)
    check("[STATIC] P1-conditional-grants-default-off", len(flags) == 3 and all(v == "false" for _, v in flags), str(flags))
    check("[STATIC] P1-only-dev-demo-environments", "fail('CDD-096 authorizes CI/CD roles only for dev and demo')" in src, "environment guard")


def check_cicd_assignments() -> None:
    src = read(MODULES / "cicd-authorization.bicep")
    assignments = re.findall(r"resource (\w+) 'Microsoft\.Authorization/roleAssignments@[^']+' = (?:if \([^)]*\) )?\{([\s\S]*?)\n\}", src)
    scopes = {}
    for name, body in assignments:
        found = re.search(r"scope: (\w+)", body)
        scopes[name] = found.group(1) if found else "RG"
    allowed = {"readerAssignment": "RG", "backendDeployer": "backend", "frontendDeployer": "frontend", "migrateRunner": "migrate",
               "goldenRestoreStarter": "goldenRestore", "registryPush": "registry", "environmentJoin": "managedEnvironment",
               "assignBackendIdentity": "idBackend", "assignFrontendIdentity": "idFrontend", "assignMigrationIdentity": "idMigration",
               "backendSecretReferences": "backend", "migrateSecretReferences": "migrate"}
    check("[STATIC] P1-cicd-assignment-scopes-exact", scopes == allowed, str(scopes) if scopes != allowed else "12 assignments at the allowed scopes")
    rg_scoped = [n for n, s in scopes.items() if s == "RG"]
    check("[STATIC] P1-only-reader-at-resource-group", rg_scoped == ["readerAssignment"]
          and "roleDefinitionId: readerRoleId" in dict(assignments)["readerAssignment"], str(rg_scoped))
    existing = re.findall(r"resource \w+ '[^']+' existing = (?:if \([^)]*\) )?\{\s*name: ([^\n]+)", src)
    bad = [e for e in existing if any(p in e for p in PROTECTED_NAMES)]
    check("[STATIC] P1-no-protected-resource-referenced", not bad, str(bad) or "no db-verify, db-bootstrap or AZCO identity")
    check("[STATIC] P1-registry-role-is-acrpush-only", ACR_PUSH in src and "registries/push" not in src.replace("registries/push/write", ""),
          "AcrPush only")
    golden = dict(assignments).get("goldenRestoreStarter", "")
    check("[STATIC] P1-golden-restore-start-only", "jobStarterRoleId" in golden and "if (isDemo)" in src, "start-only, demo-only")


def check_named_secret_access() -> None:
    src = read(MODULES / "role-assignments.bicep")
    check("[STATIC] P1-no-vault-scope-secrets-user", "scope: keyVault\n" not in src, "every Secrets User grant is at a named secret")
    backend = re.search(r"var backendSecretNames = \[([\s\S]*?)\]", src)
    migration = re.search(r"var migrationSecretNames = \[([\s\S]*?)\]", src)
    got = (set(re.findall(r"'([^']+)'", backend.group(1))) if backend else None,
           set(re.findall(r"'([^']+)'", migration.group(1))) if migration else None)
    want = ({"ctec-database-url", "ctec-runtime-handoff-key"}, {"ctec-migration-database-url"})
    check("[STATIC] P1-named-secrets-exact", got == want, str(got))
    code = "\n".join(ln for ln in src.splitlines() if not ln.strip().startswith("//"))
    check("[STATIC] P1-no-cicd-grant-in-role-assignments", "cicd" not in code.lower(),
          "the CI/CD identity receives no role from role-assignments.bicep")


# ---- OIDC -------------------------------------------------------------------------------

def _login_matrix() -> dict[str, set[str]]:
    by_identity: dict[str, set[str]] = {}
    for wf in sorted(WORKFLOWS.glob("azure-*.yml")):
        doc = yaml.safe_load(read(wf))
        for job in (doc.get("jobs") or {}).values():
            for step in job.get("steps", []) or []:
                if str(step.get("uses", "")).startswith("azure/login"):
                    m = re.search(r"NOETVA_(CICD|LIFECYCLE|VERIFY_EXEC)_CLIENT_ID", str(step.get("with", {}).get("client-id", "")))
                    if m and wf.name != "azure-cicd-permission-probe.yml":
                        by_identity.setdefault(m.group(1), set()).add(wf.name)
    return by_identity


def _bicep_list(src: str, var: str) -> set[str]:
    m = re.search(rf"var {var} = \[([\s\S]*?)\]", src)
    return set(re.findall(r"'([^']+\.yml)'", m.group(1))) if m else set()


def check_oidc() -> None:
    subjects = []
    for p in all_bicep():
        for m in re.finditer(r"federatedIdentityCredentials@[^']+' = [\s\S]*?subject: '([^']+)'", read(p)):
            subjects.append((p.relative_to(INFRA), m.group(1)))
    expected = "${githubOidcSubjectPrefix}:environment:"
    bad = [f"{p}: {s}" for p, s in subjects if not (s.startswith(expected) and ":job_workflow_ref:${githubRepository}/.github/workflows/" in s
                                                   and s.endswith("@refs/heads/main"))]
    check("[STATIC] P1-every-federated-subject-immutable-and-workflow-bound", bool(subjects) and not bad, "; ".join(bad) or f"{len(subjects)} credential declarations")
    name_based = [str(p.relative_to(INFRA)) for p in all_bicep() if "'repo:${githubRepository}" in read(p)]
    check("[STATIC] P1-no-name-based-subject", not name_based, ", ".join(name_based) or "none")
    prefixes = re.findall(r"param githubOidcSubjectPrefix string = '([^']+)'", read(INFRA / "main.bicep") + read(INFRA / "lifecycle-main.bicep"))
    check("[STATIC] P1-subject-prefix-immutable-format", len(prefixes) == 2 and len(set(prefixes)) == 1
          and re.fullmatch(r"repo:[A-Za-z0-9_.-]+@\d+/[A-Za-z0-9_.-]+@\d+", prefixes[0]) is not None, str(prefixes))
    batch = [str(p.relative_to(INFRA)) for p in all_bicep()
             if "federatedIdentityCredentials@" in read(p) and "@batchSize(1)" not in read(p)]
    check("[STATIC] P1-credential-writes-serialized", not batch, ", ".join(batch) or "@batchSize(1) on every credential loop")
    logins = _login_matrix()
    lifecycle = _bicep_list(read(MODULES / "lifecycle-identity.bicep"), "lifecycleWorkflowFiles")
    verify = _bicep_list(read(MODULES / "verify-exec-identity.bicep"), "verifyWorkflowFiles")
    cicd_src = read(INFRA / "resources.bicep")
    cicd = set(re.findall(r"'(azure-[a-z-]+\.yml)'", cicd_src[cicd_src.index("cicdWorkflowFiles:"):].split("\n")[0]))
    check("[STATIC] P1-lifecycle-credentials-match-login-matrix", lifecycle == logins.get("LIFECYCLE", set()),
          f"bicep={sorted(lifecycle)} logins={sorted(logins.get('LIFECYCLE', []))}")
    check("[STATIC] P1-verify-exec-credentials-match-login-matrix", verify == logins.get("VERIFY_EXEC", set()),
          f"bicep={sorted(verify)} logins={sorted(logins.get('VERIFY_EXEC', []))}")
    check("[STATIC] P1-cicd-credentials-match-login-matrix", cicd == logins.get("CICD", set()),
          f"bicep={sorted(cicd)} logins={sorted(logins.get('CICD', []))}")
    probe_fic = [str(p.relative_to(INFRA)) for p in all_bicep() if "azure-cicd-permission-probe" in read(p)]
    check("[STATIC] P1-probe-credential-never-declared", not probe_fic, ", ".join(probe_fic) or "temporary, operator-created only")


# ---- state separation -------------------------------------------------------------------

def check_state_separation() -> None:
    ops = read(OPS)
    fn = ops[ops.index("lifecycle_table() {"):ops.index("\n}\n", ops.index("lifecycle_table() {"))]
    check("[STATIC] P1-row-key-to-table-mapping", 'state) echo "noetvalifecycle$1"' in fn and 'ownership) echo "noetvaownership$1"' in fn
          and "unknown row key" in fn, "state -> noetvalifecycle, ownership -> noetvaownership, others refused")
    storage = [ln.strip() for ln in ops.splitlines() if "az storage entity" in ln and not ln.strip().startswith("#")]
    check("[STATIC] P1-no-batch-or-delete-table-writes", all(re.search(r"az storage entity (show|insert|replace)\b", ln) for ln in storage)
          and "batch" not in ops.lower(), f"{len(storage)} single-row calls")
    st = read(MODULES / "lifecycle-state-storage.bicep")
    writers_on_state = re.findall(r"scope: tables\[i\]\s*\n\s*name: guid\(tables\[i\]\.id, p\.(\w+), (\w+)\)", st)
    check("[STATIC] P1-state-table-single-writer", sorted(writers_on_state) == sorted([("lifecyclePrincipalId", "tableWriterRoleId"),
                                                                                       ("verifyExecPrincipalId", "tableReaderRoleId"),
                                                                                       ("cicdPrincipalId", "tableReaderRoleId")]), str(writers_on_state))
    own = re.findall(r"scope: ownershipTables\[i\]\s*\n\s*name: guid\(ownershipTables\[i\]\.id, p\.(\w+), (\w+)\)", st)
    check("[STATIC] P1-ownership-table-writers", sorted(own) == sorted([("lifecyclePrincipalId", "tableWriterRoleId"),
                                                                         ("verifyExecPrincipalId", "tableWriterRoleId"),
                                                                         ("cicdPrincipalId", "tableWriterRoleId")]), str(own))
    reader = read(MODULES / "lifecycle-identity.bicep")
    rr = reader[reader.index("resource tableReaderRole"):reader.index("resource evidenceReaderRole")]
    check("[STATIC] P1-table-reader-is-read-only", re.findall(r"'(Microsoft\.Storage[^']+)'", rr)
          == ["Microsoft.Storage/storageAccounts/tableServices/tables/entities/read"], "entities/read only")
    # state writers may run only under the lifecycle login
    offenders = []
    for wf in sorted(WORKFLOWS.glob("azure-*.yml")):
        doc = yaml.safe_load(read(wf))
        for jname, job in (doc.get("jobs") or {}).items():
            login = None
            for step in job.get("steps", []) or []:
                if str(step.get("uses", "")).startswith("azure/login"):
                    m = re.search(r"NOETVA_(\w+)_CLIENT_ID", str(step.get("with", {}).get("client-id", "")))
                    if not step.get("continue-on-error"):
                        login = m.group(1) if m else "?"
                run = str(step.get("run", ""))
                if login in ("CICD", "VERIFY_EXEC") and any(re.search(rf"\b{w}\b", run) for w in STATE_WRITERS):
                    for w in STATE_WRITERS:
                        if re.search(rf"\b{w}\b", run) and not (w == "lifecycle_row_write" and "lifecycle_row_write \"$ENV_NAME\" ownership" in run):
                            offenders.append(f"{wf.name}:{jname}:{step.get('name', '?')} [{login}] {w}")
    check("[STATIC] P1-state-written-only-under-lifecycle-login", not offenders, "; ".join(offenders) or "no state writer under CI/CD or verify-exec login")
    start = read(WORKFLOWS / "azure-lifecycle-start.yml")
    check("[STATIC] P1-start-verification-recorded-by-lifecycle", start.index("lifecycle_record_start_verification")
          > start.rindex("NOETVA_LIFECYCLE_CLIENT_ID"), "recorded after the lifecycle login")
    recon = ops[ops.index("lifecycle_reconcile_pending() {"):ops.index("# ---- Stop sequence")]
    check("[STATIC] P1-reconciliation-record-before-ownership-clear",
          recon.index("--reconciliation-json") < recon.index('lifecycle_row_write "$env" ownership'), "state record precedes the clear")


# ---- verification image and probe workflow ------------------------------------------------

def check_verify_image_and_probe() -> None:
    ops = read(OPS)
    guard = "_require_digest_pinned_verify_image"
    users = [f for f in ("verify_job_run() {", "lifecycle_record_start_verification() {", "lifecycle_stop_database() {")
             if guard in ops[ops.index(f):ops.index("\n}\n", ops.index(f))]]
    check("[STATIC] P1-verify-image-digest-required-at-trust-boundary",
          "@sha256:[0-9a-f]{64}$" in ops and len(users) == 3, f"guarded: {users}")
    run = ops[ops.index("verify_job_run() {"):ops.index("\n}\n", ops.index("verify_job_run() {"))]
    first_start = run.index("mutate_with_ownership")
    check("[STATIC] P1-verify-job-image-equals-pinned-digest",
          run.count("_verify_job_image_is_pinned") == 2 and run.index("_verify_job_image_is_pinned") < first_start
          and "all(. == $img)" in ops, "checked before the start and after the execution")
    policy = read(MODULES / "verify-job-policy.bicep")
    check("[STATIC] P1-verify-image-pinned-by-policy", "template.containers[*].image" in policy and "notEquals: '[parameters(\\'imageReference\\')]'" in policy,
          "E1 denies any other image")
    wf_path = WORKFLOWS / "azure-cicd-permission-probe.yml"
    doc = yaml.safe_load(read(wf_path))
    triggers = set((doc.get(True) or doc.get("on") or {}).keys())
    runs = "\n".join(str(s.get("run", "")) for j in doc["jobs"].values() for s in j.get("steps", []))
    check("[STATIC] P1-probe-dispatch-only", triggers == {"workflow_dispatch"}, str(triggers))
    check("[STATIC] P1-probe-no-direct-az-mutation", not re.search(r"\baz\s+(containerapp|rest|storage|keyvault|role|identity|acr)\b", runs)
          and "evaluate_permissions.py" in runs, "all calls go through the evaluator")
    matrix = json.loads(read(INFRA / "cicd" / "cicd_permission_matrix.json"))
    arm = [p for p in matrix["probes"] if p.get("kind", "arm") == "arm"]
    # P1-VM (P1-V01): an EXISTING resource is only ever read. Every non-GET request (write, delete,
    # start, listSecrets, listCredentials) targets a reserved cdd096 name proven absent, or the
    # disposable probe job. No check-then-act on a real name (TOCTOU) survives.
    unsafe = [p["id"] for p in arm if p["method"] != "get"
              and not ((p.get("target") == "absent" and "cdd096" in p["path"])
                       or (p.get("requiresIsolated") and p["path"].split("/")[-2].endswith("-cdd096-probe-job")))]
    toctou = [p["id"] for p in matrix["probes"] if "onlyIfAbsent" in p]
    secret_values = [p["id"] for p in matrix["probes"] if p.get("kind") == "secret-get" and not p["secret"].startswith("cdd096-absent")]
    try:
        json.loads(matrix["invalidBody"])
        parseable = True
    except ValueError:
        parseable = False
    check("[STATIC] P1-probe-matrix-non-mutating", not unsafe and not toctou and not parseable,
          f"non-GET on a real resource={unsafe} check-then-act={toctou} parseable body={parseable}")
    check("[STATIC] P1-probe-matrix-never-returns-secrets", not secret_values,
          f"secret value reads={secret_values}; listSecrets/listCredentials only on reserved absent names")
    declared = [str(f.relative_to(INFRA)) for f in all_bicep() if "cdd096" in read(f).lower()]
    check("[STATIC] P1-probe-reserved-names-never-declared", not declared, ", ".join(declared) or "no cdd096 resource in any Bicep")
    ev = read(INFRA / "cicd" / "evaluate_permissions.py")
    check("[STATIC] P1-same-image-confirm-gated", 'f"PROBE-SAME-IMAGE-{a.environment}"' in ev, "confirm string required")
    # P1-VM (P1-V02): evidence validity.
    check("[STATIC] P1-probe-evidence-structured-codes-only",
          not re.search(r"\\b40[034]\\b", ev) and '"AuthorizationFailure"' not in ev.split("_RBAC_DENIAL_CODES")[1].split("\n")[0]
          and "def isolated_job_safe" in ev and "def verify_principal" in ev and "INCOMPLETE" in ev,
          "no bare-status inference; network AuthorizationFailure is not RBAC; isolated-job safety and principal binding present")
    clear = next((i for i, s in enumerate(doc["jobs"]["probe"]["steps"]) if str(s.get("run", "")).strip() == "az account clear"), None)
    cicd_login = next((i for i, s in enumerate(doc["jobs"]["probe"]["steps"]) if "NOETVA_CICD_CLIENT_ID" in str(s.get("with", {}))), None)
    check("[STATIC] P1-probe-session-bound-to-cicd-on-main",
          clear is not None and cicd_login is not None and clear < cicd_login
          and doc["jobs"]["probe"].get("if") == "github.ref == 'refs/heads/main'"
          and "NOETVA_PROBE_EXPECTED_CLIENT_ID" in str(doc["jobs"]["probe"].get("env", {})),
          "foreign sessions cleared before the CI/CD login; main only; expected principal passed")


def check_bicep_builds() -> None:
    ok, details = True, []
    with tempfile.TemporaryDirectory() as out:
        for entry in ("cicd-authorization-main.bicep", "main.bicep", "lifecycle-main.bicep"):
            proc = subprocess.run(["az", "bicep", "build", "--file", str(INFRA / entry), "--outfile", str(Path(out) / (entry + ".json"))],
                                  capture_output=True, text=True)
            if proc.returncode != 0:
                ok = False
                details.append(f"{entry}: {proc.stderr.strip()[-300:]}")
    check("[STATIC] P1-bicep-builds", ok, "; ".join(details) or "cicd-authorization-main, main, lifecycle-main")


ALL = [check_no_forbidden_roles, check_cicd_roles, check_cicd_assignments, check_named_secret_access, check_oidc,
       check_state_separation, check_verify_image_and_probe, check_bicep_builds]


# ===== CDD-097 s.15.1 (AZCO-I3): append-only rules for the hibernation identity, and the
# erratum E97-2 s.4.9 rule for the id-lifecycle inventory reads. Existing rules unchanged.

I3_STATE_WRITERS = STATE_WRITERS + ("i3_fence_write", "i3_protect_intent", "i3_protect_clear", "i3_record", "i3_acquire", "i3_continue",
                                    "i3_unit_prepare", "i3_reconcile_commit", "i3_pg_config_verify", "i3_resume_contain")


def check_hibernation_identity() -> None:
    hib = read(MODULES / "hibernation-identity.bicep")
    # 1. scan ALL Bicep: a state-table writer role is granted to id-lifecycle-<env> only.
    state_writers = []
    for path in all_bicep():
        src = read(path)
        for m in re.finditer(r"resource (\w+) 'Microsoft\.Authorization/roleAssignments@[^']+' = [^\n]*\n\s*scope: (\w+)\[i\][\s\S]*?roleDefinitionId: (\w+)", src):
            scope_res = m.group(2)
            decl = re.search(rf"resource {scope_res} 'Microsoft\.Storage/storageAccounts/tableServices/tables@[^']+'[\s\S]*?name: '([^']+)'", src)
            is_state = decl is not None and decl.group(1).startswith("noetvalifecycle")
            if scope_res == "tables" and path.name == "lifecycle-state-storage.bicep":
                is_state = True
            if is_state and "Writer" in m.group(3):
                state_writers.append(f"{path.name}:{m.group(1)}")
    st = read(MODULES / "lifecycle-state-storage.bicep")
    lifecycle_only = re.findall(r"scope: tables\[i\]\s*\n\s*name: guid\(tables\[i\]\.id, p\.(\w+), tableWriterRoleId\)", st) == ["lifecyclePrincipalId"]
    check("[STATIC] P1-I3-state-table-writer-only-id-lifecycle-all-bicep", lifecycle_only and state_writers == ["lifecycle-state-storage.bicep:tableLifecycle"]
          or lifecycle_only and all(w.startswith("lifecycle-state-storage.bicep:") for w in state_writers),
          f"state-table writer assignments: {state_writers}")
    # 2. id-hibernation table roles: exactly ownership-writer + state-reader.
    table_assignments = sorted(re.findall(r"scope: (\w+)\[i\]\n\s*name: guid\(\w+\[i\]\.id, h\.principalId, (\w+)\)", hib))
    check("[STATIC] P1-I3-hibernation-table-roles-exact",
          table_assignments == [("hibernationOwnershipTables", "tableWriterRoleId"), ("stateTables", "tableReaderRoleId")]
          and "'noetvalifecycle${h.env}'" in hib and "'noetvaownership${h.env}'" in hib,
          str(table_assignments))
    # 3. no Microsoft.Authorization action in any hibernation role.
    roles = hib[hib.index("var hibernationRoles = {"):hib.index("resource roles ")]
    auth = re.findall(r"'(Microsoft\.Authorization/[^']+)'", roles)
    check("[STATIC] P1-I3-hibernation-roles-no-authorization-action", not auth and "'*'" not in roles and "/*'" not in roles, str(auth) or "none")
    # 4. hibernation credentials == the HIBERNATION login matrix.
    logins = set()
    for wf in sorted(WORKFLOWS.glob("azure-*.yml")):
        doc = yaml.safe_load(read(wf))
        for job in (doc.get("jobs") or {}).values():
            for step in job.get("steps", []) or []:
                if str(step.get("uses", "")).startswith("azure/login") and "NOETVA_HIBERNATION_CLIENT_ID" in str(step.get("with", {})):
                    logins.add(wf.name)
    creds = _bicep_list(hib, "hibernationWorkflowFiles")
    check("[STATIC] P1-I3-hibernation-credentials-match-login-matrix", creds == logins == {"azure-lifecycle-hibernate.yml", "azure-lifecycle-resume.yml"},
          f"credentials={sorted(creds)} logins={sorted(logins)}")
    # 5. no state writer runs under a HIBERNATION login.
    offenders = []
    for wf in sorted(WORKFLOWS.glob("azure-*.yml")):
        doc = yaml.safe_load(read(wf))
        for jname, job in (doc.get("jobs") or {}).items():
            logins_seen = []
            for step in job.get("steps", []) or []:
                unit = re.search(r"matrix\.unit\.login == '(\w+)'", str(step.get("if", "")))
                if str(step.get("uses", "")).startswith("azure/login"):
                    m = re.search(r"NOETVA_(\w+)_CLIENT_ID", str(step.get("with", {}).get("client-id", "")))
                    logins_seen.append((m.group(1) if m else "?", unit.group(1) if unit else None))
                    continue
                active = None
                for who, only in logins_seen:
                    if only is None or (unit and only == unit.group(1)):
                        active = who
                run = str(step.get("run", ""))
                if active == "HIBERNATION":
                    hits = [w for w in I3_STATE_WRITERS if re.search(rf"\b{w}\b", run)]
                    offenders += [f"{wf.name}:{jname}:{step.get('name', '?')}: {w}" for w in hits]
    check("[STATIC] P1-I3-no-state-writer-under-hibernation-login", not offenders, "; ".join(offenders) or "state writes only under LIFECYCLE")


def check_lifecycle_inventory_reads() -> None:
    """E97-2 s.4.9: id-lifecycle-<env> holds no Key Vault data action and no new write."""
    src = read(MODULES / "lifecycle-identity.bicep")
    op = src[src.index("resource lifecycleOperatorRole "):src.index("resource verifyExecutorReaderRole ")]
    inv = src[src.index("var inventoryRoles = {"):src.index("output environmentsValidated")]
    actions = [a for a in re.findall(r"'(Microsoft\.[^'@]+)'", op + inv)]
    frozen_non_read = {"Microsoft.App/containerApps/start/action", "Microsoft.App/containerApps/stop/action",
                       "Microsoft.DBforPostgreSQL/flexibleServers/start/action", "Microsoft.DBforPostgreSQL/flexibleServers/stop/action"}
    writes = [a for a in actions if not a.endswith("/read") and a not in frozen_non_read]
    data = re.findall(r"dataActions: \[([^\]]*)\]", op + inv)
    check("[STATIC] P1-E97-2-lifecycle-no-keyvault-data-action-no-new-write",
          not writes and all(not d.strip() for d in data) and "getSecret" not in op + inv.replace("getSecret/action, which no AZCO role holds", ""),
          f"non-read actions={writes} dataActions={data}" if writes or any(d.strip() for d in data) else "reads only (plus the frozen I1 start/stop actions); no data action")


ALL.extend([check_hibernation_identity, check_lifecycle_inventory_reads])


def main() -> int:
    for fn in ALL:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 -- any failure to evaluate a rule is a failure
            check(f"{fn.__name__}-executed", False, f"{type(exc).__name__}: {exc}")
    for name, ok, detail in results:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")
    passed = sum(1 for _, ok, _ in results if ok)
    print(f"{passed}/{len(results)} checks passed.")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
