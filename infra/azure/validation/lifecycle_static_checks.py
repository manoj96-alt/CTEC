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


def check_i2_lifecycle_never_bootstraps_or_resumes():
    hits = []
    for path in list(WORKFLOWS.glob("*.yml")) + [OPS, LIFECYCLE / "lifecycle_cli.py", LIFECYCLE / "lifecycle_controller.py", LIFECYCLE / "ownership.py"]:
        for n, line in enumerate(read(path).splitlines(), 1):
            if re.search(r"db-bootstrap|run_db_bootstrap|001_create_roles|app-tier-resume", line):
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
