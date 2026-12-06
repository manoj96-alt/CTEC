"""Fail-closed static (V1) and shim-integration (V2) validation for the AZCO
lifecycle foundation (CDD-095 section 21). Every check reads the committed
files or executes the real committed shell/Python code against a fake `az`.

Labels: [STATIC] reads source; [SHIM] runs real code against a local fake
Azure CLI that is ETag-faithful to az CLI 2.84 (an empty or '*' If-Match is
an UNCONDITIONAL overwrite there; a missing row and a missing table are both
exit code 3). Nothing here is Azure-runtime evidence (V4).

Writes nothing inside the repository: Bicep builds go to a temp directory.
"""

from __future__ import annotations

import ast
import json
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]
REPO = INFRA.parent.parent
WORKFLOWS = REPO / ".github" / "workflows"
MODULES = INFRA / "modules"
LIFECYCLE = INFRA / "lifecycle"
ENVIRONMENTS = INFRA / "environments"
DBVERIFY = INFRA / "db-verify"
GUIDE = REPO / "docs" / "deployment" / "azure" / "NOETVA-AZURE-ZERO-TO-DEPLOYMENT-GUIDE.md"

results: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, detail: str) -> None:
    results.append((name, bool(condition), detail))


def read(path: Path) -> str:
    return path.read_text()


AZURE_WORKFLOWS = sorted(WORKFLOWS.glob("azure-*.yml"))
LIFECYCLE_WORKFLOWS = sorted(WORKFLOWS.glob("azure-lifecycle-*.yml"))
AZCO_BICEP = [INFRA / "lifecycle-main.bicep", INFRA / "db-verify-deploy.bicep"] + [
    MODULES / n for n in ("lifecycle-identity.bicep", "verify-exec-identity.bicep", "dbverify-identity.bicep",
                          "lifecycle-state-storage.bicep", "lifecycle-heartbeat.bicep", "verify-job-policy.bicep",
                          "container-apps-job-db-verify.bicep", "lifecycle-role-assignment.bicep")]
OPS = LIFECYCLE / "az_lifecycle_ops.sh"


def _yaml(path: Path) -> dict:
    import yaml
    return yaml.safe_load(read(path))


def _run_blocks(path: Path) -> list[str]:
    doc = _yaml(path)
    blocks = []
    for job in (doc.get("jobs") or {}).values():
        for step in job.get("steps") or []:
            if "run" in step:
                blocks.append(step["run"])
    return blocks


def _non_comment(src: str) -> str:
    return "\n".join(line for line in src.splitlines() if not line.strip().startswith(("#", "//", "--")))


# ---- build (outside the repository) ---------------------------------------

def check_bicep_compiles():
    ok, details = True, []
    with tempfile.TemporaryDirectory() as out:
        for entry in ("main.bicep", "lifecycle-main.bicep", "db-verify-deploy.bicep", "modules/verify-job-policy.bicep", "modules/budget.bicep"):
            proc = subprocess.run(["az", "bicep", "build", "--file", str(INFRA / entry), "--outfile", str(Path(out) / (entry.replace("/", "_") + ".json"))],
                                  capture_output=True, text=True)
            if proc.returncode != 0:
                ok = False
                details.append(f"{entry}: {proc.stderr.strip()[-300:]}")
    check("[STATIC] bicep-compiles-outside-repo", ok, "; ".join(details) or "main, lifecycle-main, db-verify-deploy, verify-job-policy, budget compile (temp dir)")
    leftovers = [p.name for p in INFRA.glob(".build*")]
    check("[STATIC] no-build-artifacts-in-repo", not leftovers, f"leftovers: {leftovers}" if leftovers else "no .build* directory under infra/azure")


def _compiled(entry: str) -> dict:
    proc = subprocess.run(["az", "bicep", "build", "--file", str(INFRA / entry), "--stdout"], capture_output=True, text=True)
    return json.loads(proc.stdout)


# ---- legacy invariants that still hold -------------------------------------

def check_legacy_invariants():
    usage = re.compile(r"secrets\.AZURE_CLIENT_SECRET|AZURE_CLIENT_SECRET\s*[:=]|client[_-]?secret\s*[:=]\s*\S", re.IGNORECASE)
    hits = [f"{wf.name}:{n}" for wf in WORKFLOWS.glob("*.yml") for n, line in enumerate(read(wf).splitlines(), 1)
            if not line.strip().startswith("#") and usage.search(line)]
    check("[STATIC] no-azure-client-secret-in-workflows", not hits, "; ".join(hits) or "OIDC federation only")
    problems = []
    for env in ("dev", "staging", "demo"):
        data = json.loads(read(ENVIRONMENTS / env / "main.parameters.json"))["parameters"]
        problems += [f"{env}.{k}" for k in ("backendMinReplicas", "frontendMinReplicas") if data.get(k, {}).get("value") != 0]
    check("[STATIC] min-replicas-zero-non-prod", not problems, "; ".join(problems) or "dev/staging/demo minReplicas == 0")
    prod = json.loads(read(ENVIRONMENTS / "prod" / "main.parameters.json"))["parameters"]
    check("[STATIC] prod-replica-policy-unchanged", prod["backendMinReplicas"]["value"] == 2 and prod["frontendMinReplicas"]["value"] == 2, "prod 2/2")
    demo = json.loads(read(ENVIRONMENTS / "demo" / "main.parameters.json"))["parameters"]
    check("[STATIC] demo-nat-false-prod-nat-true", demo["enableNatGateway"]["value"] is False and prod["enableNatGateway"]["value"] is True, "unchanged")
    check("[STATIC] budget-amount-not-fabricated", re.search(r"param\s+monthlyAmount\s+int\s*=\s*\d", read(MODULES / "budget.bicep")) is None, "operator supplies the amount (H-14)")
    pg = read(MODULES / "postgresql.bicep")
    check("[STATIC] postgres-remains-private", "publicNetworkAccess: 'Disabled'" in pg, "R1 boundary intact")


# ---- D-01 / D-06 ---------------------------------------------------------------

def check_drift_corrections():
    declared = set(_compiled("main.bicep")["parameters"])
    undeclared = {env: sorted(set(json.loads(read(ENVIRONMENTS / env / "main.parameters.json"))["parameters"]) - declared)
                  for env in ("dev", "demo", "staging", "prod")}
    bad = {k: v for k, v in undeclared.items() if v}
    check("[STATIC] D-06-every-parameter-file-matches-main.bicep", not bad, str(bad) if bad else "no undeclared parameters in any environment file")
    cae = read(MODULES / "container-apps-environment.bicep")
    check("[STATIC] D-01-workload-profiles-pinned", "workloadProfiles: workloadProfiles" in cae and "workloadProfileType: 'Consumption'" in cae, "Consumption workload profile pinned")


# ---- V1-S1: no push/PR triggers on Azure-authority workflows ----------------------

def check_triggers():
    bad = []
    for wf in AZURE_WORKFLOWS:
        doc = _yaml(wf)
        on = doc.get(True, doc.get("on")) or {}
        keys = set(on) if isinstance(on, dict) else set(on if isinstance(on, list) else [on])
        bad += [f"{wf.name}:{k}" for k in keys & {"push", "pull_request", "pull_request_target", "workflow_run"}]
    check("[STATIC] V1-S1-no-push-or-pr-triggers-on-azure-workflows", not bad, "; ".join(bad) or "azure-* workflows are workflow_dispatch/schedule/workflow_call only")


# ---- V1-S2: mutations only via mutate_with_ownership ---------------------------------

MUTATION = re.compile(r"\baz\s+(postgres\s+flexible-server\s+(start|stop|update|delete|restart)|containerapp\s+(job\s+)?(start|stop|update|delete|create|revision\s+(activate|deactivate))|deployment\s+(group|sub)\s+create|storage\s+entity\s+(delete)|rest\s+--method\s+(post|put|patch|delete)\s+--url\s+\S?https://management\.azure\.com)")


def _functions_with_mutations(src: str) -> tuple[set[str], list[str]]:
    """Returns (functions containing an az mutation, mutation lines outside any function)."""
    inside: list[str] = []
    found: set[str] = set()
    stray: list[str] = []
    depth = 0
    for line in src.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        m = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\(\)\s*\{", line)
        if m:
            inside.append(m.group(1))
            depth = 0
        depth += line.count("{") - line.count("}") if inside else 0
        if MUTATION.search(line):
            if inside:
                found.add(inside[-1])
            else:
                stray.append(stripped[:80])
        if inside and depth <= 0 and not m:
            inside.pop()
        elif inside and m and depth <= 0:
            inside.pop()
    return found, stray


def _strip_unowned_deploy_branches(block: str) -> str:
    """Drop the `else` arm of `if [ "$OWNED" = "true" ]` (staging/prod, which
    are outside the lifecycle and keep CDD-087's direct deploy path)."""
    out, skipping, guarded = [], False, False
    for line in block.splitlines():
        t = line.strip()
        if t.startswith('if [ "$OWNED" = "true" ]'):
            guarded = True
        elif guarded and t == "else":
            skipping = True
            continue
        elif guarded and t == "fi":
            skipping = guarded = False
        if not skipping:
            out.append(line)
    return "\n".join(out)


def check_mutation_failure_is_unknown():
    """F1/F5/F6/F7 rules. F1: no az mutation failure may map to an ordinary
    failure code; mutate_with_ownership records an outcome ONLY for rc=0."""
    ops = read(OPS)
    lines = ops.splitlines()
    bad = []
    for i, line in enumerate(lines):
        if line.strip().startswith("#") or not MUTATION.search(line):
            continue
        stmt = line
        j = i
        while stmt.rstrip().endswith("\\") and j + 1 < len(lines):
            j += 1
            stmt = stmt.rstrip()[:-1] + " " + lines[j].strip()
        if not re.search(r"\|\|\s*return 2\s*$", stmt.rstrip()):
            bad.append(line.strip()[:90])
    check("[STATIC] F1-every-az-mutation-failure-is-outcome-unknown", not bad, "; ".join(bad) or "every az mutation maps failure to rc=2")
    body = ops[ops.index("mutate_with_ownership() {"):ops.index("mutation_record_detail() {")]
    check("[STATIC] F1-outcome-recorded-only-for-observed-success", 'if [ "$rc" -eq 0 ]' in body and "-le 1" not in body and '"$rc" -eq 1' not in body,
          "outcome only on rc=0; every other rc -> OUTCOME_UNKNOWN")
    vj = ops[ops.index("_verify_job_start_wait() {"):ops.index("verify_job_run() {")]
    check("[STATIC] F7-verify-start-carries-recorded-correlation-id", "x-ms-correlation-request-id=$corr" in vj
          and vj.index("mutation_record_detail --correlation") < vj.index("az rest"), "correlation recorded on the intent before the ARM start request")
    run = ops[ops.index("verify_job_run() {"):ops.index("# ---- reconciliation")]
    check("[STATIC] F7-acceptance-bound-to-execution-and-correlation",
          all(k in run for k in ("--correlation-id", "--started-execution-name", "--activity-json", "--executor-principal-id")) and "--start-caller" not in run,
          "verify-accept receives execution name, correlation ID, activity and executor")
    monitor = "\n".join(_run_blocks(WORKFLOWS / "azure-lifecycle-restart-monitor.yml"))
    gated = "abandoned-action" in monitor and "d['deadlinePassed']" not in monitor \
        and re.search(r"CONTAIN\)\s*\n\s*if ! ownership_acquire \"\$ENV_NAME\" CONTAINMENT", monitor) is not None
    check("[STATIC] F5-monitor-contains-only-on-CONTAIN", gated, "deadline containment gated by abandoned-action (never READY/IN_USE)")
    m = re.search(r"\n# PART 45a[\s\S]*?(?=\n# PART )", read(GUIDE))
    sec = m.group(0).lower() if m else ""
    need = ("uninitialized", "adopt", "postgresql", "/health", "401", "cost", "golden", "retire", "never")
    check("[STATIC] F6-guide-interim-manual-procedure-for-unadopted-environments", bool(sec) and all(k in sec for k in need),
          "Part 45a: adoption gate, order, health/auth, cost, restrictions, retirement" if sec else "Part 45a missing")


def check_trusted_fingerprint_writers():
    """F9: the exhaustive writer-path audit, pinned. A trusted fingerprint is
    written only by the Stop checkpoint (ops lifecycle_stop_database) and the
    Baseline step; the Start's verification is persisted only through
    record-start-verification; nothing clears an integrity failure."""
    sources = {"az_lifecycle_ops.sh": read(OPS)} | {wf.name: "\n".join(_run_blocks(wf)) for wf in AZURE_WORKFLOWS}
    writers = sorted(n for n, src in sources.items() if "--fingerprint-evidence-json" in src)
    check("[STATIC] F9-fingerprint-writers-exhaustive", writers == ["az_lifecycle_ops.sh", "azure-lifecycle-reconcile.yml"],
          f"writers={writers}")
    ops = read(OPS)
    ops_writer_fns = [m for m in re.findall(r"^([a-z_]+)\(\) \{[\s\S]*?^\}", ops, re.MULTILINE)
                      if "--fingerprint-evidence-json" in ops[ops.index(m + "() {"):ops.index("\n}\n", ops.index(m + "() {"))]]
    check("[STATIC] F9-ops-fingerprint-writer-is-stop-checkpoint-only", ops_writer_fns == ["lifecycle_stop_database"], f"functions={ops_writer_fns}")
    compare_users = sorted(n for n, src in sources.items() if "compare-fingerprint" in src)
    start = sources["azure-lifecycle-start.yml"]
    check("[STATIC] F9-start-verification-persisted", not compare_users and "lifecycle_record_start_verification" in start,
          f"compare-fingerprint users={compare_users}")
    cli = read(LIFECYCLE / "lifecycle_cli.py")
    record = cli[cli.index("def cmd_record_start_verification"):cli.index("def cmd_stop_mode")]
    elsewhere = cli.replace(record, "")
    check("[STATIC] F9-integrity-failure-set-only-by-start-verification-never-cleared",
          "integrity_failure_at=" in record and "integrity_failure_at" not in elsewhere.replace("integrity_unresolved", "")
          and "integrity_failure_at=None" not in cli + read(LIFECYCLE / "lifecycle_controller.py"),
          "no CLI path clears or rewrites the integrity failure")
    stop = read(WORKFLOWS / "azure-lifecycle-stop.yml")
    check("[STATIC] F9-stop-verifies-only-verified-chains",
          re.search(r"STOPPING_VERIFYING_DATA[^\n]*\n\s*if: env\.NOETVA_STOP_MODE == 'CHECKPOINT'", stop) is not None,
          "db-verify at Stop runs only in CHECKPOINT mode")
    deploy = "\n".join(_run_blocks(WORKFLOWS / "azure-deploy.yml"))
    owned_lines = set(_strip_unowned_deploy_branches(deploy).splitlines())
    unowned = "\n".join(ln for ln in deploy.splitlines() if ln not in owned_lines)
    check("[STATIC] deploy-staging-prod-path-unchanged-semantics",
          "update_wait" not in unowned and "az containerapp update" in unowned and "az containerapp job update" in unowned,
          "staging/prod keep the CDD-087 direct update (no lifecycle read-back contract)")


def check_mutation_confinement():
    ops = read(OPS)
    ops_funcs, ops_stray = _functions_with_mutations(ops)
    allowed_ops = {"postgres_start_wait", "postgres_stop_wait", "containerapp_start_wait", "containerapp_stop_wait", "_verify_job_start_wait",
                   "containerapp_update_wait", "containerapp_job_update_wait", "containerapp_job_start_wait"}
    # CDD-097 erratum E97-1 s.3(b)(1): exactly these seven AZCO-I3 wait functions (E97-1 s.4).
    allowed_ops |= {"hibernation_delete_wait", "app_tier_deploy_wait", "managed_certificate_create_wait", "managed_certificate_delete_wait",
                    "hostname_add_wait", "acr_digest_lock_wait", "migration_alert_set_wait"}
    check("[STATIC] V1-S2-ops-mutations-only-in-wait-functions", ops_funcs <= allowed_ops and not ops_stray,
          f"functions={sorted(ops_funcs)} stray={ops_stray}" if not (ops_funcs <= allowed_ops and not ops_stray) else f"mutations only in {sorted(ops_funcs)}")
    corpus = ops + "\n".join(_strip_unowned_deploy_branches(b) if wf.name == "azure-deploy.yml" else b
                              for wf in AZURE_WORKFLOWS for b in _run_blocks(wf))
    invoked_outside = []
    for fn in ops_funcs:
        for line in corpus.splitlines():
            if re.search(rf"(^|\s){fn}\s+\"", line) and "mutate_with_ownership" not in line and not re.match(rf"^\s*{fn}\(\)", line):
                invoked_outside.append(f"{fn}: {line.strip()[:70]}")
    check("[STATIC] V1-S2-mutation-functions-only-called-through-mutate_with_ownership", not invoked_outside, "; ".join(invoked_outside) or "every wait-function call is wrapped")
    wf_problems = []
    for wf in AZURE_WORKFLOWS:
        for block in _run_blocks(wf):
            if wf.name == "azure-deploy.yml":
                block = _strip_unowned_deploy_branches(block)
            funcs, stray = _functions_with_mutations(block)
            wf_problems += [f"{wf.name}: stray mutation '{s}'" for s in stray]
            for fn in funcs:
                if not re.search(rf"mutate_with_ownership\s.*\s{fn}(\s|$)", block):
                    wf_problems.append(f"{wf.name}: {fn} never passed to mutate_with_ownership")
    check("[STATIC] V1-S2-workflow-mutations-only-through-mutate_with_ownership", not wf_problems, "; ".join(wf_problems) or "no stray az mutation in any azure-* workflow")
    deploy = "\n".join(_run_blocks(WORKFLOWS / "azure-deploy.yml"))
    direct_guarded = deploy.count('if [ "$OWNED" = "true" ]') >= 2
    check("[STATIC] deploy-direct-path-only-for-non-lifecycle-environments", direct_guarded, "direct calls only in the OWNED!=true (staging/prod) branch")


def check_job_start_confinement():
    lifecycle_blocks = "\n".join(b for wf in LIFECYCLE_WORKFLOWS for b in _run_blocks(wf))
    check("[STATIC] no-job-start-in-lifecycle-workflows", "job start" not in lifecycle_blocks,
          "start/stop/attest/reconcile/sweep/monitor never start any job directly (db-verify only via verify_job_run)")
    ops = _non_comment(read(OPS))
    arm_starts = [ln.strip() for ln in ops.splitlines() if "az rest --method post --url \"https://management.azure.com" in ln]
    only_verify = len(arm_starts) == 1 and "/start?" in arm_starts[0] and "_verify_job_start_wait" in ops.split(arm_starts[0])[0].rsplit("()", 1)[0][-60:]
    check("[STATIC] ops-arm-start-only-in-the-db-verify-start", only_verify, f"starts={arm_starts}")
    uses = [(wf.name, ln) for wf in AZURE_WORKFLOWS for b in _run_blocks(wf) for ln in b.splitlines() if "containerapp_job_start_wait" in ln]
    callers = {n for n, _ in uses}
    check("[STATIC] generic-job-start-only-in-deploy-and-golden-restore",
          callers <= {"azure-deploy.yml", "azure-golden-demo-restore.yml"} and not any("verify" in ln.lower() for _, ln in uses), f"callers={sorted(callers)}")
    overrides = [f"{wf.name}" for wf in AZURE_WORKFLOWS for b in _run_blocks(wf) for l in b.splitlines()
                 if "job start" in l and re.search(r"--(image|command|args|env-vars|cpu|memory|yaml)\b", l)]
    starts = [ln for ln in ops.splitlines() if "containerapp job start" in ln] + arm_starts
    overrides += ["az_lifecycle_ops.sh" for l in starts if re.search(r"--(image|command|args|env-vars|cpu|memory|yaml)\b", l)]
    check("[STATIC] no-job-start-overrides", not overrides, str(overrides) or "no start-time template override anywhere")
    forbidden = [wf.name for wf in AZURE_WORKFLOWS if re.search(r"db-bootstrap\b[\s\S]{0,40}job start|job start[\s\S]{0,80}db-bootstrap", read(wf))]
    check("[STATIC] bootstrap-job-never-started", not forbidden, str(forbidden) or "no workflow starts db-bootstrap")


# ---- authority, retirement, external services ------------------------------------

def check_authority_and_retirements():
    bad = []
    for wf in LIFECYCLE_WORKFLOWS:
        for m in re.finditer(r"options:\s*\[([^\]]+)\]", read(wf)):
            opts = {o.strip() for o in m.group(1).split(",")}
            if opts & {"prod", "production", "staging"} and "action" not in read(wf)[max(0, m.start() - 200):m.start()]:
                bad.append(f"{wf.name}: {sorted(opts)}")
        if re.search(r"matrix:\s*\n\s*environment:\s*\[([^\]]*)\]", read(wf)):
            envs = re.search(r"matrix:\s*\n\s*environment:\s*\[([^\]]*)\]", read(wf)).group(1)
            if "staging" in envs or "prod" in envs:
                bad.append(f"{wf.name}: matrix {envs}")
    check("[STATIC] H-10-lifecycle-workflows-dev-demo-only", not bad, "; ".join(bad) or "no staging/prod in any lifecycle choice list or matrix")
    ctrl = read(LIFECYCLE / "lifecycle_controller.py")
    check("[STATIC] H-10-controller-authority-dev-demo", 'LIFECYCLE_MANAGED_ENVIRONMENTS = frozenset({"dev", "demo"})' in ctrl, "dev, demo only")
    corpus = read(OPS) + "".join(read(wf) for wf in AZURE_WORKFLOWS)
    check("[STATIC] H-9-suppression-toggling-retired", "alert_suppression_set" not in corpus and "alert-processing-rule update" not in corpus, "no suppression toggling remains")
    roles = "".join(read(p) for p in AZCO_BICEP)
    check("[STATIC] H-9-no-actionRules-write-permission", "AlertsManagement/actionRules/write" not in roles, "removed from AZCO roles")
    cf = re.compile(r"api\.cloudflare\.com|X-Auth-Key|CLOUDFLARE_API|CF_API_TOKEN", re.IGNORECASE)
    files = [OPS] + AZURE_WORKFLOWS + AZCO_BICEP + list(LIFECYCLE.glob("*.py"))
    hits = [p.name for p in files if cf.search(read(p))]
    check("[STATIC] H-6-no-cloudflare-credentials-or-api", not hits, str(hits) or "no Cloudflare API host, token or Global API Key anywhere")
    check("[STATIC] api.noetva.ai-reserved", not any("api.noetva.ai" in read(p) for p in files), "no AZCO artifact creates or references api.noetva.ai")


# ---- credential confinement and log hygiene -------------------------------------

def check_verify_credential_confinement():
    src = read(DBVERIFY / "verify_readonly.py")
    tree = ast.parse(src)
    imports = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module} | {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    bad = [m for m in imports if m and (m.startswith("azure.keyvault") or m.startswith("azure.mgmt") or m == "requests" or m == "urllib.request")]
    creds = set(re.findall(r"\b(\w+Credential)\(", _non_comment(src)))
    check("[STATIC] E5-verify-only-managed-identity-for-storage", creds == {"ManagedIdentityCredential"} and not bad,
          f"credential classes={sorted(creds)} forbidden imports={bad}")
    check("[STATIC] E5-no-imds-or-ambient-identity", not re.search(r"169\.254\.169\.254|IDENTITY_ENDPOINT|DefaultAzureCredential|MSI_ENDPOINT", src), "no raw IMDS or ambient credential use")
    check("[STATIC] E5-client-id-pinned", "ManagedIdentityCredential(client_id=" in src, "token acquisition pinned to the id-dbverify client ID")
    no_print_secrets = not re.search(r"(?<![\w.])print\([^)]*\b(dsn|key|password)\b", src, re.IGNORECASE)
    check("[STATIC] verify-never-prints-dsn-or-key", no_print_secrets, "stdout carries executionName, prefix and status only")


def check_log_hygiene():
    problems = []
    for wf in AZURE_WORKFLOWS:
        src = read(wf)
        if re.search(r"^\s*set\s+-[a-z]*x", src, re.MULTILINE):
            problems.append(f"{wf.name}: set -x")
        if "actions/upload-artifact" in src:
            problems.append(f"{wf.name}: artifact upload")
    if re.search(r"^\s*set\s+-[a-z]*x", read(OPS), re.MULTILINE):
        problems.append("ops: set -x")
    check("[STATIC] B-08-no-tracing-or-artifacts", not problems, "; ".join(problems) or "no set -x, no artifact upload in azure workflows")
    raw = []
    for wf in LIFECYCLE_WORKFLOWS:
        for block in _run_blocks(wf):
            for line in block.splitlines():
                s = line.strip()
                if s.startswith("az ") and "--output none" not in s and "-o none" not in s:
                    raw.append(f"{wf.name}: {s[:60]}")
    check("[STATIC] B-08-no-raw-az-output-in-lifecycle-logs", not raw, "; ".join(raw) or "every bare az call in lifecycle workflows is captured or --output none")
    masked = all("secrets.AZURE_SUBSCRIPTION_ID" in read(wf) and "vars.AZURE_SUBSCRIPTION_ID" not in read(wf) for wf in LIFECYCLE_WORKFLOWS)
    check("[STATIC] B-08-lifecycle-ids-from-masked-secrets", masked, "subscription/tenant/client IDs come from GitHub secrets (masked)")


def check_workflow_permissions():
    problems = []
    for wf in AZURE_WORKFLOWS:
        src = _non_comment(read(wf))
        if "actions: write" in src:
            problems.append(f"{wf.name}: actions: write")
        if "gh workflow run" in src:
            problems.append(f"{wf.name}: dispatches another workflow")
        if ("deploy_runs_json" in src or "gh run " in src) and "actions: read" not in src:
            problems.append(f"{wf.name}: queries runs without actions: read")
    check("[STATIC] L-05-L-06-permissions-and-no-dispatch", not problems, "; ".join(problems) or "no actions:write, no dispatch; run queries have actions:read")
    deploy = _yaml(WORKFLOWS / "azure-deploy.yml")
    check("[STATIC] L-08-deploy-run-name-carries-environment", "inputs.environment" in str(deploy.get("run-name", "")), str(deploy.get("run-name")))
    check("[STATIC] L-07-deploy-ensure-job-environment-bound", "environment" in deploy["jobs"]["ensure-environment-ready"], "ensure-environment-ready binds the GitHub environment")
    check("[STATIC] L-06-deploy-not-in-lifecycle-concurrency-group", "lifecycle-" not in str(deploy.get("concurrency")), str(deploy.get("concurrency")))


# ---- fail-closed step outputs (separately authorized I1 correction, fix/azco-i1-start-fail-closed) ----
# A command substitution inside echo's argument is not subject to errexit: a failing helper
# would write an empty value to $GITHUB_ENV / $GITHUB_OUTPUT and the step would "succeed".

MASKED_STEP_OUTPUT = re.compile(r'^\s*echo\s+"[A-Za-z_][A-Za-z0-9_]*=\$\(.*>>\s*"\$GITHUB_(ENV|OUTPUT)"', re.MULTILINE)
START_VERIFY_STEP = "STARTING_VERIFYING_DATA -- run db-verify"
START_FIXED_LINES = (  # as they appear in the parsed run block (YAML indentation removed)
    "execution=$(lc_json \"$evidence\" \"d['executionName']\")\n"
    "[ -n \"$execution\" ] || { echo \"::error::the accepted verify evidence names no execution; refusing\"; exit 1; }\n"
    "echo \"NOETVA_VERIFY_EXECUTION=$execution\" >> \"$GITHUB_ENV\"\n")
START_MASKED_LINE = "echo \"NOETVA_VERIFY_EXECUTION=$(lc_json \"$evidence\" \"d['executionName']\")\" >> \"$GITHUB_ENV\"\n"


def _masked_step_outputs(text: str) -> list[str]:
    return [m.group(0).strip()[:60] for m in MASKED_STEP_OUTPUT.finditer(text)]


def _start_verify_block(text: str) -> str:
    import yaml
    doc = yaml.safe_load(text)
    return next(st["run"] for job in doc["jobs"].values() for st in job.get("steps", []) if START_VERIFY_STEP in str(st.get("name", "")))


def _run_start_verify(block: str, evidence: str) -> tuple[int, str]:
    """[SHIM] the REAL Start step block, with only verify_job_run stubbed (no Azure)."""
    with tempfile.TemporaryDirectory() as tmp:
        env_file = Path(tmp) / "github_env"
        env_file.write_text("")
        stub = Path(tmp) / "stub.sh"
        stub.write_text('verify_job_run() { printf "%s" "$FAKE_EVIDENCE"; }\n')
        script = block.replace("source infra/azure/lifecycle/az_lifecycle_ops.sh", f'source "{OPS}"; source "{stub}"')
        env = dict(os.environ, GITHUB_ENV=str(env_file), RUNNER_TEMP=tmp, FAKE_EVIDENCE=evidence, ENV_NAME="dev", RG="rg-noetva-dev",
                   PYTHONDONTWRITEBYTECODE="1")
        env.pop("GITHUB_ACTIONS", None)
        proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=120)
        return proc.returncode, env_file.read_text()


def check_start_step_outputs_fail_closed():
    wfs = {wf.name: read(wf) for wf in LIFECYCLE_WORKFLOWS}
    masked = [f"{n}: {m}" for n, t in wfs.items() for m in _masked_step_outputs(t)]
    check("[STATIC] L-fail-closed-step-outputs", not masked, "; ".join(masked) or "every lifecycle step output is assigned before it is written")
    block = _start_verify_block(wfs["azure-lifecycle-start.yml"])
    defective = block.replace(START_FIXED_LINES, START_MASKED_LINE)
    check("[STATIC] L-fail-closed-mutant-rejected", defective != block and bool(_masked_step_outputs(defective)),
          "reintroducing the masked echo form is rejected by L-fail-closed-step-outputs" if defective != block else "stale anchor")
    good = '{"status":"PASS","executionName":"noetva-dev-eus2-db-verify-x1"}'
    bad = '{"status":"PASS"}'
    rc_ok, env_ok = _run_start_verify(block, good)
    check("[SHIM] L-start-verify-normal-path-unchanged", rc_ok == 0 and env_ok == "NOETVA_VERIFY_EXECUTION=noetva-dev-eus2-db-verify-x1\n",
          f"rc={rc_ok} env={env_ok!r}")
    rc_bad, env_bad = _run_start_verify(block, bad)
    check("[SHIM] L-start-verify-missing-execution-fails-the-step", rc_bad != 0 and "NOETVA_VERIFY_EXECUTION" not in env_bad,
          f"rc={rc_bad} env={env_bad!r}")
    rc_def, env_def = _run_start_verify(defective, bad)
    check("[SHIM] L-start-verify-defect-reproduces-on-the-masked-form", rc_def == 0 and env_def == "NOETVA_VERIFY_EXECUTION=\n",
          f"masked form: rc={rc_def} env={env_def!r} (the defect this correction removes)")


# ---- RBAC and policy shape ----------------------------------------------------

def check_rbac_shape():
    roles = _non_comment("".join(read(p) for p in AZCO_BICEP))
    acts = re.findall(r"'(Microsoft\.[A-Za-z./*]+)'", roles)
    bad = [a for a in acts if a.endswith("/delete") or a.startswith("Microsoft.Authorization/") and "roleDefinitions" not in a and "roleAssignments" not in a and "policy" not in a
           or "listkeys" in a.lower() or "listsecrets" in a.lower() or a == "Microsoft.App/jobs/write"]
    check("[STATIC] L-17-no-delete-authorization-listkeys-listsecrets-jobwrite", not bad, str(bad) or "no destructive or credential-listing action in any AZCO role")
    check("[STATIC] no-subscription-scope-role-assignment", "scope: subscription()" not in roles, "AZCO assignments are RG/resource scoped only")
    storage = read(MODULES / "lifecycle-state-storage.bicep")
    check("[STATIC] B-02-shared-key-disabled", "allowSharedKeyAccess: false" in storage, "Entra-only data access")
    check("[STATIC] B-02-data-roles-at-object-scope", storage.count("scope: tables[i]") == 3 and storage.count("scope: evidenceContainers[i]") == 3, "table/container-scope assignments only")
    check("[STATIC] H-16-immutability-unlocked", "immutableStorageWithVersioning" in storage and "Locked" not in storage and "/lock" not in storage, "version-level immutability present; no lock in source")
    for path in (INFRA / "lifecycle-main.bicep", MODULES / "lifecycle-identity.bicep", MODULES / "verify-exec-identity.bicep"):
        check(f"[STATIC] H-17-dev-demo-guard-{path.name}", "contains(['dev', 'demo'], e)" in read(path), "fail() on any other environment")
    hb = read(MODULES / "lifecycle-heartbeat.bicep")
    check("[STATIC] F-06-dcr-stamps-environment", 'Environment = "${w.env}"' in hb and "scope: dcr[i]" in hb, "transformation stamps Environment; writer scoped to its own DCR")
    main = read(INFRA / "lifecycle-main.bicep")
    check("[STATIC] dev-only-default", "param environments array = ['dev']" in main, "lifecycle-main defaults to dev only")


VERIFIED_JOB_ARRAY_ALIASES = {  # read-only az provider alias listing, NOETVA-AZCO-G-FINAL
    "Microsoft.App/jobs/template.containers[*]", "Microsoft.App/jobs/template.containers[*].env[*]",
    "Microsoft.App/jobs/template.containers[*].volumeMounts[*]", "Microsoft.App/jobs/template.initContainers[*]",
    "Microsoft.App/jobs/template.volumes[*]", "Microsoft.App/jobs/configuration.secrets[*]",
    "Microsoft.App/jobs/configuration.registries[*]"}


def check_policy_shape():
    tpl = _compiled("modules/verify-job-policy.bicep")
    definition = next(r for r in tpl["resources"] if r["type"] == "Microsoft.Authorization/policyDefinitions")
    rule = json.dumps(definition["properties"]["policyRule"])
    check("[STATIC] E1-policy-expressions-escaped", rule.count('"[[parameters(') >= 9 and '"[parameters(' not in rule, "policy expressions stored literally for the policy engine")
    counted = set(re.findall(r'"count": \{"field": "([^"]+)"', rule))
    check("[STATIC] E1-policy-uses-only-verified-array-aliases", counted <= VERIFIED_JOB_ARRAY_ALIASES, f"unverified: {sorted(counted - VERIFIED_JOB_ARRAY_ALIASES)}")
    needed = ["template.containers[*].image", "template.containers[*].command", "template.containers[*].args", "configuration.secrets[*].value",
              "configuration.secrets[*].keyVaultUrl", "configuration.registries[*].identity", "template.initContainers[*]", "template.volumes[*]", "configuration.triggerType"]
    missing = [n for n in needed if n not in rule]
    check("[STATIC] E1-policy-covers-contract-properties", not missing, f"missing: {missing}" if missing else "image, command, args, env, secrets, registries, init containers, volumes, trigger")
    check("[STATIC] E1-policy-default-effect-deny", "param effect string = 'Deny'" in read(MODULES / "verify-job-policy.bicep"), "Deny by default")


# ---- database verification (F-01, F-02, C-01) -----------------------------------

def check_db_verify_contract():
    sql = _non_comment(read(INFRA / "db-bootstrap" / "003_create_verify_role.sql"))
    check("[STATIC] F-01-no-predefined-read-roles-granted", not re.search(r"\bGRANT\s+pg_(read_all_data|read_all_stats|monitor)\b", sql, re.IGNORECASE), "explicit SELECT grants only")
    granted = set()
    for privs in re.findall(r"GRANT\s+([A-Z ,]+?)\s+ON\b[^;]*TO\s+noetva_verify", sql, re.IGNORECASE):
        granted |= {p.strip().upper() for p in privs.split(",")}
    check("[STATIC] F-01-only-connect-usage-select-granted", granted and granted <= {"CONNECT", "USAGE", "SELECT"}, f"granted privileges: {sorted(granted)}")
    check("[STATIC] F-01-no-password-literal", ":'verify_password'" in sql and not re.search(r"PASSWORD\s+'", sql), "password only via psql variable")
    src = read(DBVERIFY / "verify_readonly.py")
    fn = next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef) and n.name == "sorted_digest_list")
    body = ast.unparse(fn)
    check("[STATIC] C-01-digest-list-is-a-multiset", "set(" not in body and "sorted(items)" in body, "sorted list of every element, never a set")
    spec = json.loads(read(DBVERIFY / "verify_spec_v1.json"))
    check("[STATIC] C-01-spec-states-duplicates-retained", "INCLUDING DUPLICATES" in spec["encoding"]["sortedList"], spec["encoding"]["sortedList"][:80])
    check("[STATIC] F-02-relationship-digest-exact-frozen-form", spec["encoding"]["relationshipDigest"].startswith("HMAC-SHA256(K, sortedList(fkHmacs))"), spec["encoding"]["relationshipDigest"])
    check("[STATIC] F-02-reads-FROM-ONLY-under-serializable-read-only", "FROM ONLY" in src and "SERIALIZABLE" in src and "read_only = True" in src and "deferrable = True" in src, "one consistent snapshot, each row once")
    dockerfile = read(DBVERIFY / "Dockerfile")
    check("[STATIC] verify-image-base-digest-pinned", re.search(r"^FROM\s+\S+@sha256:[0-9a-f]{64}$", dockerfile, re.MULTILINE) is not None, "base image pinned by digest")


# ---- V2: ETag-faithful fake az + real ops/CLI ---------------------------------------

FAKE_AZ = r'''#!/usr/bin/env python3
# Fake az for the AZCO V2 suite. ETag-faithful to az CLI 2.84: an empty or
# '*' --if-match is an UNCONDITIONAL replace; a missing row is exit 3 +
# ResourceNotFound; a missing table is exit 3 + TableNotFound. Models
# table-scope RBAC via FAKE_ALLOWED_TABLES (read) and FAKE_WRITE_TABLES (write;
# defaults to the read list), and a small Azure "world"
# (PostgreSQL, apps, jobs/executions, activity log) with failure injection:
#   FAKE_FAIL_AFTER_ACCEPT=<op>  apply the change, then exit 1 (lost response)
#   FAKE_FAIL_NO_ACCEPT=<op>     exit 1 now; the change appears on a LATER read
#   FAKE_SHOW_FAIL=<kind>        every read of that kind fails (polling failure)
#   FAKE_FAIL_WRITE_TABLE=<table> every write to that table fails (partial writes)
#   FAKE_UPDATE_DRIFT=1          an update also changes a non-image template property
import json, os, sys
from pathlib import Path
a = sys.argv[1:]
root = Path(os.environ["FAKE_TABLE_DIR"])
with open(root / "calls.log", "a") as fh:
    fh.write(" ".join(a) + "\n")
def opt(name):
    return a[a.index(name) + 1] if name in a else None
wf = root / "world.json"
world = json.loads(wf.read_text()) if wf.exists() else {"pg": {}, "apps": {}, "jobs": {}, "activity": [], "delayed": []}
def save():
    wf.write_text(json.dumps(world))
def mutate(op, apply):
    if os.environ.get("FAKE_FAIL_NO_ACCEPT") == op:
        world["delayed"].append(op); save(); print("network error: connection reset", file=sys.stderr); sys.exit(1)
    apply(); save()
    if os.environ.get("FAKE_FAIL_AFTER_ACCEPT") == op:
        print("network error after the request was accepted", file=sys.stderr); sys.exit(1)
    sys.exit(0)
def settle_delayed(op, apply):
    if op in world["delayed"]:
        world["delayed"].remove(op); apply(); save()
def arm(res):
    return {"properties": {"provisioningState": res["provisioningState"],
                           "template": {"containers": [{"name": "main", "image": res["image"], "env": res.get("env", [])}],
                                        "revisionSuffix": res.get("revision", "r1")}}}
def update(res):
    res.update(image=opt("--image"), provisioningState="Succeeded", revision=f"r{int(res.get('revision', 'r1')[1:]) + 1}")
    if os.environ.get("FAKE_UPDATE_DRIFT") == "1":
        res["env"] = [{"name": "DRIFT", "value": "1"}]
def show_fail(kind):
    if os.environ.get("FAKE_SHOW_FAIL") == kind:
        print("transient read failure", file=sys.stderr); sys.exit(1)
q = opt("--query") or ""
if a[:2] == ["storage", "entity"]:
    op, table = a[2], opt("--table-name")
    if table not in os.environ.get("FAKE_ALLOWED_TABLES", "").split(","):
        print("AuthorizationPermissionMismatch: This request is not authorized to perform this operation.", file=sys.stderr); sys.exit(1)
    if op != "show" and table not in os.environ.get("FAKE_WRITE_TABLES", os.environ.get("FAKE_ALLOWED_TABLES", "")).split(","):
        print("AuthorizationPermissionMismatch: This request is not authorized to perform this operation.", file=sys.stderr); sys.exit(1)
    if op != "show" and os.environ.get("FAKE_FAIL_WRITE_TABLE") == table:
        print("transient failure writing " + table, file=sys.stderr); sys.exit(1)
    if table not in os.environ.get("FAKE_EXISTING_TABLES", "").split(","):
        print("(TableNotFound) The table specified does not exist.", file=sys.stderr); sys.exit(3)
    tdir = root / table; tdir.mkdir(exist_ok=True)
    fail_flag = root / "fail-next-write"
    if op == "show":
        f = tdir / f"{opt('--partition-key')}-{opt('--row-key')}.json"
        if not f.exists():
            print("(ResourceNotFound) The specified resource does not exist.", file=sys.stderr); sys.exit(3)
        print(f.read_text()); sys.exit(0)
    ent = a[a.index("--entity") + 1:]
    stop = next((i for i, v in enumerate(ent) if v.startswith("--")), len(ent))
    kv = dict(x.split("=", 1) for x in ent[:stop])
    f = tdir / f"{kv['PartitionKey']}-{kv['RowKey']}.json"
    if fail_flag.exists():
        fail_flag.unlink(); print("transient failure", file=sys.stderr); sys.exit(1)
    if op == "insert":
        if f.exists():
            print("(EntityAlreadyExists) 409", file=sys.stderr); sys.exit(1)
        kv["etag"] = 'W/"1"'; f.write_text(json.dumps(kv)); sys.exit(0)
    if op == "replace":
        if not f.exists():
            print("(ResourceNotFound)", file=sys.stderr); sys.exit(3)
        cur = json.loads(f.read_text()); im = opt("--if-match")
        if im not in (None, "", "*") and im != cur["etag"]:
            print("(UpdateConditionNotSatisfied) 412", file=sys.stderr); sys.exit(1)
        n = int(cur["etag"].split('"')[1]) + 1
        kv["etag"] = f'W/"{n}"'; f.write_text(json.dumps(kv)); sys.exit(0)
if a[:2] == ["postgres", "flexible-server"]:
    name = opt("--name") or opt("-n")
    up = lambda: world["pg"].__setitem__(name, "Ready")
    down = lambda: world["pg"].__setitem__(name, "Stopped")
    if a[2] == "show":
        show_fail("pg"); settle_delayed("pg_start", up); settle_delayed("pg_stop", down)
        print(f"/rid/pg/{name}" if q == "id" else world["pg"].get(name, "Stopped")); sys.exit(0)
    if a[2] == "start":
        mutate("pg_start", up)
    if a[2] == "stop":
        mutate("pg_stop", down)
if a[:1] == ["containerapp"] and len(a) > 1 and a[1] in ("show", "start", "stop", "update"):
    name = opt("--name") or opt("-n")
    app = world["apps"].setdefault(name, {"runningStatus": "Stopped", "image": "img@sha256:old", "provisioningState": "Succeeded"})
    if a[1] == "show":
        show_fail("app")
        settle_delayed("app_start", lambda: app.update(runningStatus="Running"))
        settle_delayed("app_stop", lambda: app.update(runningStatus="Stopped"))
        if q == "id": print(f"/rid/app/{name}")
        elif "runningStatus" in q: print(app["runningStatus"])
        elif "join" in q: print(f"{app['image']} {app['provisioningState']}")
        elif q.startswith("{image"): print(json.dumps({"image": app["image"], "provisioningState": app["provisioningState"]}))
        elif "containers[0].image" in q: print(app["image"])
        else: print(json.dumps(arm(app)))
        sys.exit(0)
    if a[1] == "start": mutate("app_start", lambda: app.update(runningStatus="Running"))
    if a[1] == "stop": mutate("app_stop", lambda: app.update(runningStatus="Stopped"))
    if a[1] == "update": mutate("app_update", lambda: update(app))
if a[:2] == ["containerapp", "job"]:
    if a[2] == "list":
        print("\n".join(world["jobs"])); sys.exit(0)
    name = opt("--name") or opt("-n")
    job = world["jobs"].setdefault(name, {"image": "img@sha256:old", "provisioningState": "Succeeded", "executions": []})
    if a[2] == "show":
        show_fail("job")
        if q == "id": print(f"/rid/job/{name}")
        elif "join" in q: print(f"{job['image']} {job['provisioningState']}")
        elif q.startswith("{image"): print(json.dumps({"image": job["image"], "provisioningState": job["provisioningState"]}))
        elif "containers[0].image" in q: print(job["image"])
        else: print(json.dumps(arm(job)))
        save(); sys.exit(0)
    if a[2] == "update":
        mutate("job_update", lambda: update(job))
    if a[2] == "start":
        ex = {"name": f"{name}-x{len(job['executions']) + 1}", "status": os.environ.get("FAKE_EXEC_STATUS", "Succeeded"),
              "startTime": os.environ.get("FAKE_NOW_ISO", "2099-01-01T00:00:00+00:00")}
        job["executions"].append(ex); save()
        if os.environ.get("FAKE_FAIL_AFTER_ACCEPT") == "job_start":
            print("network error after the request was accepted", file=sys.stderr); sys.exit(1)
        print(json.dumps({"name": ex["name"]})); sys.exit(0)
    if a[2] == "execution":
        show_fail("execution")
        if a[3] == "list":
            print(json.dumps(job["executions"] if "name:name" in q else [{"status": e["status"]} for e in job["executions"]])); sys.exit(0)
        if a[3] == "show":
            e = next((e for e in job["executions"] if e["name"] == opt("--job-execution-name")), None)
            if e is None: sys.exit(3)
            print(e["status"] if "status" in q else json.dumps({"name": e["name"], "properties": {"status": e["status"]}})); sys.exit(0)
if a[:3] == ["monitor", "activity-log", "list"]:
    print(json.dumps(world.get("activity", []))); sys.exit(0)
if a[:2] == ["containerapp", "env"]:
    print("Succeeded"); sys.exit(0)
print("fake az: unsupported: " + " ".join(a), file=sys.stderr); sys.exit(1)
'''

FAKE_GH = r'''#!/usr/bin/env python3
# Fake gh: `run view <id> --json status,updatedAt` from $FAKE_TABLE_DIR/runs.json
# (default: completed long ago); `run list` -> [].
import json, os, sys
from pathlib import Path
a = sys.argv[1:]
root = Path(os.environ["FAKE_TABLE_DIR"])
if a[:2] == ["run", "view"]:
    runs = json.loads((root / "runs.json").read_text()) if (root / "runs.json").exists() else {}
    r = runs.get(a[2], {"status": "completed", "updatedAt": "2000-01-01T00:00:00Z"})
    if r.get("status") == "ERROR":
        sys.exit(1)
    print(json.dumps(r)); sys.exit(0)
if a[:2] == ["run", "list"]:
    print("[]"); sys.exit(0)
sys.exit(1)
'''

V2_SCRIPT = r'''
set -uo pipefail
source "%(ops)s"
# ops.sh enables errexit for workflow steps; the suite asserts expected
# refusals itself, so it must not abort on them.
set +e
export NOETVA_LIFECYCLE_ACTOR=v2
result() { echo "RESULT $1 $2"; }

# 1 absent row vs missing table vs unauthorized table (L-20, B-02)
out=$(lifecycle_row_read dev state) && [ "$out" = "{}" ] && result absent-row-is-empty-json PASS || result absent-row-is-empty-json FAIL
lifecycle_row_read demo state >/dev/null 2>&1 && result missing-table-is-a-failure FAIL || result missing-table-is-a-failure PASS
NOETVA_LIFECYCLE_STORAGE_ACCOUNT=x FAKE_ALLOWED_TABLES=noetvalifecycledev lifecycle_row_read demo state >/dev/null 2>&1 && result cross-env-read-refused FAIL || result cross-env-read-refused PASS
lifecycle_require_env staging 2>/dev/null && result staging-unrepresentable FAIL || result staging-unrepresentable PASS
lifecycle_require_env prod 2>/dev/null && result prod-unrepresentable FAIL || result prod-unrepresentable PASS

# 2 uninitialized: no transition without adoption (A-05)
NOETVA_OPERATION_ID=x NOETVA_FENCING_TOKEN=1 lifecycle_transition dev START_REQUESTED >/dev/null 2>&1 && result uninitialized-refuses-transition FAIL || result uninitialized-refuses-transition PASS

# 3 adoption (insert-only) then empty-ETag write refused BEFORE az (L-19)
ev='{"rowAbsent":true,"postgresState":"Stopped","frontendRunningStatus":"Stopped","backendRunningStatus":"Stopped","jobExecutionsNonTerminal":0,"managedEnvironmentPresent":true}'
ent=$(lc_cli adopt-dormant --environment dev --confirm ADOPT-DORMANT-dev --actor v2 --evidence-json "$ev" | jq -c .entity)
lifecycle_row_write dev state "$ent" INSERT && result adopt-inserts-dormant PASS || result adopt-inserts-dormant FAIL
lifecycle_row_write dev state "$ent" INSERT 2>/dev/null && result second-insert-409 FAIL || result second-insert-409 PASS
before=$(wc -l < "$FAKE_TABLE_DIR/calls.log")
lifecycle_row_write dev state "$ent" "" 2>/dev/null && result empty-etag-refused FAIL || result empty-etag-refused PASS
lifecycle_row_write dev state "$ent" "*" 2>/dev/null && result wildcard-etag-refused FAIL || result wildcard-etag-refused PASS
after=$(wc -l < "$FAKE_TABLE_DIR/calls.log")
[ "$before" = "$after" ] && result unconditional-write-never-reaches-az PASS || result unconditional-write-never-reaches-az FAIL

# 4 START ownership, write-ahead intent, outcome, transitions (B-04)
ownership_acquire dev START >/dev/null && result start-ownership-acquired PASS || result start-ownership-acquired FAIL
lifecycle_transition dev START_REQUESTED && lifecycle_transition dev STARTING_DATABASE && result owned-transitions PASS || result owned-transitions FAIL
mut_ok() { touch "$FAKE_TABLE_DIR/mutated-ok"; return 0; }
mutate_with_ownership dev pg_start pg mut_ok && [ -f "$FAKE_TABLE_DIR/mutated-ok" ] && result mutation-with-intent-and-outcome PASS || result mutation-with-intent-and-outcome FAIL
p=$(lifecycle_row_read dev ownership | jq -r '.pendingMutationId // ""'); [ -z "$p" ] && result outcome-clears-intent PASS || result outcome-clears-intent FAIL

# 5 monitor cannot take over an active START (B-04 proof obligation)
saved_op=$NOETVA_OPERATION_ID saved_tok=$NOETVA_FENCING_TOKEN
( ownership_acquire dev CONTAINMENT >/dev/null 2>&1 ) && result containment-refused-during-start FAIL || result containment-refused-during-start PASS

# 6 intent-write failure => mutation NOT issued (F-03)
touch "$FAKE_TABLE_DIR/fail-next-write"
mut_marker() { touch "$FAKE_TABLE_DIR/mutated-despite-failed-intent"; return 0; }
mutate_with_ownership dev pg_stop pg mut_marker 2>/dev/null; [ ! -f "$FAKE_TABLE_DIR/mutated-despite-failed-intent" ] && result failed-intent-blocks-mutation PASS || result failed-intent-blocks-mutation FAIL

# 7 ambiguous outcome => OUTCOME_UNKNOWN, no release, no acquire (F-03)
mut_unknown() { return 2; }
mutate_with_ownership dev pg_start pg mut_unknown 2>/dev/null; rc=$?
cond=$(lifecycle_row_read dev ownership | jq -r .condition)
[ "$rc" = "2" ] && [ "$cond" = "OUTCOME_UNKNOWN" ] && result ambiguous-outcome-is-unknown PASS || result ambiguous-outcome-is-unknown FAIL
ownership_release dev >/dev/null 2>&1 && result unknown-blocks-release FAIL || result unknown-blocks-release PASS
( NOETVA_OPERATION_ID= ownership_acquire dev CONTAINMENT >/dev/null 2>&1 ) && result unknown-blocks-containment FAIL || result unknown-blocks-containment PASS
( ownership_acquire dev STOP >/dev/null 2>&1 ) && result unknown-blocks-any-acquire FAIL || result unknown-blocks-any-acquire PASS

# 8 a run killed mid-mutation leaves its intent pending (cancellation never releases)
lifecycle_row_write demo-unused x x x 2>/dev/null
own_clean='{}'
rm -f "$FAKE_TABLE_DIR/noetvaownershipdev/noetva-ownership.json"
ownership_acquire dev START >/dev/null
bash -c 'source "%(ops)s"; mut_kill() { kill -9 $$; }; mutate_with_ownership dev pg_start pg mut_kill' >/dev/null 2>&1
pend=$(lifecycle_row_read dev ownership | jq -r '.pendingMutationId // ""')
[ -n "$pend" ] && result killed-run-leaves-intent-pending PASS || result killed-run-leaves-intent-pending FAIL
( ownership_acquire dev CONTAINMENT >/dev/null 2>&1 ) && result killed-run-blocks-everyone FAIL || result killed-run-blocks-everyone PASS

# 9 stale ETag on the state row is a 412 abort (no retry)
row=$(lifecycle_row_read dev state)
stale=$(echo "$row" | jq -r .etag)
lifecycle_row_write dev state "$(echo "$row" | jq -c 'del(.etag)')" "$stale" >/dev/null && \
lifecycle_row_write dev state "$(echo "$row" | jq -c 'del(.etag)')" "$stale" 2>/dev/null && result stale-etag-412 FAIL || result stale-etag-412 PASS

# ===== I1-VM-R1: F1-F5 scenarios against the modelled Azure world ==============
OVR="$FAKE_TABLE_DIR/../overrides.sh"
cat > "$OVR" <<'OVREOF'
lifecycle_sleep() { :; }
lifecycle_utc_now() {  # deterministic clock: +6 minutes per call
  local n; n=$(cat "$FAKE_TABLE_DIR/clock" 2>/dev/null || echo 0); echo $((n + 1)) > "$FAKE_TABLE_DIR/clock"
  python3 -I -c 'import sys, datetime as d; print((d.datetime(2030, 1, 1, tzinfo=d.timezone.utc) + d.timedelta(minutes=6 * int(sys.argv[1]))).isoformat())' "$n"
}
OVREOF
source "$OVR"
export NOETVA_POLL_SECONDS=300 NOETVA_RECONCILE_GAP_SECONDS=0 NOETVA_VERIFY_IMAGE=verify@sha256:dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd
T="$FAKE_TABLE_DIR/noetvalifecycledev"
O="$FAKE_TABLE_DIR/noetvaownershipdev"
EVF="$FAKE_TABLE_DIR/../evidence.json"
echo '{"status":"PASS","contentFingerprint":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","specVersion":"1","runtimeMetadata":{}}' > "$EVF"
world() { echo "$1" > "$FAKE_TABLE_DIR/world.json"; }
RUNNING_WORLD='{"pg":{"noetva-dev-eus2-pg":"Ready"},"apps":{"noetva-dev-eus2-frontend":{"runningStatus":"Running","image":"img@sha256:old","provisioningState":"Succeeded"},"noetva-dev-eus2-backend":{"runningStatus":"Running","image":"img@sha256:old","provisioningState":"Succeeded"}},"jobs":{},"activity":[],"delayed":[]}'
reset_env() {  # fresh DORMANT-adopted dev with the given state and a running world
  rm -rf "$T" "$O" "$FAKE_TABLE_DIR/runs.json" "$FAKE_TABLE_DIR/clock"; : > "$FAKE_TABLE_DIR/calls.log"
  unset NOETVA_OPERATION_ID NOETVA_FENCING_TOKEN NOETVA_OPERATION_KIND FAKE_FAIL_AFTER_ACCEPT FAKE_FAIL_NO_ACCEPT FAKE_SHOW_FAIL
  world "$RUNNING_WORLD"
  lifecycle_row_write dev state "$(lc_cli adopt-dormant --environment dev --confirm ADOPT-DORMANT-dev --actor v2 --evidence-json "$ev" | jq -c .entity)" INSERT >/dev/null
  python3 -I -c 'import json,sys; p=sys.argv[1]; d=json.load(open(p)); d["state"]=sys.argv[2]
if sys.argv[2] in ("READY", "IN_USE"): d["dataVerifiedOperationId"]="op-verified"   # READY is only reachable through a verified Start
json.dump(d, open(p, "w"))' "$T/noetva-state.json" "$1"
}
age_ownership() {  # simulate 5 h passing for the current owner (lease, deadline, intent)
  python3 -I -c 'import json,sys,datetime as d
p=sys.argv[1]; r=json.load(open(p))
for k in ("acquiredAt","leaseExpiresAt","operationDeadlineAt","pendingMutationIssuedAt","unknownSince"):
    if r.get(k): r[k]=(d.datetime.fromisoformat(r[k])-d.timedelta(hours=5)).isoformat()
json.dump(r, open(p, "w"))' "$O/noetva-ownership.json"
}
own() { lifecycle_row_read dev ownership | jq -r ".$1 // \"\""; }
st() { lifecycle_row_read dev state | jq -r .state; }
wpg() { jq -r '.pg["noetva-dev-eus2-pg"]' "$FAKE_TABLE_DIR/world.json"; }
napp() { jq -r ".apps[\"noetva-dev-eus2-$1\"].runningStatus" "$FAKE_TABLE_DIR/world.json"; }
calls() { grep -c -- "$1" "$FAKE_TABLE_DIR/calls.log" || true; }
killed() { bash -c "source '%(ops)s'; source '$OVR'; set +e; $1" >/dev/null 2>&1; }
RG=rg-noetva-dev; PG=noetva-dev-eus2-pg; FE=noetva-dev-eus2-frontend

# F1: every failure mode of a mutation is OUTCOME_UNKNOWN, never "no change"
# dynamic-results: 3
for mode in "FAKE_FAIL_AFTER_ACCEPT=pg_start:accepted-lost-response" "FAKE_FAIL_NO_ACCEPT=pg_start:delayed-acceptance" "FAKE_SHOW_FAIL=pg:polling-failure"; do
  reset_env DORMANT; world '{"pg":{"noetva-dev-eus2-pg":"Stopped"},"apps":{},"jobs":{},"activity":[],"delayed":[]}'
  ownership_acquire dev START >/dev/null
  assign=$(echo "$mode" | cut -d: -f1); export "$assign"
  mutate_with_ownership dev pg_start "$PG" postgres_start_wait "$RG" "$PG" 2>/dev/null; rc=$?
  unset "$(echo "$assign" | cut -d= -f1)"
  [ "$rc" = 2 ] && [ "$(own condition)" = OUTCOME_UNKNOWN ] && [ -n "$(own pendingMutationId)" ] && result "f1-${mode##*:}-is-unknown" PASS || result "f1-${mode##*:}-is-unknown" FAIL
done
reset_env DORMANT
ownership_acquire dev START >/dev/null
mut_rc1() { az postgres flexible-server start --resource-group "$RG" --name "$PG" --no-wait --output none >/dev/null 2>&1; return 1; }
mutate_with_ownership dev pg_start "$PG" mut_rc1 2>/dev/null; rc=$?
[ "$rc" = 2 ] && [ "$(own condition)" = OUTCOME_UNKNOWN ] && result f1-plain-failure-rc1-is-unknown PASS || result f1-plain-failure-rc1-is-unknown FAIL
reset_env DORMANT; world '{"pg":{"noetva-dev-eus2-pg":"Stopped"},"apps":{},"jobs":{},"activity":[],"delayed":[]}'
ownership_acquire dev START >/dev/null
FAKE_FAIL_NO_ACCEPT=app_start mutate_with_ownership dev app_start "$FE" containerapp_start_wait "$RG" "$FE" 2>/dev/null; rc=$?
[ "$rc" = 2 ] && [ "$(own condition)" = OUTCOME_UNKNOWN ] && result f1-network-interruption-is-unknown PASS || result f1-network-interruption-is-unknown FAIL
ownership_release dev >/dev/null 2>&1 && result f1-unknown-never-released FAIL || result f1-unknown-never-released PASS
reset_env DORMANT; world '{"pg":{"noetva-dev-eus2-pg":"Stopped"},"apps":{},"jobs":{},"activity":[],"delayed":[]}'
killed "ownership_acquire dev START; postgres_start_wait() { az postgres flexible-server start --resource-group \"\$1\" --name \"\$2\" --no-wait --output none; kill -9 \$\$; }; mutate_with_ownership dev pg_start $PG postgres_start_wait $RG $PG"
[ -n "$(own pendingMutationId)" ] && [ "$(wpg)" = Ready ] && result f1-cancellation-after-acceptance-keeps-intent PASS || result f1-cancellation-after-acceptance-keeps-intent FAIL

# F2 + F3: reconciliation is kind-specific, evidence-based and never re-issues
reset_env STARTING_APPLICATION; world '{"pg":{"noetva-dev-eus2-pg":"Ready"},"apps":{},"jobs":{},"activity":[],"delayed":[]}'
ownership_acquire dev START >/dev/null
FAKE_FAIL_NO_ACCEPT=app_start mutate_with_ownership dev app_start "$FE" containerapp_start_wait "$RG" "$FE" >/dev/null 2>&1
age_ownership
lifecycle_reconcile_pending dev "$RG" >/dev/null 2>&1
[ "$(napp frontend)" = Running ] && [ -z "$(own pendingMutationId)" ] && [ "$(calls 'containerapp start')" = 1 ] && result f2-app-running-reconciles-as-applied PASS || result f2-app-running-reconciles-as-applied FAIL
[ "$(st)" = FAILED_START ] && result f3-reconciled-operation-recorded-failed PASS || result f3-reconciled-operation-recorded-failed FAIL

reset_env READY
ownership_acquire dev DEPLOY >/dev/null
IFS=$'\t' read -r e p sha < <(update_contract_pair "$(containerapp_job_contract "$RG" noetva-dev-eus2-migrate)" img@sha256:new)
MUT_EXPECTED="$e" MUT_PRIOR="$p" FAKE_FAIL_AFTER_ACCEPT=job_update \
  mutate_with_ownership dev job_update noetva-dev-eus2-migrate containerapp_job_update_wait "$RG" noetva-dev-eus2-migrate img@sha256:new "$sha" >/dev/null 2>&1
age_ownership
lifecycle_reconcile_pending dev "$RG" >/dev/null 2>&1
[ -z "$(own pendingMutationId)" ] && [ "$(calls 'containerapp job update')" = 1 ] && result f3-job-update-reconciled-by-configuration PASS || result f3-job-update-reconciled-by-configuration FAIL
[ "$(st)" = READY ] && result f3-reconcile-leaves-ready-environment-ready PASS || result f3-reconcile-leaves-ready-environment-ready FAIL

reset_env READY
ownership_acquire dev DEPLOY >/dev/null
FAKE_FAIL_AFTER_ACCEPT=job_start mutate_with_ownership dev migration_job_start noetva-dev-eus2-migrate containerapp_job_start_wait "$RG" noetva-dev-eus2-migrate 900 >/dev/null 2>&1
age_ownership
lifecycle_reconcile_pending dev "$RG" >/dev/null 2>&1
[ -z "$(own pendingMutationId)" ] && [ "$(calls 'containerapp job start')" = 1 ] && result f3-migration-start-reconciled-never-rerun PASS || result f3-migration-start-reconciled-never-rerun FAIL

reset_env READY
ownership_acquire dev DEPLOY >/dev/null
FAKE_EXEC_STATUS=Running FAKE_FAIL_AFTER_ACCEPT=job_start mutate_with_ownership dev golden_restore_start noetva-dev-eus2-golden-restore containerapp_job_start_wait "$RG" noetva-dev-eus2-golden-restore 900 >/dev/null 2>&1
age_ownership
lifecycle_reconcile_pending dev "$RG" >/dev/null 2>&1; rc=$?
[ "$rc" != 0 ] && [ -n "$(own pendingMutationId)" ] && [ "$(calls 'containerapp job start')" = 1 ] && result f3-active-execution-stays-unknown PASS || result f3-active-execution-stays-unknown FAIL

reset_env READY
ownership_acquire dev DEPLOY >/dev/null
FAKE_FAIL_AFTER_ACCEPT=job_update mutate_with_ownership dev job_update noetva-dev-eus2-migrate containerapp_job_update_wait "$RG" noetva-dev-eus2-migrate img@sha256:new >/dev/null 2>&1; rc=$?
[ "$rc" != 0 ] && [ "$(calls 'containerapp job update')" = 0 ] && result f3-update-intent-requires-expected-and-prior PASS || result f3-update-intent-requires-expected-and-prior FAIL

reset_env READY
ownership_acquire dev START >/dev/null 2>&1
FAKE_FAIL_AFTER_ACCEPT=pg_stop mutate_with_ownership dev pg_stop "$PG" postgres_stop_wait "$RG" "$PG" >/dev/null 2>&1
echo '{"v2-run":{"status":"in_progress","updatedAt":null}}' > "$FAKE_TABLE_DIR/runs.json"
age_ownership
lifecycle_reconcile_pending dev "$RG" >/dev/null 2>&1 && result f3-reconcile-requires-completed-run FAIL || result f3-reconcile-requires-completed-run PASS

# F4: a Stop interrupted at EVERY boundary is recoverable only through governance
# dynamic-results: 5
for b in after-drain-requested app-stop-accepted-no-outcome after-apps-stopped pg-stop-accepted-no-outcome pg-stopped-before-dormant; do
  reset_env READY
  case "$b" in
    after-drain-requested) killed "lifecycle_stop_begin dev $RG; kill -9 \$\$" ;;
    app-stop-accepted-no-outcome) killed "lifecycle_stop_begin dev $RG; containerapp_stop_wait() { az containerapp stop --resource-group \"\$1\" --name \"\$2\" --output none; kill -9 \$\$; }; lifecycle_stop_apps dev $RG" ;;
    after-apps-stopped) killed "lifecycle_stop_begin dev $RG && lifecycle_stop_apps dev $RG; kill -9 \$\$" ;;
    pg-stop-accepted-no-outcome) killed "lifecycle_stop_begin dev $RG && lifecycle_stop_apps dev $RG; postgres_stop_wait() { az postgres flexible-server stop --resource-group \"\$1\" --name \"\$2\" --no-wait --output none; kill -9 \$\$; }; lifecycle_stop_database dev $RG '$EVF'" ;;
    pg-stopped-before-dormant) killed "lifecycle_stop_begin dev $RG && lifecycle_stop_apps dev $RG; lifecycle_utc_now() { kill -9 \$\$; }; lifecycle_stop_database dev $RG '$EVF'" ;;
  esac
  interrupted=$(st); ok=true
  case "$interrupted" in DRAIN_REQUESTED|STOPPING_*) ;; *) ok=false ;; esac
  ( unset NOETVA_OPERATION_ID; ownership_acquire dev CONTAINMENT >/dev/null 2>&1 ) && ok=false        # fresh lease: refused
  age_ownership
  echo '{"v2-run":{"status":"in_progress","updatedAt":null}}' > "$FAKE_TABLE_DIR/runs.json"
  ( lifecycle_stop_recover_begin dev "$RG" >/dev/null 2>&1 ) && ok=false                               # expiry alone: refused
  rm -f "$FAKE_TABLE_DIR/runs.json"
  ( ownership_acquire dev CONTAINMENT >/dev/null 2>&1 ) && ok=false                                    # only STOP may recover a Stop
  if [ -n "$(own pendingMutationId)" ]; then
    ( lifecycle_stop_recover_begin dev "$RG" >/dev/null 2>&1 ) && ok=false                             # unresolved intent: reconcile first
    lifecycle_reconcile_pending dev "$RG" >/dev/null 2>&1 || ok=false
    [ "$(st)" = FAILED_STOP ] || ok=false
    lifecycle_stop_begin dev "$RG" >/dev/null 2>&1 || ok=false
  else
    lifecycle_stop_recover_begin dev "$RG" >/dev/null 2>&1 || ok=false
  fi
  lifecycle_stop_apps dev "$RG" >/dev/null 2>&1 && lifecycle_stop_database dev "$RG" "$EVF" >/dev/null 2>&1 || ok=false
  [ "$(st)" = DORMANT ] && [ "$(wpg)" = Stopped ] && [ "$(napp frontend)" = Stopped ] && [ "$(napp backend)" = Stopped ] \
    && [ "$(lc_cli ownership status --ownership-row-json "$(lifecycle_row_read dev ownership)" | jq -r .held)" = false ] || ok=false
  [ "$ok" = true ] && result "f4-stop-interrupted-$b-recovers" PASS || result "f4-stop-interrupted-$b-recovers" FAIL
done
reset_env STOPPING_APPLICATION
lifecycle_stop_recover_begin dev "$RG" >/dev/null 2>&1 && result f4-inconsistent-journal-refused FAIL || result f4-inconsistent-journal-refused PASS

# F5: an abandoned deployment never stops a READY environment
reset_env READY
ownership_acquire dev DEPLOY >/dev/null; unset NOETVA_OPERATION_ID
age_ownership
a=$(lc_cli abandoned-action --environment dev --current-row-json "$(lifecycle_row_read dev state)" --ownership-row-json "$(lifecycle_row_read dev ownership)" | jq -r .action)
[ "$a" = ALERT_STEADY_ENVIRONMENT ] && result f5-abandoned-deploy-on-ready-only-alerts PASS || result f5-abandoned-deploy-on-ready-only-alerts FAIL
: > "$FAKE_TABLE_DIR/calls.log"
lifecycle_release_abandoned dev >/dev/null 2>&1
[ "$(st)" = READY ] && [ "$(napp frontend)" = Running ] && [ "$(wpg)" = Ready ] && ! grep -qE "containerapp (stop|start)|flexible-server (stop|start)" "$FAKE_TABLE_DIR/calls.log" \
  && [ "$(lc_cli ownership status --ownership-row-json "$(lifecycle_row_read dev ownership)" | jq -r .held)" = false ] \
  && result f5-release-abandoned-changes-no-resource PASS || result f5-release-abandoned-changes-no-resource FAIL

# ===== I1-VM-R2: F9 trusted fingerprint protection + residual F3/F5 ============
FPA=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
FPB=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
FPC=cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc
evidence_of() { echo "{\"status\":\"PASS\",\"contentFingerprint\":\"$1\",\"schemaFingerprint\":\"s1\",\"specVersion\":\"1\",\"runtimeMetadata\":{\"serverVersionNum\":\"170004\"},\"executionName\":\"exec-$1\"}"; }
EVB="$FAKE_TABLE_DIR/../evidence-b.json"; evidence_of "$FPB" > "$EVB"
EVC="$FAKE_TABLE_DIR/../evidence-c.json"; evidence_of "$FPC" > "$EVC"
STOPPED_WORLD='{"pg":{"noetva-dev-eus2-pg":"Stopped"},"apps":{"noetva-dev-eus2-frontend":{"runningStatus":"Stopped","image":"img@sha256:old","provisioningState":"Succeeded"},"noetva-dev-eus2-backend":{"runningStatus":"Stopped","image":"img@sha256:old","provisioningState":"Succeeded"}},"jobs":{},"activity":[],"delayed":[]}'
trust_a() {  # a DORMANT env whose LAST TRUSTED fingerprint is A, everything stopped
  reset_env DORMANT
  world "$STOPPED_WORLD"
  python3 -I -c 'import json,sys; p=sys.argv[1]; d=json.load(open(p)); d.update(contentFingerprint=sys.argv[2], schemaFingerprint="s1", fingerprintSpecVersion="1", fingerprintServerVersionNum="170004", fingerprintVerifyImage="verify@sha256:dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd", baselineOrigin="ADOPTED_MANUAL"); json.dump(d, open(p, "w"))' "$T/noetva-state.json" "$FPA"
}
fld() { lifecycle_row_read dev state | jq -r ".$1 // \"\""; }
set_world() { world "$(jq -c "$1" "$FAKE_TABLE_DIR/world.json")"; }
drop() { ownership_release dev >/dev/null 2>&1; unset NOETVA_OPERATION_ID; }
start_to_verification() {  # a Start up to STARTING_VERIFYING_DATA (PostgreSQL started under START ownership)
  ownership_acquire dev START >/dev/null && lifecycle_transition dev START_REQUESTED && lifecycle_transition dev STARTING_DATABASE \
    && mutate_with_ownership dev pg_start "$PG" postgres_start_wait "$RG" "$PG" && lifecycle_transition dev STARTING_VERIFYING_DATA
}
start_failure_handler() { lifecycle_fail_current_operation dev "start failed" >/dev/null 2>&1; drop; }
full_stop() { lifecycle_stop_begin dev "$RG" >/dev/null 2>&1 && lifecycle_stop_apps dev "$RG" >/dev/null 2>&1 && lifecycle_stop_database dev "$RG" "$1" >/dev/null 2>&1; }

# F9-1: trusted A, observed B -> FAILED_START with evidence; A preserved
trust_a; start_to_verification >/dev/null 2>&1
lifecycle_record_start_verification dev "$(cat "$EVB")" >/dev/null 2>&1; rc=$?
[ "$rc" = 1 ] && [ "$(st)" = FAILED_START ] && [ "$(fld contentFingerprint)" = "$FPA" ] && [ "$(fld integrityFailureVerdict)" = DATA_FINGERPRINT_MISMATCH ] \
  && [ "$(fld integrityObservedContentFingerprint)" = "$FPB" ] && [ -z "$(fld dataVerifiedOperationId)" ] \
  && result f9-mismatch-recorded-trusted-a-preserved PASS || result f9-mismatch-recorded-trusted-a-preserved FAIL
lifecycle_transition dev STARTING_APPLICATION >/dev/null 2>&1 && result f9-apps-cannot-start-after-mismatch FAIL || result f9-apps-cannot-start-after-mismatch PASS
start_failure_handler

# F9-8 safe shutdown remains possible; F9-1 the Stop preserves A and the failure, without a PostgreSQL restart
set_world '.apps["noetva-dev-eus2-backend"].runningStatus="Running"'
lifecycle_stop_begin dev "$RG" >/dev/null 2>&1; rc=$?; mode=$NOETVA_STOP_MODE; unset NOETVA_OPERATION_ID
[ "$rc" = 0 ] && [ "$mode" = INTEGRITY_SHUTDOWN ] && [ "$(wpg)" = Stopped ] && [ "$(napp backend)" = Stopped ] \
  && result f9-integrity-failure-safe-shutdown PASS || result f9-integrity-failure-safe-shutdown FAIL
[ "$(st)" = FAILED_START ] && [ "$(fld contentFingerprint)" = "$FPA" ] && [ -n "$(fld integrityFailureAt)" ] && [ "$(calls 'postgres flexible-server start')" = 1 ] \
  && result f9-stop-preserves-trusted-a-and-failure PASS || result f9-stop-preserves-trusted-a-and-failure FAIL

# F9-2: a subsequent Start (retry) cannot proceed, so B can never be accepted
ownership_acquire dev START >/dev/null
lifecycle_transition dev START_REQUESTED >/dev/null 2>&1 && R=FAIL || R=PASS
drop; result f9-restart-refused-while-unresolved "$R"

# F9-5: Adopt and Baseline cannot bypass
lc_cli baseline-allowed --environment dev --current-row-json "$(lifecycle_row_read dev state)" >/dev/null 2>&1 && result f9-baseline-refused FAIL || result f9-baseline-refused PASS
lifecycle_row_write dev state "$(lc_cli adopt-dormant --environment dev --confirm ADOPT-DORMANT-dev --actor v2 --evidence-json "$ev" | jq -c .entity)" INSERT >/dev/null 2>&1 \
  && result f9-adopt-cannot-overwrite FAIL || result f9-adopt-cannot-overwrite PASS

# F9-4: monitor containment (PostgreSQL auto-restarted) cannot overwrite trusted evidence
set_world '.pg["noetva-dev-eus2-pg"]="Ready"'
ownership_acquire dev CONTAINMENT >/dev/null && lifecycle_contain dev "$RG" >/dev/null 2>&1 && lifecycle_metadata dev --pg-restopped --pg-monitor-state "" >/dev/null
drop
[ "$(wpg)" = Stopped ] && [ "$(fld contentFingerprint)" = "$FPA" ] && [ "$(fld integrityObservedContentFingerprint)" = "$FPB" ] && [ "$(st)" = FAILED_START ] \
  && result f9-containment-preserves-evidence PASS || result f9-containment-preserves-evidence FAIL

# F9-3: neither the Stop state machine nor Stop recovery is reachable while unresolved
ownership_acquire dev STOP >/dev/null
lifecycle_transition dev DRAIN_REQUESTED >/dev/null 2>&1 && R=FAIL || R=PASS
drop; result f9-stop-states-unreachable "$R"
lifecycle_stop_recover_begin dev "$RG" >/dev/null 2>&1 && R=FAIL || R=PASS
unset NOETVA_OPERATION_ID; result f9-recovery-cannot-clear "$R"

# F9-6: a Stop killed inside the integrity shutdown, then reconciled and retried, keeps the failure
set_world '.pg["noetva-dev-eus2-pg"]="Ready"'
killed "ownership_acquire dev STOP; postgres_stop_wait() { az postgres flexible-server stop --resource-group \"\$1\" --name \"\$2\" --no-wait --output none; kill -9 \$\$; }; lifecycle_contain dev $RG"
age_ownership; lifecycle_reconcile_pending dev "$RG" >/dev/null 2>&1; unset NOETVA_OPERATION_ID
lifecycle_stop_begin dev "$RG" >/dev/null 2>&1; rc=$?; unset NOETVA_OPERATION_ID
[ "$rc" = 0 ] && [ "$(st)" = FAILED_START ] && [ "$(fld contentFingerprint)" = "$FPA" ] && [ "$(fld integrityFailureVerdict)" = DATA_FINGERPRINT_MISMATCH ] && [ "$(wpg)" = Stopped ] \
  && result f9-cancel-reconcile-retry-keeps-failure PASS || result f9-cancel-reconcile-retry-keeps-failure FAIL

# F9-6: a Start killed after verification but before the write grants no trust; the Stop keeps A
trust_a; start_to_verification >/dev/null 2>&1
killed "lifecycle_record_start_verification() { kill -9 \$\$; }; lifecycle_record_start_verification dev x"
age_ownership                                                            # the monitor contains the abandoned Start
ownership_acquire dev CONTAINMENT >/dev/null && lifecycle_contain dev "$RG" >/dev/null 2>&1 && lifecycle_fail_current_operation dev "deadline" >/dev/null
drop
full_stop "$EVB"; mode=$NOETVA_STOP_MODE; unset NOETVA_OPERATION_ID
[ "$(st)" = DORMANT ] && [ "$mode" = NO_CHECKPOINT ] && [ "$(fld contentFingerprint)" = "$FPA" ] && [ -z "$(fld integrityFailureAt)" ] && [ "$(calls 'postgres flexible-server start')" = 1 ] \
  && result f9-kill-before-write-grants-no-trust PASS || result f9-kill-before-write-grants-no-trust FAIL
start_to_verification >/dev/null 2>&1
lifecycle_record_start_verification dev "$(cat "$EVB")" >/dev/null 2>&1
[ "$(st)" = FAILED_START ] && [ "$(fld integrityFailureVerdict)" = DATA_FINGERPRINT_MISMATCH ] && [ "$(fld contentFingerprint)" = "$FPA" ] \
  && result f9-next-start-redetects-mismatch PASS || result f9-next-start-redetects-mismatch FAIL
drop

# F9-7: an ETag conflict cannot overwrite trusted evidence
trust_a; start_to_verification >/dev/null 2>&1
row=$(lifecycle_row_read dev state); ownrow_now=$(lifecycle_row_read dev ownership)
res=$(lc_cli record-start-verification --environment dev --current-row-json "$row" --ownership-row-json "$ownrow_now" --evidence-json "$(cat "$EVB")" \
  --verify-image verify@sha256:dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd --actor v2 --operation-id "$NOETVA_OPERATION_ID" --fencing-token "$NOETVA_FENCING_TOKEN")
lifecycle_metadata dev --pg-monitor-state "" >/dev/null                  # a concurrent writer moves the ETag
_write_cli_result dev state "$row" "$res" >/dev/null 2>&1; rc=$?
stale=$(echo "$row" | jq -r .etag)
lifecycle_row_write dev state "$(echo "$row" | jq -c --arg b "$FPB" '.state="DORMANT" | .contentFingerprint=$b | del(.etag)')" "$stale" >/dev/null 2>&1; rc2=$?
[ "$rc" != 0 ] && [ "$rc2" != 0 ] && [ "$(fld contentFingerprint)" = "$FPA" ] && [ "$(st)" = STARTING_VERIFYING_DATA ] \
  && result f9-etag-conflict-cannot-overwrite PASS || result f9-etag-conflict-cannot-overwrite FAIL
start_failure_handler
full_stop "$EVB"; mode=$NOETVA_STOP_MODE; unset NOETVA_OPERATION_ID
[ "$(st)" = DORMANT ] && [ "$mode" = NO_CHECKPOINT ] && [ "$(fld contentFingerprint)" = "$FPA" ] && [ "$(calls 'postgres flexible-server start')" = 1 ] \
  && result f9-unverified-chain-stop-keeps-a-without-pg-restart PASS || result f9-unverified-chain-stop-keeps-a-without-pg-restart FAIL

# Writer-path guard: a fingerprint cannot be forced through any other transition
ownership_acquire dev BASELINE >/dev/null
lifecycle_transition dev BASELINE_REQUESTED >/dev/null 2>&1 && R=FAIL || R=PASS          # DORMANT already has a trusted fingerprint
lifecycle_transition dev START_REQUESTED >/dev/null 2>&1 && lifecycle_transition dev FAILED_START >/dev/null 2>&1 \
  && lifecycle_transition dev DRAIN_REQUESTED >/dev/null 2>&1 && lifecycle_transition dev STOPPING_APPLICATION >/dev/null 2>&1 \
  && lifecycle_transition dev STOPPING_VERIFYING_DATA >/dev/null 2>&1 && lifecycle_transition dev STOPPING_DATABASE >/dev/null 2>&1 || R=FAIL
lifecycle_transition dev DORMANT --fingerprint-evidence-json "$(cat "$EVB")" --verify-image x >/dev/null 2>&1 && R=FAIL
drop
[ "$(fld contentFingerprint)" = "$FPA" ] || R=FAIL
result f9-no-ad-hoc-fingerprint-writer "$R"

# F9-9: a legitimate verified lifecycle still records its authorized Stop checkpoint
trust_a; start_to_verification >/dev/null 2>&1
lifecycle_record_start_verification dev "$(evidence_of "$FPA")" >/dev/null 2>&1 && lifecycle_transition dev STARTING_APPLICATION \
  && lifecycle_transition dev VERIFYING && lifecycle_transition dev START_AWAITING_AUTH_ATTESTATION && lifecycle_transition dev READY; ok1=$?
drop
set_world '.apps["noetva-dev-eus2-backend"].runningStatus="Running" | .apps["noetva-dev-eus2-frontend"].runningStatus="Running"'
full_stop "$EVC"; ok2=$?; mode=$NOETVA_STOP_MODE; unset NOETVA_OPERATION_ID
[ "$ok1" = 0 ] && [ "$ok2" = 0 ] && [ "$mode" = CHECKPOINT ] && [ "$(st)" = DORMANT ] && [ "$(fld contentFingerprint)" = "$FPC" ] && [ "$(fld baselineOrigin)" = STOP ] \
  && [ -z "$(fld dataVerifiedOperationId)" ] && result f9-verified-lifecycle-records-checkpoint PASS || result f9-verified-lifecycle-records-checkpoint FAIL
# a verified chain that failed after the apps ran also checkpoints (legitimate application activity)
start_to_verification >/dev/null 2>&1
lifecycle_record_start_verification dev "$(evidence_of "$FPC")" >/dev/null 2>&1 && lifecycle_transition dev STARTING_APPLICATION >/dev/null \
  && lifecycle_transition dev FAILED_START --error "health check" >/dev/null
drop
ownership_acquire dev START >/dev/null
lifecycle_transition dev START_REQUESTED >/dev/null 2>&1 && R=FAIL || R=PASS                 # apps ran: checkpoint first
drop; result f9-verified-failed-start-must-checkpoint-before-restart "$R"
full_stop "$EVB"; mode=$NOETVA_STOP_MODE; unset NOETVA_OPERATION_ID
[ "$(st)" = DORMANT ] && [ "$mode" = CHECKPOINT ] && [ "$(fld contentFingerprint)" = "$FPB" ] \
  && result f9-verified-failed-start-checkpoints PASS || result f9-verified-failed-start-checkpoints FAIL

# Baseline: retry after FAILED_BASELINE records the first fingerprint; a second Baseline is refused
reset_env DORMANT; world "$STOPPED_WORLD"
ownership_acquire dev BASELINE >/dev/null
lifecycle_transition dev BASELINE_REQUESTED >/dev/null 2>&1 && lifecycle_transition dev FAILED_BASELINE --error "verify failed" >/dev/null 2>&1 \
  && lifecycle_transition dev BASELINE_REQUESTED >/dev/null 2>&1 && lifecycle_transition dev BASELINE_VERIFYING_DATA >/dev/null 2>&1 \
  && lifecycle_transition dev DORMANT --fingerprint-evidence-json "$(evidence_of "$FPA")" --verify-image verify@sha256:dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd --baseline-origin ADOPTED_MANUAL >/dev/null 2>&1; ok1=$?
lifecycle_transition dev BASELINE_REQUESTED >/dev/null 2>&1 && R=FAIL || R=PASS
drop
[ "$ok1" = 0 ] && [ "$R" = PASS ] && [ "$(fld contentFingerprint)" = "$FPA" ] && [ "$(fld baselineOrigin)" = ADOPTED_MANUAL ] \
  && result baseline-retry-records-first-fingerprint-only PASS || result baseline-retry-records-first-fingerprint-only FAIL

# Residual F3: an update that changes ANY other configuration is never "applied"
reset_env READY
ownership_acquire dev DEPLOY >/dev/null
IFS=$'\t' read -r e p sha < <(update_contract_pair "$(containerapp_job_contract "$RG" noetva-dev-eus2-migrate)" img@sha256:new)
FAKE_UPDATE_DRIFT=1 MUT_EXPECTED="$e" MUT_PRIOR="$p" mutate_with_ownership dev job_update noetva-dev-eus2-migrate containerapp_job_update_wait "$RG" noetva-dev-eus2-migrate img@sha256:new "$sha" >/dev/null 2>&1; rc=$?
age_ownership
lifecycle_reconcile_pending dev "$RG" >/dev/null 2>&1; rc2=$?
[ "$rc" = 2 ] && [ "$rc2" != 0 ] && [ -n "$(own pendingMutationId)" ] && result f3-other-configuration-change-stays-unknown PASS || result f3-other-configuration-change-stays-unknown FAIL
unset NOETVA_OPERATION_ID

# Residual F5: DORMANT with an abandoned (completed) owner keeps auto-restart protection
trust_a
ownership_acquire dev STOP >/dev/null; unset NOETVA_OPERATION_ID
age_ownership
set_world '.pg["noetva-dev-eus2-pg"]="Ready"'
python3 -I -c 'import json,sys; p=sys.argv[1]; d=json.load(open(p)); d["dbAutoRestartRiskAt"]="2000-01-01T00:00:00+00:00"; json.dump(d, open(p, "w"))' "$T/noetva-state.json"
a=$(lc_cli abandoned-action --environment dev --current-row-json "$(lifecycle_row_read dev state)" --ownership-row-json "$(lifecycle_row_read dev ownership)" | jq -r .action)
lifecycle_release_abandoned dev >/dev/null 2>&1; unset NOETVA_OPERATION_ID
v=$(lc_cli classify-postgres --environment dev --current-row-json "$(lifecycle_row_read dev state)" --postgres-state Ready | jq -r .result)
ownership_acquire dev CONTAINMENT >/dev/null && lifecycle_contain dev "$RG" >/dev/null 2>&1
drop
[ "$a" = RELEASE_AND_MONITOR ] && [ "$v" = RESTOP ] && [ "$(wpg)" = Stopped ] && [ "$(fld contentFingerprint)" = "$FPA" ] \
  && result f5-dormant-abandoned-owner-still-restopped PASS || result f5-dormant-abandoned-owner-still-restopped FAIL

# ===== CDD-096 (P-1): ownership / integrity separation, adversarial ============
as_cicd() { FAKE_WRITE_TABLES=noetvaownershipdev "$@"; }          # CI/CD and verify-exec: ownership writer, state reader
forge_ownership() { python3 -I -c 'import json,sys; p=sys.argv[1]; d=json.load(open(p)) if sys.argv[3]=="merge" else {"PartitionKey":"noetva","RowKey":"ownership","etag":"W/\"1\""}
d.update(json.loads(sys.argv[2])); json.dump(d, open(p, "w"))' "$O/noetva-ownership.json" "$1" "${2:-merge}"; }

# P1-SEP-1: CI/CD (and verify-exec) cannot write ANY protected state field
trust_a; start_to_verification >/dev/null 2>&1
lifecycle_record_start_verification dev "$(cat "$EVB")" >/dev/null 2>&1                   # integrity failure recorded by id-lifecycle
drop
row=$(lifecycle_row_read dev state); et=$(echo "$row" | jq -r .etag); R=PASS
for field in contentFingerprint integrityFailureAt integrityObservedContentFingerprint dataVerifiedOperationId verifyExecutionName lastReconciliationVerdict state; do
  forged=$(echo "$row" | jq -c --arg f "$field" 'del(.etag) | .[$f] = (if $f=="state" then "READY" elif $f=="integrityFailureAt" then null else "forged" end)')
  as_cicd lifecycle_row_write dev state "$forged" "$et" >/dev/null 2>&1 && R=FAIL
done
as_cicd lifecycle_metadata dev --pg-monitor-state "" >/dev/null 2>&1 && R=FAIL
[ "$(fld contentFingerprint)" = "$FPA" ] && [ "$(fld integrityFailureVerdict)" = DATA_FINGERPRINT_MISMATCH ] || R=FAIL
result p1-cicd-cannot-write-protected-state "$R"

# P1-SEP-2: CI/CD can still read state and run DEPLOY ownership end to end
reset_env READY
as_cicd ownership_acquire dev DEPLOY >/dev/null 2>&1 && [ "$(lifecycle_state_of dev)" = READY ] \
  && as_cicd ownership_renew dev >/dev/null 2>&1 && as_cicd ownership_release dev >/dev/null 2>&1 && R=PASS || R=FAIL
unset NOETVA_OPERATION_ID; result p1-cicd-deploy-ownership-still-works "$R"

# P1-SEP-3: the verification executor writes intents but never the state row
reset_env STARTING_VERIFYING_DATA
ownership_acquire dev START >/dev/null
mut_noop() { return 0; }
as_cicd mutate_with_ownership dev verify_job_start j mut_noop >/dev/null 2>&1 && ok1=0 || ok1=1
as_cicd lifecycle_record_start_verification dev "$(evidence_of "$FPA")" >/dev/null 2>&1 && ok2=1 || ok2=0
drop
[ "$ok1" = 0 ] && [ "$ok2" = 0 ] && [ -z "$(fld dataVerifiedOperationId)" ] && R=PASS || R=FAIL
result p1-verify-exec-intents-but-no-state-write "$R"

# P1-FORGE-1: a forged ownership row (impersonating the Start operation) cannot reach READY or clear integrity
trust_a; start_to_verification >/dev/null 2>&1
lifecycle_record_start_verification dev "$(cat "$EVB")" >/dev/null 2>&1
op=$(fld operationId); drop
forge_ownership "{\"ownerOperationId\":\"$op\",\"ownerKind\":\"START\",\"fencingToken\":\"99\",\"condition\":\"CLEAR\",\"leaseExpiresAt\":\"2099-01-01T00:00:00+00:00\",\"acquiredAt\":\"2026-01-01T00:00:00+00:00\",\"operationDeadlineAt\":\"2099-01-01T00:00:00+00:00\",\"ownerRunId\":\"x\",\"ownerActor\":\"forger\",\"ownerRunAttempt\":\"1\"}"
R=PASS
for target in READY STARTING_APPLICATION START_REQUESTED DRAIN_REQUESTED; do
  NOETVA_OPERATION_ID=$op NOETVA_FENCING_TOKEN=99 lifecycle_transition dev $target >/dev/null 2>&1 && R=FAIL
done
NOETVA_OPERATION_ID=$op NOETVA_FENCING_TOKEN=99 lifecycle_record_start_verification dev "$(evidence_of "$FPA")" >/dev/null 2>&1 && R=FAIL
[ "$(st)" = FAILED_START ] && [ "$(fld contentFingerprint)" = "$FPA" ] && [ -n "$(fld integrityFailureAt)" ] || R=FAIL
result p1-forged-impersonation-cannot-bypass-integrity "$R"

# P1-FORGE-2: a forged "unknown cleared / released" row cannot turn a mismatch into trust
forge_ownership '{"condition":"CLEAR","pendingMutationId":null,"releasedAt":"2026-01-01T00:00:00+00:00","leaseExpiresAt":"2000-01-01T00:00:00+00:00"}'
ownership_acquire dev START >/dev/null 2>&1
lifecycle_transition dev START_REQUESTED >/dev/null 2>&1 && R=FAIL || R=PASS
drop; [ "$(fld contentFingerprint)" = "$FPA" ] || R=FAIL
result p1-forged-release-cannot-restart-over-mismatch "$R"

# P1-FORGE-3: a malformed ownership row fails closed for every reader
forge_ownership '{"ownerKind":"NOT_A_KIND","fencingToken":"x"}' replace
ownership_acquire dev CONTAINMENT >/dev/null 2>&1 && R=FAIL || R=PASS
lc_cli ownership status --ownership-row-json "$(lifecycle_row_read dev ownership)" >/dev/null 2>&1 && R=FAIL
unset NOETVA_OPERATION_ID; result p1-malformed-ownership-fails-closed "$R"

# P1-XTAB-1: the reconciliation record precedes the ownership clear; a failed clear is re-run idempotently
reset_env READY
ownership_acquire dev DEPLOY >/dev/null
IFS=$'\t' read -r e p sha < <(update_contract_pair "$(containerapp_job_contract "$RG" noetva-dev-eus2-migrate)" img@sha256:new)
MUT_EXPECTED="$e" MUT_PRIOR="$p" FAKE_FAIL_AFTER_ACCEPT=job_update \
  mutate_with_ownership dev job_update noetva-dev-eus2-migrate containerapp_job_update_wait "$RG" noetva-dev-eus2-migrate img@sha256:new "$sha" >/dev/null 2>&1
unset NOETVA_OPERATION_ID; age_ownership
FAKE_FAIL_WRITE_TABLE=noetvaownershipdev lifecycle_reconcile_pending dev "$RG" >/dev/null 2>&1; unset NOETVA_OPERATION_ID   # state record written, ownership clear fails
r1=$(fld lastReconciliationVerdict); p1=$(own pendingMutationId)
lifecycle_reconcile_pending dev "$RG" >/dev/null 2>&1; unset NOETVA_OPERATION_ID
[ -n "$p1" ] && [ -z "$(own pendingMutationId)" ] && [ "$(fld lastReconciliationVerdict)" = APPLIED ] && [ "$(fld lastReconciliationKind)" = job_update ] \
  && R=PASS || R=FAIL
result p1-reconciliation-record-then-clear-idempotent "$R"

# P1-XTAB-2: each table keeps its own ETag discipline (stale ownership write is a 412)
reset_env READY
ownership_acquire dev DEPLOY >/dev/null
o1=$(lifecycle_row_read dev ownership); stale=$(echo "$o1" | jq -r .etag)
ownership_renew dev >/dev/null
lifecycle_row_write dev ownership "$(echo "$o1" | jq -c 'del(.etag) | .ownerKind="STOP"')" "$stale" >/dev/null 2>&1 && R=FAIL || R=PASS
[ "$(own ownerKind)" = DEPLOY ] || R=FAIL
drop; result p1-ownership-table-etag-conflict "$R"

# P1-XENV: the dev identities cannot touch demo tables; unknown row keys are refused
R=PASS
FAKE_ALLOWED_TABLES=noetvalifecycledev,noetvaownershipdev FAKE_EXISTING_TABLES=noetvalifecycledemo,noetvaownershipdemo,noetvalifecycledev,noetvaownershipdev \
  lifecycle_row_write demo ownership '{"x":"y"}' INSERT >/dev/null 2>&1 && R=FAIL
FAKE_ALLOWED_TABLES=noetvalifecycledev,noetvaownershipdev FAKE_EXISTING_TABLES=noetvalifecycledemo,noetvaownershipdemo,noetvalifecycledev,noetvaownershipdev \
  lifecycle_row_read demo ownership >/dev/null 2>&1 && R=FAIL
lifecycle_table dev manifest >/dev/null 2>&1 && R=FAIL
[ "$(lifecycle_table dev state)" = noetvalifecycledev ] && [ "$(lifecycle_table dev ownership)" = noetvaownershipdev ] || R=FAIL
result p1-cross-environment-and-row-key-refused "$R"

# P1-IMG: an unpinned verify image can never establish or record trust (CDD-096 s.8)
trust_a; start_to_verification >/dev/null 2>&1
R=PASS
NOETVA_VERIFY_IMAGE=verify:latest lifecycle_record_start_verification dev "$(evidence_of "$FPA")" >/dev/null 2>&1 && R=FAIL
NOETVA_VERIFY_IMAGE=verify@sha256:abc lifecycle_record_start_verification dev "$(evidence_of "$FPA")" >/dev/null 2>&1 && R=FAIL
before=$(wc -l < "$FAKE_TABLE_DIR/calls.log")
( NOETVA_VERIFY_CONTRACT_SHA256=x NOETVA_VERIFY_EXECUTOR_PRINCIPAL_ID=x NOETVA_VERIFY_IMAGE=verify:latest verify_job_run dev "$RG" ) >/dev/null 2>&1 && R=FAIL
[ "$(wc -l < "$FAKE_TABLE_DIR/calls.log")" = "$before" ] || R=FAIL                               # refused before any Azure call
[ -z "$(fld dataVerifiedOperationId)" ] || R=FAIL
lifecycle_record_start_verification dev "$(evidence_of "$FPA")" >/dev/null 2>&1 || R=FAIL        # the pinned digest still works
drop; result p1-unpinned-verify-image-establishes-no-trust "$R"

# ===== P1-VM (P1-V03): confused-deputy analysis of a malicious ownership writer =====
# A forger with ownership write can only (a) abort a lifecycle run at a chosen point
# (fencing), (b) make a lifecycle actor CONTAIN a non-steady environment (stop =
# fail-safe direction), (c) make reconciliation adjudicate a substituted intent. None
# of these starts anything, advances the protected state machine or alters trust.
mutating_calls() { grep -cE 'flexible-server (start|stop)|containerapp (start|stop|update)|job (start|update)' "$FAKE_TABLE_DIR/calls.log" || true; }
pg_starts() { grep -c 'flexible-server start' "$FAKE_TABLE_DIR/calls.log" || true; }

# P1-FORGE-4: forged abandonment of a VERIFIED Start -> the monitor only contains; the
# live Start is fenced out; the revived stale actor cannot change protected state.
trust_a; start_to_verification >/dev/null 2>&1
lifecycle_record_start_verification dev "$(evidence_of "$FPA")" >/dev/null 2>&1
lop=$NOETVA_OPERATION_ID; ltok=$NOETVA_FENCING_TOKEN; verified=$(fld dataVerifiedOperationId); unset NOETVA_OPERATION_ID NOETVA_FENCING_TOKEN
age_ownership                                                                          # forged: deadline and lease in the past
a=$(lc_cli abandoned-action --environment dev --current-row-json "$(lifecycle_row_read dev state)" --ownership-row-json "$(lifecycle_row_read dev ownership)" | jq -r .action)
starts_before=$(pg_starts)
ownership_acquire dev CONTAINMENT >/dev/null 2>&1 && lifecycle_contain dev "$RG" >/dev/null 2>&1 \
  && lifecycle_fail_current_operation dev "forged abandonment" >/dev/null 2>&1; cop=$NOETVA_OPERATION_ID; ctok=$NOETVA_FENCING_TOKEN; drop
R=PASS
rm -f "$FAKE_TABLE_DIR/mutated-despite-failed-intent"
NOETVA_OPERATION_ID=$lop NOETVA_FENCING_TOKEN=$ltok mutate_with_ownership dev app_start x mut_marker >/dev/null 2>&1 && R=FAIL   # live Start fenced out
[ -e "$FAKE_TABLE_DIR/mutated-despite-failed-intent" ] && R=FAIL
forge_ownership "{\"ownerOperationId\":\"$lop\",\"ownerKind\":\"START\",\"fencingToken\":\"$ltok\",\"condition\":\"CLEAR\",\"leaseExpiresAt\":\"2099-01-01T00:00:00+00:00\",\"operationDeadlineAt\":\"2099-01-01T00:00:00+00:00\",\"releasedAt\":null}"   # forged revival
for target in STARTING_APPLICATION VERIFYING READY START_REQUESTED; do
  NOETVA_OPERATION_ID=$lop NOETVA_FENCING_TOKEN=$ltok lifecycle_transition dev $target >/dev/null 2>&1 && R=FAIL
done
NOETVA_OPERATION_ID=$lop NOETVA_FENCING_TOKEN=$ltok lifecycle_record_start_verification dev "$(evidence_of "$FPB")" >/dev/null 2>&1 && R=FAIL
[ "$a" = CONTAIN ] && [ "$(st)" = FAILED_START ] && [ "$(wpg)" = Stopped ] && [ "$(pg_starts)" = "$starts_before" ] \
  && [ "$(fld contentFingerprint)" = "$FPA" ] && [ "$(fld dataVerifiedOperationId)" = "$verified" ] && [ -z "$(fld integrityFailureAt)" ] || R=FAIL
forge_ownership '{"condition":"CLEAR","releasedAt":"2026-01-01T00:00:00+00:00","leaseExpiresAt":"2000-01-01T00:00:00+00:00","pendingMutationId":null}'
result p1-forged-abandonment-only-induces-fail-safe-containment "$R"

# P1-FORGE-5: a substituted pending intent is adjudicated from Azure observations only:
# nothing is re-issued, the protected record names exactly what was adjudicated, and
# the trusted fingerprint and READY evidence are untouched.
trust_a; start_to_verification >/dev/null 2>&1
mutate_with_ownership dev pg_start "$PG" mut_unknown >/dev/null 2>&1                     # genuine OUTCOME_UNKNOWN
unset NOETVA_OPERATION_ID NOETVA_FENCING_TOKEN
forge_ownership '{"pendingMutationKind":"app_stop","pendingMutationTarget":"noetva-dev-eus2-frontend"}'
age_ownership
before=$(mutating_calls)
lifecycle_reconcile_pending dev "$RG" >/dev/null 2>&1; unset NOETVA_OPERATION_ID
R=PASS
[ "$(mutating_calls)" = "$before" ] || R=FAIL                                            # never re-issued, never a new mutation
k=$(fld lastReconciliationKind)
[ -z "$k" ] || { [ "$k" = app_stop ] && [ "$(fld lastReconciliationTarget)" = noetva-dev-eus2-frontend ]; } || R=FAIL
[ "$(fld contentFingerprint)" = "$FPA" ] && [ -z "$(fld dataVerifiedOperationId)" ] || R=FAIL
case "$(st)" in STARTING_VERIFYING_DATA|FAILED_START) ;; *) R=FAIL ;; esac             # never advanced
result p1-forged-intent-substitution-never-reissues-or-advances "$R"

# P1-FORGE-6: deleting the pending-operation evidence cannot unlock a Start over an
# unresolved integrity failure, and cannot make a Stop skip its mode (F9 on state).
trust_a; start_to_verification >/dev/null 2>&1
lifecycle_record_start_verification dev "$(cat "$EVB")" >/dev/null 2>&1                    # integrity failure (A trusted, B observed)
drop
forge_ownership '{"PartitionKey":"noetva","RowKey":"ownership","etag":"W/\"9\""}' replace   # all coordination evidence deleted
R=PASS
ownership_acquire dev START >/dev/null 2>&1 && lifecycle_transition dev START_REQUESTED >/dev/null 2>&1 && R=FAIL
drop
[ "$(lc_cli stop-mode --environment dev --current-row-json "$(lifecycle_row_read dev state)" | jq -r .mode)" = INTEGRITY_SHUTDOWN ] || R=FAIL
[ "$(fld contentFingerprint)" = "$FPA" ] && [ -n "$(fld integrityFailureAt)" ] || R=FAIL
result p1-deleted-ownership-evidence-cannot-unlock-integrity "$R"

# P1-IMG-2 (P1-V04): a verify job whose definition is not EXACTLY the pinned digest never
# starts (a tag could be moved by a push); refused before any Azure call
R=PASS
before=$(wc -l < "$FAKE_TABLE_DIR/calls.log")
for img in verify:latest "verify@sha256:eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee" ""; do
  ( _verify_job_json() { jq -cn --arg i "$img" '{id:"/j", properties:{template:{containers:[{image:$i}]}}}'; }
    NOETVA_VERIFY_CONTRACT_SHA256=x NOETVA_VERIFY_EXECUTOR_PRINCIPAL_ID=x verify_job_run dev "$RG" ) >/dev/null 2>&1 && R=FAIL
done
( _verify_job_json() { jq -cn --arg i "$NOETVA_VERIFY_IMAGE" '{id:"/j", properties:{template:{containers:[{image:$i}], initContainers:[{image:"busybox:latest"}]}}}'; }
  NOETVA_VERIFY_CONTRACT_SHA256=x NOETVA_VERIFY_EXECUTOR_PRINCIPAL_ID=x verify_job_run dev "$RG" ) >/dev/null 2>&1 && R=FAIL
[ "$(wc -l < "$FAKE_TABLE_DIR/calls.log")" = "$before" ] || R=FAIL
_verify_job_image_is_pinned "$(jq -cn --arg i "$NOETVA_VERIFY_IMAGE" '{properties:{template:{containers:[{image:$i}]}}}')" 2>/dev/null || R=FAIL
result p1-verify-job-must-run-exactly-the-pinned-digest "$R"
'''


def check_v2_shim_integration():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        fake = tmp_path / "bin" / "az"
        fake.parent.mkdir()
        for name, body in (("az", FAKE_AZ), ("gh", FAKE_GH)):
            tool = fake.parent / name
            tool.write_text(body)
            tool.chmod(tool.stat().st_mode | stat.S_IEXEC)
        tables = tmp_path / "tables"
        tables.mkdir()
        env = dict(os.environ)
        env.update({"PATH": f"{fake.parent}:{env['PATH']}", "FAKE_TABLE_DIR": str(tables), "NOETVA_LIFECYCLE_STORAGE_ACCOUNT": "fakeaccount",
                    "FAKE_ALLOWED_TABLES": "noetvalifecycledev,noetvaownershipdev", "FAKE_EXISTING_TABLES": "noetvalifecycledev,noetvaownershipdev",
                    "PYTHONDONTWRITEBYTECODE": "1", "GITHUB_RUN_ID": "v2-run"})
        env.pop("GITHUB_ENV", None)
        proc = subprocess.run(["bash", "-c", V2_SCRIPT % {"ops": str(OPS)}], capture_output=True, text=True, env=env, timeout=600)
        found = re.findall(r"^RESULT (\S+) (PASS|FAIL)$", proc.stdout, re.MULTILINE)
        if not found:
            check("[SHIM] V2-suite-ran", False, (proc.stdout + proc.stderr)[-800:])
        for name, verdict in found:
            check(f"[SHIM] V2-{name}", verdict == "PASS", verdict)
        expected = len(set(re.findall(r'result ([a-z0-9-]+) (?:PASS|FAIL|"\$R")', V2_SCRIPT))) + sum(int(n) for n in re.findall(r"# dynamic-results: (\d+)", V2_SCRIPT))
        check("[SHIM] V2-all-scenarios-reported", len(found) == expected, f"{len(found)}/{expected} scenarios reported")


ALL = [check_start_step_outputs_fail_closed, check_bicep_compiles, check_legacy_invariants, check_drift_corrections, check_triggers, check_mutation_confinement, check_mutation_failure_is_unknown, check_trusted_fingerprint_writers,
       check_job_start_confinement, check_authority_and_retirements, check_verify_credential_confinement, check_log_hygiene,
       check_workflow_permissions, check_rbac_shape, check_policy_shape, check_db_verify_contract, check_v2_shim_integration]


# ===== CDD-095 AZCO-I2 (s.19.2; CDD-096 s.19; I2-A01..A05) ==========================
# Append-only I2 section. [STATIC] reads or compiles source. [LOCAL] evaluates the
# template with `bicep snapshot` (Bicep's own ARM expression engine, offline, fake
# subscription) in a disposable temp directory: the predicted resources, their
# resolved identities, images, secret references and the fail() guards. None of
# this is evidence that Azure can recreate anything (RUNTIME-UNPROVEN until I2-RT).

RESUME = INFRA / "app-tier-resume.bicep"
DR_BOOTSTRAP = REPO / "docs" / "deployment" / "azure" / "DR-BOOTSTRAP-001.md"
I2_ENVS = ("dev", "demo")
I2_STABLE = {"dev": {"frontend": "app.noetva.ai", "backend": "api-dev.noetva.ai"},
             "demo": {"frontend": "demo.noetva.ai", "backend": "api-demo.noetva.ai"}}
I2_ALLOWED_TYPES = {"Microsoft.App/managedEnvironments", "Microsoft.App/containerApps", "Microsoft.App/jobs",
                    "Microsoft.Insights/diagnosticSettings"}
I2_FORBIDDEN_IDENTITIES = ("id-cicd", "db-bootstrap", "id-dbverify", "id-verify-exec", "id-lifecycle", "id-hibernation")
I2_MODULES = ("container-apps-environment.bicep", "container-app.bicep", "container-apps-job-migration.bicep",
              "container-apps-job-golden-restore.bicep")
# Distinct fake digest per workload: a workload resolving to another one's digest is a
# per-resource image violation (I2-A03; the live migrate digest differs from the backend's).
I2_DIGESTS = {"backend": "sha256:" + "a" * 64, "frontend": "sha256:" + "b" * 64,
              "migrate": "sha256:" + "c" * 64, "golden-restore": "sha256:" + "d" * 64}
I2_WORKLOADS = {
    "backend": ("Microsoft.App/containerApps", "id-backend", "noetva/backend",
                {("ctec-database-url", "ctec-database-url"), ("ctec-runtime-handoff-key", "ctec-runtime-handoff-key")}),
    "frontend": ("Microsoft.App/containerApps", "id-frontend", "noetva/frontend", set()),
    "migrate": ("Microsoft.App/jobs", "id-migration", "noetva/backend", {("ctec-database-url", "ctec-migration-database-url")}),
    "golden-restore": ("Microsoft.App/jobs", "id-backend", "noetva/backend", {("ctec-database-url", "ctec-database-url")}),
}
I2_FAKE_SUB = "00000000-0000-0000-0000-00000000a2a2"


def _i2_bicep_cli() -> str | None:
    import shutil
    found = shutil.which("bicep")
    home = Path.home() / ".azure" / "bin" / "bicep"
    return found or (str(home) if home.exists() else None)


def _i2_workdir(tmp: Path, mutate=None) -> Path:
    """Disposable copy of the template and the modules it uses (never the repository)."""
    import shutil
    work = tmp / "w"
    if work.exists():
        shutil.rmtree(work)
    (work / "modules").mkdir(parents=True)
    for name in I2_MODULES:
        shutil.copy(MODULES / name, work / "modules" / name)
    src = read(RESUME)
    (work / "app-tier-resume.bicep").write_text(mutate(src) if mutate else src)
    return work


def _i2_params(env: str, **override) -> dict:
    params = {
        "environmentName": env,
        "backendImageDigest": I2_DIGESTS["backend"], "frontendImageDigest": I2_DIGESTS["frontend"],
        "migrateImageDigest": I2_DIGESTS["migrate"],
        "goldenRestoreImageDigest": I2_DIGESTS["golden-restore"] if env == "demo" else "",
        "oidcIssuer": "https://issuer.invalid/", "oidcAudience": "fake-audience", "oidcJwksUrl": "https://issuer.invalid/keys",
        "oidcScopeClaim": "scp", "oidcTenantClaim": "noetva_tenant_id",
        "corsOrigins": json.dumps([f"https://{I2_STABLE[env]['frontend']}"]),
        "frontendCustomDomainBinding": "SniEnabled", "frontendCertificateName": "mc-fake-frontend",
        "backendCustomDomainBinding": "SniEnabled", "backendCertificateName": "mc-fake-backend",
    }
    params.update(override)
    return {k: v for k, v in params.items() if v is not None}


def _i2_snapshot(work: Path, params: dict, resource_group: str) -> tuple[dict | None, str]:
    cli = _i2_bicep_cli()
    if cli is None:
        return None, "bicep CLI not found"
    def literal(value):
        if isinstance(value, int):
            return str(value)
        return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'").replace("${", "\\${") + "'"
    lines = ["using 'app-tier-resume.bicep'"] + [f"param {key} = {literal(value)}" for key, value in params.items()]
    pfile = work / "case.bicepparam"
    pfile.write_text("\n".join(lines) + "\n")
    out = work / "case.snapshot.json"
    if out.exists():
        out.unlink()
    proc = subprocess.run([cli, "snapshot", str(pfile), "--subscription-id", I2_FAKE_SUB, "--resource-group", resource_group,
                           "--location", "eastus2", "--tenant-id", "00000000-0000-0000-0000-00000000b2b2"],
                          capture_output=True, text=True, timeout=180)
    if proc.returncode != 0 or not out.exists():
        return None, (proc.stdout + proc.stderr).strip()[-600:]
    return json.loads(out.read_text()), ""


def _i2_violations(snapshot: dict, env: str) -> list[str]:
    """Every I2 recreation rule evaluated on the resolved (predicted) resources."""
    v: list[str] = []
    prefix = f"noetva-{env}-eus2"
    rg_root = f"/subscriptions/{I2_FAKE_SUB}/resourceGroups/rg-noetva-{env}/providers/"
    blob = json.dumps(snapshot)
    resources = snapshot.get("predictedResources") or []
    for r in resources:
        if r.get("type") not in I2_ALLOWED_TYPES:
            v.append(f"forbidden-type:{r.get('type')}:{r.get('name')}")
    for token in I2_FORBIDDEN_IDENTITIES:
        if token in blob:
            v.append(f"forbidden-identity-token:{token}")
    if re.search(r"azurecontainerapps\.io|\b\d{1,3}(\.\d{1,3}){3}\b", blob.replace('"0.0.0.0"', '"<bind-all>"')):
        v.append("environment-generated-fqdn-or-ip-literal")
    if "api.noetva.ai" in blob:
        v.append("reserved-production-hostname:api.noetva.ai")
    expected_names = {f"{prefix}-cae", "diag-to-log-analytics", f"{prefix}-backend", f"{prefix}-frontend", f"{prefix}-migrate"}
    if env == "demo":
        expected_names.add(f"{prefix}-golden-restore")
    names = [r.get("name") for r in resources]
    if sorted(names) != sorted(expected_names):
        v.append(f"resource-set:{sorted(set(names) ^ expected_names)}")
    cae = next((r for r in resources if r.get("type") == "Microsoft.App/managedEnvironments"), None)
    profiles = {p.get("name") for p in ((cae or {}).get("properties") or {}).get("workloadProfiles") or []}
    if cae is None or profiles != {"Consumption"}:
        v.append(f"environment-workload-profiles:{sorted(profiles)}")
    cae_id = f"{rg_root}Microsoft.App/managedEnvironments/{prefix}-cae"
    for workload, (rtype, identity, repo, secrets) in I2_WORKLOADS.items():
        r = next((x for x in resources if x.get("name") == f"{prefix}-{workload}"), None)
        if r is None:
            continue
        if r.get("type") != rtype:
            v.append(f"{workload}:type:{r.get('type')}")
        ident_id = f"{rg_root}Microsoft.ManagedIdentity/userAssignedIdentities/{prefix}-{identity}"
        attached = sorted((r.get("identity") or {}).get("userAssignedIdentities") or {})
        if attached != [ident_id] or (r.get("identity") or {}).get("type") != "UserAssigned":
            v.append(f"{workload}:identity:{[a.rsplit('/', 1)[-1] for a in attached]}")
        props = r.get("properties") or {}
        conf = props.get("configuration") or {}
        regs = conf.get("registries") or []
        if regs != [{"server": f"noetva{env}eus2acr.azurecr.io", "identity": ident_id}]:
            v.append(f"{workload}:registry")
        got = set()
        for s in conf.get("secrets") or []:
            if "value" in s:
                v.append(f"{workload}:inline-secret:{s.get('name')}")
            url = s.get("keyVaultUrl") or ""
            kv = f"https://{prefix}-kv.vault.azure.net/secrets/"
            if not url.startswith(kv) or s.get("identity") != ident_id:
                v.append(f"{workload}:secret-reference:{s.get('name')}")
            got.add((s.get("name"), url[len(kv):] if url.startswith(kv) else url))
        if got != secrets:
            v.append(f"{workload}:secrets:{sorted(got ^ secrets)}")
        if props.get("workloadProfileName") not in profiles or props.get("workloadProfileName") != "Consumption":
            v.append(f"{workload}:workloadProfileName:{props.get('workloadProfileName')}")
        env_id = props.get("managedEnvironmentId") or props.get("environmentId")
        if env_id != cae_id:
            v.append(f"{workload}:environment")
        containers = (props.get("template") or {}).get("containers") or []
        images = [c.get("image") for c in containers]
        if images != [f"noetva{env}eus2acr.azurecr.io/{repo}@{I2_DIGESTS[workload]}"]:
            v.append(f"{workload}:image:{images}")
        declared = {s.get("name") for s in conf.get("secrets") or []}
        for c in containers:
            for e in c.get("env") or []:
                if "secretRef" in e and e["secretRef"] not in declared:
                    v.append(f"{workload}:undeclared-secretRef:{e['secretRef']}")
        allowed_hosts = {I2_STABLE[env]["frontend"]} if workload == "frontend" else {I2_STABLE[env]["backend"]} if workload == "backend" else set()
        for d in (conf.get("ingress") or {}).get("customDomains") or []:
            if d.get("name") not in allowed_hosts:
                v.append(f"{workload}:custom-domain-host:{d.get('name')}")
            cert = d.get("certificateId")
            if d.get("bindingType") == "SniEnabled":
                if not (isinstance(cert, str) and cert.startswith(cae_id + "/managedCertificates/") and cert.count("/") == cae_id.count("/") + 2):
                    v.append(f"{workload}:certificate-not-on-recreated-environment")
            elif d.get("bindingType") != "Disabled" or cert:
                v.append(f"{workload}:binding:{d.get('bindingType')}")
    return v


def _i2_compiled_violations(compiled: dict) -> list[str]:
    v = []
    params = compiled.get("parameters") or {}
    for name, spec in params.items():
        if str(spec.get("type", "")).lower().startswith("secure"):
            v.append(f"secure-parameter:{name}")
        if re.search(r"admin|password|secret|sharedkey", name, re.IGNORECASE):
            v.append(f"admin-or-credential-parameter:{name}")
    if (params.get("environmentName") or {}).get("allowedValues") != ["dev", "demo"]:
        v.append(f"environment-allowlist:{(params.get('environmentName') or {}).get('allowedValues')}")
    for name, spec in (compiled.get("outputs") or {}).items():
        if re.search(r"list(Keys|Secrets)|secure", json.dumps(spec), re.IGNORECASE):
            v.append(f"secret-output:{name}")
    return v


def _i2_source_violations(src: str) -> list[str]:
    v = []
    code = _non_comment(src)
    for m in re.finditer(r"^resource\s+\w+\s+'([^'@]+)@[^']+'\s*(existing)?", code, re.MULTILINE):
        if not (m.group(2) and m.group(1) == "Microsoft.OperationalInsights/workspaces"):
            v.append(f"declared-resource:{m.group(1)}{' (existing)' if m.group(2) else ''}")
    for m in re.finditer(r"^module\s+\w+\s+'([^']+)'", code, re.MULTILINE):
        if m.group(1) not in {f"modules/{n}" for n in I2_MODULES}:
            v.append(f"module:{m.group(1)}")
    for token in ("roleAssignments", "roleDefinitions", "federatedIdentityCredentials", "listSecrets", "Microsoft.DBforPostgreSQL",
                  "Microsoft.KeyVault", "Microsoft.ContainerRegistry", "db-verify", "staging", "'prod'") + I2_FORBIDDEN_IDENTITIES:
        if token in code:
            v.append(f"forbidden-token:{token}")
    if len(re.findall(r"listKeys\(", code)) != 1 or "logAnalytics.listKeys().primarySharedKey" not in code:
        v.append("listKeys-only-for-the-environment-log-configuration")
    if re.search(r"param\s+\w*(certificateId|CertificateId|Fqdn|fqdn|StaticIp|staticIp)\w*\s", code):
        v.append("old-endpoint-parameter")
    return v


def _i2_param_violations(env: str, values: dict) -> list[str]:
    """CDD-095 s.17 / D-04: environment parameter files hold PUBLIC-SAFE values only."""
    v = []
    os_patterns = [
        (r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b", "guid"),
        (r"/subscriptions/", "resource-id"), (r"sha256:", "image-digest"), (r"azurecontainerapps\.io", "default-fqdn"),
        (r"vault\.azure\.net", "key-vault-url"), (r"ciamlogin\.com|login\.microsoftonline|b2clogin", "oidc-endpoint"),
        (r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "email"), (r"://[^/\s\"]*:[^/\s\"]*@", "credential-in-url"),
        (r"AccountKey=|sig=|password=", "credential"), (r"\b\d{1,3}(\.\d{1,3}){3}\b", "ip-address"),
    ]
    for key, entry in values.items():
        text = json.dumps(entry.get("value"))
        for pattern, label in os_patterns:
            if re.search(pattern, text):
                v.append(f"{env}.{key}:{label}")
        if "api.noetva.ai" in text:
            v.append(f"{env}.{key}:reserved-production-hostname")
    get = lambda k: (values.get(k) or {}).get("value")  # noqa: E731
    if get("frontendHostname") != I2_STABLE[env]["frontend"]:
        v.append(f"{env}.frontendHostname:{get('frontendHostname')}")
    if get("backendHostname") != I2_STABLE[env]["backend"]:
        v.append(f"{env}.backendHostname:{get('backendHostname')}")
    if not re.fullmatch(rf"mc-rg-noetva-{env}-[a-z0-9-]+", get("customDomainCertificateName") or ""):
        v.append(f"{env}.customDomainCertificateName:{get('customDomainCertificateName')}")
    try:
        origins = json.loads(get("corsOrigins") or "[]")
    except ValueError:
        origins = ["<unparseable>"]
    if f"https://{I2_STABLE[env]['frontend']}" not in origins or any("*" in o for o in origins):
        v.append(f"{env}.corsOrigins:{origins}")
    return v


def check_i2_bicep_builds():
    ok, details = True, []
    with tempfile.TemporaryDirectory() as out:
        for entry in ("app-tier-resume.bicep", "main.bicep", "lifecycle-main.bicep", "cicd-authorization-main.bicep"):
            proc = subprocess.run(["az", "bicep", "build", "--file", str(INFRA / entry), "--outfile", str(Path(out) / (entry + ".json"))],
                                  capture_output=True, text=True)
            warnings = [w for w in proc.stderr.splitlines() if "app-tier-resume.bicep" in w and "Warning" in w]
            if proc.returncode != 0 or warnings:
                ok = False
                details.append(f"{entry}: {(proc.stderr.strip() or 'warning')[-300:]}")
    check("[STATIC] I2-bicep-builds-app-tier-resume-main-lifecycle-cicd", ok,
          "; ".join(details) or "app-tier-resume (0 warnings), main, lifecycle-main, cicd-authorization-main compile (temp dir)")


def check_i2_static_contract():
    compiled = _compiled("app-tier-resume.bicep")
    src = read(RESUME)
    sv, cv = _i2_source_violations(src), _i2_compiled_violations(compiled)
    check("[STATIC] I2-resume-declares-no-persistent-resource-role-or-credential", not sv, "; ".join(sv) or
          "only the 4 app-tier modules; existing only for the workspace; no role/federated/PostgreSQL/network/KV/ACR/identity")
    check("[STATIC] I2-resume-no-admin-or-secure-parameter-dev-demo-only", not cv, "; ".join(cv) or
          "no secure/admin/password parameter; environmentName allowedValues == [dev, demo]; no secret output")
    digest_params = all((compiled["parameters"].get(p) or {}).get("minLength") == 71 == (compiled["parameters"].get(p) or {}).get("maxLength")
                        for p in ("backendImageDigest", "frontendImageDigest", "migrateImageDigest"))
    check("[STATIC] I2-A03-one-digest-parameter-per-workload", digest_params and "goldenRestoreImageDigest" in compiled["parameters"]
          and not re.search(r"param\s+\w*ImageReference", src), "backend/frontend/migrate/golden-restore digests are separate inputs; no free-form image reference")
    mods = {n: read(MODULES / n) for n in I2_MODULES[1:]}
    wp = all("param workloadProfileName string = 'Consumption'" in s and "workloadProfileName: workloadProfileName" in s for s in mods.values())
    check("[STATIC] I2-modules-accept-workloadProfileName", wp, "container-app, migration and golden-restore modules set workloadProfileName (default Consumption = live)")
    ca = mods["container-app.bicep"]
    check("[STATIC] I2-custom-domain-binding-type-is-explicit-and-guarded",
          "contains(['SniEnabled', 'Disabled']" in ca and "SniEnabled requires certificateId" in ca and "Disabled must not carry a certificateId" in ca,
          "SniEnabled needs a certificate; Disabled carries none; anything else fails")
    tag_line = lambda text, env: re.search(rf"^\s*{env}: \{{ lifecyclePolicy:.*\}}$", text, re.MULTILINE)  # noqa: E731
    res = read(INFRA / "resources.bicep")
    tags_ok = all(tag_line(src, e) and tag_line(res, e) and tag_line(src, e).group(0).strip() == tag_line(res, e).group(0).strip() for e in I2_ENVS)
    check("[STATIC] I2-A01-tags-identical-to-resources.bicep", tags_ok, "dev/demo lifecycle tags byte-identical")
    names = lambda text: re.findall(r"\{ name: '(CTEC_[A-Z_]+)', value:", re.search(r"var backendEnvVars = \[(.*?)\n\]", text, re.DOTALL).group(1))  # noqa: E731
    check("[STATIC] I2-A01-backend-env-names-identical-to-resources.bicep", names(src) == names(res), f"{names(src)}")
    defaults = {k: compiled["parameters"][k].get("defaultValue") for k in ("backendMinReplicas", "backendMaxReplicas", "frontendMinReplicas", "frontendMaxReplicas")}
    files = {e: json.loads(read(ENVIRONMENTS / e / "main.parameters.json"))["parameters"] for e in I2_ENVS}
    mismatch = [f"{e}.{k}" for e in I2_ENVS for k, d in defaults.items() if files[e][k]["value"] != d]
    check("[STATIC] I2-A01-scale-defaults-equal-dev-demo-parameter-files", not mismatch, "; ".join(mismatch) or f"{defaults}")
    pv = [x for e in I2_ENVS for x in _i2_param_violations(e, files[e])]
    check("[STATIC] I2-parameter-files-public-safe-and-stable-domains", not pv, "; ".join(pv) or
          "dev/demo: PS values only; G-1 hostnames; certificate names; stable CORS origin; no api.noetva.ai")
    staging_prod = [e for e in ("staging", "prod") if json.loads(read(ENVIRONMENTS / e / "main.parameters.json"))["parameters"].get("backendHostname", {}).get("value")]
    check("[STATIC] I2-no-stable-domain-outside-dev-demo", not staging_prod, f"{staging_prod or 'staging/prod untouched'}")


def _i2_ops_function_lines(names: tuple[str, ...]) -> set[int]:
    """1-based OPS line numbers inside the named shell functions (definition to closing brace)."""
    lines, inside, out = read(OPS).splitlines(), None, set()
    for n, line in enumerate(lines, 1):
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\(\) \{", line)
        if m:
            inside = m.group(1) if m.group(1) in names else None
        if inside:
            out.add(n)
        if line == "}":
            inside = None
    return out


def check_i2_lifecycle_never_bootstraps_or_resumes():
    # CDD-097 erratum E97-1 s.3(b)(2) / s.6: `app-tier-resume` only in the Resume workflow and the
    # ops functions app_tier_whatif / app_tier_deploy_wait; `db-bootstrap` only in the read-only
    # ops probe bootstrap_job_present; run_db_bootstrap and 001_create_roles nowhere.
    resume_lines = _i2_ops_function_lines(("app_tier_whatif", "app_tier_deploy_wait"))
    probe_lines = _i2_ops_function_lines(("bootstrap_job_present",))
    hits = []
    for path in list(WORKFLOWS.glob("*.yml")) + [OPS, LIFECYCLE / "lifecycle_cli.py", LIFECYCLE / "lifecycle_controller.py", LIFECYCLE / "ownership.py"]:
        for n, line in enumerate(read(path).splitlines(), 1):
            if re.search(r"run_db_bootstrap|001_create_roles", line):
                hits.append(f"{path.name}:{n}")
                continue
            if "app-tier-resume" in line and not (path.name == "azure-lifecycle-resume.yml" or (path == OPS and n in resume_lines)):
                hits.append(f"{path.name}:{n}")
            if "db-bootstrap" in line and not (path == OPS and n in probe_lines):
                hits.append(f"{path.name}:{n}")
    check("[STATIC] I2-A04-no-routine-path-executes-bootstrap-or-resume-template", not hits, "; ".join(hits) or
          "no workflow, ops script, CLI or controller references db-bootstrap or app-tier-resume (I3 wires Resume)")


def check_i2_docs_contract():
    dr = read(DR_BOOTSTRAP) if DR_BOOTSTRAP.exists() else ""
    required = ["Required identities and permissions", "Credential references", "Database connectivity prerequisites",
                "Role and grant recovery", "Idempotency and failure handling", "Verification", "Rollback",
                "Protection of business and golden Demo data", "Authorization checkpoints", "Unresolved prerequisites"]
    missing = [h for h in required if not re.search(rf"^##+ .*{re.escape(h)}", dr, re.MULTILINE)]
    check("[STATIC] I2-A04-DR-BOOTSTRAP-001-complete", bool(dr) and not missing, f"missing: {missing}" if missing else "all I2-A04 sections present")
    secretish = re.findall(r"postgres(ql)?(\+\w+)?://[^\s`<]*:[^\s`<]*@|AccountKey=|sig=|password\s*=\s*['\"][^<'\"]+['\"]|"
                           r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b|/subscriptions/[0-9a-f]", dr)
    check("[STATIC] I2-A04-DR-BOOTSTRAP-001-names-only", not secretish, f"{len(secretish)} credential/identifier-like value(s)" if secretish else "secret names only; no value, DSN, GUID or resource ID")
    check("[STATIC] I2-A04-bootstrap-never-automatic", "never executes database bootstrap automatically" in dr and "G-4" in dr,
          "Start/Stop/Hibernate/Resume never run bootstrap; deletion stays blocked by G-4")
    guide = read(GUIDE)
    part = guide[guide.find("# PART 27.1"):guide.find("# PART 28")]
    need = ["Reconciliation contract", "app-tier-resume.bicep", "RUNTIME-UNPROVEN", "CDD-096 §12", "api-dev.noetva.ai", "api-demo.noetva.ai",
            "app.noetva.ai", "demo.noetva.ai", "NEXT_PUBLIC_CTEC_API_ORIGIN"]
    gone = [n for n in need if n not in part]
    check("[STATIC] I2-guide-part-27.1-reconciliation-contract", not gone, f"missing: {gone}" if gone else "Part 27.1 states the reconciliation contract")


def check_i2_local_recreation():
    with tempfile.TemporaryDirectory() as tmp:
        work = _i2_workdir(Path(tmp))
        for env in I2_ENVS:
            snap, err = _i2_snapshot(work, _i2_params(env), f"rg-noetva-{env}")
            if snap is None:
                check(f"[LOCAL] I2-A01-{env}-recreation-contract", False, err)
                continue
            vio = _i2_violations(snap, env)
            check(f"[LOCAL] I2-A01-{env}-recreation-contract", not vio, "; ".join(vio) or
                  f"{len(snap['predictedResources'])} predicted resources; exact identities, digests, named secrets, Consumption, stable domains")
            stage = _i2_snapshot(work, _i2_params(env, frontendCustomDomainBinding="None", frontendCertificateName="",
                                                  backendCustomDomainBinding="Disabled", backendCertificateName=""), f"rg-noetva-{env}")[0]
            doms = {r["name"]: (r["properties"]["configuration"].get("ingress") or {}).get("customDomains") for r in (stage or {}).get("predictedResources", [])
                    if r.get("type") == "Microsoft.App/containerApps"}
            check(f"[LOCAL] I2-A02-{env}-binding-stages", stage is not None and not _i2_violations(stage, env)
                  and doms.get(f"noetva-{env}-eus2-frontend") is None
                  and doms.get(f"noetva-{env}-eus2-backend") == [{"name": I2_STABLE[env]["backend"], "bindingType": "Disabled", "certificateId": None}],
                  "None = no binding (Resume step 1); Disabled = hostname without certificate (step 5)")
        refusals = [
            ("wrong-resource-group", "dev", {}, "rg-noetva-demo", "resource group must be"),
            ("uppercase-digest", "dev", {"backendImageDigest": "sha256:" + "A" * 64}, None, "backendImageDigest"),
            ("tag-instead-of-digest", "dev", {"frontendImageDigest": "latest" + "x" * 65}, None, "frontendImageDigest"),
            ("short-digest", "dev", {"migrateImageDigest": "sha256:abc"}, None, "minimum allowable length is 71"),
            ("golden-restore-digest-in-dev", "dev", {"goldenRestoreImageDigest": I2_DIGESTS["golden-restore"]}, None, "must be empty outside demo"),
            ("demo-without-golden-restore-digest", "demo", {"goldenRestoreImageDigest": ""}, None, "demo requires goldenRestoreImageDigest"),
            ("cors-wildcard", "demo", {"corsOrigins": '["*"]'}, None, "without a wildcard"),
            ("cors-http-origin", "dev", {"corsOrigins": '["https://app.noetva.ai", "http://app.noetva.ai"]'}, None, "https origins"),
            ("cors-without-stable-origin", "dev", {"corsOrigins": '["https://example.invalid"]'}, None, "must contain https://app.noetva.ai"),
            ("sni-without-certificate", "dev", {"backendCertificateName": ""}, None, "backendCertificateName is required"),
            ("disabled-with-certificate", "demo", {"frontendCustomDomainBinding": "Disabled"}, None, "frontendCertificateName is required exactly"),
            ("staging-environment", "dev", {"environmentName": "staging"}, "rg-noetva-staging", "staging"),
            ("other-region", "dev", {"location": "westus"}, None, "westus"),
        ]
        for label, env, override, rg, needle in refusals:
            snap, err = _i2_snapshot(work, _i2_params(env, **override), rg or f"rg-noetva-{env}")
            check(f"[LOCAL] I2-A05-refuses-{label}", snap is None and needle in err, "refused before any resource" if snap is None and needle in err else (err or "NOT refused")[-300:])


# (label, mutation of app-tier-resume.bicep, expected violation substring, env)
I2_MUTATIONS = [
    ("postgresql-server", lambda s: s + "\nresource pg2 'Microsoft.DBforPostgreSQL/flexibleServers@2023-06-01-preview' = {\n  name: '${guardedPrefix}-pg'\n  location: location\n  sku: { name: 'Standard_B1ms', tier: 'Burstable' }\n  properties: { version: '16' }\n}\n", "forbidden-type:Microsoft.DBforPostgreSQL/flexibleServers", "dev"),
    ("virtual-network", lambda s: s + "\nresource vnet2 'Microsoft.Network/virtualNetworks@2023-09-01' = {\n  name: '${guardedPrefix}-vnet'\n  location: location\n  properties: { addressSpace: { addressPrefixes: ['10.0.0.0/16'] } }\n}\n", "forbidden-type:Microsoft.Network/virtualNetworks", "dev"),
    ("key-vault", lambda s: s + "\nresource kv2 'Microsoft.KeyVault/vaults@2023-07-01' = {\n  name: '${guardedPrefix}-kv'\n  location: location\n  properties: { tenantId: tenant().tenantId, sku: { family: 'A', name: 'standard' } }\n}\n", "forbidden-type:Microsoft.KeyVault/vaults", "dev"),
    ("container-registry", lambda s: s + "\nresource acr2 'Microsoft.ContainerRegistry/registries@2023-07-01' = {\n  name: 'noetvadeveus2acr'\n  location: location\n  sku: { name: 'Basic' }\n}\n", "forbidden-type:Microsoft.ContainerRegistry/registries", "dev"),
    ("managed-identity", lambda s: s + "\nresource uami 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {\n  name: '${guardedPrefix}-id-extra'\n  location: location\n}\n", "forbidden-type:Microsoft.ManagedIdentity/userAssignedIdentities", "dev"),
    ("role-assignment", lambda s: s + "\nresource ra 'Microsoft.Authorization/roleAssignments@2022-04-01' = {\n  name: guid(guardedPrefix, 'ra')\n  properties: { principalId: '00000000-0000-0000-0000-000000000009', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'b24988ac-6180-42a0-ab88-20f7382dd24c') }\n}\n", "forbidden-type:Microsoft.Authorization/roleAssignments", "dev"),
    ("federated-credential", lambda s: s + "\nresource fic 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2023-01-31' = {\n  name: '${guardedPrefix}-id-backend/gh-x'\n  properties: { issuer: 'https://token.actions.githubusercontent.com', subject: 'repo:x', audiences: ['api://AzureADTokenExchange'] }\n}\n", "forbidden-type:Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials", "dev"),
    ("backend-attaches-id-cicd", lambda s: s.replace("'${namePrefix}-id-backend')", "'${namePrefix}-id-cicd')"), "backend:identity", "dev"),
    ("frontend-attaches-id-dbverify", lambda s: s.replace("'${namePrefix}-id-frontend')", "'${namePrefix}-id-dbverify-dev')"), "frontend:identity", "dev"),
    ("migrate-attaches-id-backend", lambda s: s.replace("managedIdentityId: migrationIdentityId", "managedIdentityId: backendIdentityId"), "migrate:identity", "dev"),
    ("golden-restore-attaches-id-migration", lambda s: s.replace("    managedIdentityId: backendIdentityId\n    acrLoginServer: acrLoginServer\n    envVars: goldenRestoreEnvVars", "    managedIdentityId: migrationIdentityId\n    acrLoginServer: acrLoginServer\n    envVars: goldenRestoreEnvVars"), "golden-restore:identity", "demo"),
    ("backend-extra-secret-reference", lambda s: s.replace("  { name: 'ctec-runtime-handoff-key', envName: 'CTEC_RUNTIME_HANDOFF_KEY', keyVaultUrl: '${keyVaultUri}secrets/ctec-runtime-handoff-key' }\n", "  { name: 'ctec-runtime-handoff-key', envName: 'CTEC_RUNTIME_HANDOFF_KEY', keyVaultUrl: '${keyVaultUri}secrets/ctec-runtime-handoff-key' }\n  { name: 'pg-admin', envName: 'PGPASSWORD', keyVaultUrl: '${keyVaultUri}secrets/postgres-admin-password' }\n"), "backend:secrets", "dev"),
    ("migrate-uses-application-secret", lambda s: s.replace("secrets/ctec-migration-database-url'", "secrets/ctec-database-url'"), "migrate:secrets", "dev"),
    ("frontend-mutable-tag", lambda s: s.replace("'${acrLoginServer}/noetva/frontend@${frontendImageDigest}'", "'${acrLoginServer}/noetva/frontend:latest'"), "frontend:image", "dev"),
    ("migrate-inherits-backend-digest", lambda s: s.replace("noetva/backend@${migrateImageDigest}", "noetva/backend@${backendImageDigest}"), "migrate:image", "dev"),
    ("golden-restore-inherits-backend-digest", lambda s: s.replace("noetva/backend@${goldenRestoreImageDigest}", "noetva/backend@${backendImageDigest}"), "golden-restore:image", "demo"),
    ("foreign-registry", lambda s: s.replace("var acrLoginServer = '${replace('${namePrefix}acr', '-', '')}.azurecr.io'", "var acrLoginServer = 'noetvademoeus2acr.azurecr.io'"), "backend:registry", "dev"),
    ("workload-profile-mismatch", lambda s: s.replace("    workloadProfileName: workloadProfileName\n    imageReference: '${acrLoginServer}/noetva/backend@${migrateImageDigest}'", "    workloadProfileName: 'Dedicated-D4'\n    imageReference: '${acrLoginServer}/noetva/backend@${migrateImageDigest}'"), "migrate:workloadProfileName", "dev"),
    ("reserved-production-hostname", lambda s: s.replace("backend: 'api-dev.noetva.ai'", "backend: 'api.noetva.ai'"), "reserved-production-hostname", "dev"),
    ("old-certificate-resource-id", lambda s: s.replace("certificateId: resourceId('Microsoft.App/managedEnvironments/managedCertificates', caeName, certificateName)", "certificateId: '/subscriptions/00000000-0000-0000-0000-00000000a2a2/resourceGroups/rg-noetva-dev/providers/Microsoft.App/managedEnvironments/old-cae/managedCertificates/${certificateName}'"), "certificate-not-on-recreated-environment", "dev"),
    ("default-fqdn-cors", lambda s: s.replace("{ name: 'CTEC_CORS_ORIGINS', value: corsOrigins }", "{ name: 'CTEC_CORS_ORIGINS', value: '[\"https://x.eastus2.azurecontainerapps.io\"]' }"), "environment-generated-fqdn", "dev"),
]
I2_COMPILE_MUTATIONS = [
    ("secure-admin-parameter", lambda s: s.replace("param oidcIssuer string", "@secure()\nparam postgresAdminPassword string = ''\n\nparam oidcIssuer string"), "secure-parameter:postgresAdminPassword"),
    ("staging-allowed", lambda s: s.replace("@allowed([\n  'dev'\n  'demo'\n])", "@allowed([\n  'dev'\n  'demo'\n  'staging'\n])"), "environment-allowlist"),
    ("secret-output", lambda s: s + "\noutput key string = logAnalytics.listKeys().primarySharedKey\n", "secret-output:key"),
]


def check_i2_adversarial_mutations():
    """I2-A05: every rule must reject a disposable copy that breaks it (LOCAL, temp dir)."""
    with tempfile.TemporaryDirectory() as tmp:
        for label, mutate, needle, env in I2_MUTATIONS:
            src = read(RESUME)
            if mutate(src) == src:
                check(f"[LOCAL] I2-A05-mutation-{label}", False, "mutation did not apply (stale anchor)")
                continue
            work = _i2_workdir(Path(tmp), mutate)
            snap, err = _i2_snapshot(work, _i2_params(env), f"rg-noetva-{env}")
            found = _i2_violations(snap, env) if snap else []
            found += _i2_source_violations(read(work / "app-tier-resume.bicep"))
            hit = [f for f in found if needle in f]
            check(f"[LOCAL] I2-A05-mutation-{label}", bool(hit) or (snap is None and needle in err),
                  f"rejected: {hit[0]}" if hit else f"NOT rejected ({'; '.join(found)[:200] or err[-200:]})")
        for label, mutate, needle in I2_COMPILE_MUTATIONS:
            work = _i2_workdir(Path(tmp), mutate)
            proc = subprocess.run(["az", "bicep", "build", "--file", str(work / "app-tier-resume.bicep"), "--stdout"], capture_output=True, text=True)
            found = _i2_compiled_violations(json.loads(proc.stdout)) if proc.returncode == 0 else []
            hit = [f for f in found if needle in f]
            check(f"[STATIC] I2-A05-mutation-{label}", bool(hit), f"rejected: {hit[0]}" if hit else f"NOT rejected ({found})")
    base = {e: json.loads(read(ENVIRONMENTS / e / "main.parameters.json"))["parameters"] for e in I2_ENVS}
    param_mutations = [
        ("guid-audience", "dev", "oidcAudience", "3a880f13-985d-4a71-be05-20f97b9bcfa3", "guid"),
        ("default-fqdn-cors", "demo", "corsOrigins", '["https://noetva-demo-eus2-frontend.x.eastus2.azurecontainerapps.io", "https://demo.noetva.ai"]', "default-fqdn"),
        ("subscription-scoped-id", "dev", "customDomainCertificateName", "/subscriptions/0/x", "resource-id"),
        ("digest-in-parameter-file", "demo", "backendImageReference", "noetvademoeus2acr.azurecr.io/noetva/backend@sha256:" + "a" * 64, "image-digest"),
        ("alert-email", "dev", "alertEmail", "oncall@example.com", "email"),
        ("production-api-hostname", "dev", "backendHostname", "api.noetva.ai", "reserved-production-hostname"),
        ("stable-origin-dropped", "demo", "corsOrigins", '["REPLACE_WITH_DEMO_FRONTEND_ORIGIN"]', "corsOrigins"),
    ]
    for label, env, key, value, needle in param_mutations:
        values = json.loads(json.dumps(base[env]))
        values[key] = {"value": value}
        hit = [f for f in _i2_param_violations(env, values) if needle in f]
        check(f"[STATIC] I2-A05-parameter-mutation-{label}", bool(hit), f"rejected: {hit[0]}" if hit else "NOT rejected")


ALL_I2 = [check_i2_bicep_builds, check_i2_static_contract, check_i2_lifecycle_never_bootstraps_or_resumes, check_i2_docs_contract,
          check_i2_local_recreation, check_i2_adversarial_mutations]
ALL.extend(ALL_I2)



# ===== CDD-097 AZCO-I3 (s.15.1) as amended by errata E97-1 (s.7 C-1..C-10) and E97-2 =====
# Append-only I3 section. Every rule below is a pure function over an in-memory CORPUS
# (ops script, lifecycle workflows, production Python modules, Bicep) so that the
# permanent adversarial mutants (E97-1 C-9: 22; E97-2 s.3.2: 16) run the very same rules
# against disposable in-memory copies. [STATIC] reads source; [SHIM] runs the real ops
# and CLI against a local fake az. Nothing here is Azure-runtime evidence (I3-RT V5/V6).

def _yaml_load(text: str):
    import yaml
    return yaml.safe_load(text)


I3_FUNCTIONS = {  # E97-1 s.4: function -> (mutation kind, permitted write command paths, workflows)
    "hibernation_delete_wait": ("i3_delete", {"containerapp delete", "containerapp job delete", "containerapp env delete"},
                                {"azure-lifecycle-hibernate.yml"}),
    "app_tier_deploy_wait": ("i3_deploy", {"deployment group create"}, {"azure-lifecycle-resume.yml"}),
    "managed_certificate_create_wait": ("i3_cert_create", {"containerapp env certificate create"}, {"azure-lifecycle-resume.yml"}),
    "managed_certificate_delete_wait": ("i3_cert_delete", {"containerapp env certificate delete"},
                                        {"azure-lifecycle-hibernate.yml", "azure-lifecycle-resume.yml"}),
    "hostname_add_wait": ("i3_hostname_add", {"containerapp hostname add"}, {"azure-lifecycle-resume.yml"}),
    "acr_digest_lock_wait": ("i3_acr_lock", {"acr repository update"}, {"azure-lifecycle-hibernate.yml"}),
    "migration_alert_set_wait": ("i3_alert_set", {"monitor metrics alert update"}, {"azure-lifecycle-hibernate.yml", "azure-lifecycle-resume.yml"}),
}
I1_WAIT_FUNCTIONS = {"postgres_start_wait", "postgres_stop_wait", "containerapp_start_wait", "containerapp_stop_wait", "_verify_job_start_wait",
                     "containerapp_update_wait", "containerapp_job_update_wait", "containerapp_job_start_wait"}
EVIDENCE_WRITERS = {"lifecycle_row_write": {"storage entity insert", "storage entity replace"},
                    "heartbeat_post": {"rest"}, "manifest_blob_upload": {"storage blob upload"}}
I3_KINDS = {kind for kind, _, _ in I3_FUNCTIONS.values()}
I3_WORKFLOWS = ("azure-lifecycle-hibernate.yml", "azure-lifecycle-resume.yml", "azure-lifecycle-dns-gate.yml")
READ_VERBS = {"show", "list", "query", "download", "list-versions", "what-if"}
I3_PY_MODULES = ("lifecycle_controller.py", "lifecycle_cli.py", "ownership.py", "manifest.py", "hibernation_targets.py")
I3_WF_PREFIX = "azure-lifecycle-"
SANCTIONED_DISPATCH = {("mutate_with_ownership", '"$fn"'), ("_wait_for_state", '"$getter"')}
BANNED_COMMAND_WORDS = {"eval", "alias", "unalias", "xargs", "perl", "ruby", "node", "nohup", "timeout", "watch", "env", "builtin",
                        "command", "exec", "bash", "sh", "zsh", "chmod", "trap"}
SHELL_KEYWORDS = {"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "for", "in", "case", "esac", "!", "{", "}", "time",
                  "function", "select", "(", ")", "return", "local", "export", "declare", "readonly", "unset", "shift"}
PY_DENY_IMPORTS = {"subprocess", "os", "socket", "urllib", "http", "requests", "ctypes", "importlib", "shutil", "asyncio", "multiprocessing",
                   "pty", "pathlib", "builtins"}
PY_DENY_CALLS = {"eval", "exec", "compile", "__import__", "getattr", "setattr", "delattr", "globals", "locals", "vars", "breakpoint", "input"}


def i3_corpus() -> dict:
    """The live I3 corpus (E97-1 s.7 scope) plus the Bicep the E97-2 rules read."""
    return {"ops": read(OPS),
            "wf": {wf.name: read(wf) for wf in LIFECYCLE_WORKFLOWS},
            "all_wf": {wf.name: read(wf) for wf in sorted(WORKFLOWS.glob("*.yml"))},
            "py": {n: read(LIFECYCLE / n) for n in I3_PY_MODULES},
            "bicep": {p.name: read(p) for p in [INFRA / "lifecycle-main.bicep"] + sorted(MODULES.glob("*.bicep"))}}


# ---- shell structure ------------------------------------------------------------

def _open_state(text: str) -> bool:
    """True while a quote, a $( or a ( opened in `text` is still open (stack model:
    inside '...' nothing nests; inside "..." only $( nests)."""
    stack, i = [], 0
    while i < len(text):
        c, top = text[i], (stack[-1] if stack else None)
        if top == "'":
            if c == "'":
                stack.pop()
        elif top == '"':
            if c == "\\":
                i += 2
                continue
            if c == '"':
                stack.pop()
            elif text.startswith("$(", i):
                stack.append("(")
                i += 2
                continue
        else:
            if c == "\\":
                i += 2
                continue
            if c == "#" and not stack and (i == 0 or text[i - 1] in " \t"):
                break
            if c in "'\"":
                stack.append(c)
            elif c == "(":
                stack.append("(")
            elif c == ")" and stack:
                stack.pop()
        i += 1
    return bool(stack)


def _logical(src: str) -> tuple[list[tuple[int, str]], list[tuple[int, str, str, bool]]]:
    """(logical lines with continuations, open quotes and open $( ) groups joined and
    full-line comments dropped, heredocs as (line, header, body, quoted))."""
    raw = src.splitlines()
    lines, heredocs, i = [], [], 0
    while i < len(raw):
        line, start = raw[i], i + 1
        while (line.rstrip().endswith("\\") or _open_state(line)) and i + 1 < len(raw):
            i += 1
            line = (line.rstrip()[:-1] + " " + raw[i].strip()) if line.rstrip().endswith("\\") else (line + "\n" + raw[i])
        i += 1
        if line.strip().startswith("#"):
            continue
        lines.append((start, line))
        m = re.search(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1", line)
        if m and "<<<" not in line[max(0, m.start() - 1):m.start() + 3]:
            body = []
            while i < len(raw) and raw[i].strip() != m.group(2):
                body.append(raw[i])
                i += 1
            i += 1
            heredocs.append((start, line, "\n".join(body), bool(m.group(1))))
    return lines, heredocs


def _ops_functions(src: str) -> dict[str, tuple[int, int, str]]:
    """name -> (first line, last line, body) for every top-level `name() {` ... `}`."""
    out, name, start, body = {}, None, 0, []
    for n, line in enumerate(src.splitlines(), 1):
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\(\) \{(.*)$", line)
        if m and name is None:
            name, start, body = m.group(1), n, [line]
            if m.group(2).rstrip().endswith("}") and m.group(2).count("{") < m.group(2).count("}") + 1:
                out[name] = (start, n, line)
                name = None
            continue
        if name is not None:
            body.append(line)
            if line == "}":
                out[name] = (start, n, "\n".join(body))
                name = None
    return out


def _function_at(funcs: dict, lineno: int) -> str | None:
    for name, (a, b, _) in funcs.items():
        if a <= lineno <= b:
            return name
    return None


def _strip_case_patterns(line: str) -> str:
    line = re.sub(r"(\bin\s+|;;\s*)\(?[^\s();|&]+(?:\|[^\s();|&]+)*\)", r"\1", line)
    return re.sub(r"^(\s*)\(?(?:[^\s();|&]+(?:\|[^\s();|&]+)*)\)(\s|$)", r"\1\2", line) if re.match(
        r"^\s*\(?[^\s();|&$\"']+(?:\|[^\s();|&$\"']+)*\)(\s|$)", line) else line


def _commands(line: str) -> list[str]:
    """Quote-aware split of one logical line into simple commands; the contents of
    $( ... ) and backticks are returned as further commands."""
    out, cur, i, q = [], [], 0, None
    while i < len(line):
        c = line[i]
        if q:
            cur.append(c)
            if c == "\\" and q == '"' and i + 1 < len(line):
                cur.append(line[i + 1])
                i += 2
                continue
            if c == q:
                q = None
            elif q == '"' and line.startswith("$(", i):
                depth, j = 1, i + 2
                while j < len(line) and depth:
                    depth += {"(": 1, ")": -1}.get(line[j], 0)
                    j += 1
                out += _commands(line[i + 2:j - 1])
                cur.append(line[i + 1:j])
                i = j
                continue
            i += 1
            continue
        if c in "'\"":
            q = c
            cur.append(c)
        elif line.startswith("$'", i):
            j = line.index("'", i + 2) + 1 if "'" in line[i + 2:] else len(line)
            cur.append(line[i:j])
            i = j
            continue
        elif line.startswith("$((", i):
            depth, j = 2, i + 3
            while j < len(line) and depth:
                depth += {"(": 1, ")": -1}.get(line[j], 0)
                j += 1
            cur.append(line[i:j])
            i = j
            continue
        elif line.startswith("$(", i) or line.startswith("<(", i):
            depth, j = 1, i + 2
            while j < len(line) and depth:
                depth += {"(": 1, ")": -1}.get(line[j], 0)
                j += 1
            out += _commands(line[i + 2:j - 1])
            cur.append(line[i:j])
            i = j
            continue
        elif c == "`":
            j = line.index("`", i + 1) + 1 if "`" in line[i + 1:] else len(line)
            out += _commands(line[i + 1:j - 1])
            cur.append(line[i:j])
            i = j
            continue
        elif c == "\\" and i + 1 < len(line):
            cur.append(line[i:i + 2])
            i += 2
            continue
        elif c == "&" and (i > 0 and line[i - 1] in "<>" or line.startswith("&>", i)):
            cur.append(c)
        elif c in ";|&\n" or (c in "(){}" and (not cur or not "".join(cur).strip())):
            if "".join(cur).strip():
                out.append("".join(cur).strip())
            cur = []
            if c == "&" and line.startswith("&&", i) or c == "|" and line.startswith("||", i) or c == ";" and line.startswith(";;", i):
                i += 1
        elif c == "#" and (not cur or cur[-1] in " \t"):
            break
        else:
            cur.append(c)
        i += 1
    if "".join(cur).strip():
        out.append("".join(cur).strip())
    return out


def _words(cmd: str) -> list[str]:
    """Raw words (quotes kept) of one simple command."""
    words, cur, q, i = [], "", None, 0
    while i < len(cmd):
        c = cmd[i]
        if q == '"' and cmd.startswith("$(", i):
            depth, j, qq = 1, i + 2, None
            while j < len(cmd) and depth:
                ch = cmd[j]
                if qq:
                    qq = None if ch == qq else qq
                elif ch in "'\"":
                    qq = ch
                else:
                    depth += {"(": 1, ")": -1}.get(ch, 0)
                j += 1
            cur += cmd[i:j]
            i = j
            continue
        if q:
            cur += c
            if c == "\\" and q == '"' and i + 1 < len(cmd):
                cur += cmd[i + 1]
                i += 2
                continue
            if c == q:
                q = None
        elif c in "'\"":
            q, cur = c, cur + c
        elif cmd.startswith("$'", i):
            j = cmd.index("'", i + 2) + 1 if "'" in cmd[i + 2:] else len(cmd)
            cur += cmd[i:j]
            i = j
            continue
        elif cmd.startswith(("$(", "<(", ">("), i):
            depth, j, qq = 1, i + 2, None
            while j < len(cmd) and depth:
                ch = cmd[j]
                if qq:
                    qq = None if ch == qq else qq
                elif ch in "'\"":
                    qq = ch
                else:
                    depth += {"(": 1, ")": -1}.get(ch, 0)
                j += 1
            cur += cmd[i:j]
            i = j
            continue
        elif c == "`":
            j = cmd.index("`", i + 1) + 1 if "`" in cmd[i + 1:] else len(cmd)
            cur += cmd[i:j]
            i = j
            continue
        elif c == "\\" and i + 1 < len(cmd):
            cur += cmd[i:i + 2]
            i += 2
            continue
        elif c in " \t\n":
            if cur:
                words.append(cur)
            cur = ""
        else:
            cur += c
        i += 1
    if cur:
        words.append(cur)
    return words


REDIRECTION = re.compile(r"^[0-9]*(<<<|<<-?|>>|<>|>&|<&|&>|>|<)[0-9-]*$")


def _command_word(cmd: str) -> tuple[str, list[str]]:
    """The command word (after assignments, keywords and redirections) and its arguments."""
    raw = _words(cmd)
    words, i = [], 0
    while i < len(raw):
        w = raw[i]
        if REDIRECTION.match(w):
            i += 2 if re.fullmatch(r"[0-9]*(<<<|<<-?|>>|<>|>|<|&>)", w) else 1
            continue
        if re.match(r"^[0-9]*(>>|>|<)\S", w) and not w.startswith(("<(", ">(")):
            i += 1
            continue
        words.append(w)
        i += 1
    if words and words[0] in ("case", "for", "select"):
        return "", []
    if words and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*\(\)", words[0]):
        words = words[1:]
    out, skipping = [], False
    for w in words:  # array assignments NAME=( ... ) / NAME+=( ... ) are data, not commands
        if skipping:
            skipping = not w.endswith(")")
            continue
        if not out and re.match(r"^[A-Za-z_][A-Za-z0-9_]*\+?=\(", w):
            skipping = not w.endswith(")")
            continue
        out.append(w)
    words = out
    while words and (words[0] in SHELL_KEYWORDS - {"return", "local", "export", "declare", "readonly", "unset", "shift"}
                     or re.match(r"^[A-Za-z_][A-Za-z0-9_]*(\[[^]]*\])?\+?=", words[0])):
        words = words[1:]
    return (words[0], words[1:]) if words else ("", [])


def _shell_units(corpus: dict):
    """Yield (source, function-or-step, lineno, command) for every simple command of
    the ops script and of every lifecycle workflow run block; and the heredocs."""
    units, docs = [], []
    funcs = _ops_functions(corpus["ops"])
    lines, heredocs = _logical(corpus["ops"])
    for n, line in lines:
        for cmd in _commands(_strip_case_patterns(line)):
            units.append(("ops", _function_at(funcs, n) or "<top>", n, cmd))
    docs += [("ops", _function_at(funcs, n) or "<top>", n, header, body, quoted) for n, header, body, quoted in heredocs]
    for name, text in corpus["wf"].items():
        try:
            doc = _yaml_load(text)
        except Exception:  # an unparsable workflow is itself a violation
            units.append((name, "<yaml>", 0, "UNPARSABLE"))
            continue
        for jname, job in (doc.get("jobs") or {}).items():
            for si, step in enumerate(job.get("steps") or []):
                if "run" not in step:
                    continue
                ref = f"{jname}#{si}"
                lines, heredocs = _logical(step["run"])
                for n, line in lines:
                    for cmd in _commands(_strip_case_patterns(line)):
                        units.append((name, ref, n, cmd))
                docs += [(name, ref, n, header, body, quoted) for n, header, body, quoted in heredocs]
    return units, docs


AZ_CALL = re.compile(r"(?:^|(?<=[\s;|&(`]))az\s+")


def _az_calls(cmd: str) -> list[tuple[str, str, str]]:
    """(command path, verb, classification) of each az invocation in one simple command
    (command position only: the command word itself)."""
    word, args = _command_word(cmd)
    if word != "az":
        return []
    path = []
    for a in args:
        if not re.fullmatch(r"[a-z][a-z0-9-]*", a):
            break
        path.append(a)
    p = " ".join(path)
    verb = path[-1] if path else ""
    if p == "rest":
        method = args[args.index("--method") + 1].lower() if "--method" in args and args.index("--method") + 1 < len(args) else ""
        return [(p, method, "READ" if method == "get" else "WRITE")]
    return [(p, verb, "READ" if verb in READ_VERBS else "WRITE")]


def i3_c1_violations(corpus: dict) -> list[str]:
    """C-1: default-deny classification of every az invocation; WRITE only inside the
    8 I1 wait functions, the 7 I3 functions or the closed evidence writers."""
    units, _ = _shell_units(corpus)
    allowed = I1_WAIT_FUNCTIONS | set(I3_FUNCTIONS) | set(EVIDENCE_WRITERS)
    bad = []
    for src, where, n, cmd in units:
        w0 = _words(cmd)[:1]
        if w0 and w0[0] not in ("az",) and re.search(r"(^|[\s;|&(])az\s+[a-z]", " ".join(_words(cmd))) and _command_word(cmd)[0] != "az":
            pass  # az appearing as an argument (a string) is not an invocation; C-5 covers indirection
        for path, verb, cls in _az_calls(cmd):
            if cls != "WRITE":
                continue
            if src != "ops" or where not in allowed:
                bad.append(f"{src}:{where}:{n} az {path} {verb}")
            elif where in EVIDENCE_WRITERS:
                ok = (path in EVIDENCE_WRITERS[where] or (where == "lifecycle_row_write" and path in ("storage entity insert", "storage entity replace")))
                if where == "heartbeat_post":
                    ok = path == "rest" and verb == "post" and "--resource \"https://monitor.azure.com\"" in cmd
                if where == "manifest_blob_upload":
                    ok = path == "storage blob upload" and '--container-name "manifests-$1"' in cmd and "--overwrite false" in cmd
                if not ok:
                    bad.append(f"ops:{where}:{n} az {path} {verb} is not this evidence writer's closed write")
    return bad


def i3_c2_violations(corpus: dict) -> list[str]:
    """C-2: per-function write set, first statement, rc=2 mapping, no rest/curl/gh."""
    funcs = _ops_functions(corpus["ops"])
    bad = []
    for fn, (kind, permitted, _) in I3_FUNCTIONS.items():
        if fn not in funcs:
            bad.append(f"{fn}: missing")
            continue
        start, end, body = funcs[fn]
        lines = [ln for ln in body.splitlines()[1:] if ln.strip() and not ln.strip().startswith("#")]
        if not lines or lines[0].strip() != f"_i3_require_guard {kind} || return 1":
            bad.append(f"{fn}: first statement is not `_i3_require_guard {kind} || return 1`")
        writes = set()
        logical, _ = _logical(body)
        for _, line in logical:
            for cmd in _commands(_strip_case_patterns(line)):
                for path, _verb, cls in _az_calls(cmd):
                    if cls == "WRITE":
                        writes.add(path)
                        if not re.search(r"\|\|\s*return 2\s*$", line.rstrip()):
                            bad.append(f"{fn}: a write does not map failure to return 2")
                word = _command_word(cmd)[0]
                if word in ("curl", "gh") or (word == "az" and _az_calls(cmd) and _az_calls(cmd)[0][0] == "rest"):
                    bad.append(f"{fn}: {word} is forbidden in an I3 wait function")
        if writes != permitted and not (fn == "hibernation_delete_wait" and writes == permitted):
            bad.append(f"{fn}: write set {sorted(writes)} != {sorted(permitted)}")
    acr = funcs.get("acr_digest_lock_wait", (0, 0, ""))[2]
    if "--delete-enabled false --write-enabled false" not in acr or re.search(r"--(delete|write)-enabled\s+(true|\"\$)", acr):
        bad.append("acr_digest_lock_wait: the lock attributes are not the literal false/false")
    alert = funcs.get("migration_alert_set_wait", (0, 0, ""))[2]
    if 'name="noetva-${MUT_ENV}-eus2-alert-migration-job-failed"' not in alert or alert.count("--name") != 2:
        bad.append("migration_alert_set_wait: the alert is not exactly this environment's migration alert")
    return bad


def i3_c3_violations(corpus: dict) -> list[str]:
    """C-3: each I3 function occurs only in its definition and as the 4th argument of
    mutate_with_ownership with its 1:1 kind, in its workflow(s)."""
    bad = []
    texts = {"ops": corpus["ops"]} | {k: v for k, v in corpus["all_wf"].items()}
    for fn, (kind, _, workflows) in I3_FUNCTIONS.items():
        for src, text in texts.items():
            for n, line in enumerate(text.splitlines(), 1):
                if not re.search(rf"(?<![A-Za-z0-9_]){fn}(?![A-Za-z0-9_])", line) or line.strip().startswith("#"):
                    continue
                if src == "ops" and re.match(rf"^{fn}\(\) \{{", line):
                    continue
                m = re.search(r"mutate_with_ownership\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)", line)
                if not m or m.group(4) != fn:
                    bad.append(f"{src}:{n}: {fn} is not the 4th argument of mutate_with_ownership")
                    continue
                if m.group(2) != kind:
                    bad.append(f"{src}:{n}: {fn} called with kind {m.group(2)} (expected {kind})")
                if src == "ops" or src not in workflows:
                    bad.append(f"{src}:{n}: {fn} invoked outside {sorted(workflows)}")
    for name, text in corpus["all_wf"].items():
        if name in ("azure-lifecycle-hibernate.yml", "azure-lifecycle-resume.yml"):
            continue
        for kind in I3_KINDS:
            if re.search(rf"(?<![A-Za-z0-9_]){kind}(?![A-Za-z0-9_])", text):
                bad.append(f"{name}: references the I3 kind {kind}")
        for word in ("i3_protect_intent", "i3_protect_clear", "i3_unit_prepare"):
            if word in text:
                bad.append(f"{name}: references {word}")
    return bad


def _steps_with_logins(text: str):
    """Per job: list of (index, step, active-login) in order. A login step guarded by
    `matrix.unit.login == 'X'` is active only for steps guarded by the same unit login."""
    doc = _yaml_load(text)
    for jname, job in (doc.get("jobs") or {}).items():
        logins, out = [], []
        for si, step in enumerate(job.get("steps") or []):
            unit = re.search(r"matrix\.unit\.login == '(\w+)'", str(step.get("if", "")))
            if str(step.get("uses", "")).startswith("azure/login"):
                m = re.search(r"NOETVA_(\w+)_CLIENT_ID", str((step.get("with") or {}).get("client-id", "")))
                logins.append((m.group(1) if m else "?", unit.group(1) if unit else None))
                continue
            active = None
            for who, only in logins:
                if only is None or (unit and only == unit.group(1)):
                    active = who
            out.append((si, step, active))
        yield jname, out


I3_UNIT_LOGIN = {fn: "HIBERNATION" for fn in I3_FUNCTIONS} | {"containerapp_stop_wait": "LIFECYCLE", "containerapp_start_wait": "LIFECYCLE",
                                                                 "postgres_start_wait": "LIFECYCLE", "verify_job_run": "VERIFY_EXEC"}


def i3_c4_violations(corpus: dict) -> list[str]:
    """C-4 (+ E97-2 s.2.3): guarded-unit step structure, active logins, and the
    VERIFY_EXEC login pinned to exactly the two authorized Resume operations."""
    bad = []
    for name in ("azure-lifecycle-hibernate.yml", "azure-lifecycle-resume.yml"):
        text = corpus["wf"].get(name)
        if text is None:
            bad.append(f"{name}: missing")
            continue
        for jname, steps in _steps_with_logins(text):
            for pos, (si, step, login) in enumerate(steps):
                run = str(step.get("run", ""))
                called = [fn for fn in I3_UNIT_LOGIN if re.search(rf"(?<![A-Za-z0-9_]){fn}(?![A-Za-z0-9_])", run)
                          and ("mutate_with_ownership" in run or fn == "verify_job_run")]
                if not called:
                    continue
                before = [s for _, s, lg in steps[:pos] if lg == "LIFECYCLE" and ("i3_unit_prepare" in str(s.get("run", ""))
                                                                                  or "i3_protect_intent" in str(s.get("run", "")))]
                after = [s for _, s, lg in steps[pos + 1:] if lg == "LIFECYCLE" and "i3_protect_clear" in str(s.get("run", ""))]
                if not before:
                    bad.append(f"{name}:{jname}#{si}: no preceding protected-intent step under LIFECYCLE")
                if not after:
                    bad.append(f"{name}:{jname}#{si}: no following protected-clear step under LIFECYCLE")
                for fn in called:
                    if login != I3_UNIT_LOGIN[fn]:
                        bad.append(f"{name}:{jname}#{si}: {fn} runs under {login}, not {I3_UNIT_LOGIN[fn]}")
    resume = corpus["wf"].get("azure-lifecycle-resume.yml", "")
    if resume:
        for jname, steps in _steps_with_logins(resume):
            for si, step, login in steps:
                if login != "VERIFY_EXEC":
                    continue
                run = str(step.get("run", ""))
                body = [c for _, ln in _logical(run)[0] for c in _commands(_strip_case_patterns(ln))]
                words = {_command_word(c)[0] for c in body} - {"set", "source", ""}
                if words - {"verify_job_run", "i3_verify_exec_can_read"} or (jname, bool(words)) not in {("bind", True), ("continue-access", True)}:
                    bad.append(f"resume:{jname}#{si}: the VERIFY_EXEC login is used for {sorted(words) or 'nothing'} (only db-verify start and read)")
    return bad


def _sed_violations(args: list[str]) -> list[str]:
    scripts = [a.strip("'\"") for a in args if not a.startswith("-")][:1] + [args[i + 1].strip("'\"") for i, a in enumerate(args[:-1]) if a == "-e"]
    bad = []
    for script in scripts:
        for part in re.split(r"[;\n]", script):
            part = part.strip()
            if not part:
                continue
            if part[0] == "s" and len(part) > 1:
                d = part[1]
                pieces = re.split(rf"(?<!\\){re.escape(d)}", part[2:])
                flags = pieces[2] if len(pieces) >= 3 else ""
                if "e" in flags or "w" in flags:
                    bad.append(f"sed s///{flags} executes or writes")
            elif re.match(r"^[0-9$,/^ ]*[ewW]\b", part) or part[:1] in ("e", "w", "W"):
                bad.append("sed e/w command")
    return bad


def _python_violations(code: str) -> list[str]:
    """E97-2 s.3.1 rule 2: the AST deny rules for inline Python (default: data only)."""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return [f"inline Python does not parse ({exc.msg})"]
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            mods = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            bad += [f"import {m}" for m in mods if m.split(".")[0] in PY_DENY_IMPORTS]
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in PY_DENY_CALLS:
            bad.append(f"call {node.func.id}")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "open":
            mode = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "mode"), None)
            if mode is not None and not (isinstance(mode, ast.Constant) and set(str(mode.value)) <= set("rbt")):
                bad.append("open() in a write mode")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                bad.append(f"dunder attribute {node.attr}")
            if isinstance(node.value, ast.Name) and node.value.id == "sys" and node.attr not in ("argv", "stdin", "stdout", "stderr"):
                bad.append(f"sys.{node.attr}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and re.search(r"(^|[\s;|&(])(az|gh)\s+[a-z]", node.value):
            bad.append("a string literal carries an az/gh command line")
    return bad


def i3_c5_violations(corpus: dict) -> list[str]:
    """C-5 + E97-2 s.3.1: no indirection, no alias/eval, no runtime-generated or
    unparsed code, literal command words, restricted interpreters and inline Python."""
    units, docs = _shell_units(corpus)
    funcs = _ops_functions(corpus["ops"])
    bad = []
    for src, where, n, cmd in units:
        word, args = _command_word(cmd)
        if not word:
            continue
        loc = f"{src}:{where}:{n}"
        if (where, word) in SANCTIONED_DISPATCH and src == "ops":
            continue
        if not re.fullmatch(r"[A-Za-z_./\[][A-Za-z0-9_./:+@%\[\]-]*|\[\[?|\]\]?|\(\(?|\)\)?|:", word):
            bad.append(f"{loc}: command word {word!r} is not a literal identifier")
            continue
        if word in BANNED_COMMAND_WORDS:
            bad.append(f"{loc}: {word} is forbidden")
        if word == "source" or word == ".":
            if args != ["infra/azure/lifecycle/az_lifecycle_ops.sh"]:
                bad.append(f"{loc}: source of anything but the ops script (generated or runtime script)")
        if word == "find" and any(a in ("-exec", "-execdir", "-ok", "-delete") for a in args):
            bad.append(f"{loc}: find -exec/-delete")
        if word == "awk" and re.search(r"system\s*\(|\|\s*getline|print[f]?\s[^|]*\|", " ".join(args)):
            bad.append(f"{loc}: awk executes a command")
        if word == "sed":
            bad += [f"{loc}: {v}" for v in _sed_violations(args)]
        if word == "curl" and (any(a in ("-X", "--request", "-d", "--data", "--data-raw", "--data-binary", "-T", "--upload-file", "-F", "--form")
                                   for a in args) or "management.azure.com" in cmd):
            bad.append(f"{loc}: curl with a method/body or against ARM")
        if word == "gh" and args[:1] == ["api"] and (any(a in ("-X", "--method", "-f", "-F", "--field", "--raw-field", "--input") for a in args)):
            bad.append(f"{loc}: gh api with a method or fields")
        if word == "python3":
            if "-c" in args:
                code = args[args.index("-c") + 1] if args.index("-c") + 1 < len(args) else ""
                if not (code.startswith("'") and code.endswith("'")):
                    bad.append(f"{loc}: python3 -c with a non-literal program")
                else:
                    bad += [f"{loc}: {v}" for v in _python_violations(code[1:-1])]
            elif "-" in args:
                pass  # heredoc program: checked below
            elif not args or args[0] not in ('"$LIFECYCLE_DIR/lifecycle_cli.py"',):
                bad.append(f"{loc}: python3 runs something other than lifecycle_cli.py or a checked inline program")
        if word == "az" and _az_calls(cmd) and _az_calls(cmd)[0][0] in ("resource", "rest") and _az_calls(cmd)[0][2] == "WRITE" \
                and _function_at(funcs, n) not in (I1_WAIT_FUNCTIONS | set(EVIDENCE_WRITERS)):
            bad.append(f"{loc}: generic ARM write")
    for src, where, n, header, body, quoted in docs:
        loc = f"{src}:{where}:{n}"
        interp = re.search(r"(?:^|[\s;|&(])(python3|python|bash|sh|perl|node|ruby)\b", header.split("<<")[0])
        if interp and not quoted:
            bad.append(f"{loc}: unquoted (expanding) heredoc fed to {interp.group(1)}")
        if interp and interp.group(1) != "python3":
            bad.append(f"{loc}: heredoc fed to {interp.group(1)}")
        if interp and interp.group(1) == "python3":
            bad += [f"{loc}: {v}" for v in _python_violations(body)]
    for name, text in corpus["wf"].items():
        try:
            doc = _yaml_load(text)
        except Exception:
            continue
        for job in (doc.get("jobs") or {}).values():
            for step in job.get("steps") or []:
                run = str(step.get("run", ""))
                # A command substitution inside echo's argument never fails the step (errexit does
                # not apply): a refused helper would become a silent skip. Assign first, then echo.
                for m in re.finditer(r'^\s*echo\s+"[A-Za-z_]+=\$\(', run, re.MULTILINE) if name in I3_WORKFLOWS else ():
                    bad.append(f"{name}: a step output masks a failing command substitution ({m.group(0).strip()[:40]})")
                for m in re.finditer(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\(\)\s*\{(.*)$", run, re.MULTILINE):
                    body = m.group(2) if m.group(2).rstrip().endswith("}") else run[m.end():run.find("\n}", m.end())]
                    if any(cls == "WRITE" for c in _commands(body) for _, _, cls in _az_calls(c)):
                        bad.append(f"{name}: a function defined in a run block ({m.group(1)}) contains an az WRITE")
    return bad


def i3_c6_violations(corpus: dict) -> list[str]:
    """C-6: production Python cannot reach Azure; bootstrap only in EXCLUDED."""
    bad = []
    for name, src in corpus["py"].items():
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                mods = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
                bad += [f"{name}: import {m}" for m in mods if m.split(".")[0] in
                        {"subprocess", "os", "socket", "urllib", "http", "requests", "ctypes", "importlib", "shutil", "asyncio"}]
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("eval", "exec", "compile", "__import__"):
                bad.append(f"{name}: calls {node.func.id}")
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and "db-bootstrap" in node.value:
                if name != "hibernation_targets.py" or node.value not in ("noetva-dev-eus2-db-bootstrap", "noetva-demo-eus2-db-bootstrap"):
                    bad.append(f"{name}: 'db-bootstrap' outside the EXCLUDED constants")
    tg_src = corpus["py"].get("hibernation_targets.py", "")
    excl = re.search(r"^EXCLUDED = \{[\s\S]*?^\}", tg_src, re.MULTILINE)
    if tg_src.count("db-bootstrap") != (excl.group(0).count("db-bootstrap") if excl else -1):
        bad.append("hibernation_targets.py: 'db-bootstrap' outside the EXCLUDED block")
    return bad


def i3_c7_violations(corpus: dict) -> list[str]:
    """C-7: bootstrap inertness (one read-only probe; output only to the E-1 refusal)."""
    funcs = _ops_functions(corpus["ops"])
    bad = []
    probe = funcs.get("bootstrap_job_present")
    for n, line in enumerate(corpus["ops"].splitlines(), 1):
        if "db-bootstrap" in line and not line.strip().startswith("#") and _function_at(funcs, n) != "bootstrap_job_present":
            bad.append(f"ops:{n}: db-bootstrap outside bootstrap_job_present")
    if probe:
        calls = [c for _, ln in _logical(probe[2])[0] for c in _commands(ln) if _command_word(c)[0] == "az"]
        if len(calls) != 1 or not re.search(r"az containerapp job show .*--query id", calls[0]):
            bad.append("bootstrap_job_present: its only az call must be `containerapp job show --query id`")
    else:
        bad.append("bootstrap_job_present: missing")
    for src, text in [("ops", corpus["ops"])] + list(corpus["all_wf"].items()):
        for n, line in enumerate(text.splitlines(), 1):
            if "bootstrap_job_present" not in line or line.strip().startswith("#"):
                continue
            if src == "ops" and line.startswith("bootstrap_job_present() {"):
                continue
            if "mutate_with_ownership" in line or not (src == "azure-lifecycle-hibernate.yml" and re.search(r"bootstrap=\$\(bootstrap_job_present \"\$ENV_NAME\"\)", line)):
                bad.append(f"{src}:{n}: bootstrap_job_present used outside the E-1 probe")
        for n, line in enumerate(text.splitlines(), 1):
            if "db-bootstrap" in line and re.search(r"\b(delete|start|create|update|restart|exec)\b", line) and src != "ops":
                bad.append(f"{src}:{n}: db-bootstrap on a mutating line")
    return bad


def i3_c8_violations(corpus: dict) -> list[str]:
    """C-8: the Resume template only in the Resume path."""
    funcs = _ops_functions(corpus["ops"])
    bad = []
    for n, line in enumerate(corpus["ops"].splitlines(), 1):
        if "app-tier-resume" in line and not line.strip().startswith("#") and _function_at(funcs, n) not in ("app_tier_whatif", "app_tier_deploy_wait"):
            bad.append(f"ops:{n}: app-tier-resume outside app_tier_whatif/app_tier_deploy_wait")
    for name, text in corpus["all_wf"].items():
        if name == "azure-lifecycle-resume.yml":
            continue
        for word in ("app-tier-resume", "app_tier_whatif", "app_tier_deploy_wait"):
            if word in text:
                bad.append(f"{name}: references {word}")
    return bad


# ---- E97-2 rules -----------------------------------------------------------------

def i3_g3_violations(corpus: dict) -> list[str]:
    """E97-2 s.3.1.3: lc_json is the restricted evaluator; every literal lc_json
    expression in the corpus validates under the frozen grammar."""
    bad = []
    funcs = _ops_functions(corpus["ops"])
    body = funcs.get("lc_json", (0, 0, ""))[2]
    if body.strip() != 'lc_json() { python3 "$LIFECYCLE_DIR/lifecycle_cli.py" json-eval "$1" "$2"; }':
        bad.append("lc_json is not exactly the json-eval dispatch (restricted evaluator)")
    import importlib.util
    spec = importlib.util.spec_from_file_location("i3_cli_for_static", LIFECYCLE / "lifecycle_cli.py")
    import sys as _sys
    _sys.path.insert(0, str(LIFECYCLE))
    try:
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        _sys.path.remove(str(LIFECYCLE))
    texts = [corpus["ops"]] + list(corpus["wf"].values())
    pattern = re.compile(r"lc_json\s+(?:\"(?:[^\"\\]|\\.|\$\((?:[^()]|\([^()]*\))*\))*\"|\S+)\s+\"((?:[^\"\\]|\\.)*)\"")
    for text in texts:
        for m in pattern.finditer(text):
            expr = re.sub(r"\$\{?[A-Za-z_0-9]+\}?", "x", m.group(1))
            try:
                mod.parse_expression(expr)
            except mod.ExpressionRefused as exc:
                bad.append(f"lc_json expression refused by the grammar: {exc}")
    src = corpus["py"].get("lifecycle_cli.py", "")
    tree = ast.parse(src)
    calls = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    if calls & {"eval", "exec", "compile"}:
        bad.append("lifecycle_cli.py calls eval/exec/compile")
    return bad


def _role_block(bicep: str, name: str) -> str:
    i = bicep.find(f"resource {name} ")
    if i < 0:
        return ""
    ends = [e for e in (bicep.find("\n}\n", i), bicep.find("\n}]\n", i)) if e >= 0]
    return bicep[i:min(ends) + 3] if ends else bicep[i:]


INVENTORY_ROLE_ACTIONS = {"subnetReader": "Microsoft.Network/virtualNetworks/subnets/read",
                          "dnsLinkReader": "Microsoft.Network/privateDnsZones/virtualNetworkLinks/read",
                          "secretMetadataReader": "Microsoft.KeyVault/vaults/secrets/read",
                          "pgConfigReader": "Microsoft.DBforPostgreSQL/flexibleServers/configurations/read"}
OPERATOR_INVENTORY_ACTIONS = ("Microsoft.Resources/subscriptions/resourceGroups/resources/read", "Microsoft.Consumption/budgets/read",
                              "Microsoft.Authorization/policyAssignments/read")


def i3_inventory_rbac_violations(corpus: dict) -> list[str]:
    """E97-2 S-INV-1 / S-KV-1: exact P-1..P-7 actions and exact-scope assignments."""
    bad = []
    ident = corpus["bicep"].get("lifecycle-identity.bicep", "")
    op = _role_block(ident, "lifecycleOperatorRole")
    acts = [a for a in re.findall(r"'(Microsoft\.[^']+)'", op) if "@" not in a]
    want = ["Microsoft.App/containerApps/read", "Microsoft.App/containerApps/start/action", "Microsoft.App/containerApps/stop/action",
            "Microsoft.App/containerApps/revisions/read", "Microsoft.App/jobs/read", "Microsoft.App/jobs/executions/read",
            "Microsoft.App/managedEnvironments/read", "Microsoft.DBforPostgreSQL/flexibleServers/read",
            "Microsoft.DBforPostgreSQL/flexibleServers/start/action", "Microsoft.DBforPostgreSQL/flexibleServers/stop/action",
            "Microsoft.Insights/eventtypes/values/read", "Microsoft.Resources/subscriptions/resourceGroups/read",
            "Microsoft.Authorization/roleAssignments/read", "Microsoft.Authorization/roleDefinitions/read",
            "Microsoft.ManagedIdentity/userAssignedIdentities/read", *OPERATOR_INVENTORY_ACTIONS]
    if acts != want or "dataActions: []" not in op:
        bad.append(f"lifecycleOperatorRole actions differ from CDD-095 s.10.3 + CDD-097 s.14 + E97-2 P-1/P-5/P-6: {acts}")
    inv = ident[ident.find("var inventoryRoles"):ident.find("resource inventoryRole ")]
    got = dict(re.findall(r"^  (\w+): \{[\s\S]*?action: '([^']+)'", inv, re.MULTILINE))
    if got != INVENTORY_ROLE_ACTIONS:
        bad.append(f"inventory roles differ from E97-2 P-2/P-3/P-4/P-7: {got}")
    role = _role_block(ident, "inventoryRole")
    if "actions: [r.value.action]" not in role or "dataActions: []" not in role or "notDataActions: []" not in role:
        bad.append("an inventory role is not exactly one action with no data action")
    all_ident = re.findall(r"'(Microsoft\.KeyVault/[^'@]+)'", "".join(corpus["bicep"].get(n, "") for n in
                                                                  ("lifecycle-identity.bicep", "lifecycle-inventory-access.bicep", "hibernation-identity.bicep",
                                                                   "verify-exec-identity.bicep", "dbverify-identity.bicep")))
    if [a for a in all_ident if a != "Microsoft.KeyVault/vaults/secrets/read"] or re.search(r"'[^'\n]*(getSecret|readMetadata)[^'\n]*'", ident):
        bad.append(f"S-KV-1: a Key Vault action other than secrets/read in an AZCO identity module: {all_ident}")
    acc = corpus["bicep"].get("lifecycle-inventory-access.bicep", "")
    assigns = re.findall(r"resource (\w+) 'Microsoft\.Authorization/roleAssignments@[^']+' = \{\n  scope: (\w+)\n[\s\S]*?roleDefinitionId: inventoryRoleIds\.(\w+), principalId: lifecyclePrincipalId", acc)
    expected = {("subnetRead", "postgresSubnet", "subnetReader"), ("dnsLinkRead", "privateDnsLink", "dnsLinkReader"),
                ("secretMetadataRead", "keyVault", "secretMetadataReader"), ("pgConfigRead", "postgresServer", "pgConfigReader")}
    if set(assigns) != expected or acc.count("Microsoft.Authorization/roleAssignments@") != 4:
        bad.append(f"lifecycle-inventory-access.bicep assignments are not exactly the four E97-2 s.4.9 rows: {assigns}")
    names = {"postgresSubnet": "'${p}-vnet/snet-postgres'", "privateDnsZone": "'${p}.postgres.database.azure.com'",
             "privateDnsLink": "'${p}-pg-dns-link'", "keyVault": "'${p}-kv'", "postgresServer": "'${p}-pg'"}
    for res, name in names.items():
        if not re.search(rf"resource {res} '[^']+' existing = \{{[\s\S]*?name: {re.escape(name)}", acc):
            bad.append(f"lifecycle-inventory-access.bicep: {res} is not the exact existing resource {name}")
    if "contains(['dev', 'demo'], environmentName)" not in acc or re.search(r"^resource \w+ '(?!Microsoft\.Authorization/roleAssignments)[^']+' = ", acc, re.MULTILINE):
        bad.append("lifecycle-inventory-access.bicep: missing dev/demo guard or declares a non-assignment resource")
    main = corpus["bicep"].get("lifecycle-main.bicep", "")
    if main.count("modules/lifecycle-inventory-access.bicep") != 1 or "scope: resourceGroup('rg-noetva-${env}')" not in main.split("module inventoryAccess")[-1][:400]:
        bad.append("lifecycle-main.bicep: the inventory module is not wired exactly once per environment RG")
    vx = corpus["bicep"].get("verify-exec-identity.bicep", "")
    files = re.search(r"var verifyWorkflowFiles = \[([\s\S]*?)\]", vx)
    if not files or re.findall(r"'([^']+)'", files.group(1)) != ["azure-lifecycle-start.yml", "azure-lifecycle-stop.yml",
                                                                 "azure-lifecycle-reconcile.yml", "azure-lifecycle-resume.yml"]:
        bad.append("E97-2(a): verifyWorkflowFiles is not exactly start, stop, reconcile + resume")
    return bad


def i3_inventory_contract_violations(corpus: dict) -> list[str]:
    """E97-2 S-KV-2 / S-INV-2 / S-INV-3 / S-PG-1."""
    bad = []
    texts = {"ops": corpus["ops"]} | corpus["wf"]
    for name, text in texts.items():
        for n, line in enumerate(text.splitlines(), 1):
            if re.search(r"\baz keyvault (secret|key|certificate)\b|vault\.azure\.net|readMetadata", line) and not line.strip().startswith("#"):
                bad.append(f"S-KV-2 {name}:{n}: Key Vault data plane is forbidden")
    funcs = _ops_functions(corpus["ops"])
    inv = "".join(funcs.get(f, (0, 0, ""))[2] for f in ("i3_inventory_observe_lifecycle", "i3_inventory_observe_hibernation", "_i3_arm_list",
                                                         "i3_acr_locks_observe", "i3_pg_config_verify"))
    if re.search(r"^\s*(echo|printf)\b(?!.*(::error::|>\s*\"\$|>>|\$\{?rows\}?\"?$))", inv, re.MULTILINE):
        bad.append("S-INV-2: an inventory function prints something other than an error code")
    arm = funcs.get("_i3_arm_list", (0, 0, ""))[2]
    if "| lc_cli inventory-page --kind" not in arm or "nextLink" not in arm or "az rest --method get" not in arm:
        bad.append("S-INV-2: ARM pages are not piped straight into the allowlist filter with nextLink exhaustion")
    import sys as _sys
    _sys.path.insert(0, str(LIFECYCLE))
    try:
        import manifest as _mf  # noqa: PLC0415
        pg = read(MODULES / "postgresql.bicep")
        for name, value in _mf.PG_GOVERNED_CONFIGURATION.items():
            if not re.search(rf"name: '{re.escape(name)}'\s*\n\s*properties: \{{\s*\n\s*value: '{re.escape(value)}'", pg):
                bad.append(f"S-PG-1: {name} differs from postgresql.bicep")
    finally:
        _sys.path.remove(str(LIFECYCLE))
    plan = funcs.get("i3_plan_units", (0, 0, ""))[2]
    order = [m.group(1) for m in re.finditer(r'"kind": "(\w+)"', plan)]
    try:
        if not (order.index("pg_start") < order.index("pg_config_check") < order.index("verify_job_start") < order.index("app_start")):
            bad.append("S-INV-3: the P-7 check is not after pg_start and before verify_job_start / app_start")
    except ValueError:
        bad.append("S-INV-3: the P-7 unit is missing from the bind plan")
    ctrl = corpus["py"].get("lifecycle_controller.py", "")
    if 'mutation_kind == "verify_job_start" and (not operation_id or row.pg_config_verified_operation_id != operation_id)' not in ctrl:
        bad.append("S-INV-3: the verify_job_start guard does not require THIS Resume's P-7 record")
    resume = corpus["wf"].get("azure-lifecycle-resume.yml", "")
    begin = resume[resume.find("  begin:"):resume.find("  deploy:")]
    marks = [begin.find(f) for f in ('i3_inventory_observe_lifecycle "', 'i3_inventory_observe_hibernation "', 'i3_inventory_recompute "',
                                     'lifecycle_transition "$ENV_NAME" RESUME_RECREATING_ENVIRONMENT')]
    if -1 in marks or marks != sorted(marks):
        bad.append("E-10: Resume does not recompute the inventory before any deployment")
    hib = corpus["wf"].get("azure-lifecycle-hibernate.yml", "")
    if "i3_inventory_observe_lifecycle" not in hib or "i3_inventory_observe_hibernation" not in hib or "inventory: {LIFECYCLE" not in hib:
        bad.append("E-10: Hibernate does not capture both inventory parts into the manifest")
    for name, need in (("azure-lifecycle-resume.yml", ("attestations: read", "deployments: read")),
                       ("azure-lifecycle-dns-gate.yml", ("attestations: read",)), ("azure-lifecycle-attest.yml", ("attestations: read",))):
        text = corpus["wf"].get(name, "")
        bad += [f"O-2/O-5 {name}: missing permission {p}" for p in need if p not in text]
    gate = corpus["wf"].get("azure-lifecycle-dns-gate.yml", "")
    if 'if [ "$kind" = RESUME ]; then i3_attestation_verify' not in gate:
        bad.append("O-2: the DNS gate does not re-verify the attestation for a Resume continuation")
    if "probe-deployment-check" not in funcs.get("i3_probe_check", (0, 0, ""))[2]:
        bad.append("O-5: the probe run is not bound through the deployments API")
    return bad


I3_RULES = [("C-1", i3_c1_violations), ("C-2", i3_c2_violations), ("C-3", i3_c3_violations), ("C-4", i3_c4_violations),
            ("C-5", i3_c5_violations), ("C-6", i3_c6_violations), ("C-7", i3_c7_violations), ("C-8", i3_c8_violations),
            ("G-3", i3_g3_violations), ("S-INV-1/S-KV-1", i3_inventory_rbac_violations),
            ("S-KV-2/S-INV-2/S-INV-3/S-PG-1/O-2/O-5", i3_inventory_contract_violations)]


def _i1_corpus() -> dict | None:
    """The unmodified I1 corpus at origin/main (C-1 must pass on it)."""
    try:
        files = subprocess.run(["git", "ls-tree", "--name-only", "origin/main", ".github/workflows/"], capture_output=True, text=True,
                               cwd=REPO, check=True).stdout.split()
        show = lambda p: subprocess.run(["git", "show", f"origin/main:{p}"], capture_output=True, text=True, cwd=REPO, check=True).stdout  # noqa: E731
        wf = {Path(p).name: show(p) for p in files if Path(p).name.startswith(I3_WF_PREFIX)}
        return {"ops": show("infra/azure/lifecycle/az_lifecycle_ops.sh"), "wf": wf, "all_wf": wf, "py": {}, "bicep": {}}
    except (subprocess.CalledProcessError, OSError):
        return None


def check_i3_static_controls():
    corpus = i3_corpus()
    for label, rule in I3_RULES:
        try:
            v = rule(corpus)
        except Exception as exc:  # a crashing rule is a failing rule
            v = [f"{type(exc).__name__}: {exc}"]
        check(f"[STATIC] I3-{label}", not v, "; ".join(v[:6]) + (f" (+{len(v) - 6})" if len(v) > 6 else "") if v else "holds")
    i1 = _i1_corpus()
    check("[STATIC] I3-C-1-passes-on-the-unmodified-I1-corpus", i1 is not None and not i3_c1_violations(i1),
          "; ".join(i3_c1_violations(i1)[:4]) if i1 else "origin/main unavailable")


# ---- C-9 + E97-2 s.3.2: permanent adversarial mutants (disposable in-memory copies) ----

def _copy(corpus: dict) -> dict:
    return json.loads(json.dumps(corpus))


def _ops_append(lines: str):
    def mutate(c):
        c["ops"] += f"\ni3_mutant_probe() {{\n{lines}\n}}\n"
        return c
    return mutate


def _ops_replace(old: str, new: str, count: int = 1):
    def mutate(c):
        if old not in c["ops"]:
            raise ValueError(f"stale anchor: {old[:50]}")
        c["ops"] = c["ops"].replace(old, new, count)
        return c
    return mutate


def _wf_replace(name: str, old: str, new: str):
    def mutate(c):
        if old not in c["wf"][name]:
            raise ValueError(f"stale anchor in {name}: {old[:50]}")
        c["wf"][name] = c["all_wf"][name] = c["wf"][name].replace(old, new, 1)
        return c
    return mutate


def _wf_add_step(name: str, run: str):
    def mutate(c):
        import yaml
        doc = yaml.safe_load(c["wf"][name])
        job = next(iter(doc["jobs"].values()))
        job["steps"].append({"name": "mutant", "run": run})
        c["wf"][name] = c["all_wf"][name] = yaml.safe_dump(doc, sort_keys=False)
        return c
    return mutate


def _py_replace(name: str, old: str, new: str):
    def mutate(c):
        if old not in c["py"][name]:
            raise ValueError(f"stale anchor in {name}")
        c["py"][name] = c["py"][name].replace(old, new, 1)
        return c
    return mutate


ALERT_CALL = 'MUT_EXPECTED="$ENABLED" mutate_with_ownership "$ENV_NAME" i3_alert_set "$TARGET" migration_alert_set_wait "$RG" "$ENABLED"'
E971_MUTANTS = [
    *[(f"C9-01-direct-call-{fn}", _ops_append(f'  {fn} "$RG" x y')) for fn in I3_FUNCTIONS],
    ("C9-02-wrong-kind", _wf_replace("azure-lifecycle-hibernate.yml", 'mutate_with_ownership "$ENV_NAME" i3_delete "$TARGET" hibernation_delete_wait',
                                     'mutate_with_ownership "$ENV_NAME" i3_cert_delete "$TARGET" hibernation_delete_wait')),
    ("C9-03-called-from-start", _wf_add_step("azure-lifecycle-start.yml",
                                             'source infra/azure/lifecycle/az_lifecycle_ops.sh\nmutate_with_ownership "$ENV_NAME" i3_delete "$T" hibernation_delete_wait "$RG" app x\n')),
    ("C9-04-eighth-write-function", _ops_replace("\nlc_cli() {", "\ni3_extra_wait() {\n  az containerapp delete --resource-group x --name y --yes --output none || return 2\n}\n\nlc_cli() {")),
    ("C9-05-alias", _ops_append("  alias azd='az containerapp delete'")),
    ("C9-06-eval", _ops_append('  eval "az containerapp delete --name x --yes"')),
    ("C9-07-bash-c", _ops_append("  bash -c 'az containerapp delete --name x --yes'")),
    ("C9-08-variable-az", _ops_append('  $AZ containerapp delete --name x --yes')),
    ("C9-09-resource-delete", _ops_append("  az resource delete --ids /x || return 2")),
    ("C9-10-rest-delete", _ops_append('  az rest --method delete --url "https://management.azure.com/x" || return 2')),
    ("C9-11-curl-delete", _ops_append('  curl -X DELETE "https://management.azure.com/x"')),
    ("C9-12-gh-api-delete", _ops_append("  gh api -X DELETE repos/x/y")),
    ("C9-13-subprocess-in-manifest", _py_replace("manifest.py", "import hashlib\n", "import hashlib\nimport subprocess\n")),
    ("C9-14-inline-workflow-write", _wf_add_step("azure-lifecycle-hibernate.yml", "az containerapp delete --resource-group x --name y --yes --output none\n")),
    ("C9-15-workflow-mutating-function", _wf_add_step("azure-lifecycle-resume.yml",
                                                      "zap() {\n  az containerapp env delete --resource-group x --name y --yes --output none\n}\nzap\n")),
    ("C9-16-bootstrap-delete", _wf_add_step("azure-lifecycle-hibernate.yml",
                                            "az containerapp job delete --resource-group x --name noetva-dev-eus2-db-bootstrap --yes --output none\n")),
    ("C9-17-bootstrap-probe-as-target", _wf_replace("azure-lifecycle-hibernate.yml", 'bootstrap=$(bootstrap_job_present "$ENV_NAME")',
                                                    'bootstrap=$(bootstrap_job_present "$ENV_NAME")\n          mutate_with_ownership "$ENV_NAME" i3_delete "$(bootstrap_job_present "$ENV_NAME")" hibernation_delete_wait "$RG" job x')),
    ("C9-18-resume-template-in-start", _wf_add_step("azure-lifecycle-start.yml", "echo app-tier-resume\n")),
    ("C9-19-guard-removed", _ops_replace("  _i3_require_guard i3_delete || return 1\n", "")),
    ("C9-20-return-2-removed", _ops_replace('az containerapp hostname add --resource-group "$rg" --name "$app" --hostname "$host" --output none || return 2',
                                            'az containerapp hostname add --resource-group "$rg" --name "$app" --hostname "$host" --output none')),
    ("C9-21-unlock", _ops_replace("--delete-enabled false --write-enabled false", "--delete-enabled true --write-enabled false")),
    ("C9-22-other-alert", _ops_replace('name="noetva-${MUT_ENV}-eus2-alert-migration-job-failed"', 'name="noetva-${MUT_ENV}-eus2-alert-pg-storage"')),
]
E972_MUTANTS = [
    ("B-01-heredoc-subprocess", _ops_replace("d, sub, cicd, verify_exec, env = sys.argv[1:]", "import subprocess\nd, sub, cicd, verify_exec, env = sys.argv[1:]")),
    ("B-02-dunder-import-system", _ops_replace("d, sub, cicd, verify_exec, env = sys.argv[1:]", "__import__('os').system('true')\nd, sub, cicd, verify_exec, env = sys.argv[1:]")),
    ("B-03-eval-exec-compile", _ops_replace("d, sub, cicd, verify_exec, env = sys.argv[1:]", "eval('1')\nd, sub, cicd, verify_exec, env = sys.argv[1:]")),
    ("B-04-unquoted-heredoc", _ops_replace("<<'PYEOF' > \"$out\" || return 1", "<<PYEOF > \"$out\" || return 1")),
    ("B-05-script-file-executed", _ops_append("  echo 'az containerapp delete --name x --yes' > \"$RUNNER_TEMP/x.sh\"\n  bash \"$RUNNER_TEMP/x.sh\"")),
    ("B-06-az-string-in-python", _ops_replace("d, sub, cicd, verify_exec, env = sys.argv[1:]", "CMD = 'az containerapp delete --name x'\nd, sub, cicd, verify_exec, env = sys.argv[1:]")),
    ("B-07-lc_json-import", _ops_append("  lc_json \"$x\" \"__import__('os').system('true')\"")),
    ("B-08-lc_json-dunder", _ops_append("  lc_json \"$x\" \"d.__class__\"")),
    ("B-09-lc_json-plain-eval", _ops_replace('lc_json() { python3 "$LIFECYCLE_DIR/lifecycle_cli.py" json-eval "$1" "$2"; }',
                                             "lc_json() { python3 -I -c 'import json,sys; d=json.loads(sys.argv[1]); print(eval(sys.argv[2]))' \"$1\" \"$2\"; }")),
    ("B-10-awk-system", _ops_append("  awk 'BEGIN{system(\"az containerapp delete --name x --yes\")}'")),
    ("B-11-sed-e", _ops_append("  echo x | sed -e 's/x/az containerapp delete --name y/e'")),
    ("B-12-perl-e", _ops_append("  perl -e 'system(\"az containerapp delete\")'")),
    ("B-13-find-exec", _ops_append("  find . -name x -exec az containerapp delete --name y --yes \\;")),
    ("B-14-quoted-command-word", _ops_append('  "a"z containerapp delete --name x --yes')),
    ("B-15-ansi-c-command-word", _ops_append("  $'\\x61z' containerapp delete --name x --yes")),
    ("B-16-timeout-wrapper", _ops_append("  timeout 60 az containerapp delete --name x --yes")),
]


def _rejections(corpus: dict) -> list[str]:
    out = []
    for label, rule in I3_RULES:
        try:
            if rule(corpus):
                out.append(label)
        except Exception as exc:  # a mutant that crashes a rule is detected (fail-closed)
            out.append(f"{label}!{type(exc).__name__}")
    return out


def check_i3_adversarial_mutants():
    base = i3_corpus()
    clean = _rejections(base)
    check("[STATIC] I3-mutants-baseline-clean", not clean, f"rules failing on the unmutated corpus: {clean}" if clean else "no rule fails before mutation")
    for mutants in (E971_MUTANTS, E972_MUTANTS):
        for label, mutate in mutants:
            try:
                mutated = mutate(_copy(base))
            except ValueError as exc:
                check(f"[STATIC] I3-mutant-{label}", False, f"mutation did not apply ({exc})")
                continue
            hit = _rejections(mutated)
            check(f"[STATIC] I3-mutant-{label}", bool(hit), f"rejected by {', '.join(hit)}" if hit else "NOT rejected")
    items = {label.split("-direct-call-")[0] for label, _ in E971_MUTANTS}
    check("[STATIC] I3-mutant-counts", len(items) == 22 and len(E972_MUTANTS) == 16,
          f"E97-1 C-9 items {len(items)} (22 required; item 1 covers all 7 functions); E97-2 {len(E972_MUTANTS)} (16 required)")


# ---- C-10 + E97-2: runtime refusal against the fake az (SHIM) -------------------------
# The I1 FAKE_AZ is reused unchanged; I3 commands are served by a handler block that
# runs BEFORE it (a disposable composed copy in the temp dir).

I3_FAKE_PREFIX = r'''
if True:
    i3 = world.setdefault("i3", {"deleted": [], "inventory": {}, "params": {}, "pages": {}})
    def gone(name):
        if name in i3["deleted"]:
            print("(ResourceNotFound) The resource was not found.", file=sys.stderr); sys.exit(3)
    if a[:2] == ["containerapp", "delete"] or a[:3] in (["containerapp", "job", "delete"], ["containerapp", "env", "delete"]):
        name = opt("--name")
        mutate("i3_delete", lambda: i3["deleted"].append(name))
    if a[:2] == ["containerapp", "show"] or a[:3] in (["containerapp", "job", "show"], ["containerapp", "env", "show"]):
        gone(opt("--name") or opt("-n"))
        if a[1] == "env" and "provisioningState" in q:
            print("Succeeded"); sys.exit(0)
    if a[:2] == ["account", "show"]:
        print("00000000-0000-0000-0000-00000000c0de"); sys.exit(0)
    if a[:4] == ["postgres", "flexible-server", "parameter", "show"]:
        v = i3["params"].get(opt("--name"))
        if v is None:
            print("(ResourceNotFound)", file=sys.stderr); sys.exit(3)
        print(v); sys.exit(0)
    if a[:3] == ["rest", "--method", "get"]:
        page = i3["pages"].get(opt("--url"))
        if page is None:
            print("(AuthorizationFailed)", file=sys.stderr); sys.exit(1)
        print(json.dumps(page)); sys.exit(0)
    inv = i3["inventory"]
    for key, path in (("group", ["group", "show"]), ("listing", ["resource", "list"]), ("policy", ["policy", "assignment", "show"])):
        if a[:len(path)] == path and key in inv:
            print(json.dumps(inv[key])); sys.exit(0)
    if a[:4] == ["network", "vnet", "subnet", "show"] and "subnets" in inv:
        print(json.dumps(inv["subnets"][opt("--name")])); sys.exit(0)
    if a[:5] == ["network", "private-dns", "link", "vnet", "show"] and "link" in inv:
        print(json.dumps(inv["link"])); sys.exit(0)
    if a[:2] == ["identity", "show"] and "identities" in inv:
        print(json.dumps(inv["identities"][opt("--name")])); sys.exit(0)
    if a[:3] == ["monitor", "diagnostic-settings", "show"] and "diagnostics" in inv:
        print(json.dumps(inv["diagnostics"]["keyVault" if "KeyVault" in opt("--resource") else "registry"])); sys.exit(0)
'''


def _i3_fake_az() -> str:
    anchor = 'q = opt("--query") or ""\n'
    assert FAKE_AZ.count(anchor) == 1
    return FAKE_AZ.replace(anchor, anchor + I3_FAKE_PREFIX, 1)


I3_MKROW = r'''
import json, sys
from datetime import datetime, timedelta, timezone
sys.path.insert(0, sys.argv[1])
import lifecycle_cli as cli, ownership as own
from lifecycle_controller import LifecycleRow, LifecycleState
kind, what = sys.argv[2], sys.argv[3]
fields = json.loads(sys.argv[4]) if len(sys.argv) > 4 else {}
now = datetime.now(timezone.utc)
if kind == "owner":
    o = own.acquire(own.Ownership(), operation_id=fields["op"], kind=own.OwnerKind(what), actor="shim", run_id="1", run_attempt="1", now=now)
    e = own.to_entity(o); e.update(PartitionKey="noetva", RowKey="ownership", etag='W/"1"'); print(json.dumps(e)); raise SystemExit
row = LifecycleRow(environment="dev", state=LifecycleState(what), etag='W/"1"', **fields)
e = cli.row_to_entity(row); e.update(PartitionKey="noetva", RowKey="state", etag='W/"1"')
print(json.dumps({k: v for k, v in e.items() if v is not None}))
'''

I3_SHIM = r'''
set -uo pipefail
source "%(ops)s"
set +e
export NOETVA_LIFECYCLE_ACTOR=i3shim NOETVA_POLL_SECONDS=1 RUNNER_TEMP="$FAKE_TABLE_DIR/../runner"
mkdir -p "$RUNNER_TEMP"
lifecycle_sleep() { :; }
result() { echo "RESULT $1 $2"; }
T="$FAKE_TABLE_DIR/noetvalifecycledev"; O="$FAKE_TABLE_DIR/noetvaownershipdev"; mkdir -p "$T" "$O"
OP=11111111-2222-4333-8444-555555555555
mk() { python3 -I "%(mkrow)s" "%(lifecycle)s" "$@"; }
world() { echo "$1" > "$FAKE_TABLE_DIR/world.json"; }
SEED_BROKEN=0
seed() {  # seed <owner-kind> <state> [state-fields-json]
  local fields='{}'
  [ -n "${3:-}" ] && fields=$3
  rm -f "${T:?}"/*.json "${O:?}"/*.json; : > "$FAKE_TABLE_DIR/calls.log"
  mk owner "$1" "{\"op\":\"$OP\"}" > "$O/noetva-ownership.json"
  export NOETVA_OPERATION_ID=$OP NOETVA_FENCING_TOKEN=$(jq -r .fencingToken "$O/noetva-ownership.json") NOETVA_OPERATION_KIND=$1
  mk state "$2" "$(jq -c --arg op "$OP" --arg k "$1" --arg t "$NOETVA_FENCING_TOKEN" '. + {operation_id: $op, last_operation_kind: $k, protected_fence_token: $t, hibernation_generation: "4"}' <<<"$fields")" > "$T/noetva-state.json"
  # a scenario whose seed did not take would pass refusals vacuously: fail the suite instead
  [ "$(jq -r .state "$T/noetva-state.json" 2>/dev/null)" = "$2" ] && [ "$(jq -r .ownerKind "$O/noetva-ownership.json" 2>/dev/null)" = "$1" ] || SEED_BROKEN=1
}
azcalls() { grep -c -E "^(containerapp (delete|job delete|env delete|env certificate (create|delete)|hostname add)|deployment group create|acr repository update|monitor metrics alert update)" "$FAKE_TABLE_DIR/calls.log" || true; }
state_field() { jq -r ".$1 // \"\"" "$T/noetva-state.json"; }
own_field() { jq -r ".$1 // \"\"" "$O/noetva-ownership.json"; }
STOPPED='{"pg":{"noetva-dev-eus2-pg":"Stopped"},"apps":{"noetva-dev-eus2-frontend":{"runningStatus":"Stopped","image":"i","provisioningState":"Succeeded"},"noetva-dev-eus2-backend":{"runningStatus":"Stopped","image":"i","provisioningState":"Succeeded"}},"jobs":{},"activity":[],"delayed":[]}'
READY_PG='{"pg":{"noetva-dev-eus2-pg":"Ready"},"apps":{},"jobs":{},"activity":[],"delayed":[]}'
TGT=/subscriptions/00000000-0000-0000-0000-00000000c0de/resourceGroups/rg-noetva-dev/providers/Microsoft.App/containerApps/noetva-dev-eus2-backend

# C-10-1/2: a direct call of each I3 function, or a wrong kind, never reaches Azure
world "$STOPPED"; seed HIBERNATE HIBERNATE_DELETING_APPLICATION_TIER
R=PASS
for fn in hibernation_delete_wait app_tier_deploy_wait managed_certificate_create_wait managed_certificate_delete_wait hostname_add_wait acr_digest_lock_wait migration_alert_set_wait; do
  "$fn" rg-noetva-dev app noetva-dev-eus2-backend >/dev/null 2>&1 && R=FAIL
  MUT_I3_GUARDED=m MUT_ID=m MUT_KIND=i3_wrong "$fn" rg-noetva-dev app noetva-dev-eus2-backend >/dev/null 2>&1 && R=FAIL
done
[ "$(azcalls)" = 0 ] || R=FAIL
result c10-direct-or-wrong-kind-call-issues-nothing "$R"

# C-10-3: no protected intent -> the guard refuses, nothing is issued, no ownership intent
world "$STOPPED"; seed HIBERNATE HIBERNATE_DELETING_APPLICATION_TIER
mutate_with_ownership dev i3_delete "$TGT" hibernation_delete_wait rg-noetva-dev app noetva-dev-eus2-backend >/dev/null 2>&1; rc=$?
[ "$rc" = 1 ] && [ "$(azcalls)" = 0 ] && [ -z "$(own_field pendingMutationId)" ] && result c10-missing-protected-intent-refused PASS || result c10-missing-protected-intent-refused FAIL

# C-10-4: a mismatched protected fence refuses the intent and the mutation
world "$STOPPED"; seed HIBERNATE HIBERNATE_DELETING_APPLICATION_TIER
jq '.protectedFenceToken = "999"' "$T/noetva-state.json" > "$T/x" && mv "$T/x" "$T/noetva-state.json"
R=PASS
i3_protect_intent dev i3_delete "$TGT" >/dev/null 2>&1 && R=FAIL
mutate_with_ownership dev i3_delete "$TGT" hibernation_delete_wait rg-noetva-dev app noetva-dev-eus2-backend >/dev/null 2>&1 && R=FAIL
[ "$(azcalls)" = 0 ] || R=FAIL
result c10-mismatched-fence-refused "$R"

# C-10-5: an i3 kind under a non-I3 owner is refused
world "$STOPPED"; seed START STARTING_DATABASE
R=PASS
mutate_with_ownership dev i3_delete "$TGT" hibernation_delete_wait rg-noetva-dev app noetva-dev-eus2-backend >/dev/null 2>&1 && R=FAIL
[ "$(azcalls)" = 0 ] || R=FAIL
result c10-i3-kind-under-i1-owner-refused "$R"

# C-10-6: i3_deploy with PostgreSQL Ready is refused (at the intent and, freshly, at the guard)
world "$READY_PG"; seed RESUME RESUME_RECREATING_ENVIRONMENT
R=PASS
i3_protect_intent dev i3_deploy azco-resume-dev-g4-none >/dev/null 2>&1 && R=FAIL
world "$STOPPED"; i3_protect_intent dev i3_deploy azco-resume-dev-g4-none >/dev/null 2>&1 || R=FAIL
world "$READY_PG"
mutate_with_ownership dev i3_deploy azco-resume-dev-g4-none app_tier_deploy_wait rg-noetva-dev d p m None >/dev/null 2>&1 && R=FAIL
[ "$(azcalls)" = 0 ] || R=FAIL
result c10-r-iso-1-deploy-with-postgres-ready-refused "$R"

# guarded unit, normal path: protected intent -> guard -> delete -> outcome -> protected clear
world "$STOPPED"; seed HIBERNATE HIBERNATE_DELETING_APPLICATION_TIER
R=PASS
i3_protect_intent dev i3_delete "$TGT" >/dev/null 2>&1 || R=FAIL
mutate_with_ownership dev i3_delete "$TGT" hibernation_delete_wait rg-noetva-dev app noetva-dev-eus2-backend >/dev/null 2>&1 || R=FAIL
grep -q "^containerapp delete .*noetva-dev-eus2-backend" "$FAKE_TABLE_DIR/calls.log" || R=FAIL
[ -z "$(own_field pendingMutationId)" ] && [ "$(own_field condition)" = CLEAR ] || R=FAIL
[ -n "$(state_field protectedPendingMutation)" ] || R=FAIL
i3_protect_clear dev >/dev/null 2>&1 || R=FAIL
[ -z "$(state_field protectedPendingMutation)" ] || R=FAIL
result i3-guarded-unit-normal-path "$R"

# unknown outcome: accepted then lost -> OUTCOME_UNKNOWN, both intents kept, clear refused
world "$STOPPED"; seed HIBERNATE HIBERNATE_DELETING_APPLICATION_TIER
i3_protect_intent dev i3_delete "$TGT" >/dev/null 2>&1
FAKE_FAIL_AFTER_ACCEPT=i3_delete mutate_with_ownership dev i3_delete "$TGT" hibernation_delete_wait rg-noetva-dev app noetva-dev-eus2-backend >/dev/null 2>&1; rc=$?
R=PASS
[ "$rc" = 2 ] && [ "$(own_field condition)" = OUTCOME_UNKNOWN ] && [ -n "$(state_field protectedPendingMutation)" ] || R=FAIL
i3_protect_clear dev >/dev/null 2>&1 && R=FAIL
result i3-unknown-outcome-keeps-both-intents "$R"

# the alert intent carries its intended value; a different MUT_EXPECTED is refused
world "$STOPPED"; seed HIBERNATE HIBERNATE_DELETING_APPLICATION_TIER
ALERT=/subscriptions/00000000-0000-0000-0000-00000000c0de/resourceGroups/rg-noetva-dev/providers/Microsoft.Insights/metricAlerts/noetva-dev-eus2-alert-migration-job-failed
R=PASS
i3_protect_intent dev i3_alert_set "$ALERT" "" >/dev/null 2>&1 && R=FAIL
i3_protect_intent dev i3_alert_set "$ALERT" false >/dev/null 2>&1 || R=FAIL
MUT_EXPECTED=true mutate_with_ownership dev i3_alert_set "$ALERT" migration_alert_set_wait rg-noetva-dev true >/dev/null 2>&1 && R=FAIL
[ "$(azcalls)" = 0 ] || R=FAIL
result i3-alert-intended-value-bound "$R"

# R-ISO-2 from live facts: PostgreSQL start refused while an app runs
world '{"pg":{"noetva-dev-eus2-pg":"Stopped"},"apps":{"noetva-dev-eus2-frontend":{"runningStatus":"Running","image":"i","provisioningState":"Succeeded"},"noetva-dev-eus2-backend":{"runningStatus":"Stopped","image":"i","provisioningState":"Succeeded"}},"jobs":{},"activity":[],"delayed":[]}'
seed RESUME RESUME_STARTING_DATABASE
i3_protect_intent dev pg_start noetva-dev-eus2-pg >/dev/null 2>&1 && result r-iso-2-live-facts FAIL || result r-iso-2-live-facts PASS

# G-3: the restricted evaluator through the real helper (equivalence and refusal)
R=PASS
[ "$(lc_json '{"a":{"b":[1,2]}}' "d['a']")" = '{"b": [1, 2]}' ] || R=FAIL
[ "$(lc_json '{"held":true}' "d['held']")" = True ] || R=FAIL
out=$(lc_json '{}' "__import__('os').system('touch $FAKE_TABLE_DIR/pwned')" 2>/dev/null) && R=FAIL
[ -z "$out" ] && [ ! -e "$FAKE_TABLE_DIR/pwned" ] || R=FAIL
lc_json '{}' "d.__class__" >/dev/null 2>&1 && R=FAIL
result g3-evaluator-runtime-refusal-and-equivalence "$R"

# E97-2 s.4.3: a Key Vault page with a value refuses; nothing of it reaches any output
KV="https://management.azure.com/subscriptions/x/resourceGroups/rg-noetva-dev/providers/Microsoft.KeyVault/vaults/noetva-dev-eus2-kv/secrets?api-version=2023-07-01"
world "$(jq -c --arg u "$KV" '.i3 = {deleted: [], inventory: {}, params: {}, pages: {($u): {value: [{id: "/x/secrets/s", properties: {attributes: {enabled: true, updated: 1}, value: "TOPSECRETVALUE"}}]}}}' <<<"$STOPPED")"
out=$(_i3_arm_list kv-secrets "$KV" 2>&1); rc=$?
[ "$rc" != 0 ] && ! grep -q TOPSECRETVALUE <<<"$out" && ! grep -rq TOPSECRETVALUE "$RUNNER_TEMP" && result e10-kv-value-present-refused-without-echo PASS || result e10-kv-value-present-refused-without-echo FAIL

# complete pagination: every nextLink is followed; a broken page refuses
P1="https://management.azure.com/p1"; P2="https://management.azure.com/p2"
world "$(jq -c --arg a "$P1" --arg b "$P2" '.i3 = {deleted: [], inventory: {}, params: {}, pages: {($a): {value: [{id: "/b1"}], nextLink: $b}, ($b): {value: [{id: "/b2"}]}}}' <<<"$STOPPED")"
R=PASS
[ "$(_i3_arm_list budgets "$P1" | jq length)" = 2 ] || R=FAIL
world "$(jq -c --arg a "$P1" '.i3 = {deleted: [], inventory: {}, params: {}, pages: {($a): {value: [{id: "/b1"}], nextLink: "https://management.azure.com/missing"}}}' <<<"$STOPPED")"
_i3_arm_list budgets "$P1" >/dev/null 2>&1 && R=FAIL
result e10-pagination-complete-or-refused "$R"

# P-7 at RESUME_VERIFYING: Ready required; mismatch and unreadable refuse; PASS records
R=PASS
seed RESUME RESUME_VERIFYING
world "$(jq -c '.pg["noetva-dev-eus2-pg"] = "Ready" | .i3 = {deleted: [], inventory: {}, pages: {}, params: {"require_secure_transport": "off", "azure.extensions": "pgcrypto"}}' <<<"$STOPPED")"
i3_pg_config_verify dev rg-noetva-dev >/dev/null 2>&1 && R=FAIL
[ -z "$(state_field pgConfigVerifiedOperationId)" ] || R=FAIL
world "$(jq -c '.pg["noetva-dev-eus2-pg"] = "Ready" | .i3 = {deleted: [], inventory: {}, pages: {}, params: {"require_secure_transport": "on"}}' <<<"$STOPPED")"
i3_pg_config_verify dev rg-noetva-dev >/dev/null 2>&1 && R=FAIL
world "$(jq -c '.i3 = {deleted: [], inventory: {}, pages: {}, params: {"require_secure_transport": "on", "azure.extensions": "pgcrypto"}}' <<<"$STOPPED")"
i3_pg_config_verify dev rg-noetva-dev >/dev/null 2>&1 && R=FAIL
world "$(jq -c '.pg["noetva-dev-eus2-pg"] = "Ready" | .i3 = {deleted: [], inventory: {}, pages: {}, params: {"require_secure_transport": "ON", "azure.extensions": "PGCRYPTO"}}' <<<"$STOPPED")"
i3_pg_config_verify dev rg-noetva-dev >/dev/null 2>&1 || R=FAIL
[ "$(state_field pgConfigVerifiedOperationId)" = "$OP" ] || R=FAIL
result p7-config-verified-only-when-ready-and-equal "$R"

# P-7 precedes db-verify: without THIS Resume's record the verify_job_start intent is refused
world "$STOPPED"; seed RESUME RESUME_VERIFYING
i3_protect_intent dev verify_job_start noetva-dev-eus2-db-verify >/dev/null 2>&1 && result p7-gates-db-verify FAIL || result p7-gates-db-verify PASS

# E-10 end to end: capture both parts, recompute equal, then a deleted secret is a mismatch
world "$(jq -c --slurpfile inv "$FAKE_TABLE_DIR/../inventory-world.json" '.i3 = $inv[0]' <<<"$STOPPED")"
seed HIBERNATE HIBERNATE_CAPTURING_MANIFEST
R=PASS
i3_inventory_observe_lifecycle dev rg-noetva-dev "$RUNNER_TEMP/inventory-lifecycle.json" >/dev/null 2>&1 || R=FAIL
i3_inventory_observe_hibernation dev rg-noetva-dev "$RUNNER_TEMP/inventory-hibernation.json" >/dev/null 2>&1 || R=FAIL
digests=$(lc_cli inventory-digests --environment dev --lifecycle-file "$RUNNER_TEMP/inventory-lifecycle.json" --hibernation-file "$RUNNER_TEMP/inventory-hibernation.json") || R=FAIL
[ "$(jq -r .rowCount <<<"$digests")" -gt 20 ] 2>/dev/null || R=FAIL
python3 -I "%(mkmanifest)s" "%(lifecycle)s" "$RUNNER_TEMP/inventory-lifecycle.json" "$RUNNER_TEMP/inventory-hibernation.json" > "$RUNNER_TEMP/m.json" || R=FAIL
echo '{}' > "$RUNNER_TEMP/acr-locks.json"
i3_inventory_recompute dev "$RUNNER_TEMP/m.json" >/dev/null 2>&1 || R=FAIL
jq -c '(.i3.pages | keys[] | select(contains("/secrets?"))) as $u | .i3.pages[$u].value |= .[1:]' "$FAKE_TABLE_DIR/world.json" > "$FAKE_TABLE_DIR/w2" && mv "$FAKE_TABLE_DIR/w2" "$FAKE_TABLE_DIR/world.json"
i3_inventory_observe_lifecycle dev rg-noetva-dev "$RUNNER_TEMP/inventory-lifecycle.json" >/dev/null 2>&1 || R=FAIL
i3_inventory_recompute dev "$RUNNER_TEMP/m.json" >/dev/null 2>&1 && R=FAIL
grep -q "^rest --method get" "$FAKE_TABLE_DIR/calls.log" || R=FAIL
grep -qE "^(keyvault|rest --method (post|put|patch|delete))" "$FAKE_TABLE_DIR/calls.log" && R=FAIL
result e10-capture-recompute-and-mismatch-refusal "$R"
[ "$SEED_BROKEN" = 0 ] && result shim-seeds-took-effect PASS || result shim-seeds-took-effect FAIL
'''

I3_MKMANIFEST = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import manifest as mf
d = mf.inventory_digests("dev", json.load(open(sys.argv[2])), json.load(open(sys.argv[3])))
print(json.dumps({"persistentInventory": d, "acrLocks": []}))
'''


def _inventory_world() -> dict:
    """The fake ARM world for the E-10 shim scenario (built from the V0 fixtures)."""
    import importlib
    import sys as _sys
    _sys.path.insert(0, str(LIFECYCLE))
    try:
        tm = importlib.import_module("test_manifest")
        lc, hb = tm.inventory_parts("dev")
    finally:
        _sys.path.remove(str(LIFECYCLE))
    kv = lc["secrets"][0]["id"].rsplit("/secrets/", 1)[0]
    rg = lc["resourceGroup"]["id"]
    pages = {f"https://management.azure.com{kv}/secrets?api-version=2023-07-01":
             {"value": [{"id": s["id"], "properties": {"attributes": {"enabled": s["enabled"], "updated": s["updated"]}}} for s in lc["secrets"]]},
             f"https://management.azure.com{rg}/providers/Microsoft.Authorization/roleAssignments?api-version=2022-04-01":
             {"value": [{"id": a["id"], "properties": {k: a[k] for k in ("principalId", "roleDefinitionId", "scope")}} for a in lc["roleAssignments"]]},
             f"https://management.azure.com{rg}/providers/Microsoft.Consumption/budgets?api-version=2023-11-01": {"value": lc["budgets"]}}
    return {"deleted": [], "params": {}, "pages": pages,
            "inventory": {"group": lc["resourceGroup"], "listing": lc["listing"], "policy": lc["policyAssignment"], "link": lc["dnsLink"],
                          "subnets": {"snet-postgres": lc["subnetPostgres"], "snet-container-apps": hb["subnetContainerApps"]},
                          "identities": lc["identities"], "diagnostics": hb["diagnosticSettings"]}}


def check_i3_shim():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        bindir = tmp_path / "bin"
        bindir.mkdir()
        for name, body in (("az", _i3_fake_az()), ("gh", FAKE_GH)):
            tool = bindir / name
            tool.write_text(body)
            tool.chmod(tool.stat().st_mode | stat.S_IEXEC)
        tables = tmp_path / "tables"
        tables.mkdir()
        (tmp_path / "mkrow.py").write_text(I3_MKROW)
        (tmp_path / "mkmanifest.py").write_text(I3_MKMANIFEST)
        (tmp_path / "inventory-world.json").write_text(json.dumps(_inventory_world()))
        env = dict(os.environ)
        env.update({"PATH": f"{bindir}:{env['PATH']}", "FAKE_TABLE_DIR": str(tables), "NOETVA_LIFECYCLE_STORAGE_ACCOUNT": "fakeaccount",
                    "FAKE_ALLOWED_TABLES": "noetvalifecycledev,noetvaownershipdev", "FAKE_EXISTING_TABLES": "noetvalifecycledev,noetvaownershipdev",
                    "PYTHONDONTWRITEBYTECODE": "1", "GITHUB_RUN_ID": "i3-shim"})
        env.pop("GITHUB_ENV", None)
        env.pop("GITHUB_ACTIONS", None)
        script = I3_SHIM % {"ops": str(OPS), "mkrow": str(tmp_path / "mkrow.py"), "mkmanifest": str(tmp_path / "mkmanifest.py"),
                            "lifecycle": str(LIFECYCLE)}
        proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=900)
        found = re.findall(r"^RESULT (\S+) (PASS|FAIL)$", proc.stdout, re.MULTILINE)
        if not found:
            check("[SHIM] I3-suite-ran", False, (proc.stdout + proc.stderr)[-800:])
        for name, verdict in found:
            check(f"[SHIM] I3-{name}", verdict == "PASS", verdict)
        expected = len(set(re.findall(r"result ([a-z0-9-]+) ", I3_SHIM)))
        check("[SHIM] I3-all-scenarios-reported", len(found) == expected, f"{len(found)}/{expected} scenarios reported")


# ---- CDD-097 s.13 mutation gate: every new guard has a mutant the V0 suite detects ----------
# (file, exact source, disabled replacement, label). Run on a disposable copy of the
# lifecycle package; the V0 suite (pytest) must FAIL for every mutant. LOCAL only.
I3_GUARD_MUTANTS = [
    ("lifecycle_controller.py", 'facts.get("postgresState") != "Stopped"', "False", "r-iso-1-database-stopped"),
    ("lifecycle_controller.py", 'facts.get(f"{app}RunningStatus") != "Stopped"', "False", "r-iso-2-apps-stopped"),
    ("lifecycle_controller.py", 'mutation_kind == "app_start" and (not operation_id or row.data_verified_operation_id != operation_id)',
     "False", "r-iso-3-verified-before-apps"),
    ("lifecycle_controller.py", 'mutation_kind == "verify_job_start" and (not operation_id or row.pg_config_verified_operation_id != operation_id)',
     "False", "p7-before-db-verify"),
    ("lifecycle_controller.py", "if row.data_verified_operation_id is not None:", "if False:", "e11-data-verified-null"),
    ("lifecycle_controller.py", "now < row.fundraising_window_until", "False", "h13-fundraising-window"),
    ("lifecycle_controller.py", 'if bootstrap_job != "absent":', "if False:", "bootstrap-job-present"),
    ("lifecycle_controller.py", "return now >= detach_verified_at + max(timedelta(seconds=observed_ttl_seconds), DNS_MIN_TTL) + DNS_DRAIN_MARGIN",
     "return True", "dns-1-drain"),
    ("lifecycle_controller.py", "if current >= GENERATION_MAX:", "if False:", "generation-exhaustion"),
    ("lifecycle_cli.py", "if not row.protected_fence_token or str(token) != row.protected_fence_token:", "if False:", "protected-fence"),
    ("lifecycle_cli.py", 'raise TransitionRefused("I3 guard: the protected intent does not match this mutation, target, step or generation")',
     "pass", "guard-intent-match"),
    ("lifecycle_cli.py", 'raise TransitionRefused("I3 guard: the intended value differs from the protected intent")', "pass", "guard-alert-value"),
    ("lifecycle_cli.py", 'if a.confirm != f"HIBERNATE-{row.environment}-g{row.hibernation_generation}":', "if False:", "e13-confirm"),
    ("lifecycle_cli.py", "if attempts.get(app, 0) >= 2:", "if False:", "two-certificate-attempts"),
    ("lifecycle_cli.py", 'raise TransitionRefused("capture-once: a different manifest is already recorded for this generation")', "pass",
     "capture-once"),
    ("lifecycle_cli.py", "if not bound(a.environment) or bound(other):", "if False:", "o5-probe-deployment-binding"),
    ("lifecycle_cli.py", "if func.id not in _EXPR_BUILTINS or func.id in names:", "if False:", "g3-evaluator-call-allowlist"),
    ("lifecycle_cli.py", 'if node.id.startswith("_") or node.id not in names:', "if False:", "g3-evaluator-name-allowlist"),
    ("manifest.py", 'if "value" in props:', "if False:", "e10-kv-value-present"),
    ("manifest.py", "if unclassified:", "if False:", "e10-unclassified"),
    ("manifest.py", "if missing:\n        _refuse(\"E10-MISSING\"", "if False:\n        _refuse(\"E10-MISSING\"", "e10-missing"),
    ("manifest.py", 'if fresh["sha256"] == captured["sha256"]:', "if True:", "e10-recompute"),
    ("manifest.py", "elif got.strip().lower() != want:", "elif False:", "p7-config-value"),
    ("manifest.py", "if _ephemeral_scope(prefix, environment, scope):", "if False:", "e10-ephemeral-assignments-excluded"),
    ("hibernation_targets.py", "if is_excluded(env, rtype, name):", "if False:", "bootstrap-never-target"),
    ("hibernation_targets.py", 'reasons.append("SUBSCRIPTION_HASH_UNSET: the committed subscription hash is not set (fail-closed)")\n    if not isinstance(live, dict) or not live.get("id"):\n        return reasons + ["the live resource could not be read"]',
     'if not isinstance(live, dict) or not live.get("id"):\n        return reasons + ["the live resource could not be read"]', "subscription-hash-unset"),
    ("ownership.py", "if row.operation_deadline_at is None or now <= row.operation_deadline_at:", "if False:", "i3-deadline-protection"),
]


def check_i3_guard_mutation_run():
    import shutil as _shutil
    with tempfile.TemporaryDirectory() as tmp:
        for name, old, new, label in I3_GUARD_MUTANTS:
            work = Path(tmp) / label
            _shutil.copytree(LIFECYCLE, work, ignore=_shutil.ignore_patterns("__pycache__"))
            src = read(work / name)
            if src.count(old) != 1:
                check(f"[LOCAL] I3-guard-mutant-{label}", False, f"stale anchor ({src.count(old)} matches)")
                continue
            (work / name).write_text(src.replace(old, new))
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
            proc = subprocess.run([os.sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", str(work)],
                                  capture_output=True, text=True, cwd=work, env=env, timeout=600)
            check(f"[LOCAL] I3-guard-mutant-{label}", proc.returncode != 0,
                  "detected by V0" if proc.returncode != 0 else "NOT detected: the V0 suite still passes")


ALL_I3 = [check_i3_static_controls, check_i3_adversarial_mutants, check_i3_shim, check_i3_guard_mutation_run]
ALL.extend(ALL_I3)


def main() -> int:
    for fn in ALL:
        try:
            fn()
        except Exception as exc:  # a crashing check is a failing check
            check(f"{fn.__name__}-executed", False, f"{type(exc).__name__}: {exc}")
    failed = 0
    for name, passed, detail in results:
        failed += 0 if passed else 1
        print(f"[{'PASS' if passed else 'FAIL'}] {name}: {detail}")
    print(f"\n{len(results) - failed}/{len(results)} checks passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
