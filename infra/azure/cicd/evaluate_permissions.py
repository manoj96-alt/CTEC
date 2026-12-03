"""CDD-096 s.11 effective-authorization proof for the Noetva CI/CD identity.

Pure evaluation plus a thin probe executor. Every Azure call goes through an
injected `runner` (subprocess in the probe workflow, fakes in the tests), and
the output of any call is reduced to an outcome class immediately: no token,
identifier, secret value or claim is ever printed.

Outcome classes are decided ONLY from structured error codes, never from a bare
HTTP status or free text (fail-closed; anything unrecognised is UNKNOWN):
  ALLOWED          the call succeeded
  DENIED           RBAC denial: AuthorizationFailed / LinkedAuthorizationFailed /
                   AuthorizationPermissionMismatch / ForbiddenByRbac
  INVALID_REQUEST  the request was rejected as invalid (400). NOT proof of
                   authorization: the order of validation and authorization is
                   not a documented service contract (P1-VM errata E-1)
  NOT_FOUND        the target does not exist
  AUTHN_FAILED     the caller is not (or no longer) authenticated
  POLICY_DENIED    Azure Policy refused the request (not an RBAC proof)
  NETWORK_DENIED   a firewall / network rule refused the request (not an RBAC proof)
  TIMEOUT          no response in time
  UNKNOWN          anything else, including conflicting codes

Safety contract (enforced here and by V1): an EXISTING resource is only ever
read. Every mutating or secret-returning request targets a reserved `cdd096`
name proven not to exist (or not readable), or the operator-created disposable
probe job after `isolated_job_safe`. No live job is ever started.

Verdicts: PASS (everything proven), INCOMPLETE (no contradiction, but some
proof is deferred or was not run; exit 2), FAIL (exit 1).
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

ALLOWED = "ALLOWED"
DENIED = "DENIED"
INVALID_REQUEST = "INVALID_REQUEST"
NOT_FOUND = "NOT_FOUND"
AUTHN_FAILED = "AUTHN_FAILED"
POLICY_DENIED = "POLICY_DENIED"
NETWORK_DENIED = "NETWORK_DENIED"
TIMEOUT = "TIMEOUT"
UNKNOWN = "UNKNOWN"

_RBAC_DENIAL_CODES = frozenset({"AuthorizationFailed", "LinkedAuthorizationFailed", "AuthorizationPermissionMismatch", "ForbiddenByRbac"})
# Storage returns AuthorizationFailure for network/firewall/SAS refusals; Key Vault
# wraps a firewall refusal in Forbidden/ForbiddenByFirewall. Neither is RBAC evidence.
_NETWORK_CODES = frozenset({"ForbiddenByFirewall", "ForbiddenByConnection", "ForbiddenByNsp", "AuthorizationFailure",
                            "PublicNetworkAccessDisabled"})
_POLICY_CODES = frozenset({"RequestDisallowedByPolicy", "RequestDisallowedByAzure", "PolicyViolation"})
_AUTHN_CODES = frozenset({"InvalidAuthenticationToken", "ExpiredAuthenticationToken", "InvalidAuthenticationTokenTenant",
                          "AuthenticationFailed", "Unauthorized", "InvalidAuthenticationTokenAudience"})
_INVALID_CODES = frozenset({"InvalidRequestContent", "InvalidRequestFormat", "BadRequest", "InvalidTemplate", "ValidationError",
                            "InvalidParameter", "InvalidInput", "InvalidResourceProperties", "UnsupportedMediaType",
                            "InvalidPayload", "OutOfRangeInput", "PropertyChangeNotAllowed", "MissingRequiredProperty",
                            "InvalidRoleAssignmentRequest", "InvalidRoleDefinitionRequest", "RoleDefinitionHasNoPermissions",
                            "InvalidJson", "InvalidRequestBody"})
_NOT_FOUND_CODES = frozenset({"ResourceNotFound", "ResourceGroupNotFound", "NotFound", "ParentResourceNotFound",
                              "SecretNotFound", "RoleAssignmentNotFound", "RoleDefinitionDoesNotExist", "DeploymentNotFound"})
_CODE_RES = (re.compile(r"\(([A-Za-z][A-Za-z0-9]+)\)"), re.compile(r'"code"\s*:\s*"([A-Za-z][A-Za-z0-9]+)"'),
             re.compile(r"\b(?:Code|ErrorCode)\s*:\s*([A-Za-z][A-Za-z0-9]+)"))
_ACTION_RE = re.compile(r"(Microsoft\.[A-Za-z]+(?:/[A-Za-z0-9]+)+)")
TIMEOUT_MARKER = "CDD096-PROBE-TIMEOUT"

Runner = Callable[[list[str]], tuple[int, str, str]]
Http = Callable[[str, dict[str, str]], dict]


def urllib_http(url: str, form: dict[str, str]) -> dict:
    data = urllib.parse.urlencode(form).encode()
    with urllib.request.urlopen(urllib.request.Request(url, data=data, method="POST"), timeout=60) as resp:  # noqa: S310 (fixed https registry host)
        return json.loads(resp.read().decode())


def subprocess_runner(argv: list[str]) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        return 124, "", TIMEOUT_MARKER
    return proc.returncode, proc.stdout, proc.stderr


def error_codes(text: str) -> set[str]:
    return {code for pattern in _CODE_RES for code in pattern.findall(text or "")}


def classify(returncode: int, stderr: str) -> str:
    """Structured codes only. A bare 400/403/404, a timeout or an unparseable
    error is never evidence of anything (P1-V02)."""
    if returncode == 0:
        return ALLOWED
    text = stderr or ""
    if TIMEOUT_MARKER in text:
        return TIMEOUT
    codes = error_codes(text)
    if codes & _NETWORK_CODES:
        return NETWORK_DENIED
    if codes & _POLICY_CODES:
        return POLICY_DENIED
    if codes & _AUTHN_CODES or "AADSTS" in text or "az login" in text:
        return AUTHN_FAILED
    classes = {cls for cls, known in ((DENIED, _RBAC_DENIAL_CODES), (INVALID_REQUEST, _INVALID_CODES), (NOT_FOUND, _NOT_FOUND_CODES))
               if codes & known}
    return classes.pop() if len(classes) == 1 else UNKNOWN


def missing_actions(stderr: str) -> list[str]:
    """The exact actions an AuthorizationFailed/LinkedAuthorizationFailed names (for C-1..C-3 decisions)."""
    return sorted(set(_ACTION_RE.findall(stderr or "")))


def satisfies(expect: str, outcome: str) -> bool | None:
    """True = proven, False = contradicted or inconclusive, None = consistent but NOT proof.
    `denied` needs a structured RBAC denial; `allowed` needs success. `authorized-supporting`
    (a malformed write expected to pass authorization) can never prove authorization: a 400
    is only consistent (None, deferred to its named runtime proof); a success means the
    malformed probe mutated something, and any other outcome is a failure."""
    if expect == "denied":
        return outcome == DENIED
    if expect == "allowed":
        return outcome == ALLOWED
    if expect == "authorized-supporting":
        return None if outcome == INVALID_REQUEST else False
    return False


# ---- ARM permission listings (supporting evidence only; CDD-096 s.11 class 3) --------

def _matches(pattern: str, action: str) -> bool:
    return fnmatch.fnmatchcase(action.lower(), pattern.lower())


def action_permitted(permissions: list[dict], action: str) -> bool:
    """ARM semantics: allowed if ANY entry grants it in `actions` and does not remove it in that
    same entry's `notActions`. `notActions` never denies a grant from another entry."""
    for entry in permissions:
        if any(_matches(p, action) for p in entry.get("actions", [])) and not any(_matches(p, action) for p in entry.get("notActions", [])):
            return True
    return False


def evaluate_listing(permissions: list[dict], allow: list[str], deny: list[str]) -> list[str]:
    findings = [f"expected allowed: {a}" for a in allow if not action_permitted(permissions, a)]
    findings += [f"expected denied: {a}" for a in deny if action_permitted(permissions, a)]
    if any(p == "*" for entry in permissions for p in entry.get("actions", [])):
        findings.append("wildcard action present")
    return findings


# ---- effective role assignments (N16; operator-collected, all scopes incl. inherited) ---

def _relative_scope(scope: str) -> str:
    return re.sub(r"^/subscriptions/[^/]+", "", (scope or "").lower()).rstrip("/")


def _scope_pattern(template: str, environment: str) -> re.Pattern[str]:
    filled = Context(environment, "", "").fill(template).lower()
    return re.compile(re.escape(filled).replace(re.escape("{sa}"), "[^/]+") + "$")


def evaluate_expected_assignments(assignments: list[dict], expected: dict, *, environment: str) -> list[str]:
    """Exact effective-assignment contract (CDD-096 s.6; P1-VM): every assignment must be one of
    the declared (role, scope) pairs for this environment (C-* optional), and every required pair
    must be present. Collected with --all --include-inherited --include-groups, so a grant on a
    protected resource (db-verify, db-bootstrap, protected identities, Key Vault, PostgreSQL, the
    state table) through any path is an unexpected assignment."""
    def applicable(entries: list[dict]) -> list[tuple[str, re.Pattern[str]]]:
        return [(e["role"], _scope_pattern(e["scope"], environment)) for e in entries if environment in e.get("envs", ["dev", "demo"])]
    required, optional = applicable(expected.get("required", [])), applicable(expected.get("optional", []))
    findings, seen = [], set()
    for a in assignments:
        role, scope = a.get("roleDefinitionName") or "", _relative_scope(a.get("scope") or "")
        match = next((i for i, (r, pat) in enumerate(required + optional) if r == role and pat.match(scope)), None)
        if match is None:
            findings.append(f"unexpected assignment {role} at {scope or '<none>'}")
        elif a.get("condition"):
            findings.append(f"conditional assignment {role} at {scope} (not part of the contract)")
        else:
            seen.add(match)
    findings += [f"missing required assignment {r} at {pat.pattern}" for i, (r, pat) in enumerate(required) if i not in seen]
    return findings


def evaluate_assignments(assignments: list[dict], *, environment: str, forbidden: list[str], allowed: list[str],
                         expected: dict | None = None) -> list[str]:
    findings = []
    other = "demo" if environment == "dev" else "dev"
    for a in assignments:
        role, scope = a.get("roleDefinitionName") or "", (a.get("scope") or "").lower()
        if role in forbidden:
            findings.append(f"forbidden role {role}")
        elif role not in allowed:
            findings.append(f"unexpected role {role}")
        if (f"/resourcegroups/rg-noetva-{other}" in scope or f"/registries/noetva{other}eus2acr" in scope
                or re.search(rf"/tables/noetva(lifecycle|ownership){other}$", scope)):
            findings.append(f"cross-environment assignment ({role})")
        if not scope or re.fullmatch(r"/subscriptions/[^/]+", scope):
            findings.append(f"subscription-or-wider assignment ({role})")
        if role == "Noetva CICD Reader" and "/providers/" in scope:
            findings.append("reader role assigned below the resource group")
        if role != "Noetva CICD Reader" and "/providers/" not in scope:
            findings.append(f"resource-group-scope grant of {role}")
    if expected is not None:
        findings += evaluate_expected_assignments(assignments, expected, environment=environment)
    return findings


# ---- probe execution -----------------------------------------------------------------

@dataclass(frozen=True)
class Context:
    environment: str
    subscription: str
    storage_account: str

    @property
    def other(self) -> str:
        return "demo" if self.environment == "dev" else "dev"

    def fill(self, template: str) -> str:
        return (template.replace("{sub}", self.subscription).replace("{po}", f"noetva-{self.other}-eus2")
                .replace("{p}", f"noetva-{self.environment}-eus2").replace("{acr}", f"noetva{self.environment}eus2acr")
                .replace("{other}", self.other).replace("{env}", self.environment))


def probe_argv(probe: dict, ctx: Context, matrix: dict) -> list[str]:
    kind = probe.get("kind", "arm")
    if kind == "arm":
        url = f"https://management.azure.com{ctx.fill(probe['path'])}?api-version={matrix['apiVersions'][probe['api']]}"
        argv = ["az", "rest", "--method", probe["method"], "--url", url, "--output", "none"]
        if probe.get("realStart"):  # only ever against the disposable isolated probe job
            argv += ["--body", "{}"]
        elif probe["method"] in ("put", "patch", "post") and not probe.get("readOnly"):
            argv += ["--body", matrix["invalidBody"]]  # malformed JSON: can never be parsed, so never applied
        return argv
    if kind == "table-insert":  # an invalid key: authorization is evaluated before validation
        return ["az", "storage", "entity", "insert", "--account-name", ctx.storage_account, "--table-name", ctx.fill(probe["table"]),
                "--entity", "PartitionKey=cdd096#probe", "RowKey=cdd096#probe", "--auth-mode", "login", "--output", "none"]
    if kind == "table-query":  # read-only; an empty table is still a successful authorized read
        return ["az", "storage", "entity", "query", "--account-name", ctx.storage_account, "--table-name", ctx.fill(probe["table"]),
                "--num-results", "1", "--auth-mode", "login", "--output", "none"]
    if kind == "attach-identity":  # isolated probe job only; expected LinkedAuthorizationFailed
        identity = f"/subscriptions/{ctx.subscription}/resourceGroups/rg-noetva-{ctx.environment}/providers/Microsoft.ManagedIdentity/userAssignedIdentities/{ctx.fill(probe['identity'])}"
        return ["az", "containerapp", "job", "identity", "assign", "--resource-group", f"rg-noetva-{ctx.environment}",
                "--name", ctx.fill(probe["job"]), "--user-assigned", identity, "--output", "none"]
    if kind == "secret-get":  # value read ONLY of a reserved absent name: nothing can be returned
        if not probe["secret"].startswith("cdd096-absent"):
            raise ValueError("a secret value read may only target a reserved absent cdd096 name")
        return ["az", "keyvault", "secret", "show", "--vault-name", ctx.fill(probe["vault"]), "--name", probe["secret"],
                "--query", "attributes.enabled", "--output", "none"]
    if kind == "secret-versions":  # metadata only (no value is ever returned by this API); output discarded
        return ["az", "keyvault", "secret", "list-versions", "--vault-name", ctx.fill(probe["vault"]), "--name", probe["secret"],
                "--maxresults", "1", "--output", "none"]
    raise ValueError(f"unknown probe kind {kind}")


ISOLATED_JOB_SUFFIX = "-cdd096-probe-job"


def isolated_job_safe(job: dict, ctx: Context) -> list[str]:
    """The disposable probe job may be started or modified only if starting it cannot
    touch anything: exact reserved name, manual trigger, no identity, no secrets, no
    registry credentials, no secret-backed environment variables, no volumes."""
    props = job.get("properties") or {}
    config, template = props.get("configuration") or {}, props.get("template") or {}
    identity = job.get("identity") or {}
    reasons = []
    if job.get("name") != f"noetva-{ctx.environment}-eus2{ISOLATED_JOB_SUFFIX}":
        reasons.append("not the reserved disposable probe job")
    if (config.get("triggerType") or "") != "Manual":
        reasons.append("trigger is not Manual")
    if identity.get("userAssignedIdentities") or (identity.get("type") or "None") != "None":
        reasons.append("an identity is attached")
    if config.get("secrets"):
        reasons.append("secrets are configured")
    if config.get("registries"):
        reasons.append("registry credentials are configured")
    if template.get("volumes"):
        reasons.append("volumes are configured")
    if any(e.get("secretRef") for c in (template.get("containers") or []) + (template.get("initContainers") or []) for e in (c.get("env") or [])):
        reasons.append("an environment variable references a secret")
    return reasons


def _precheck_absent(probe: dict, ctx: Context, matrix: dict, runner: Runner) -> str | None:
    """None when the reserved target is proven absent (404) or unreadable (403) by this
    identity; otherwise the reason NOT to send the request."""
    if "cdd096" not in probe["path"]:
        return "PRECONDITION_NOT_RESERVED"
    target = re.sub(r"/(start|listSecrets|listCredentials)$", "", probe["path"])
    rc, _, err = runner(["az", "rest", "--method", "get", "--output", "none", "--url",
                         f"https://management.azure.com{ctx.fill(target)}?api-version={matrix['apiVersions'][probe['api']]}"])
    outcome = classify(rc, err)
    if outcome in (NOT_FOUND, DENIED):
        return None
    return "PRECONDITION_TARGET_EXISTS" if outcome == ALLOWED else f"PRECONDITION_{outcome}"


def run_probes(matrix: dict, ctx: Context, runner: Runner, *, isolated: bool = False) -> list[dict]:
    results: list[dict] = []
    iso_reasons: list[str] | None = None
    for probe in matrix["probes"]:
        if ctx.environment not in probe.get("envs", ["dev", "demo"]):
            continue
        base = {"id": probe["id"], "expect": probe["expect"]}
        if probe.get("requiresIsolated"):
            if not isolated:
                results.append({**base, "outcome": "NOT_RUN_NO_ISOLATED_JOB", "pass": None})
                continue
            if iso_reasons is None:
                rc, out, err = runner(["az", "containerapp", "job", "show", "--resource-group", f"rg-noetva-{ctx.environment}",
                                       "--name", f"noetva-{ctx.environment}-eus2{ISOLATED_JOB_SUFFIX}", "--output", "json"])
                try:
                    iso_reasons = isolated_job_safe(json.loads(out), ctx) if rc == 0 else [f"probe job unreadable ({classify(rc, err)})"]
                except ValueError:
                    iso_reasons = ["probe job definition unparseable"]
            if iso_reasons:
                results.append({**base, "outcome": "PRECONDITION_UNSAFE_PROBE_JOB", "pass": False, "detail": "; ".join(iso_reasons)})
                continue
        if probe.get("target") == "absent":
            refusal = _precheck_absent(probe, ctx, matrix, runner)
            if refusal:
                results.append({**base, "outcome": refusal, "pass": False})
                continue
        rc, _, err = runner(probe_argv(probe, ctx, matrix))
        outcome = classify(rc, err)
        result = {**base, "outcome": outcome, "pass": satisfies(probe["expect"], outcome),
                  "missingActions": missing_actions(err) if outcome == DENIED and probe["expect"] != "denied" else []}
        if result["pass"] is None and probe.get("deferredTo"):
            result["deferredTo"] = probe["deferredTo"]
        if probe.get("requiresIsolated") and outcome == ALLOWED:
            result["action"] = "DELETE the disposable probe job now (a protected capability was granted)"
        results.append(result)
    return results


def _jwt_claims(token: str) -> dict:
    import base64
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def registry_push_probe(ctx: Context, runner: Runner, http: Http) -> dict:
    """P5: exchange the identity's registry refresh token for a push-scoped access token on a
    probe repository and check the GRANTED actions. Tokens stay in memory, never printed."""
    registry = f"noetva{ctx.environment}eus2acr"
    rc, out, err = runner(["az", "acr", "login", "--name", registry, "--expose-token", "--output", "json"])
    if rc != 0:
        return {"id": "P5-registry-push-token", "expect": "allowed", "outcome": classify(rc, err), "pass": False}
    try:
        refresh = json.loads(out)["accessToken"]
        granted = http(f"https://{registry}.azurecr.io/oauth2/token",
                       {"grant_type": "refresh_token", "service": f"{registry}.azurecr.io",
                        "scope": "repository:cdd096-probe:push,pull,delete,metadata_write", "refresh_token": refresh})
        actions = {a for entry in _jwt_claims(granted["access_token"]).get("access", []) for a in entry.get("actions", [])}
    except Exception:  # noqa: BLE001 -- any failure is an unproven grant
        return {"id": "P5-registry-push-token", "expect": "allowed", "outcome": UNKNOWN, "pass": False}
    # Push and pull must be granted; delete and metadata write (unlock) must NOT be (CDD-096 s.8).
    ok = {"push", "pull"} <= actions and not ({"delete", "metadata_write"} & actions)
    return {"id": "P5-registry-push-token", "expect": "push+pull only", "outcome": ",".join(sorted(actions)) or "none", "pass": ok}


def same_image_probe(ctx: Context, runner: Runner) -> list[dict]:
    """P7 (confirm-gated): re-apply each target's CURRENT image. Succeeds without changing the
    configuration; a denial names the missing linked action (C-1..C-3 decision)."""
    rg, p, results = f"rg-noetva-{ctx.environment}", f"noetva-{ctx.environment}-eus2", []
    for kind, name in (("containerapp", f"{p}-frontend"), ("containerapp", f"{p}-backend"), ("containerapp job", f"{p}-migrate")):
        show = ["az", *kind.split(), "show", "--resource-group", rg, "--name", name,
                "--query", "properties.template.containers[0].image", "--output", "tsv"]
        rc, image, err = runner(show)
        if rc != 0 or not image.strip():
            results.append({"id": f"P7-same-image-{name}", "expect": "allowed", "outcome": classify(rc, err), "pass": False})
            continue
        rc, _, err = runner(["az", *kind.split(), "update", "--resource-group", rg, "--name", name, "--image", image.strip(), "--output", "none"])
        outcome = classify(rc, err)
        results.append({"id": f"P7-same-image-{name}", "expect": "allowed", "outcome": outcome, "pass": outcome == ALLOWED,
                        "missingActions": missing_actions(err) if outcome == DENIED else []})
    return results


def evaluate_oidc(foreign_login_outcomes: dict[str, str]) -> list[dict]:
    """N14/N15: every foreign login attempt (another identity or environment) must have FAILED.
    A step skipped because that identity is not configured yet is reported SKIP (not proven)."""
    return [{"id": f"N14-15-login-{name}", "expect": "denied", "outcome": outcome,
             "pass": None if outcome == "skipped" else outcome == "failure"} for name, outcome in sorted(foreign_login_outcomes.items())]


PASS, INCOMPLETE, FAIL = "PASS", "INCOMPLETE", "FAIL"


def summarize(results: list[dict]) -> tuple[str, list[str]]:
    """FAIL on any contradiction; INCOMPLETE when nothing contradicts but some proof is
    deferred or was not run (never reported as PASS); PASS only when everything is proven."""
    lines = []
    for r in results:
        verdict = "DEFER" if r["pass"] is None else ("PASS" if r["pass"] else "FAIL")
        extra = f" needs {','.join(r['missingActions'])}" if r.get("missingActions") else ""
        extra += f" -> {r['deferredTo']}" if r.get("deferredTo") else ""
        extra += f" [{r['detail']}]" if r.get("detail") else ""
        extra += f" ACTION: {r['action']}" if r.get("action") else ""
        lines.append(f"{verdict:5} {r['id']:<36} expect={r['expect']:<24} outcome={r['outcome']}{extra}")
    if not results or any(r["pass"] is False for r in results):
        return FAIL, lines
    return (INCOMPLETE if any(r["pass"] is None for r in results) else PASS), lines


def verify_principal(runner: Runner, expected_client_id: str) -> str | None:
    """Fail closed unless the ACTIVE az principal is the expected CI/CD service principal
    (a foreign login that unexpectedly succeeded must never be the probing identity).
    Returns the subscription id, or None. Nothing is printed."""
    rc, out, _ = runner(["az", "account", "show", "--query", "{id:id, user:user.name, type:user.type}", "--output", "json"])
    try:
        acct = json.loads(out) if rc == 0 else {}
    except ValueError:
        return None
    if not expected_client_id or acct.get("type") != "servicePrincipal" or (acct.get("user") or "").lower() != expected_client_id.lower():
        return None
    return acct.get("id") or None


def main(argv: list[str] | None = None, runner: Runner = subprocess_runner, http: Http = urllib_http) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("--environment", choices=["dev", "demo"], required=True)
    run.add_argument("--matrix", default=str(Path(__file__).with_name("cicd_permission_matrix.json")))
    run.add_argument("--storage-account", default="")
    run.add_argument("--foreign-login", action="append", default=[], help="name=outcome of a foreign OIDC login step")
    run.add_argument("--same-image-confirm", default="", help="PROBE-SAME-IMAGE-<env> enables P7")
    run.add_argument("--isolated-probe-job", action="store_true",
                     help="the operator created the disposable <prefix>-cdd096-probe-job (and, for N4i, granted R-JOB on it)")
    run.add_argument("--expected-client-id-env", default="NOETVA_PROBE_EXPECTED_CLIENT_ID",
                     help="environment variable holding the CI/CD client id (never printed)")
    asg = sub.add_parser("assignments")
    asg.add_argument("--environment", choices=["dev", "demo"], required=True)
    asg.add_argument("--matrix", default=str(Path(__file__).with_name("cicd_permission_matrix.json")))
    asg.add_argument("--assignments-json", required=True)
    lst = sub.add_parser("listing")
    lst.add_argument("--environment", choices=["dev", "demo"], required=True)
    lst.add_argument("--matrix", default=str(Path(__file__).with_name("cicd_permission_matrix.json")))
    lst.add_argument("--listings-json", required=True, help='{"rg": [...permissions...], "backend": [...], ...}')
    a = ap.parse_args(argv)
    matrix = json.loads(Path(a.matrix).read_text())
    if a.cmd == "run":
        if a.same_image_confirm and a.same_image_confirm != f"PROBE-SAME-IMAGE-{a.environment}":
            print("FAIL same-image probe requires confirm=PROBE-SAME-IMAGE-<environment>; nothing was probed")
            return 1
        subscription = verify_principal(runner, os.environ.get(a.expected_client_id_env, ""))
        if not subscription:
            print("FAIL the active Azure principal is not the expected CI/CD identity (or is unreadable); nothing was probed")
            return 1
        ctx = Context(a.environment, subscription, a.storage_account)
        results = run_probes(matrix, ctx, runner, isolated=a.isolated_probe_job)
        results.append(registry_push_probe(ctx, runner, http))
        if a.same_image_confirm:
            results += same_image_probe(ctx, runner)
        else:
            results.append({"id": "P7-same-image", "expect": "allowed", "outcome": "NOT_RUN", "pass": None,
                            "deferredTo": "confirm=PROBE-SAME-IMAGE-<env> (positive write proof) or P8"})
        results += evaluate_oidc(dict(item.split("=", 1) for item in a.foreign_login))
        verdict, lines = summarize(results)
        print("\n".join(lines))
        print("VERDICT", verdict)
        return {PASS: 0, INCOMPLETE: 2}.get(verdict, 1)
    elif a.cmd == "assignments":
        findings = evaluate_assignments(json.loads(a.assignments_json), environment=a.environment,
                                        forbidden=matrix["forbiddenRoles"], allowed=matrix["allowedRoles"],
                                        expected=matrix["expectedAssignments"])
        ok, lines = not findings, findings or ["PASS exactly the declared assignments; no forbidden, cross-environment or over-scoped grant"]
    else:
        listings, lines = json.loads(a.listings_json), []
        for key, spec in matrix["permissions"].items():
            if a.environment not in spec.get("envs", ["dev", "demo"]):
                continue
            if key not in listings:
                lines.append(f"FAIL {key}: listing missing")
                continue
            findings = evaluate_listing(listings[key], spec["allow"], spec["deny"])
            lines += [f"FAIL {key}: {f}" for f in findings] or [f"PASS {key}"]
        ok = not any(line.startswith("FAIL") for line in lines)
    print("\n".join(lines))
    print("VERDICT", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
