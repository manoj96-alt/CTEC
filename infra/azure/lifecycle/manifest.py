"""AZCO-I3 recovery manifest: capture, validation, Resume parameters, revision
integrity and attestation policy (CDD-095 s.14; CDD-097 s.6, s.8, s.10.2, s.12;
E97-1 C-6).

Pure functions over plain data. No Azure, network, subprocess or clock I/O:
az_lifecycle_ops.sh observes Azure and passes JSON in through lifecycle_cli.py.
Every unknown or malformed input is a refusal. A manifest instance is
OPERATIONALLY-SENSITIVE and is never printed; only its SHA-256 (PUBLIC-SAFE by
design, CDD-095 s.17) and refusal reasons (no values) leave this module.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import hibernation_targets as tg

SCHEMA_PATH = Path(__file__).with_name("manifest_schema.json")
SCHEMA_VERSION = "azco-manifest/v1"
PREDICATE_TYPE = "https://noetva.ai/azco/manifest/v1"
PREDICATE_SCHEMA = "azco-manifest-attestation/v1"
SIGNER_WORKFLOW = "manoj96-alt/CTEC/.github/workflows/azure-lifecycle-hibernate.yml"
SOURCE_REF = "refs/heads/main"

# The Resume template (app-tier-resume.bicep) reproduces exactly these backend
# settings; a live value it cannot reproduce is refused at capture (I2-A01).
BACKEND_PLAIN_ENV = ("CTEC_ENVIRONMENT", "CTEC_LOG_LEVEL", "CTEC_CORS_ORIGINS", "CTEC_OIDC_ISSUER", "CTEC_OIDC_AUDIENCE",
                     "CTEC_OIDC_JWKS_URL", "CTEC_OIDC_SCOPE_CLAIM", "CTEC_OIDC_TENANT_CLAIM", "CTEC_RUNTIME_HANDOFF_KEY_ID")
BACKEND_FIXED_ENV = {"CTEC_ENVIRONMENT": "development", "CTEC_LOG_LEVEL": "INFO", "CTEC_RUNTIME_HANDOFF_KEY_ID": "primary"}
BACKEND_SECRETS = {("ctec-database-url", "CTEC_DATABASE_URL", "ctec-database-url"),
                   ("ctec-runtime-handoff-key", "CTEC_RUNTIME_HANDOFF_KEY", "ctec-runtime-handoff-key")}
MIGRATE_SECRETS = {("ctec-database-url", "CTEC_DATABASE_URL", "ctec-migration-database-url")}
GOLDEN_SECRETS = {("ctec-database-url", "CTEC_DATABASE_URL", "ctec-database-url")}
BACKEND_COMMAND = ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
SUFFIX = re.compile(r"^azco-[1-9][0-9]{0,5}$")

# CDD-095 s.14.2 secret-value scanner: credential shapes never allowed anywhere in a manifest.
SECRET_PATTERNS = [
    re.compile(r"://[^/\s\"]*:[^@/\s\"]*@"),
    re.compile(r"AccountKey=", re.IGNORECASE),
    re.compile(r"[?&]sig=", re.IGNORECASE),
    re.compile(r"SharedAccessSignature", re.IGNORECASE),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\."),
    re.compile(r"\"(password|passwd|pwd|secret|clientSecret|value)\"\s*:", re.IGNORECASE),
    re.compile(r"(password|pwd)=[^&\s\"]+", re.IGNORECASE),
]


class ManifestRefused(Exception):
    pass


# ---- strict JSON-schema subset (no third-party dependency) ------------------

_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


def _is_type(value, name: str) -> bool:
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, _TYPES[name])


SUPPORTED_KEYWORDS = {"$schema", "$id", "$ref", "$defs", "title", "description", "type", "const", "enum", "pattern",
                      "required", "properties", "additionalProperties", "items", "minimum", "maximum", "minItems", "maxItems"}


def unsupported_keywords(schema: dict) -> set[str]:
    found: set[str] = set()

    def walk(node, in_properties=False):
        if isinstance(node, dict):
            for k, v in node.items():
                if not in_properties:
                    if k not in SUPPORTED_KEYWORDS:
                        found.add(k)
                walk(v, in_properties=(k in ("properties", "$defs") and not in_properties))
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(schema)
    return found


def schema_violations(instance, schema: dict, root: dict | None = None, path: str = "$") -> list[str]:
    root = root or schema
    if "$ref" in schema:
        ref = schema["$ref"]
        if not ref.startswith("#/$defs/"):
            return [f"{path}: unsupported $ref"]
        return schema_violations(instance, root["$defs"][ref[len("#/$defs/"):]], root, path)
    out: list[str] = []
    if "const" in schema and instance != schema["const"]:
        return [f"{path}: must equal the constant"]
    if "enum" in schema and instance not in schema["enum"]:
        return [f"{path}: not an allowed value"]
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is_type(instance, t) for t in types):
            return [f"{path}: wrong type"]
    if isinstance(instance, str) and "pattern" in schema and not re.search(schema["pattern"], instance):
        out.append(f"{path}: does not match the required pattern")
    if isinstance(instance, int) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            out.append(f"{path}: below minimum")
        if "maximum" in schema and instance > schema["maximum"]:
            out.append(f"{path}: above maximum")
    if isinstance(instance, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in instance:
                out.append(f"{path}.{key}: required")
        if schema.get("additionalProperties") is False:
            out += [f"{path}.{k}: additional property" for k in instance if k not in props]
        for key, sub in props.items():
            if key in instance:
                out += schema_violations(instance[key], sub, root, f"{path}.{key}")
    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            out.append(f"{path}: too few items")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            out.append(f"{path}: too many items")
        if "items" in schema:
            for i, item in enumerate(instance):
                out += schema_violations(item, schema["items"], root, f"{path}[{i}]")
    return out


def load_schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text())


def secret_findings(text: str) -> list[str]:
    return [f"secret-like content ({p.pattern[:24]}...)" for p in SECRET_PATTERNS if p.search(text)]


# ---- canonical bytes and digest ---------------------------------------------

def canonical_bytes(manifest: dict) -> bytes:
    return json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---- capture ------------------------------------------------------------------

def _props(doc: dict) -> dict:
    return (doc or {}).get("properties") or {}


def _container(doc: dict) -> dict:
    containers = (_props(doc).get("template") or {}).get("containers") or []
    if len(containers) != 1:
        raise ManifestRefused("each workload must run exactly one container")
    return containers[0]


def _digest_of(image: str, acr: str, repository: str) -> str:
    prefix = f"{acr}.azurecr.io/{repository}@"
    if not isinstance(image, str) or not image.startswith(prefix) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image[len(prefix):]):
        raise ManifestRefused(f"{repository}: the live image is not a digest in this environment's registry")
    return image[len(prefix):]


def _single_identity(doc: dict) -> str:
    ids = list(((doc or {}).get("identity") or {}).get("userAssignedIdentities") or {})
    if len(ids) != 1:
        raise ManifestRefused("each workload must carry exactly one user-assigned identity (E-8)")
    return ids[0]


def _secret_refs(doc: dict, identity: str) -> list[dict]:
    secrets = (_props(doc).get("configuration") or {}).get("secrets") or []
    env = {e.get("secretRef"): e.get("name") for e in _container(doc).get("env") or [] if e.get("secretRef")}
    refs = []
    for s in secrets:
        if s.get("value") is not None or not s.get("keyVaultUrl"):
            raise ManifestRefused("an inline (non-Key Vault) secret exists; refusing capture")
        if (s.get("identity") or "").lower() != identity.lower():
            raise ManifestRefused("a secret reference resolves through another identity")
        refs.append({"name": s["name"], "envName": env.get(s["name"], ""), "keyVaultUrl": s["keyVaultUrl"], "identityId": s["identity"]})
    return sorted(refs, key=lambda r: r["name"])


def build_manifest(*, environment: str, generation: int, operation_id: str, captured_at: str, run_id: str,
                   subscription_id: str, observed: dict, verify_image: str, verify_contract_sha256: str,
                   trusted_fingerprint: dict) -> dict:
    """`observed` holds the live `show` documents: backend, frontend, migrate,
    goldenRestore (demo; else None), dbVerify, environment (managed environment),
    migrationAlert ({enabled}), accessRestoration ({c1Join, c3SecRef, assignments}),
    inventory ({LIFECYCLE: part, HIBERNATION: part}; E97-2 s.4.5), customDomains
    ({frontend:{hostname, certificateName}, backend:{...}})."""
    acr = tg.acr_name(environment)
    backend, frontend, migrate = observed["backend"], observed["frontend"], observed["migrate"]
    golden = observed.get("goldenRestore")
    if (environment == "demo") != (golden is not None):
        raise ManifestRefused("the golden-restore job must exist exactly in demo")
    benv = {e.get("name"): e.get("value") for e in _container(backend).get("env") or [] if e.get("value") is not None}
    images = {
        "backend": _digest_of(_container(backend).get("image"), acr, "noetva/backend"),
        "frontend": _digest_of(_container(frontend).get("image"), acr, "noetva/frontend"),
        "migrate": _digest_of(_container(migrate).get("image"), acr, "noetva/backend"),
        "goldenRestore": _digest_of(_container(golden).get("image"), acr, "noetva/backend") if golden else None,
        "dbVerify": _container(observed["dbVerify"]).get("image"),
    }
    identities = {"backend": _single_identity(backend), "frontend": _single_identity(frontend),
                  "migration": _single_identity(migrate), "goldenRestore": _single_identity(golden) if golden else None}
    scale = {f"{app}{k}": ((_props(doc).get("template") or {}).get("scale") or {}).get(f"{k[0].lower()}{k[1:]}")
             for app, doc in (("backend", backend), ("frontend", frontend)) for k in ("MinReplicas", "MaxReplicas")}
    locks = [{"repository": "noetva/backend", "digest": images["backend"]},
             {"repository": "noetva/frontend", "digest": images["frontend"]},
             {"repository": "noetva/backend", "digest": images["migrate"]}]
    if images["goldenRestore"]:
        locks.append({"repository": "noetva/backend", "digest": images["goldenRestore"]})
    vrepo, _, vdigest = (verify_image or "").partition("@")
    locks.append({"repository": vrepo.split(".azurecr.io/", 1)[-1], "digest": vdigest})
    unique_locks = sorted({(lk["repository"], lk["digest"]) for lk in locks})
    inventory = observed["inventory"]
    inventory_digest = inventory_digests(environment, inventory.get("LIFECYCLE"), inventory.get("HIBERNATION"))
    manifest = {
        "schemaVersion": SCHEMA_VERSION,
        "environment": environment,
        "generation": generation,
        "operationId": operation_id,
        "capturedAt": captured_at,
        "capturedByRunId": run_id,
        "subscriptionIdSha256": sha256_hex(subscription_id.encode()),
        "images": images,
        "identities": identities,
        "backend": {"oidcIssuer": benv.get("CTEC_OIDC_ISSUER"), "oidcAudience": benv.get("CTEC_OIDC_AUDIENCE"),
                    "oidcJwksUrl": benv.get("CTEC_OIDC_JWKS_URL"), "oidcScopeClaim": benv.get("CTEC_OIDC_SCOPE_CLAIM"),
                    "oidcTenantClaim": benv.get("CTEC_OIDC_TENANT_CLAIM"), "corsOrigins": benv.get("CTEC_CORS_ORIGINS")},
        "scale": scale,
        "secretRefs": {"backend": _secret_refs(backend, identities["backend"]), "migrate": _secret_refs(migrate, identities["migration"]),
                       "goldenRestore": _secret_refs(golden, identities["goldenRestore"]) if golden else []},
        "customDomains": observed["customDomains"],
        "customDomainVerificationId": (_props(observed["environment"]).get("customDomainConfiguration") or {}).get("customDomainVerificationId")
        or _props(observed["environment"]).get("customDomainVerificationId"),
        "migrationAlert": {"name": tg.migration_alert_name(environment), "priorEnabled": observed["migrationAlert"]["enabled"]},
        "acrLocks": [{"repository": r, "digest": d} for r, d in unique_locks],
        "accessRestoration": observed["accessRestoration"],
        "persistentInventory": inventory_digest,
        "trustedFingerprint": trusted_fingerprint,
        "dbVerifyContractSha256": verify_contract_sha256,
        "excluded": [name for _, name in tg.EXCLUDED[environment]],
    }
    capture_reasons = _capture_semantics(backend, benv, environment)
    capture_reasons += secret_references_present(environment, manifest, inventory.get("LIFECYCLE") or {})
    if capture_reasons:
        raise ManifestRefused("; ".join(capture_reasons))
    return manifest


def _capture_semantics(backend: dict, benv: dict, environment: str) -> list[str]:
    reasons = []
    names = [e.get("name") for e in _container(backend).get("env") or [] if e.get("value") is not None]
    if sorted(names) != sorted(BACKEND_PLAIN_ENV):
        reasons.append("the backend plain environment names differ from the Resume template")
    for k, v in BACKEND_FIXED_ENV.items():
        if benv.get(k) != v:
            reasons.append(f"backend {k} differs from the Resume template value")
    if _container(backend).get("command") != BACKEND_COMMAND:
        reasons.append("the backend command is not the pinned uvicorn command (no migration on start)")
    return reasons


# ---- validation (CDD-095 s.14.2) ---------------------------------------------

def validate_manifest(manifest: dict, *, environment: str, verify_image: str, verify_contract_sha256: str,
                      subscription_id_sha256: str | None) -> list[str]:
    reasons = schema_violations(manifest, load_schema())
    text = json.dumps(manifest, sort_keys=True)
    reasons += secret_findings(text)
    if re.search(r"\b(prod|production|staging)\b", text.replace("noetva-dev", "").replace("noetva-demo", ""), re.IGNORECASE):
        reasons.append("a production or staging reference is present")
    if reasons:
        return reasons
    env = manifest["environment"]
    if env != environment:
        reasons.append("the manifest environment differs from the workflow environment")
    other = "demo" if env == "dev" else "dev"
    if f"noetva-{other}-" in text or f"rg-noetva-{other}" in text or f"noetva{other}eus2" in text:
        reasons.append("a cross-environment reference is present")
    if subscription_id_sha256 is None or manifest["subscriptionIdSha256"] != subscription_id_sha256:
        reasons.append("the subscription hash is unset or differs")
    if manifest["images"]["dbVerify"] != verify_image or manifest["dbVerifyContractSha256"] != verify_contract_sha256:
        reasons.append("the db-verify image or contract differs from the pinned values")
    if (env == "demo") != (manifest["images"]["goldenRestore"] is not None):
        reasons.append("golden-restore must exist exactly in demo")
    hosts = tg.STABLE_HOSTNAMES[env]
    for app in ("frontend", "backend"):
        if manifest["customDomains"][app]["hostname"] != hosts[app]:
            reasons.append(f"the {app} hostname is not the G-1 hostname")
    try:
        cors = json.loads(manifest["backend"]["corsOrigins"])
    except ValueError:
        cors = None
    if not isinstance(cors, list) or not cors or any(not isinstance(o, str) or not o.startswith("https://") or "*" in o for o in cors) \
            or f"https://{hosts['frontend']}" not in cors:
        reasons.append("CORS origins must be https only, without a wildcard, and include the stable frontend origin")
    if manifest["identities"]["backend"].rsplit("/", 1)[-1] != f"noetva-{env}-eus2-id-backend" \
            or manifest["identities"]["frontend"].rsplit("/", 1)[-1] != f"noetva-{env}-eus2-id-frontend" \
            or manifest["identities"]["migration"].rsplit("/", 1)[-1] != f"noetva-{env}-eus2-id-migration":
        reasons.append("E-8: an identity attachment differs from the template mapping")
    if env == "demo" and manifest["identities"]["goldenRestore"] != manifest["identities"]["backend"]:
        reasons.append("E-8: golden restore must run as the backend identity")
    expected = {
        "backend": BACKEND_SECRETS, "migrate": MIGRATE_SECRETS, "goldenRestore": GOLDEN_SECRETS if env == "demo" else set()}
    for wl, want in expected.items():
        got = {(r["name"], r["envName"], r["keyVaultUrl"].rsplit("/", 1)[-1]) for r in manifest["secretRefs"][wl]}
        if got != want:
            reasons.append(f"{wl}: the named-secret references differ from the template (CDD-096 s.10.1)")
    contract = tg.access_restoration_contract(env, c1_join=manifest["accessRestoration"]["c1Join"],
                                              c3_secref=manifest["accessRestoration"]["c3SecRef"])
    got = sorted((a["principalKey"], a["roleName"], a["scopeType"], a["scopeName"]) for a in manifest["accessRestoration"]["assignments"])
    if got != contract:
        reasons.append("E-9: the captured access-restoration set differs from the declared contract")
    if manifest["migrationAlert"]["name"] != tg.migration_alert_name(env):
        reasons.append("the migration alert is not this environment's")
    if manifest["excluded"] != [name for _, name in tg.EXCLUDED[env]]:
        reasons.append("the excluded set differs")
    return reasons


# ---- Resume parameters (app-tier-resume.bicep) --------------------------------

STAGES = ("None", "Disabled", "SniEnabled")


def resume_parameters(manifest: dict, *, stage: str, revision_suffix: str) -> dict:
    if stage not in STAGES:
        raise ManifestRefused(f"unknown binding stage {stage!r}")
    if not SUFFIX.match(revision_suffix) or revision_suffix != f"azco-{manifest['generation']}":
        raise ManifestRefused("the revision suffix must be azco-<this manifest's generation>")
    b, sc, cd = manifest["backend"], manifest["scale"], manifest["customDomains"]
    values = {
        "environmentName": manifest["environment"],
        "backendImageDigest": manifest["images"]["backend"],
        "frontendImageDigest": manifest["images"]["frontend"],
        "migrateImageDigest": manifest["images"]["migrate"],
        "goldenRestoreImageDigest": manifest["images"]["goldenRestore"] or "",
        "oidcIssuer": b["oidcIssuer"], "oidcAudience": b["oidcAudience"], "oidcJwksUrl": b["oidcJwksUrl"],
        "oidcScopeClaim": b["oidcScopeClaim"], "oidcTenantClaim": b["oidcTenantClaim"], "corsOrigins": b["corsOrigins"],
        "backendMinReplicas": sc["backendMinReplicas"], "backendMaxReplicas": sc["backendMaxReplicas"],
        "frontendMinReplicas": sc["frontendMinReplicas"], "frontendMaxReplicas": sc["frontendMaxReplicas"],
        "frontendCustomDomainBinding": stage, "backendCustomDomainBinding": stage,
        "frontendCertificateName": cd["frontend"]["certificateName"] if stage == "SniEnabled" else "",
        "backendCertificateName": cd["backend"]["certificateName"] if stage == "SniEnabled" else "",
        "revisionSuffix": revision_suffix,
    }
    return {"$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#",
            "contentVersion": "1.0.0.0", "parameters": {k: {"value": v} for k, v in values.items()}}


# ---- AM-R1 revision integrity (CDD-097 s.6.2) ---------------------------------

def _num(v) -> str:
    try:
        return format(float(v), "g")
    except (TypeError, ValueError):
        return str(v)


def project_template(template: dict) -> dict:
    """Normalized complete revision-scoped configuration: every field the Resume
    template sets, plus exact counts/lists of anything that could add code or data
    paths (init containers, volumes, service binds). Read-only server defaults are dropped."""
    def container(c: dict) -> dict:
        return {
            "name": c.get("name"), "image": c.get("image"), "command": c.get("command") or None, "args": c.get("args") or None,
            "env": sorted([e.get("name"), e.get("value"), e.get("secretRef")] for e in c.get("env") or []),
            "resources": {"cpu": _num((c.get("resources") or {}).get("cpu")), "memory": (c.get("resources") or {}).get("memory")},
            "probes": sorted([p.get("type"), (p.get("httpGet") or {}).get("path"), (p.get("httpGet") or {}).get("port")]
                             for p in c.get("probes") or []),
            "volumeMounts": sorted(json.dumps(v, sort_keys=True) for v in c.get("volumeMounts") or []),
        }
    scale = template.get("scale") or {}
    return {
        "revisionSuffix": template.get("revisionSuffix") or None,
        "containers": [container(c) for c in template.get("containers") or []],
        "initContainers": [container(c) for c in template.get("initContainers") or []],
        "volumes": sorted(json.dumps(v, sort_keys=True) for v in template.get("volumes") or []),
        "serviceBinds": sorted(json.dumps(v, sort_keys=True) for v in template.get("serviceBinds") or []),
        "scale": {"minReplicas": scale.get("minReplicas"), "maxReplicas": scale.get("maxReplicas"),
                  "rules": sorted([r.get("name"), ((r.get("http") or {}).get("metadata") or {}).get("concurrentRequests")]
                                  for r in scale.get("rules") or [])},
    }


def project_app_config(doc: dict, *, include_domains: bool = True) -> dict:
    props = _props(doc)
    cfg = props.get("configuration") or {}
    ingress = cfg.get("ingress") or {}
    out = {
        "identities": sorted(k.lower() for k in ((doc.get("identity") or {}).get("userAssignedIdentities") or {})),
        "workloadProfileName": props.get("workloadProfileName"),
        "activeRevisionsMode": (cfg.get("activeRevisionsMode") or "").lower(),
        "registries": sorted([(r.get("server") or "").lower(), (r.get("identity") or "").lower()] for r in cfg.get("registries") or []),
        "secrets": sorted([s.get("name"), s.get("keyVaultUrl"), (s.get("identity") or "").lower(), s.get("value") is not None]
                          for s in cfg.get("secrets") or []),
        "ingress": {"external": ingress.get("external"), "targetPort": ingress.get("targetPort"),
                    "transport": (ingress.get("transport") or "").lower(), "allowInsecure": bool(ingress.get("allowInsecure"))},
    }
    if include_domains:
        out["customDomains"] = sorted([d.get("name"), d.get("bindingType"), (d.get("certificateId") or "").rsplit("/", 1)[-1] or None]
                                      for d in ingress.get("customDomains") or [])
    return out


def _digest(obj) -> str:
    return sha256_hex(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode())


def expected_app(manifest: dict, app: str, *, stage: str) -> tuple[dict, dict]:
    """Expected (template, config) projections of `app` as app-tier-resume.bicep
    deploys it from this manifest (mirrors container-app.bicep; equality with the
    compiled template is a LOCAL check)."""
    env = manifest["environment"]
    p = tg.prefix(env)
    acr = f"{tg.acr_name(env)}.azurecr.io"
    kv = f"https://{p}-kv.vault.azure.net/secrets/"
    port = 8000 if app == "backend" else 3000
    name = f"{p}-{app}"
    identity = manifest["identities"][app]
    if app == "backend":
        b = manifest["backend"]
        plain = [("CTEC_ENVIRONMENT", "development"), ("CTEC_LOG_LEVEL", "INFO"), ("CTEC_CORS_ORIGINS", b["corsOrigins"]),
                 ("CTEC_OIDC_ISSUER", b["oidcIssuer"]), ("CTEC_OIDC_AUDIENCE", b["oidcAudience"]), ("CTEC_OIDC_JWKS_URL", b["oidcJwksUrl"]),
                 ("CTEC_OIDC_SCOPE_CLAIM", b["oidcScopeClaim"]), ("CTEC_OIDC_TENANT_CLAIM", b["oidcTenantClaim"]),
                 ("CTEC_RUNTIME_HANDOFF_KEY_ID", "primary")]
        env_vars = [{"name": k, "value": v} for k, v in plain] + [
            {"name": "CTEC_DATABASE_URL", "secretRef": "ctec-database-url"},
            {"name": "CTEC_RUNTIME_HANDOFF_KEY", "secretRef": "ctec-runtime-handoff-key"}]
        secrets = [{"name": "ctec-database-url", "keyVaultUrl": kv + "ctec-database-url", "identity": identity},
                   {"name": "ctec-runtime-handoff-key", "keyVaultUrl": kv + "ctec-runtime-handoff-key", "identity": identity}]
        command, image = BACKEND_COMMAND, f"{acr}/noetva/backend@{manifest['images']['backend']}"
    else:
        env_vars, secrets, command, image = [], [], None, f"{acr}/noetva/frontend@{manifest['images']['frontend']}"
    template = {
        "revisionSuffix": f"azco-{manifest['generation']}",
        "containers": [{"name": name, "image": image, "command": command, "resources": {"cpu": 0.5, "memory": "1Gi"}, "env": env_vars,
                        "probes": [{"type": "Liveness", "httpGet": {"path": "/health", "port": port}},
                                   {"type": "Startup", "httpGet": {"path": "/health", "port": port}}]}],
        "scale": {"minReplicas": manifest["scale"][f"{app}MinReplicas"], "maxReplicas": manifest["scale"][f"{app}MaxReplicas"],
                  "rules": [{"name": "http-concurrency", "http": {"metadata": {"concurrentRequests": "50"}}}]},
    }
    host = manifest["customDomains"][app]
    domains = [] if stage == "None" else [{"name": host["hostname"], "bindingType": "SniEnabled" if stage == "SniEnabled" else "Disabled",
                                           "certificateId": f"/x/managedCertificates/{host['certificateName']}" if stage == "SniEnabled" else None}]
    config_doc = {"identity": {"userAssignedIdentities": {identity: {}}},
                  "properties": {"workloadProfileName": "Consumption",
                                 "configuration": {"activeRevisionsMode": "Single", "registries": [{"server": acr, "identity": identity}],
                                                   "secrets": secrets,
                                                   "ingress": {"external": True, "targetPort": port, "transport": "auto",
                                                               "allowInsecure": False, "customDomains": domains}}}}
    return project_template(template), project_app_config(config_doc)


def revision_check(manifest: dict, app: str, *, stage: str, live_app: dict | None, live_revisions: list | None,
                   phase: str) -> tuple[str, list[str]]:
    """AM-R1. phase='pre' (before any deploy attempt) or 'post' (reconciliation).
    Returns (verdict, reasons): verdict in DEPLOY / NOOP_REPUT / REVISION_CONFLICT /
    APP_CONFIG_CONFLICT / RECONCILED / UNRECONCILED."""
    exp_template, exp_config = expected_app(manifest, app, stage=stage)
    expected_name = f"{tg.prefix(manifest['environment'])}-{app}--azco-{manifest['generation']}"
    if live_app is None:
        return ("DEPLOY", []) if phase == "pre" else ("UNRECONCILED", ["the app does not exist after the deployment"])
    if not isinstance(live_revisions, list):
        return ("REVISION_CONFLICT" if phase == "pre" else "UNRECONCILED"), ["revisions could not be listed"]
    names = sorted(r.get("name") for r in live_revisions)
    reasons = []
    if names != [expected_name]:
        reasons.append(f"revisions are not exactly [{expected_name}]")
    rev = next((r for r in live_revisions if r.get("name") == expected_name), None)
    if rev is None or project_template(_props(rev).get("template") or {}) != exp_template:
        reasons.append("the revision-scoped configuration differs from the approved configuration")
    if project_template(_props(live_app).get("template") or {}) != exp_template:
        reasons.append("the app template differs from the approved configuration")
    if reasons:
        return ("REVISION_CONFLICT" if phase == "pre" else "UNRECONCILED"), reasons
    config_reasons = []
    pre_stage_config = project_app_config(live_app, include_domains=False)
    if pre_stage_config != {k: v for k, v in exp_config.items() if k != "customDomains"}:
        config_reasons.append("the application-scope configuration differs from the approved configuration")
    if phase == "post":
        props = _props(live_app)
        if project_app_config(live_app) != exp_config:
            config_reasons.append("the custom-domain binding differs from this stage")
        if props.get("latestRevisionName") != expected_name or (props.get("latestReadyRevisionName") not in (None, expected_name)):
            config_reasons.append("the active revision is not the approved revision")
        if props.get("provisioningState") != "Succeeded" or _props(rev).get("provisioningState") not in ("Provisioned", None):
            config_reasons.append("the app or revision is not terminally provisioned")
        if config_reasons:
            return "UNRECONCILED", config_reasons
        return "RECONCILED", []
    if config_reasons:
        return "APP_CONFIG_CONFLICT", config_reasons
    return "NOOP_REPUT", []


# ---- attestation policy (CDD-097 s.12.2) --------------------------------------

def attestation_predicate(manifest: dict, *, blob_name: str, blob_version_id: str) -> dict:
    return {"schema": PREDICATE_SCHEMA, "environment": manifest["environment"], "generation": manifest["generation"],
            "operationId": manifest["operationId"], "manifestBlobName": blob_name, "manifestBlobVersionId": blob_version_id,
            "capturedAt": manifest["capturedAt"]}


def evaluate_attestation(verify_output: object, *, manifest_sha256: str, expected_predicate: dict) -> list[str]:
    """`verify_output` is `gh attestation verify --format json` (already verified
    by gh against signer workflow, ref, issuer, runner and predicate type). This
    adds the replay defence: subject digest and every predicate field must equal
    the protected state row. Any other shape is a refusal (UNPROVEN until V4)."""
    if not isinstance(verify_output, list) or not verify_output:
        return ["ATTESTATION_UNAVAILABLE: no verified attestation"]
    matched = False
    for item in verify_output:
        st = ((item or {}).get("verificationResult") or {}).get("statement") or {}
        if st.get("predicateType") != PREDICATE_TYPE:
            continue
        subjects = [((s or {}).get("digest") or {}).get("sha256") for s in st.get("subject") or []]
        if subjects == [manifest_sha256] and st.get("predicate") == expected_predicate:
            matched = True
    return [] if matched else ["ATTESTATION_MISMATCH: no attestation binds this digest to this operation and generation"]


# ---- E-10 persistent-inventory evidence (CDD-097 s.8; erratum E97-2 s.4.3-s.4.6) ----
# Establishes EXISTENCE (E) for every required PERMANENT resource of rg-noetva-<env>,
# plus the named configuration (C) and access (A) fields of the rows that carry them.
# It never establishes data integrity (that is the F9 fingerprint, E-11) and never the
# PostgreSQL configuration VALUES (that is the s.4.4 check at RESUME_VERIFYING).
# Every refusal reason is a code plus counts or row classes: no identifier, secret
# name, principal ID or budget detail ever leaves this module (s.4.6 "Output").

INVENTORY_SCHEMA = "azco-inventory/v1"
INVENTORY_LOGINS = ("LIFECYCLE", "HIBERNATION")
# Explicit per-row field allowlists (E97-2 s.4.5). Anything else is dropped before
# normalization; excluded volatile fields (PostgreSQL state, migration-alert enabled,
# changedTime, createdTime, tags, etag) are therefore never hashed.
LISTED_FIELDS = ("id", "type", "provisioningState")


class InventoryRefused(ManifestRefused):
    pass


def _refuse(code: str, detail: str) -> None:
    raise InventoryRefused(f"{code}: {detail}")


def canonical_id(resource_id: str) -> str:
    """Full ARM ID with keyword, provider-namespace and type segments lower-cased and
    names kept as returned (E97-2 s.4.6: types case-insensitive, names case-sensitive)."""
    if not isinstance(resource_id, str) or not resource_id.startswith("/subscriptions/"):
        _refuse("E10-INCOMPLETE", "a resource ID is missing or malformed")
    parts = resource_id.rstrip("/").split("/")
    if len(parts) < 5 or parts[3].lower() != "resourcegroups":
        _refuse("E10-INCOMPLETE", "a resource ID is not resource-group scoped")
    out = ["", "subscriptions", parts[2], "resourcegroups", parts[4]]
    rest = parts[5:]
    while rest:
        if rest[0].lower() != "providers" or len(rest) < 4:
            _refuse("E10-INCOMPLETE", "a resource ID has an unexpected shape")
        out += ["providers", rest[1].lower(), rest[2].lower(), rest[3]]
        rest = rest[4:]
        while len(rest) >= 2 and rest[0].lower() != "providers":
            out += [rest[0].lower(), rest[1]]
            rest = rest[2:]
        if len(rest) == 1:
            _refuse("E10-INCOMPLETE", "a resource ID has an unexpected shape")
    return "/".join(out)


def _rg_prefix(environment: str, rg_id: str) -> str:
    c = canonical_id(rg_id)
    if not c.endswith(f"/resourcegroups/{tg.resource_group(environment)}") or c.count("/") != 4:
        _refuse("E10-INCOMPLETE", "the resource-group read is not this environment's resource group")
    return c + "/"


def _under(prefix: str, resource_id: str) -> str:
    c = canonical_id(resource_id)
    if not c.startswith(prefix):
        _refuse("E10-SCOPE", "a captured resource is outside this environment's resource group")
    return c


def _required(section, name: str):
    if section is None:
        _refuse("E10-UNREADABLE", f"{name} could not be read")
    return section


def _state(value, name: str) -> str:
    if not isinstance(value, str) or not value:
        _refuse("E10-INCOMPLETE", f"{name} has no provisioningState")
    return value


def inventory_page_filter(kind: str, page: dict) -> dict:
    """One raw ARM list page (E97-2 s.4.2 P-4, P-5 and the R17 listing) -> the
    allowlisted rows and the nextLink. The raw page is consumed from a pipe and never
    stored or printed. A secret page whose item carries `properties.value` refuses
    (E10-KV-VALUE-PRESENT) without echoing anything (E97-2 s.4.3)."""
    if not isinstance(page, dict) or not isinstance(page.get("value"), list):
        _refuse("E10-INCOMPLETE", f"the {kind} page is malformed")
    rows = []
    for item in page["value"]:
        props = (item or {}).get("properties") or {}
        if kind == "kv-secrets":
            if "value" in props:
                _refuse("E10-KV-VALUE-PRESENT", "a secret list item carries a value; nothing is stored or printed")
            attrs = props.get("attributes") or {}
            if not isinstance(attrs.get("enabled"), bool) or attrs.get("updated") in (None, ""):
                _refuse("E10-INCOMPLETE", "a secret item lacks enabled/updated metadata")
            rows.append({"id": item.get("id"), "enabled": attrs["enabled"], "updated": attrs["updated"]})
        elif kind == "budgets":
            rows.append({"id": item.get("id")})
        elif kind == "role-assignments":
            rows.append({"id": item.get("id"), "principalId": props.get("principalId"),
                         "roleDefinitionId": props.get("roleDefinitionId"), "scope": props.get("scope")})
        else:
            _refuse("E10-INCOMPLETE", f"unknown page kind {kind!r}")
    next_link = page.get("nextLink")
    if next_link is not None and (not isinstance(next_link, str) or not next_link.startswith("https://management.azure.com/")):
        _refuse("E10-INCOMPLETE", "a nextLink does not point at Azure Resource Manager")
    return {"rows": rows, "nextLink": next_link}


def _row(cls: str, login: str, fields: dict) -> dict:
    return {"class": cls, "login": login, "fields": fields}


def _ephemeral_scope(prefix: str, environment: str, scope: str) -> bool:
    for rtype, name in tg.deletion_targets(environment):
        base = prefix + "providers/" + rtype.lower() + "/" + name
        if scope == base or scope.startswith(base + "/"):
            return True
    return False


def _subnet_fields(doc: dict, prefix: str, name: str) -> dict:
    sid = _under(prefix, _required(doc, name).get("id"))
    if not sid.endswith(f"/subnets/{name}"):
        _refuse("E10-MISSING", f"{name} is not the expected subnet")
    return {"id": sid, "provisioningState": _state(doc.get("provisioningState"), name),
            "delegations": sorted(str(d).lower() for d in doc.get("delegations") or []),
            "addressPrefix": doc.get("addressPrefix")}


def inventory_rows(environment: str, lifecycle: dict, hibernation: dict) -> list[dict]:
    """Build the normalized E-10 rows from the two login parts; refuse on anything
    missing, unreadable, incomplete, unclassified or out of scope."""
    names = tg.inventory_reads(environment)
    rows: list[dict] = []
    lifecycle = _required(lifecycle, "the LIFECYCLE inventory part")
    hibernation = _required(hibernation, "the HIBERNATION inventory part")
    rg = _required(lifecycle.get("resourceGroup"), "the resource group")
    prefix = _rg_prefix(environment, rg.get("id"))
    rows.append(_row("R1", "LIFECYCLE", {"id": prefix.rstrip("/"), "provisioningState": _state(rg.get("provisioningState"), "the resource group")}))

    # P-1 listing: classify every item; required PERMANENT top-level resources must all be present.
    listing = _required(lifecycle.get("listing"), "the resource-group listing")
    if not isinstance(listing, list):
        _refuse("E10-INCOMPLETE", "the resource-group listing is malformed")
    expected = {(t.lower(), n): cls for cls, t, n in tg.permanent_expected(environment)}
    seen: dict[tuple[str, str], dict] = {}
    unclassified = 0
    for item in listing:
        rid = _under(prefix, (item or {}).get("id"))
        provider_path = rid[len(prefix) + len("providers/"):].split("/")
        rtype = "/".join([provider_path[0]] + provider_path[1::2])
        rname = "/".join(provider_path[2::2])
        cls = tg.classify_listed(environment, rtype, rname)
        if cls == "UNCLASSIFIED":
            unclassified += 1
            continue
        if cls != "PERMANENT":
            continue
        key = (rtype.lower(), rname)
        if key in seen:
            _refuse("E10-INCOMPLETE", "the listing returned a resource twice")
        seen[key] = {"id": rid, "type": rtype.lower(), "provisioningState": _state((item or {}).get("provisioningState"), "a listed resource")}
    if unclassified:
        _refuse("E10-UNCLASSIFIED", f"{unclassified} listed resource(s) are not classified PERMANENT, EPHEMERAL or CONDITIONAL")
    missing = sorted({cls for key, cls in expected.items() if key not in seen})
    if missing:
        _refuse("E10-MISSING", f"required PERMANENT resource(s) absent from the listing (rows {', '.join(missing)})")
    identities = _required(lifecycle.get("identities"), "the identities")
    for key, fields in sorted(seen.items()):
        cls = expected[key]
        if cls == "R16":
            ident = identities.get(key[1]) if isinstance(identities, dict) else None
            if not ident or canonical_id(ident.get("id") or "") != fields["id"] or not ident.get("principalId"):
                _refuse("E10-UNREADABLE", "an identity principal could not be read")
            fields = dict(fields, principalId=ident["principalId"])
        rows.append(_row(cls, "LIFECYCLE", fields))
    by_type = {k[0]: v for k, v in seen.items()}

    # Direct reads (child and extension resources; E97-2 s.4.5 R7, R9, R12, R17, R18, R23).
    rows.append(_row("R7", "LIFECYCLE", _subnet_fields(lifecycle.get("subnetPostgres"), prefix, names["subnetPostgres"])))
    link = _required(lifecycle.get("dnsLink"), "the private DNS link")
    link_id = _under(prefix, link.get("id"))
    vnet_id = by_type["microsoft.network/virtualnetworks"]["id"]
    if not link_id.endswith(f"/virtualnetworklinks/{names['dnsLink']}") or canonical_id(link.get("virtualNetwork") or "") != vnet_id:
        _refuse("E10-MISSING", "the private DNS link is missing or not linked to this environment's VNet")
    rows.append(_row("R9", "LIFECYCLE", {"id": link_id, "provisioningState": _state(link.get("provisioningState"), "the DNS link"),
                                         "virtualNetwork": vnet_id, "registrationEnabled": bool(link.get("registrationEnabled"))}))
    vault_id = by_type["microsoft.keyvault/vaults"]["id"]
    for s in _required(lifecycle.get("secrets"), "the Key Vault secret metadata"):
        sid = _under(prefix, s.get("id"))
        if not sid.startswith(vault_id + "/secrets/") or not isinstance(s.get("enabled"), bool) or not s.get("updated"):
            _refuse("E10-INCOMPLETE", "a secret metadata row is malformed")
        rows.append(_row("R12", "LIFECYCLE", {"id": sid, "enabled": s["enabled"], "updated": str(s["updated"])}))
    for a in _required(lifecycle.get("roleAssignments"), "the role assignments"):
        raw_scope = str(a.get("scope") or "").rstrip("/")
        if not raw_scope:
            _refuse("E10-INCOMPLETE", "a role assignment has no scope")
        if not (raw_scope.lower() + "/").startswith(prefix.lower()):
            continue  # inherited from above the resource group: outside the scope (E97-2 s.4.7 operator boundary)
        scope = canonical_id(raw_scope)
        if _ephemeral_scope(prefix, environment, scope):
            continue  # at an EPHEMERAL scope: deleted with it, re-applied at the access checkpoint (s.10.2)
        if not a.get("principalId") or not a.get("roleDefinitionId") or not a.get("id"):
            _refuse("E10-INCOMPLETE", "a role assignment row is malformed")
        rows.append(_row("R17", "LIFECYCLE", {"id": canonical_id(a["id"]), "principalId": a["principalId"],
                                              "roleDefinitionId": str(a["roleDefinitionId"]).lower(), "scope": scope}))
    policy = _required(lifecycle.get("policyAssignment"), "the H-12 policy assignment")
    policy_id = _under(prefix, policy.get("id"))
    if not policy_id.endswith(f"/policyassignments/{names['policyAssignment']}") or not policy.get("policyDefinitionId"):
        _refuse("E10-MISSING", "the H-12 policy assignment is missing")
    rows.append(_row("R18", "LIFECYCLE", {"id": policy_id, "policyDefinitionId": str(policy["policyDefinitionId"]).lower(),
                                          "enforcementMode": policy.get("enforcementMode")}))
    for b in _required(lifecycle.get("budgets"), "the budgets"):
        rows.append(_row("R23", "LIFECYCLE", {"id": _under(prefix, b.get("id"))}))

    # HIBERNATION part (R6, R15).
    rows.append(_row("R6", "HIBERNATION", _subnet_fields(hibernation.get("subnetContainerApps"), prefix, names["subnetContainerApps"])))
    workspace_id = by_type["microsoft.operationalinsights/workspaces"]["id"]
    diags = _required(hibernation.get("diagnosticSettings"), "the diagnostic settings")
    for parent_key, parent_id in (("keyVault", vault_id), ("registry", by_type["microsoft.containerregistry/registries"]["id"])):
        d = _required(diags.get(parent_key), f"the {parent_key} diagnostic setting")
        did = canonical_id(d.get("id") or "")
        if not did.startswith(parent_id + "/providers/microsoft.insights/diagnosticsettings/") \
                or canonical_id(d.get("workspaceId") or "") != workspace_id:
            _refuse("E10-MISSING", f"the {parent_key} diagnostic setting is missing or not sent to the workload workspace")
        rows.append(_row("R15", "HIBERNATION", {"id": did, "workspaceId": workspace_id}))
    ids = [r["fields"]["id"].lower() for r in rows]
    if len(ids) != len(set(ids)):
        _refuse("E10-INCOMPLETE", "duplicate rows")
    return sorted(rows, key=lambda r: r["fields"]["id"].lower())


def _digest_rows(rows: list[dict]) -> str:
    return sha256_hex(json.dumps(rows, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode())


def inventory_digests(environment: str, lifecycle: dict, hibernation: dict) -> dict:
    """The manifest's `persistentInventory` object: digests only."""
    rows = inventory_rows(environment, lifecycle, hibernation)
    doc = {"schema": INVENTORY_SCHEMA, "environment": environment, "rows": rows}
    return {"schema": INVENTORY_SCHEMA, "sha256": _digest_rows([doc]),
            "parts": {login: _digest_rows([r for r in rows if r["login"] == login]) for login in INVENTORY_LOGINS},
            "rowCount": len(rows), "rowDigests": sorted(_digest_rows([r]) for r in rows)}


def secret_references_present(environment: str, manifest_like: dict, lifecycle: dict) -> list[str]:
    """Every named Key Vault secret the recreated workloads reference must be captured
    and enabled (R12; a precondition of the capture, not a value check)."""
    vault = f"{tg.prefix(environment)}-kv"
    captured = {}
    for s in lifecycle.get("secrets") or []:
        rid = canonical_id(s.get("id") or "")
        if f"/providers/microsoft.keyvault/vaults/{vault}/secrets/" in rid:
            captured[rid.rsplit("/", 1)[-1]] = s.get("enabled")
    wanted = {r["keyVaultUrl"].rsplit("/", 1)[-1] for refs in manifest_like["secretRefs"].values() for r in refs}
    missing = sorted(n for n in wanted if captured.get(n) is not True)
    return [f"E10-SECRET-REFERENCE: {len(missing)} referenced secret(s) are not present and enabled"] if missing else []


def inventory_recompute(manifest: dict, environment: str, lifecycle: dict, hibernation: dict) -> list[str]:
    """Resume entry / V5: the fresh digests must equal the captured ones exactly."""
    fresh = inventory_digests(environment, lifecycle, hibernation)
    captured = manifest["persistentInventory"]
    if fresh["sha256"] == captured["sha256"]:
        return []
    changed = len(set(fresh["rowDigests"]) ^ set(captured["rowDigests"]))
    parts = sorted(k for k in INVENTORY_LOGINS if fresh["parts"][k] != captured["parts"][k])
    return [f"E10-RECOMPUTE-MISMATCH: {changed} row digest(s) differ (parts: {', '.join(parts) or 'none'}; "
            f"rows {captured['rowCount']} -> {fresh['rowCount']})"]


# ---- E97-2 s.4.4 PostgreSQL configuration contract (P-7; Resume only) ----------
# The two governed parameters of infra/azure/modules/postgresql.bicep (main). A static
# check (S-PG-1) asserts these constants equal the Bicep declarations; nothing here
# captures a baseline or introduces a value.
PG_GOVERNED_CONFIGURATION = {"require_secure_transport": "on", "azure.extensions": "pgcrypto"}


def evaluate_pg_configuration(observed: dict) -> list[str]:
    """`observed`: {name: value-or-None}. Reason codes name the parameter, never a value."""
    reasons = []
    for name, want in PG_GOVERNED_CONFIGURATION.items():
        got = observed.get(name) if isinstance(observed, dict) else None
        if not isinstance(got, str):
            reasons.append(f"PG_CONFIG_UNREADABLE: {name}")
        elif name == "azure.extensions":
            if {t.strip().lower() for t in got.split(",") if t.strip()} != {t.strip() for t in want.split(",")}:
                reasons.append(f"PG_CONFIG_MISMATCH: {name}")
        elif got.strip().lower() != want:
            reasons.append(f"PG_CONFIG_MISMATCH: {name}")
    return reasons


# ---- access restoration (CDD-097 s.10.2) --------------------------------------

def _scope_is(scope: str | None, env: str, name: str) -> bool:
    """Exactly an ephemeral resource scope of THIS environment (never inherited)."""
    if not scope:
        return False
    parts = scope.split("/")
    return (len(parts) == 9 and parts[1] == "subscriptions" and parts[3].lower() == "resourcegroups"
            and parts[4] == tg.resource_group(env) and parts[5] == "providers" and parts[8] == name
            and f"{parts[6]}/{parts[7]}".lower() in {t.lower() for t, n in tg.ephemeral_scopes(env) if n == name})


def evaluate_access_restoration(manifest: dict, observed: dict, *, other_env_principals: list[str]) -> list[str]:
    """`observed`: {scopeName: [{principalId, roleDefinitionId, principalType, scope}]}
    -- assignments listed at EXACTLY each ephemeral scope (no inherited ones).
    Expected = the manifest's captured set (already equal to the declared contract)."""
    env = manifest["environment"]
    expected: dict[str, set] = {name: set() for _, name in tg.ephemeral_scopes(env)}
    for a in manifest["accessRestoration"]["assignments"]:
        expected.setdefault(a["scopeName"], set()).add((a["principalId"], a["roleDefinitionId"], "ServicePrincipal"))
    reasons = []
    for scope, want in sorted(expected.items()):
        rows = observed.get(scope)
        if rows is None:
            reasons.append(f"{scope}: assignments could not be listed")
            continue
        exact = [r for r in rows if _scope_is(r.get("scope"), env, scope)]
        got = {(r.get("principalId"), r.get("roleDefinitionId"), r.get("principalType")) for r in exact}
        if got != want:
            reasons.append(f"{scope}: assignments differ from the exact contract ({len(got - want)} unexpected, {len(want - got)} missing)")
        if any(r.get("principalId") in other_env_principals for r in rows):
            reasons.append(f"{scope}: a principal of the other environment is assigned")
        if len(exact) != len(rows):
            reasons.append(f"{scope}: a listed assignment is not at exactly this scope")
    return reasons
