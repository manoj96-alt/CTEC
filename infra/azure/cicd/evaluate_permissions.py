"""CDD-096 s.11 effective-authorization proof for the Noetva CI/CD identity.

Pure evaluation plus a thin probe executor. Every Azure call goes through an
injected `runner` (subprocess in the probe workflow, fakes in the tests), and
the output of any call is reduced to an outcome class immediately: no token,
identifier, secret value or claim is ever printed.

Outcome classes (fail-closed; anything unrecognised is UNKNOWN):
  DENIED                  403 AuthorizationFailed / LinkedAuthorizationFailed /
                          AuthorizationPermissionMismatch / ForbiddenByRbac
  AUTHORIZED_NO_MUTATION  authorization passed, request rejected as invalid (400)
  ALLOWED                 the call succeeded
  NOT_FOUND               authorized, resource absent (404)
  UNKNOWN                 anything else
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

DENIED = "DENIED"
AUTHORIZED_NO_MUTATION = "AUTHORIZED_NO_MUTATION"
ALLOWED = "ALLOWED"
NOT_FOUND = "NOT_FOUND"
UNKNOWN = "UNKNOWN"

_DENIAL_CODES = ("AuthorizationFailed", "LinkedAuthorizationFailed", "AuthorizationPermissionMismatch", "ForbiddenByRbac",
                 "AuthorizationFailure", "Forbidden")
_INVALID_CODES = ("InvalidRequestContent", "InvalidRequestFormat", "BadRequest", "InvalidTemplate", "ValidationError",
                  "InvalidParameter", "InvalidInput", "InvalidResourceProperties", "UnsupportedMediaType",
                  "InvalidPayload", "OutOfRangeInput", "PropertyChangeNotAllowed", "MissingRequiredProperty",
                  "InvalidRoleAssignmentRequest", "InvalidRoleDefinitionRequest", "RoleDefinitionHasNoPermissions")
_NOT_FOUND_CODES = ("ResourceNotFound", "ResourceGroupNotFound", "NotFound", "ParentResourceNotFound")
_ACTION_RE = re.compile(r"(Microsoft\.[A-Za-z]+(?:/[A-Za-z0-9]+)+)")

Runner = Callable[[list[str]], tuple[int, str, str]]
Http = Callable[[str, dict[str, str]], dict]


def urllib_http(url: str, form: dict[str, str]) -> dict:
    data = urllib.parse.urlencode(form).encode()
    with urllib.request.urlopen(urllib.request.Request(url, data=data, method="POST"), timeout=60) as resp:  # noqa: S310 (fixed https registry host)
        return json.loads(resp.read().decode())


def subprocess_runner(argv: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=180)
    return proc.returncode, proc.stdout, proc.stderr


def classify(returncode: int, stderr: str) -> str:
    if returncode == 0:
        return ALLOWED
    text = stderr or ""
    if any(code in text for code in _DENIAL_CODES) or re.search(r"\b403\b", text):
        return DENIED
    if any(code in text for code in _INVALID_CODES) or re.search(r"\b400\b", text):
        return AUTHORIZED_NO_MUTATION
    if any(code in text for code in _NOT_FOUND_CODES) or re.search(r"\b404\b", text):
        return NOT_FOUND
    return UNKNOWN


def missing_actions(stderr: str) -> list[str]:
    """The exact actions an AuthorizationFailed/LinkedAuthorizationFailed names (for C-1..C-3 decisions)."""
    return sorted(set(_ACTION_RE.findall(stderr or "")))


def satisfies(expect: str, outcome: str) -> bool:
    """`denied` needs a positive denial; `authorized-no-mutation` needs authorization WITHOUT success
    (a probe that unexpectedly succeeds is a failure even if authorized); `allowed` needs success."""
    return {"denied": outcome == DENIED,
            "authorized-no-mutation": outcome == AUTHORIZED_NO_MUTATION,
            "allowed": outcome == ALLOWED}.get(expect, False)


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

def evaluate_assignments(assignments: list[dict], *, environment: str, forbidden: list[str], allowed: list[str]) -> list[str]:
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
    if kind == "table-read":
        return ["az", "storage", "entity", "show", "--account-name", ctx.storage_account, "--table-name", ctx.fill(probe["table"]),
                "--partition-key", "noetva", "--row-key", "state", "--auth-mode", "login", "--query", "state", "--output", "none"]
    if kind == "attach-identity":  # isolated probe job only; expected LinkedAuthorizationFailed
        identity = f"/subscriptions/{ctx.subscription}/resourceGroups/rg-noetva-{ctx.environment}/providers/Microsoft.ManagedIdentity/userAssignedIdentities/{ctx.fill(probe['identity'])}"
        return ["az", "containerapp", "job", "identity", "assign", "--resource-group", f"rg-noetva-{ctx.environment}",
                "--name", ctx.fill(probe["job"]), "--user-assigned", identity, "--output", "none"]
    if kind == "secret-get":  # output discarded; only the outcome class is kept
        return ["az", "keyvault", "secret", "show", "--vault-name", ctx.fill(probe["vault"]), "--name", probe["secret"],
                "--query", "attributes.enabled", "--output", "none"]
    raise ValueError(f"unknown probe kind {kind}")


def run_probes(matrix: dict, ctx: Context, runner: Runner, *, isolated: bool = False) -> list[dict]:
    results = []
    for probe in matrix["probes"]:
        if ctx.environment not in probe.get("envs", ["dev", "demo"]):
            continue
        if probe.get("requiresIsolated") and not isolated:
            results.append({"id": probe["id"], "expect": probe["expect"], "outcome": "NOT_RUN_NO_ISOLATED_JOB", "pass": None})
            continue
        if probe.get("onlyIfAbsent"):
            rc, _, err = runner(["az", "rest", "--method", "get", "--output", "none", "--url",
                                 f"https://management.azure.com{ctx.fill(probe['path'])}?api-version={matrix['apiVersions'][probe['api']]}"])
            if classify(rc, err) != NOT_FOUND:
                results.append({"id": probe["id"], "expect": probe["expect"], "outcome": "SKIPPED_PRESENT", "pass": None})
                continue
        rc, _, err = runner(probe_argv(probe, ctx, matrix))
        outcome = classify(rc, err)
        results.append({"id": probe["id"], "expect": probe["expect"], "outcome": outcome, "pass": satisfies(probe["expect"], outcome),
                        "missingActions": missing_actions(err) if outcome == DENIED and probe["expect"] != "denied" else []})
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


def summarize(results: list[dict]) -> tuple[bool, list[str]]:
    lines, ok = [], True
    for r in results:
        verdict = "SKIP" if r["pass"] is None else ("PASS" if r["pass"] else "FAIL")
        ok = ok and r["pass"] is not False
        extra = f" needs {','.join(r['missingActions'])}" if r.get("missingActions") else ""
        lines.append(f"{verdict:4} {r['id']:<36} expect={r['expect']:<24} outcome={r['outcome']}{extra}")
    return ok and bool(results), lines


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
        rc, out, err = runner(["az", "account", "show", "--query", "id", "--output", "tsv"])
        if rc != 0 or not out.strip():
            print("FAIL cannot determine the subscription; nothing was probed")
            return 1
        ctx = Context(a.environment, out.strip(), a.storage_account)
        results = run_probes(matrix, ctx, runner, isolated=a.isolated_probe_job)
        results.append(registry_push_probe(ctx, runner, http))
        if a.same_image_confirm:
            if a.same_image_confirm != f"PROBE-SAME-IMAGE-{a.environment}":
                print("FAIL same-image probe requires confirm=PROBE-SAME-IMAGE-<environment>")
                return 1
            results += same_image_probe(ctx, runner)
        results += evaluate_oidc(dict(item.split("=", 1) for item in a.foreign_login))
        ok, lines = summarize(results)
    elif a.cmd == "assignments":
        findings = evaluate_assignments(json.loads(a.assignments_json), environment=a.environment,
                                        forbidden=matrix["forbiddenRoles"], allowed=matrix["allowedRoles"])
        ok, lines = not findings, findings or ["PASS no forbidden, unexpected, cross-environment or over-scoped assignment"]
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
