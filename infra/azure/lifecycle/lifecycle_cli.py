"""CLI bridge from az_lifecycle_ops.sh (bash) to the pure decision modules
lifecycle_controller.py and ownership.py (CDD-095 AZCO-I1).

Every subcommand prints exactly ONE JSON object on stdout. Exit 0 = the
decision allows the action; exit 1 = refusal, with {"error": ...}. The shell
never re-derives a decision. All emitted values are PUBLIC-SAFE (state names,
timestamps, operation IDs, fencing tokens, hashes); nothing secret is read.

An absent lifecycle state row (`{}`) is UNINITIALIZED: every command except
`adopt-dormant` refuses it (CDD-095 A-05, L-20).
"""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import fields, replace
from datetime import datetime, timezone

import ownership as own
from lifecycle_controller import (
    INTEGRITY_FAILURE_VERDICTS,
    AbandonedAction,
    AdoptionEvidence,
    FingerprintVerdict,
    LifecycleRow,
    LifecycleState,
    LockConflict,
    ReadyEvidence,
    StopPreconditions,
    TransitionRefused,
    Uninitialized,
    abandoned_operation_action,
    apply_transition,
    guard_fingerprint_transition,
    integrity_unresolved,
    stop_mode,
    baseline_allowed,
    can_extend,
    classify_postgres,
    compare_fingerprints,
    compute_db_auto_restart_risk_at,
    compute_ttl_expiry,
    deployment_in_progress,
    evaluate_adoption,
    evaluate_ready,
    evaluate_stop_preconditions,
    extend_ttl,
    is_hold_active,
    migration_job_running,
    parse_timestamp,
    sweep_decision,
    validate_environment,
    validate_hold_until,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _camel(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(p.capitalize() for p in rest)


_DATETIME_FIELDS = {f.name for f in fields(LifecycleRow) if "datetime" in str(f.type)}
_ENTITY_FIELDS = [f.name for f in fields(LifecycleRow) if f.name not in ("etag",)]


def row_from_entity(environment: str, data: dict) -> LifecycleRow:
    """L-20: `{}` means the row is absent -> Uninitialized, never DORMANT."""
    if not data:
        raise Uninitialized(f"no lifecycle row exists for {environment}: run reconcile/adopt-dormant")
    if not data.get("etag"):
        raise LockConflict("lifecycle row was read without an ETag; refusing to proceed")
    kwargs: dict = {"environment": environment, "state": LifecycleState(data["state"]), "etag": data["etag"]}
    for name in _ENTITY_FIELDS:
        if name in ("environment", "state"):
            continue
        raw = data.get(_camel(name))
        if raw in (None, ""):
            continue
        kwargs[name] = parse_timestamp(raw) if name in _DATETIME_FIELDS else raw
    row = LifecycleRow(**kwargs)
    validate_environment(row.environment)
    return row


def row_to_entity(row: LifecycleRow) -> dict:
    out = {}
    for name in _ENTITY_FIELDS:
        value = getattr(row, name)
        if isinstance(value, datetime):
            value = value.isoformat()
        elif isinstance(value, LifecycleState):
            value = value.value
        out[_camel(name)] = value
    return out


def _load(raw: str | None) -> dict:
    return json.loads(raw) if raw else {}


# ---- state transitions and metadata ------------------------------------------

def cmd_apply_transition(a) -> dict:
    row = row_from_entity(a.environment, _load(a.current_row_json))
    _require_ownership(a)
    target = LifecycleState(a.target)
    guard_fingerprint_transition(row, target, operation_id=a.operation_id, records_fingerprint=bool(a.fingerprint_evidence_json),
                                 baseline_origin=a.baseline_origin)
    new = apply_transition(row, target, expected_etag=row.etag, new_etag="pending", actor=a.actor,
                           now=_now(), workflow_run_id=a.workflow_run_id, error=a.error)
    updates: dict = {"operation_id": a.operation_id, "last_operation_kind": a.operation_kind}
    if target in (LifecycleState.START_REQUESTED, LifecycleState.DORMANT):
        # A new Start must re-verify; a DORMANT row has consumed (or never had) its verified chain.
        updates["data_verified_operation_id"] = None
    if a.ttl_expires_at:
        updates["ttl_expires_at"] = parse_timestamp(a.ttl_expires_at)
    if a.target == LifecycleState.DORMANT.value:
        stopped = parse_timestamp(a.pg_stopped_at) if a.pg_stopped_at else None
        # Unknown stop time is pessimistic (as for adoption): risk "now".
        updates.update(pg_stopped_at=stopped, db_auto_restart_risk_at=compute_db_auto_restart_risk_at(stopped) if stopped else _now(),
                       pg_monitor_state=None, pg_monitor_observed_at=None, ttl_expires_at=None)
    if a.fingerprint_evidence_json:
        updates.update(_fingerprint_fields(json.loads(a.fingerprint_evidence_json), a.verify_image, a.baseline_origin))
    if a.verify_execution_name:
        # Records that THIS operation's db-verify evidence was accepted AND its
        # fingerprint matched; the attestation run requires both (L-12).
        updates["verify_execution_name"] = a.verify_execution_name
    elif a.target in (LifecycleState.START_REQUESTED.value, LifecycleState.DRAIN_REQUESTED.value):
        updates["verify_execution_name"] = None
    new = replace(new, **{k: v for k, v in updates.items() if v is not None or k.startswith(("pg_monitor", "ttl", "verify_execution", "pg_stopped", "db_auto", "data_verified"))})
    return {"entity": row_to_entity(new), "etag": row.etag}


def _require_ownership(a) -> None:
    """State transitions require the caller's valid ownership token in the
    same CLI call (CDD-095 section 12.2 step 6)."""
    data = _load(a.ownership_row_json)
    own.validate(own.from_entity(data), operation_id=a.operation_id, fencing_token=int(a.fencing_token), now=_now())


def _fingerprint_fields(evidence: dict, verify_image: str | None, baseline_origin: str | None) -> dict:
    if evidence.get("status") != "PASS" or not evidence.get("contentFingerprint"):
        raise TransitionRefused("refusing to record a fingerprint from non-PASS evidence")
    runtime = evidence.get("runtimeMetadata") or {}
    meta = {"runtime": runtime, "verifyImage": verify_image}
    return {
        "content_fingerprint": evidence["contentFingerprint"],
        "schema_fingerprint": evidence.get("schemaFingerprint"),
        "fingerprint_spec_version": evidence.get("specVersion"),
        "fingerprint_runtime_metadata_sha256": hashlib.sha256(json.dumps(meta, sort_keys=True).encode()).hexdigest(),
        "fingerprint_server_version_num": runtime.get("serverVersionNum"),
        "fingerprint_verify_image": verify_image,
        "fingerprint_at": _now(),
        "baseline_origin": baseline_origin or "STOP",
    }


def cmd_persist_metadata(a) -> dict:
    row = row_from_entity(a.environment, _load(a.current_row_json))
    now = _now()
    updates: dict = {"last_actor": a.actor, "last_workflow_run_id": a.workflow_run_id or row.last_workflow_run_id}
    if a.extend_hours is not None:
        if not can_extend(row):
            raise TransitionRefused(f"cannot extend from {row.state.value}; only READY/IN_USE")
        updates["ttl_expires_at"] = extend_ttl(row.ttl_expires_at, a.extend_hours, now)
    if a.hold_until is not None:
        hold = parse_timestamp(a.hold_until)
        validate_hold_until(hold, now)
        updates["hold_until"] = hold
    if a.pg_monitor_state is not None:
        updates["pg_monitor_state"] = a.pg_monitor_state or None
        updates["pg_monitor_observed_at"] = now
    if a.pg_restopped:
        updates.update(pg_stopped_at=now, db_auto_restart_risk_at=compute_db_auto_restart_risk_at(now), pg_contained_at=now)
    if a.last_error is not None:
        updates["last_error"] = a.last_error or None
    if a.reconciliation_json:
        r = json.loads(a.reconciliation_json)
        if r.get("verdict") not in ("APPLIED", "NOT_APPLIED") or not r.get("kind") or not r.get("target"):
            raise TransitionRefused("a reconciliation record needs kind, target and a definite verdict")
        updates.update(last_reconciliation_at=now, last_reconciliation_kind=r["kind"], last_reconciliation_target=r["target"],
                       last_reconciliation_mutation_id=r.get("mutationId") or None, last_reconciliation_verdict=r["verdict"],
                       last_reconciliation_detail=str(r.get("detail") or "")[:512])
    return {"entity": row_to_entity(replace(row, **updates)), "etag": row.etag}


def cmd_adopt_dormant(a) -> dict:
    """A-05: insert-only DORMANT, only with complete observed evidence and the
    exact operator confirmation string."""
    validate_environment(a.environment)
    if a.confirm != f"ADOPT-DORMANT-{a.environment}":
        raise TransitionRefused("adoption requires confirm=ADOPT-DORMANT-<environment>")
    e = json.loads(a.evidence_json)
    evidence = AdoptionEvidence(
        row_absent=e.get("rowAbsent"), postgres_state=e.get("postgresState"),
        frontend_running_status=e.get("frontendRunningStatus"), backend_running_status=e.get("backendRunningStatus"),
        job_executions_nonterminal=e.get("jobExecutionsNonTerminal"), managed_environment_present=e.get("managedEnvironmentPresent"))
    reasons = evaluate_adoption(evidence)
    if reasons:
        raise TransitionRefused("adoption refused: " + "; ".join(reasons))
    now = _now()
    stopped = parse_timestamp(e["pgStoppedAt"]) if e.get("pgStoppedAt") else None
    row = LifecycleRow(environment=a.environment, state=LifecycleState.DORMANT, etag="new", last_actor=a.actor,
                       last_transition_at=now, last_workflow_run_id=a.workflow_run_id, last_operation_kind="ADOPT",
                       pg_stopped_at=stopped,
                       # Unknown stop time is pessimistic: risk "now" so the monitor re-stops on first sighting.
                       db_auto_restart_risk_at=compute_db_auto_restart_risk_at(stopped) if stopped else now,
                       adoption_evidence_sha256=hashlib.sha256(json.dumps(e, sort_keys=True).encode()).hexdigest())
    return {"entity": row_to_entity(row), "insertOnly": True}


# ---- evaluations ---------------------------------------------------------------

def _tri(value: str | None) -> bool | None:
    return {"true": True, "false": False}.get((value or "").lower())


def cmd_evaluate_stop(a) -> dict:
    row = row_from_entity(a.environment, _load(a.current_row_json))
    executions = None if a.migration_executions_json in (None, "", "ERROR") else json.loads(a.migration_executions_json)
    runs = None if a.deploy_runs_json in (None, "", "ERROR") else json.loads(a.deploy_runs_json)
    reasons = evaluate_stop_preconditions(StopPreconditions(
        migration_job_running=migration_job_running(executions) if executions is not None else None,
        deployment_in_progress=deployment_in_progress(runs, a.environment) if runs is not None else None,
        hold_active=is_hold_active(row, _now())))
    if reasons:
        raise TransitionRefused("stop refused: " + "; ".join(reasons))
    return {"canStop": True}


def cmd_evaluate_ready(a) -> dict:
    e = json.loads(a.evidence_json)
    if a.current_row_json:
        row = row_from_entity(a.environment, _load(a.current_row_json))
        bound = bool(row.verify_execution_name) and row.operation_id == a.operation_id
        # db-verify PASS and fingerprint equality are taken ONLY from the row
        # written by this operation's verified Start run, never from the caller.
        e["dbVerifyPassed"] = bound
        e["fingerprintMatchesRecorded"] = bound
    missing = evaluate_ready(ReadyEvidence(*(e.get(k) for k in (
        "dbVerifyPassed", "fingerprintMatchesRecorded", "backendHealthOk", "frontendOk",
        "unauthenticatedRequestRejected", "operatorAttestedAuthentication", "ownershipValid"))))
    if missing:
        raise TransitionRefused("READY refused; missing: " + "; ".join(missing))
    return {"ready": True}


def _observed_fingerprint(evidence: dict, verify_image: str | None) -> dict:
    return {"contentFingerprint": evidence.get("contentFingerprint"), "schemaFingerprint": evidence.get("schemaFingerprint"),
            "specVersion": evidence.get("specVersion"), "serverVersionNum": (evidence.get("runtimeMetadata") or {}).get("serverVersionNum"),
            "verifyImage": verify_image}


def _trusted_fingerprint(row: LifecycleRow) -> dict | None:
    if not row.content_fingerprint:
        return None
    return {"contentFingerprint": row.content_fingerprint, "schemaFingerprint": row.schema_fingerprint,
            "specVersion": row.fingerprint_spec_version, "serverVersionNum": row.fingerprint_server_version_num,
            "verifyImage": row.fingerprint_verify_image}


def cmd_record_start_verification(a) -> dict:
    """F9: the Start's data verification is PERSISTED in one ETag-conditional
    write. PASS marks THIS operation's data chain verified (the only way apps
    may start). A content/schema mismatch or a governed-reconciliation verdict
    records FAILED_START with the observed evidence while the LAST TRUSTED
    fingerprint is left untouched; nothing may later convert it into trust."""
    row = row_from_entity(a.environment, _load(a.current_row_json))
    _require_ownership(a)
    if row.state != LifecycleState.STARTING_VERIFYING_DATA or row.operation_id != a.operation_id:
        raise TransitionRefused("start verification is recorded only by the owning operation in STARTING_VERIFYING_DATA")
    if integrity_unresolved(row):
        raise TransitionRefused(f"unresolved {row.integrity_failure_verdict}")
    evidence = json.loads(a.evidence_json)
    if evidence.get("status") != "PASS":
        raise TransitionRefused("db-verify evidence is not PASS: " + ",".join(evidence.get("reasons", [])))
    verdict = compare_fingerprints(_trusted_fingerprint(row), _observed_fingerprint(evidence, a.verify_image))
    now = _now()
    if verdict is FingerprintVerdict.PASS:
        new = replace(row, data_verified_operation_id=a.operation_id, last_actor=a.actor,
                      last_workflow_run_id=a.workflow_run_id or row.last_workflow_run_id)
    elif verdict.value in INTEGRITY_FAILURE_VERDICTS:
        new = apply_transition(row, LifecycleState.FAILED_START, expected_etag=row.etag, new_etag="pending", actor=a.actor,
                               now=now, workflow_run_id=a.workflow_run_id, error=verdict.value)
        new = replace(new, data_verified_operation_id=None, integrity_failure_at=now, integrity_failure_verdict=verdict.value,
                      integrity_failure_operation_id=a.operation_id,
                      integrity_observed_content_fingerprint=evidence.get("contentFingerprint"),
                      integrity_observed_schema_fingerprint=evidence.get("schemaFingerprint"),
                      integrity_observed_execution_name=evidence.get("executionName"))
    else:  # NO_BASELINE: not an integrity failure; Baseline is still required.
        raise TransitionRefused(verdict.value)
    return {"entity": row_to_entity(new), "etag": row.etag, "verdict": verdict.value}


def cmd_stop_mode(a) -> dict:
    return {"mode": stop_mode(row_from_entity(a.environment, _load(a.current_row_json))).value}


def cmd_contract_digest(a) -> dict:
    """F3: the authorized update contract of an app/job = its image plus a
    digest of the rest of its template (revisionSuffix excluded), so a
    reconciliation or read-back detects ANY other configuration change."""
    resource = json.loads(a.resource_json)
    template = json.loads(json.dumps((resource.get("properties") or {}).get("template") or {}))
    containers = template.get("containers") or []
    image = containers[0].get("image") if containers else None
    if containers:
        containers[0].pop("image", None)
    template.pop("revisionSuffix", None)
    digest = hashlib.sha256(json.dumps(template, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"image": image, "templateSha256": digest, "provisioningState": (resource.get("properties") or {}).get("provisioningState")}


def cmd_compare_fingerprint(a) -> dict:
    row = row_from_entity(a.environment, _load(a.current_row_json))
    if integrity_unresolved(row):
        raise TransitionRefused(f"unresolved {row.integrity_failure_verdict}")
    evidence = json.loads(a.evidence_json)
    if evidence.get("status") != "PASS":
        raise TransitionRefused("db-verify evidence is not PASS: " + ",".join(evidence.get("reasons", [])))
    recorded = None
    if row.content_fingerprint:
        recorded = {"contentFingerprint": row.content_fingerprint, "schemaFingerprint": row.schema_fingerprint,
                    "specVersion": row.fingerprint_spec_version, "serverVersionNum": row.fingerprint_server_version_num,
                    "verifyImage": row.fingerprint_verify_image}
    observed = {"contentFingerprint": evidence.get("contentFingerprint"), "schemaFingerprint": evidence.get("schemaFingerprint"),
                "specVersion": evidence.get("specVersion"), "serverVersionNum": (evidence.get("runtimeMetadata") or {}).get("serverVersionNum"),
                "verifyImage": a.verify_image}
    verdict = compare_fingerprints(recorded, observed)
    if verdict is not FingerprintVerdict.PASS:
        raise TransitionRefused(verdict.value)
    return {"verdict": verdict.value}


def cmd_classify_postgres(a) -> dict:
    row = row_from_entity(a.environment, _load(a.current_row_json))
    state = None if a.postgres_state in (None, "", "ERROR") else a.postgres_state
    return {"result": classify_postgres(row, state, _now()).value}


def cmd_sweep_decision(a) -> dict:
    data = _load(a.current_row_json)
    row = row_from_entity(a.environment, data) if data else None
    runs = None if a.deploy_runs_json in (None, "", "ERROR") else json.loads(a.deploy_runs_json)
    running = deployment_in_progress(runs, a.environment) if runs is not None else None
    return {"action": sweep_decision(row, now=_now(), deployment_running=running).value}


def cmd_baseline_allowed(a) -> dict:
    row = row_from_entity(a.environment, _load(a.current_row_json))
    if not baseline_allowed(row):
        raise TransitionRefused("BASELINE only from DORMANT or FAILED_BASELINE with no trusted fingerprint and no integrity failure")
    return {"allowed": True}


def cmd_compute_ttl_expiry(a) -> dict:
    return {"ttlExpiresAt": compute_ttl_expiry(_now(), a.ttl_hours).isoformat()}


# ---- ownership ---------------------------------------------------------------------

def _own(a) -> own.Ownership:
    return own.from_entity(_load(a.ownership_row_json))


def _own_out(row: own.Ownership, prior: dict) -> dict:
    return {"entity": own.to_entity(row), "etag": prior.get("etag", ""), "fencingToken": row.fencing_token,
            "operationId": row.owner_operation_id}


def _ts(value: str | None) -> datetime | None:
    return parse_timestamp(value) if value else None


def cmd_ownership(a) -> dict:
    prior = _load(a.ownership_row_json)
    row, now = own.from_entity(prior), _now()
    op, token = a.operation_id, int(a.fencing_token or 0)
    action = a.action
    if action == "acquire":
        te = None
        if a.takeover_evidence_json:
            t = json.loads(a.takeover_evidence_json)
            te = own.TakeoverEvidence(t.get("priorRunCompleted"), _ts(t.get("priorRunCompletedAt")))
        new = own.acquire(row, operation_id=op, kind=own.OwnerKind(a.kind), actor=a.actor, run_id=a.run_id,
                          run_attempt=a.run_attempt, now=now, takeover_evidence=te)
    elif action == "continue":
        new = own.continue_operation(row, operation_id=op, actor=a.actor, run_id=a.run_id, run_attempt=a.run_attempt, now=now)
    elif action == "validate":
        own.validate(row, operation_id=op, fencing_token=token, now=now)
        return {"valid": True}
    elif action == "renew":
        new = own.renew(row, operation_id=op, fencing_token=token, now=now)
    elif action == "intent":
        new = own.record_intent(row, operation_id=op, fencing_token=token, mutation_id=a.mutation_id, kind=a.mutation_kind,
                                target=a.target, now=now, expected=a.expected, prior=a.prior)
    elif action == "detail":
        new = own.record_detail(row, operation_id=op, fencing_token=token, mutation_id=a.mutation_id,
                                execution=a.execution, correlation=a.correlation)
    elif action == "outcome":
        new = own.record_outcome(row, operation_id=op, fencing_token=token, mutation_id=a.mutation_id)
    elif action == "unknown":
        new = own.mark_unknown(row, now=now)
    elif action == "release":
        new = own.release(row, operation_id=op, fencing_token=token, now=now)
    elif action == "reconcile":
        e = json.loads(a.evidence_json)
        ev = own.ReconcileEvidence(
            e.get("priorRunCompleted"), _ts(e.get("priorRunCompletedAt")),
            _ts(e.get("firstAt")), e.get("first"), _ts(e.get("secondAt")), e.get("second"),
            e.get("activityNonTerminalOps"), e.get("activityStartEvents"))
        new, verdict, detail = own.resolve_unknown(row, evidence=ev, now=now)
        out = _own_out(new, prior)
        out.update({"verdict": verdict.value, "detail": detail})
        return out
    elif action == "status":
        return {"held": row.held, "condition": row.condition.value, "pending": row.pending is not None,
                "ownerKind": row.owner_kind.value if row.owner_kind else None, "ownerRunId": row.owner_run_id,
                "ownerOperationId": row.owner_operation_id, "unknownAlertDue": own.unknown_alert_due(row, now),
                "deadlinePassed": bool(row.held and row.operation_deadline_at and now > row.operation_deadline_at),
                "leaseExpired": bool(row.held and row.lease_expires_at and now > row.lease_expires_at + own.SKEW)}
    else:
        raise ValueError(f"unknown ownership action {action}")
    return _own_out(new, prior)


def cmd_abandoned_action(a) -> dict:
    """F5: what (if anything) the monitor may do about an abandoned operation."""
    data = _load(a.current_row_json)
    if not data:
        return {"action": AbandonedAction.NONE.value}
    row = row_from_entity(a.environment, data)
    o = own.from_entity(_load(a.ownership_row_json))
    now = _now()
    deadline_passed = bool(o.held and o.operation_deadline_at and now > o.operation_deadline_at)
    unresolved = o.pending is not None or o.condition is own.Condition.OUTCOME_UNKNOWN
    return {"action": abandoned_operation_action(row.state, deadline_passed=deadline_passed, intent_unresolved=unresolved).value}


# ---- verification-job execution contract (CDD-095 section 13.5) ------------------

def canonical_contract(job: dict) -> dict:
    """Projects an `az containerapp job show` document (or an execution
    template) onto the security-relevant contract (E1-E4)."""
    props = job.get("properties", job)
    config = props.get("configuration", {}) or {}
    template = props.get("template", {}) or {}
    containers = template.get("containers") or []
    identity = (job.get("identity") or {}).get("userAssignedIdentities") or {}
    trigger = config.get("manualTriggerConfig") or {}
    return {
        "triggerType": config.get("triggerType"),
        "replicaTimeout": config.get("replicaTimeout"),
        "replicaRetryLimit": config.get("replicaRetryLimit"),
        "parallelism": trigger.get("parallelism"),
        "replicaCompletionCount": trigger.get("replicaCompletionCount"),
        "registries": sorted(((r.get("server") or "").lower(), (r.get("identity") or "").lower()) for r in config.get("registries") or []),
        "secrets": sorted((s.get("name"), s.get("keyVaultUrl"), (s.get("identity") or "").lower(), "value" in s and s.get("value") is not None)
                          for s in config.get("secrets") or []),
        "identities": sorted(k.lower() for k in identity),
        "initContainers": len(template.get("initContainers") or []),
        "volumes": len(template.get("volumes") or []),
        "containers": [{
            "image": c.get("image"), "command": c.get("command"), "args": c.get("args"),
            "env": sorted((e.get("name"), e.get("value"), e.get("secretRef")) for e in c.get("env") or []),
            "resources": {"cpu": str((c.get("resources") or {}).get("cpu")), "memory": (c.get("resources") or {}).get("memory")},
            "probes": len(c.get("probes") or []), "volumeMounts": len(c.get("volumeMounts") or []),
        } for c in containers],
    }


def contract_sha256(contract: dict) -> str:
    return hashlib.sha256(json.dumps(contract, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def cmd_verify_contract(a) -> dict:
    """E3 pre/post check of the job DEFINITION (identity set included)
    against the pinned contract hash. The full contract holds resource IDs
    (OPERATIONALLY-SENSITIVE), so only its SHA-256 is pinned (PUBLIC-SAFE)."""
    actual = contract_sha256(canonical_contract(json.loads(a.job_json)))
    if not a.expected_contract_sha256 or actual != a.expected_contract_sha256:
        raise TransitionRefused("verify job definition deviates from the pinned execution contract")
    return {"contractSha256": actual}


START_ACTION = "microsoft.app/jobs/start/action"


def evaluate_start_correlation(activity: list[dict], *, job_id: str, correlation_id: str, executor_principal_id: str) -> list[str]:
    """F7: the start of THIS execution is proven only through the ARM
    correlation ID the executor itself supplied when starting it. Every start
    of this job recorded since the intent must carry that correlation and the
    executor as caller; anything missing, extra or conflicting is rejected.
    Whether ARM preserves a client-supplied correlation ID is
    RUNTIME-UNPROVEN until V4 (V4 STOPs if it cannot be demonstrated)."""
    if not correlation_id:
        return ["no correlation ID was recorded for this execution"]
    starts = [e for e in activity
              if ((e.get("operationName") or {}).get("value") or "").lower() == START_ACTION
              and (e.get("resourceId") or "").lower() == job_id.lower()]
    mine = [e for e in starts if e.get("correlationId") == correlation_id]
    others = [e for e in starts if e.get("correlationId") != correlation_id]
    reasons = []
    if not mine:
        reasons.append("no activity-log start event carries this execution's correlation ID")
    if any(((e.get("status") or {}).get("value")) == "Failed" for e in mine):
        reasons.append("this execution's start is recorded as Failed")
    if not any(((e.get("status") or {}).get("value")) == "Succeeded" for e in mine):
        reasons.append("this execution's start is not recorded as Succeeded")
    callers = {(e.get("caller") or "").lower() for e in mine if e.get("caller")}
    if callers != {executor_principal_id.lower()}:
        reasons.append("the correlated start caller is missing, ambiguous or not the verify executor")
    if others:
        reasons.append(f"{len({e.get('correlationId') for e in others})} other start(s) of this job since the intent (ambiguous)")
    return reasons


def cmd_verify_accept(a) -> dict:
    """E4: evidence is accepted only if the job definition still matches the
    pinned contract, the EXECUTION template equals the definition template
    (no start-time override), the execution succeeded, its start is bound to
    the executor through the execution's own correlation ID (F7), and the
    evidence names this execution."""
    job = json.loads(a.job_json)
    contract = canonical_contract(job)
    execution = json.loads(a.execution_json)
    exec_template = canonical_contract({"properties": {"template": (execution.get("properties") or {}).get("template") or {}}})
    reasons = []
    if contract_sha256(contract) != a.expected_contract_sha256:
        reasons.append("job definition deviates from the pinned execution contract")
    if exec_template["containers"] != contract["containers"] or exec_template["initContainers"] != 0:
        reasons.append("execution template differs from the contract (start-time override)")
    if (execution.get("properties") or {}).get("status") != "Succeeded":
        reasons.append("execution did not succeed")
    if a.started_execution_name != execution.get("name"):
        reasons.append("the execution read back is not the execution this run started")
    reasons += evaluate_start_correlation(json.loads(a.activity_json), job_id=job.get("id") or "",
                                          correlation_id=a.correlation_id, executor_principal_id=a.executor_principal_id)
    evidence = json.loads(a.evidence_json)
    if evidence.get("executionName") != execution.get("name"):
        reasons.append("evidence does not name this execution")
    if reasons:
        raise TransitionRefused("; ".join(reasons))
    return {"accepted": True, "status": evidence.get("status")}


# ---- parser --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="lifecycle_cli")
    sub = p.add_subparsers(dest="command", required=True)

    def add(name, func, *args):
        s = sub.add_parser(name)
        for arg in args:
            if isinstance(arg, tuple):
                s.add_argument(arg[0], **arg[1])
            else:
                s.add_argument(arg, default=None)
        s.set_defaults(func=func)
        return s

    env = ("--environment", {"required": True})
    row = ("--current-row-json", {"default": "{}"})
    ownrow = ("--ownership-row-json", {"default": "{}"})
    add("apply-transition", cmd_apply_transition, env, row, ownrow, ("--target", {"required": True}), ("--actor", {"required": True}),
        ("--operation-id", {"required": True}), ("--fencing-token", {"required": True}), "--operation-kind",
        "--workflow-run-id", "--error", "--ttl-expires-at", "--pg-stopped-at", "--fingerprint-evidence-json", "--verify-image", "--baseline-origin", "--verify-execution-name")
    add("persist-metadata", cmd_persist_metadata, env, row, ("--actor", {"required": True}), "--workflow-run-id",
        ("--extend-hours", {"type": float, "default": None}), "--hold-until", "--pg-monitor-state",
        ("--pg-restopped", {"action": "store_true"}), "--last-error", "--reconciliation-json")
    add("adopt-dormant", cmd_adopt_dormant, env, ("--evidence-json", {"required": True}), ("--confirm", {"required": True}),
        ("--actor", {"required": True}), "--workflow-run-id")
    add("evaluate-stop", cmd_evaluate_stop, env, row, "--migration-executions-json", "--deploy-runs-json")
    add("evaluate-ready", cmd_evaluate_ready, ("--evidence-json", {"required": True}), ("--environment", {"default": "dev"}),
        ("--current-row-json", {"default": None}), "--operation-id")
    add("record-start-verification", cmd_record_start_verification, env, row, ownrow, ("--evidence-json", {"required": True}),
        ("--verify-image", {"required": True}), ("--actor", {"required": True}), ("--operation-id", {"required": True}),
        ("--fencing-token", {"required": True}), "--workflow-run-id")
    add("stop-mode", cmd_stop_mode, env, row)
    add("contract-digest", cmd_contract_digest, ("--resource-json", {"required": True}))
    add("compare-fingerprint", cmd_compare_fingerprint, env, row, ("--evidence-json", {"required": True}), ("--verify-image", {"required": True}))
    add("classify-postgres", cmd_classify_postgres, env, row, "--postgres-state")
    add("contract-sha256", lambda a: {"contractSha256": contract_sha256(canonical_contract(json.loads(a.job_json)))}, ("--job-json", {"required": True}))
    add("sweep-decision", cmd_sweep_decision, env, row, "--deploy-runs-json")
    add("baseline-allowed", cmd_baseline_allowed, env, row)
    add("compute-ttl-expiry", cmd_compute_ttl_expiry, ("--ttl-hours", {"type": int, "required": True}))
    add("ownership", cmd_ownership, ("action", {"choices": ["acquire", "continue", "validate", "renew", "intent", "detail", "outcome", "unknown", "release", "reconcile", "status"]}),
        ownrow, "--operation-id", "--fencing-token", "--kind", "--actor", "--run-id", "--run-attempt",
        "--mutation-id", "--mutation-kind", "--target", "--expected", "--prior", "--execution", "--correlation",
        "--evidence-json", "--takeover-evidence-json")
    add("abandoned-action", cmd_abandoned_action, env, row, ownrow)
    add("verify-contract", cmd_verify_contract, ("--job-json", {"required": True}), ("--expected-contract-sha256", {"required": True}))
    add("verify-accept", cmd_verify_accept, ("--job-json", {"required": True}), ("--execution-json", {"required": True}),
        ("--evidence-json", {"required": True}), ("--expected-contract-sha256", {"required": True}),
        ("--activity-json", {"required": True}), ("--correlation-id", {"required": True}),
        ("--started-execution-name", {"required": True}), ("--executor-principal-id", {"required": True}))
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = args.func(args)
    except (TransitionRefused, LockConflict, Uninitialized, own.OwnershipRefused, ValueError, KeyError) as exc:
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
