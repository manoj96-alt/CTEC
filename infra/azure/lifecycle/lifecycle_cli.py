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
import ast
import hashlib
import json
import re
import sys
import uuid
from dataclasses import fields, replace
from datetime import datetime, timezone
from pathlib import Path

import hibernation_targets as tg
import manifest as mf
import ownership as own
from lifecycle_controller import (
    CHECKPOINT_STATES,
    HIBERNATE_FAMILY,
    RESUME_FAMILY,
    evaluate_dns_attach,
    evaluate_dns_detach,
    evaluate_hibernate_abandon,
    evaluate_hibernate_entry,
    evaluate_i3_mutation,
    evaluate_resume_entry,
    dns_drain_complete,
    dns_propagation_complete,
    i3_failed_state,
    i3_guard_required,
    next_hibernation_generation,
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


# ---- restricted JSON-expression evaluator (CDD-097 E97-2 s.3.1.3; closure finding G-3) ----
# `lc_json <json> <expr>` evaluates <expr> over the parsed document `d` with a tree-walking
# interpreter over ast.parse(expr, mode="eval"). There is no eval/exec/compile path and no
# code object: every node, name, attribute and call is checked against the frozen grammar
# BEFORE anything is evaluated (default-deny), and the permitted operations are the plain
# Python operations, so an I1 expression yields byte-identical output.

class ExpressionRefused(Exception):
    pass


_EXPR_BUILTINS = {"len": len, "str": str, "int": int, "float": float, "bool": bool, "sorted": sorted, "list": list,
                  "tuple": tuple, "set": set, "sum": sum, "min": min, "max": max, "any": any, "all": all}
_EXPR_ANY_METHODS = frozenset({"get"})
_EXPR_STR_METHODS = {"join": str.join, "lower": str.lower, "upper": str.upper, "startswith": str.startswith,
                     "endswith": str.endswith, "split": str.split}
_EXPR_DICT_METHODS = {"keys": dict.keys, "values": dict.values, "items": dict.items}
_EXPR_COMPARE = {ast.Eq: lambda x, y: x == y, ast.NotEq: lambda x, y: x != y, ast.Lt: lambda x, y: x < y,
                 ast.LtE: lambda x, y: x <= y, ast.Gt: lambda x, y: x > y, ast.GtE: lambda x, y: x >= y,
                 ast.In: lambda x, y: x in y, ast.NotIn: lambda x, y: x not in y, ast.Is: lambda x, y: x is y,
                 ast.IsNot: lambda x, y: x is not y}
_EXPR_COMPREHENSIONS = (ast.GeneratorExp, ast.ListComp, ast.SetComp)


def _expr_index_ok(node: ast.AST, names: frozenset) -> bool:
    if isinstance(node, ast.Constant) and not isinstance(node.value, bytes):
        return True
    if isinstance(node, ast.Name):
        return node.id in names
    return isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant) \
        and isinstance(node.operand.value, int) and not isinstance(node.operand.value, bool)


def validate_expression(node: ast.AST, names: frozenset = frozenset({"d"})) -> None:
    """Default-deny grammar check of the WHOLE tree; raises ExpressionRefused on any
    node, name, attribute or call outside E97-2 s.3.1.3. Nothing is evaluated here."""
    def bad(why: str):
        raise ExpressionRefused(why)

    if isinstance(node, ast.Expression):
        return validate_expression(node.body, names)
    if isinstance(node, ast.Constant):
        if not isinstance(node.value, (str, int, float, bool, type(None))):
            bad("only str, int, float, bool and None literals are permitted")
        return
    if isinstance(node, (ast.Tuple, ast.List)):
        for elt in node.elts:
            if isinstance(elt, ast.Starred):
                bad("starred expressions are refused")
            validate_expression(elt, names)
        return
    if isinstance(node, ast.Dict):
        if any(k is None for k in node.keys):
            bad("dict unpacking is refused")
        for part in list(node.keys) + list(node.values):
            validate_expression(part, names)
        return
    if isinstance(node, ast.Name):
        if node.id.startswith("_") or node.id not in names:
            bad(f"the name {node.id!r} is not permitted")
        return
    if isinstance(node, ast.Subscript):
        validate_expression(node.value, names)
        idx = node.slice
        if isinstance(idx, ast.Slice):
            for part in (idx.lower, idx.upper, idx.step):
                if part is not None and not _expr_index_ok(part, names):
                    bad("slice bounds must be literals or names")
        elif not _expr_index_ok(idx, names):
            bad("a subscript index must be a literal or a name")
        return
    if isinstance(node, ast.BoolOp):
        for v in node.values:
            validate_expression(v, names)
        return
    if isinstance(node, ast.UnaryOp):
        if not isinstance(node.op, (ast.Not, ast.USub)):
            bad("only 'not' and unary '-' are permitted")
        return validate_expression(node.operand, names)
    if isinstance(node, ast.IfExp):
        for part in (node.test, node.body, node.orelse):
            validate_expression(part, names)
        return
    if isinstance(node, ast.Compare):
        if any(type(op) not in _EXPR_COMPARE for op in node.ops):
            bad("comparison operator not permitted")
        for part in [node.left] + list(node.comparators):
            validate_expression(part, names)
        return
    if isinstance(node, _EXPR_COMPREHENSIONS):
        inner = set(names)
        for gen in node.generators:
            if gen.is_async:
                bad("async comprehensions are refused")
            validate_expression(gen.iter, frozenset(inner))
            if not isinstance(gen.target, ast.Name) or gen.target.id.startswith("_") or gen.target.id in _EXPR_BUILTINS:
                bad("comprehension targets must be plain names")
            inner.add(gen.target.id)
            for cond in gen.ifs:
                validate_expression(cond, frozenset(inner))
        return validate_expression(node.elt, frozenset(inner))
    if isinstance(node, ast.Call):
        if node.keywords:
            bad("keyword arguments are refused")
        if any(isinstance(arg, ast.Starred) for arg in node.args):
            bad("starred arguments are refused")
        func = node.func
        if isinstance(func, ast.Name):
            if func.id not in _EXPR_BUILTINS or func.id in names:
                bad(f"the call {func.id!r} is not permitted")
        elif isinstance(func, ast.Attribute):
            if func.attr.startswith("_") or func.attr not in _EXPR_ANY_METHODS | set(_EXPR_STR_METHODS) | set(_EXPR_DICT_METHODS):
                bad(f"the method {func.attr!r} is not permitted")
            if func.attr == "get" and len(node.args) not in (1, 2):
                bad(".get takes one or two arguments")
            validate_expression(func.value, names)
        else:
            bad("only calls of permitted builtins and methods are allowed")
        for arg in node.args:
            validate_expression(arg, names)
        return
    bad(f"{type(node).__name__} is not permitted")


def _eval_node(node: ast.AST, env: dict):
    if isinstance(node, ast.Expression):
        return _eval_node(node.body, env)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Tuple):
        return tuple(_eval_node(e, env) for e in node.elts)
    if isinstance(node, ast.List):
        return [_eval_node(e, env) for e in node.elts]
    if isinstance(node, ast.Dict):
        return {_eval_node(k, env): _eval_node(v, env) for k, v in zip(node.keys, node.values, strict=True)}
    if isinstance(node, ast.Name):
        return env[node.id]
    if isinstance(node, ast.Subscript):
        value = _eval_node(node.value, env)
        idx = node.slice
        if isinstance(idx, ast.Slice):
            part = lambda n: None if n is None else _eval_node(n, env)  # noqa: E731
            return value[slice(part(idx.lower), part(idx.upper), part(idx.step))]
        return value[_eval_node(idx, env)]
    if isinstance(node, ast.BoolOp):
        result = None
        for v in node.values:
            result = _eval_node(v, env)
            if isinstance(node.op, ast.And) and not result:
                return result
            if isinstance(node.op, ast.Or) and result:
                return result
        return result
    if isinstance(node, ast.UnaryOp):
        operand = _eval_node(node.operand, env)
        return (not operand) if isinstance(node.op, ast.Not) else -operand
    if isinstance(node, ast.IfExp):
        return _eval_node(node.body, env) if _eval_node(node.test, env) else _eval_node(node.orelse, env)
    if isinstance(node, ast.Compare):
        left = _eval_node(node.left, env)
        for op, comparator in zip(node.ops, node.comparators, strict=True):
            right = _eval_node(comparator, env)
            if not _EXPR_COMPARE[type(op)](left, right):
                return False
            left = right
        return True
    if isinstance(node, _EXPR_COMPREHENSIONS):
        def produce(generators, scope):
            if not generators:
                yield _eval_node(node.elt, scope)
                return
            gen = generators[0]
            for item in _eval_node(gen.iter, scope):
                inner = dict(scope, **{gen.target.id: item})
                if all(_eval_node(c, inner) for c in gen.ifs):
                    yield from produce(generators[1:], inner)
        items = produce(list(node.generators), env)
        if isinstance(node, ast.ListComp):
            return list(items)
        if isinstance(node, ast.SetComp):
            return set(items)
        return items
    if isinstance(node, ast.Call):
        args = [_eval_node(a, env) for a in node.args]
        if isinstance(node.func, ast.Name):
            return _EXPR_BUILTINS[node.func.id](*args)
        receiver, method = _eval_node(node.func.value, env), node.func.attr
        if method in _EXPR_ANY_METHODS:
            if not isinstance(receiver, dict):
                raise TypeError(f".{method} needs an object")
            return receiver.get(*args)
        if method in _EXPR_STR_METHODS:
            if not isinstance(receiver, str):
                raise TypeError(f".{method} needs a string")
            return _EXPR_STR_METHODS[method](receiver, *args)
        if not isinstance(receiver, dict):
            raise TypeError(f".{method} needs an object")
        return _EXPR_DICT_METHODS[method](receiver, *args)
    raise ExpressionRefused(f"{type(node).__name__} is not permitted")  # unreachable after validation


def parse_expression(expr: str) -> ast.Expression:
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise ExpressionRefused(f"syntax error: {exc.msg}") from None
    validate_expression(tree)
    return tree


def json_eval(document: str, expr: str):
    """Validate first (nothing evaluated on refusal), then evaluate over d."""
    tree = parse_expression(expr)
    return _eval_node(tree, {"d": json.loads(document)})


def json_eval_main(argv: list[str]) -> int:
    """`lifecycle_cli.py json-eval <json> <expr>`: the I1 lc_json output contract,
    unchanged. A grammar refusal exits 2 and a runtime error 1; neither prints on stdout."""
    if len(argv) != 2:
        print("json-eval: exactly <json> <expression> are required", file=sys.stderr)
        return 2
    try:
        tree = parse_expression(argv[1])
    except ExpressionRefused as exc:
        print(f"json-eval refused: {exc}", file=sys.stderr)
        return 2
    try:
        r = _eval_node(tree, {"d": json.loads(argv[0])})
    except Exception as exc:  # the I1 contract: any evaluation error is a failure with no output
        print(f"json-eval: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print("" if r is None else (json.dumps(r) if isinstance(r, (dict, list)) else r))
    return 0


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
    i3_updates = _guard_i3_transition(a, row, target)
    new = apply_transition(row, target, expected_etag=row.etag, new_etag="pending", actor=a.actor,
                           now=_now(), workflow_run_id=a.workflow_run_id, error=a.error)
    updates: dict = {"operation_id": a.operation_id, "last_operation_kind": a.operation_kind}
    updates.update(i3_updates)
    if target in (LifecycleState.START_REQUESTED, LifecycleState.DORMANT, LifecycleState.HIBERNATE_REQUESTED,
                  LifecycleState.RESUME_REQUESTED):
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
    new = replace(new, **{k: v for k, v in updates.items() if v is not None or k.startswith(("pg_monitor", "ttl", "verify_execution", "pg_stopped", "db_auto", "data_verified", "checkpoint", "manifest", "access_restoration", "app_tier", "detach", "attach", "deletion", "pg_config", "certificate", "dns_"))})
    return {"entity": row_to_entity(new), "etag": row.etag}


I3_SCOPE = HIBERNATE_FAMILY | RESUME_FAMILY | {LifecycleState.HIBERNATED, LifecycleState.FAILED_HIBERNATE, LifecycleState.FAILED_RESUME}


def _require_fence(row: LifecycleRow, token: str | int | None) -> None:
    """CDD-097 s.7: the protected fence (writable only by id-lifecycle) must equal
    the caller's ownership token; a forged ownership row cannot satisfy it."""
    if not row.protected_fence_token or str(token) != row.protected_fence_token:
        raise TransitionRefused("protected fence token does not equal this owner's token (stale or forged owner)")


def _guard_i3_transition(a, row: LifecycleRow, target: LifecycleState) -> dict:
    """AZCO-I3 transition rules; returns protected-field updates. I1 transitions
    (neither side in the I3 scope) are untouched."""
    if row.state not in I3_SCOPE and target not in I3_SCOPE:
        return {}
    _require_fence(row, a.fencing_token)
    owner = own.from_entity(_load(a.ownership_row_json)).owner_kind
    owner_kind = owner.value if owner else None
    entering = target in (LifecycleState.HIBERNATE_REQUESTED, LifecycleState.RESUME_REQUESTED)
    if entering or (target in HIBERNATE_FAMILY | RESUME_FAMILY | {LifecycleState.HIBERNATED}):
        expected = "HIBERNATE" if (target in HIBERNATE_FAMILY or target == LifecycleState.HIBERNATED) else "RESUME"
        if owner_kind != expected or a.operation_kind != expected:
            raise TransitionRefused(f"{target.value} requires {expected} ownership")
    if target == LifecycleState.READY and row.state == LifecycleState.RESUME_AWAITING_AUTH_ATTESTATION and owner_kind != "RESUME":
        raise TransitionRefused("Resume READY requires the RESUME owner (continuation)")
    updates: dict = {}
    facts = json.loads(a.i3_evidence_json) if a.i3_evidence_json else {}
    now = _now()
    if target == LifecycleState.HIBERNATE_REQUESTED:
        reasons = evaluate_hibernate_entry(row, now=now, verify_image=a.verify_image, bootstrap_job=facts.get("bootstrapJob"))
        if reasons:
            raise TransitionRefused("Hibernate refused: " + "; ".join(reasons))
        generation = next_hibernation_generation(row)
        updates["hibernation_generation"] = str(generation)
        if row.state == LifecycleState.DORMANT:  # a NEW capture: no manifest yet for this generation
            updates.update(manifest_blob_name=None, manifest_blob_version_id=None, manifest_sha256=None,
                           manifest_verified_at=None, manifest_attestation_verified_at=None, deletion_started_at=None,
                           detach_verified_at=None, attach_verified_at=None, access_restoration=None, app_tier_recreated_at=None,
                           dns_observed_ttl_seconds=None)
    if target == LifecycleState.RESUME_REQUESTED:
        reasons = evaluate_resume_entry(row)
        if reasons:
            raise TransitionRefused("Resume refused: " + "; ".join(reasons))
        updates.update(attach_verified_at=None, access_restoration=None, app_tier_recreated_at=None, certificate_attempts=None,
                       dns_negative_ttl_seconds=None, verify_execution_name=None, pg_config_verified_operation_id=None)
    if target == LifecycleState.DORMANT and row.state == LifecycleState.FAILED_HIBERNATE:
        reasons = evaluate_hibernate_abandon(row, ephemeral_all_present=facts.get("ephemeralAllPresent"))
        if reasons:
            raise TransitionRefused("abandon refused: " + "; ".join(reasons))
    if target == LifecycleState.HIBERNATE_MANIFEST_VERIFIED and not (row.manifest_sha256 and row.manifest_verified_at
                                                                      and row.manifest_attestation_verified_at):
        raise TransitionRefused("E-5: the manifest must be read back, verified and attested first")
    if target == LifecycleState.HIBERNATE_DNS_DRAINING and row.detach_verified_at is None:
        raise TransitionRefused("E-12: authoritative DNS absence must be verified first")
    if target == LifecycleState.HIBERNATE_DELETING_APPLICATION_TIER:
        ttl = int(row.dns_observed_ttl_seconds) if row.dns_observed_ttl_seconds else None
        if not dns_drain_complete(row.detach_verified_at, observed_ttl_seconds=ttl, now=now):
            raise TransitionRefused("DNS-1: the drain period has not elapsed")
        if a.confirm != f"HIBERNATE-{row.environment}-g{row.hibernation_generation}":
            raise TransitionRefused("E-13: confirm must be HIBERNATE-<env>-g<generation>")
    if target == LifecycleState.RESUME_AWAITING_ACCESS_RESTORATION and row.app_tier_recreated_at is None:
        raise TransitionRefused("the application tier is not recorded as recreated and reconciled")
    if target == LifecycleState.RESUME_AWAITING_DNS_ATTACH and not row.access_restoration:
        raise TransitionRefused("access restoration is not machine-verified (CDD-097 s.10.2)")
    negative = int(row.dns_negative_ttl_seconds) if row.dns_negative_ttl_seconds else None
    if target == LifecycleState.RESUME_BINDING_HOSTNAMES and not dns_propagation_complete(
            row.attach_verified_at, negative_ttl_seconds=negative, now=now):
        raise TransitionRefused("DNS-2: propagation wait (negative TTL + 120 s) has not elapsed")
    if target in CHECKPOINT_STATES:
        updates.update(checkpoint_name=target.value, checkpoint_entered_at=now)
    elif row.state in CHECKPOINT_STATES:
        updates.update(checkpoint_name=None, checkpoint_entered_at=None)
    return updates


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
    if a.fundraising_window_until is not None:
        # CDD-095 H-13 / CDD-097 s.8 E-1 (E97-2 O-3): the Demo fundraising window. Set or
        # cleared ("") only on Demo and only in a steady state (never inside an operation).
        if row.environment != "demo":
            raise TransitionRefused("the fundraising window applies to demo only (H-13)")
        if row.state not in (LifecycleState.DORMANT, LifecycleState.READY, LifecycleState.IN_USE, LifecycleState.HIBERNATED):
            raise TransitionRefused(f"the fundraising window can only change in a steady state, not {row.state.value}")
        until = parse_timestamp(a.fundraising_window_until) if a.fundraising_window_until else None
        if until is not None and until <= now:
            raise TransitionRefused("the fundraising window must end in the future (clear it with an empty value)")
        updates["fundraising_window_until"] = until
    if a.reconciliation_json:
        r = json.loads(a.reconciliation_json)
        if r.get("verdict") not in ("APPLIED", "NOT_APPLIED") or not r.get("kind") or not r.get("target"):
            raise TransitionRefused("a reconciliation record needs kind, target and a definite verdict")
        updates.update(last_reconciliation_at=now, last_reconciliation_kind=r["kind"], last_reconciliation_target=r["target"],
                       last_reconciliation_mutation_id=r.get("mutationId") or None, last_reconciliation_verdict=r["verdict"],
                       last_reconciliation_detail=str(r.get("detail") or "")[:512])
        # CDD-097 s.7.3: the protected intent of the SAME mutation is cleared first,
        # together with its protected record (before any ownership clear).
        pending = json.loads(row.protected_pending_mutation) if row.protected_pending_mutation else None
        if pending and r.get("mutationId") and pending.get("mutationId") == r["mutationId"]:
            updates["protected_pending_mutation"] = None
        elif pending:
            raise TransitionRefused("an unrelated protected intent is unresolved; reconcile it first")
    return {"entity": row_to_entity(replace(row, **updates)), "etag": row.etag}


# ---- AZCO-I3: protected fencing (CDD-097 s.7; E97-1 s.5) ------------------------

def _validated_owner(a) -> own.Ownership:
    o = own.from_entity(_load(a.ownership_row_json))
    own.validate(o, operation_id=a.operation_id, fencing_token=int(a.fencing_token), now=_now())
    return o


def cmd_i3_fence(a) -> dict:
    """Mirror the ownership fencing token into the protected state row after an
    acquire, continue or takeover. Monotonic: a stale actor can never lower it."""
    row = row_from_entity(a.environment, _load(a.current_row_json))
    _validated_owner(a)
    current = int(row.protected_fence_token or 0)
    if int(a.fencing_token) < current:
        raise TransitionRefused("refusing to lower the protected fence (stale owner)")
    return {"entity": row_to_entity(replace(row, protected_fence_token=str(int(a.fencing_token)), last_actor=a.actor)), "etag": row.etag}


def _i3_check(a, row: LifecycleRow, o: own.Ownership) -> str:
    owner_kind = o.owner_kind.value if o.owner_kind else None
    facts = json.loads(a.facts_json) if a.facts_json else {}
    reasons = evaluate_i3_mutation(row, owner_kind=owner_kind, mutation_kind=a.mutation_kind, operation_id=a.operation_id, facts=facts)
    if reasons:
        raise TransitionRefused("I3 guard: " + "; ".join(reasons))
    _require_fence(row, a.fencing_token)
    return owner_kind or ""


def cmd_i3_protect_intent(a) -> dict:
    """CDD-097 s.7.2 step 1 (LIFECYCLE login): the protected write-ahead intent."""
    row = row_from_entity(a.environment, _load(a.current_row_json))
    o = _validated_owner(a)
    _i3_check(a, row, o)
    if row.protected_pending_mutation:
        raise TransitionRefused("a protected intent is already pending (reconcile first)")
    if o.pending is not None or o.condition is not own.Condition.CLEAR:
        raise TransitionRefused("an ownership intent or OUTCOME_UNKNOWN is unresolved")
    intent = {"mutationId": str(uuid.uuid4()), "kind": a.mutation_kind, "targetResourceId": a.target,
              "step": row.state.value, "generation": row.hibernation_generation, "issuedAt": _now().isoformat()}
    if a.mutation_kind == "i3_alert_set":
        # The intended value is part of the protected intent so that a protected-only
        # reconciliation can decide APPLIED / NOT_APPLIED (ownership.reconcile_outcome).
        if a.expected not in ("true", "false"):
            raise TransitionRefused("an i3_alert_set intent must record its intended enabled value (true|false)")
        intent["expected"] = a.expected
    elif a.expected:
        raise TransitionRefused("only i3_alert_set intents carry an expected value")
    return {"entity": row_to_entity(replace(row, protected_pending_mutation=json.dumps(intent, sort_keys=True), last_actor=a.actor)),
            "etag": row.etag, "mutationId": intent["mutationId"]}


def cmd_i3_guard(a) -> dict:
    """CDD-097 s.7.2 step 2 (inside mutate_with_ownership, any login; read-only).
    Inactive for I1 owners with I1 kinds; otherwise every predicate must hold."""
    row = row_from_entity(a.environment, _load(a.current_row_json))
    o = own.from_entity(_load(a.ownership_row_json))
    if not i3_guard_required(o.owner_kind.value if o.owner_kind else None, a.mutation_kind):
        return {"required": False}
    own.validate(o, operation_id=a.operation_id, fencing_token=int(a.fencing_token), now=_now())
    _i3_check(a, row, o)
    pending = json.loads(row.protected_pending_mutation) if row.protected_pending_mutation else None
    if not pending:
        raise TransitionRefused("I3 guard: no protected intent was written for this mutation")
    if (pending.get("kind"), pending.get("targetResourceId"), pending.get("step"), pending.get("generation")) != \
            (a.mutation_kind, a.target, row.state.value, row.hibernation_generation):
        raise TransitionRefused("I3 guard: the protected intent does not match this mutation, target, step or generation")
    if (pending.get("expected") or "") != (a.expected or ""):
        raise TransitionRefused("I3 guard: the intended value differs from the protected intent")
    return {"required": True, "mutationId": pending["mutationId"]}


def cmd_i3_protect_clear(a) -> dict:
    """CDD-097 s.7.2 step 8 (LIFECYCLE login): only after the ownership outcome was
    recorded (no ownership intent, condition CLEAR)."""
    row = row_from_entity(a.environment, _load(a.current_row_json))
    o = _validated_owner(a)
    _require_fence(row, a.fencing_token)
    pending = json.loads(row.protected_pending_mutation) if row.protected_pending_mutation else None
    if not pending or pending.get("mutationId") != a.mutation_id:
        raise TransitionRefused("no matching protected intent")
    if o.pending is not None or o.condition is not own.Condition.CLEAR:
        raise TransitionRefused("the ownership outcome is not recorded; leave the protected intent for reconciliation")
    return {"entity": row_to_entity(replace(row, protected_pending_mutation=None, last_actor=a.actor)), "etag": row.etag}


I3_RECORD_RULES = {
    # field -> states in which it may be written (each under the owning I3 operation)
    "manifest": {LifecycleState.HIBERNATE_CAPTURING_MANIFEST},
    "manifestVerified": {LifecycleState.HIBERNATE_CAPTURING_MANIFEST},
    "manifestAttested": {LifecycleState.HIBERNATE_CAPTURING_MANIFEST},
    "detachVerified": {LifecycleState.HIBERNATE_AWAITING_DNS_DETACH},
    "deletionStarted": {LifecycleState.HIBERNATE_DELETING_APPLICATION_TIER},
    "appTierRecreated": {LifecycleState.RESUME_RECREATING_APPLICATION_TIER},
    "accessRestoration": {LifecycleState.RESUME_AWAITING_ACCESS_RESTORATION},
    "attachVerified": {LifecycleState.RESUME_AWAITING_DNS_ATTACH},
    "dnsTtlObserved": {LifecycleState.HIBERNATE_MANIFEST_VERIFIED},
    "certificateAttempt": {LifecycleState.RESUME_ISSUING_CERTIFICATES},
    "verifyExecution": {LifecycleState.RESUME_VERIFYING},
    "pgConfigVerified": {LifecycleState.RESUME_VERIFYING},
    "resumeAttestationVerified": {LifecycleState.RESUME_REQUESTED, LifecycleState.RESUME_AWAITING_ACCESS_RESTORATION,
                                  LifecycleState.RESUME_AWAITING_DNS_ATTACH, LifecycleState.RESUME_AWAITING_AUTH_ATTESTATION},
}


def cmd_i3_record(a) -> dict:
    row = row_from_entity(a.environment, _load(a.current_row_json))
    _validated_owner(a)
    _require_fence(row, a.fencing_token)
    if row.operation_id != a.operation_id:
        raise TransitionRefused("the protected state row is not this operation's")
    if row.state not in I3_RECORD_RULES.get(a.field, set()):
        raise TransitionRefused(f"{a.field} may not be recorded in {row.state.value}")
    v = json.loads(a.value_json) if a.value_json else {}
    now = _now()
    if a.field == "manifest":
        fields_ = {"manifest_blob_name": v["blobName"], "manifest_blob_version_id": v["versionId"], "manifest_sha256": v["sha256"]}
        if row.manifest_sha256 and (row.manifest_sha256, row.manifest_blob_name, row.manifest_blob_version_id) != \
                (v["sha256"], v["blobName"], v["versionId"]):
            raise TransitionRefused("capture-once: a different manifest is already recorded for this generation")
        if v["blobName"] != f"manifest-{row.environment}-g{row.hibernation_generation}.json" or len(v["sha256"]) != 64:
            raise TransitionRefused("the manifest blob name or digest is malformed")
        updates = fields_
    elif a.field == "manifestVerified":
        if not row.manifest_sha256 or v.get("sha256") != row.manifest_sha256:
            raise TransitionRefused("E-5: the read-back digest differs from the recorded digest")
        updates = {"manifest_verified_at": now}
    elif a.field == "manifestAttested":
        if not row.manifest_verified_at or v.get("sha256") != row.manifest_sha256:
            raise TransitionRefused("E-5: attestation requires the verified read-back digest")
        updates = {"manifest_attestation_verified_at": now}
    elif a.field == "resumeAttestationVerified":
        if v.get("sha256") != row.manifest_sha256:
            raise TransitionRefused("the attested digest differs from the recorded manifest")
        updates = {"manifest_attestation_verified_at": now}
    elif a.field == "deletionStarted":
        updates = {"deletion_started_at": row.deletion_started_at or now}
    elif a.field == "detachVerified":
        updates = {"detach_verified_at": row.detach_verified_at or now}
    elif a.field == "attachVerified":
        negative = int(v.get("negativeTtlSeconds", -1))
        if not 0 <= negative <= 86400:
            raise TransitionRefused("the observed negative TTL is missing or implausible")
        updates = {"attach_verified_at": row.attach_verified_at or now, "dns_negative_ttl_seconds": str(negative)}
    elif a.field == "dnsTtlObserved":
        ttl = int(v.get("ttlSeconds", -1))
        if not 0 < ttl <= 86400:
            raise TransitionRefused("the observed CNAME TTL is missing or implausible")
        updates = {"dns_observed_ttl_seconds": str(ttl)}
    elif a.field == "verifyExecution":
        if row.data_verified_operation_id != a.operation_id or not v.get("executionName"):
            raise TransitionRefused("the verification execution is recorded only after THIS Resume's verification passed")
        updates = {"verify_execution_name": v["executionName"]}
    elif a.field == "pgConfigVerified":
        # E97-2 s.4.4: recorded only with a PASS of the governed configuration check.
        if mf.evaluate_pg_configuration(v.get("observed") or {}):
            raise TransitionRefused("the governed PostgreSQL configuration did not verify")
        updates = {"pg_config_verified_operation_id": a.operation_id}
    elif a.field == "certificateAttempt":
        attempts = json.loads(row.certificate_attempts or "{}")
        app = v.get("app")
        if app not in ("frontend", "backend"):
            raise TransitionRefused("certificateAttempt needs app frontend|backend")
        if attempts.get(app, 0) >= 2:
            raise TransitionRefused(f"{app}: two certificate attempts are exhausted; containment (CDD-095 s.15.1)")
        attempts[app] = attempts.get(app, 0) + 1
        updates = {"certificate_attempts": json.dumps(attempts, sort_keys=True)}
    elif a.field == "appTierRecreated":
        updates = {"app_tier_recreated_at": now}
    else:  # accessRestoration: machine verification already passed (evidence hash, probe run, operator)
        if not v.get("evidenceSha256") or not v.get("probeRunId") or v.get("verdict") != "PASS":
            raise TransitionRefused("access restoration needs a PASS verdict, an evidence hash and the probe run")
        updates = {"access_restoration": json.dumps({"verifiedAt": now.isoformat(), "evidenceSha256": v["evidenceSha256"],
                                                     "probeRunId": str(v["probeRunId"]), "operator": a.actor}, sort_keys=True)}
    return {"entity": row_to_entity(replace(row, last_actor=a.actor, **updates)), "etag": row.etag}


# ---- AZCO-I3: manifest, revision, attestation, access, DNS (pure evaluation) ------

def _file(path: str) -> bytes:
    return Path(path).read_bytes()


def cmd_manifest_build(a) -> dict:
    row = row_from_entity(a.environment, _load(a.current_row_json))
    observed = json.loads(_file(a.observed_file))
    m = mf.build_manifest(environment=a.environment, generation=int(row.hibernation_generation or 0), operation_id=a.operation_id,
                          captured_at=_now().replace(microsecond=0).isoformat(), run_id=a.workflow_run_id or "local",
                          subscription_id=observed["subscriptionId"], observed=observed, verify_image=a.verify_image,
                          verify_contract_sha256=a.verify_contract_sha256,
                          trusted_fingerprint={"contentFingerprint": row.content_fingerprint, "schemaFingerprint": row.schema_fingerprint,
                                               "specVersion": row.fingerprint_spec_version,
                                               "fingerprintAt": row.fingerprint_at.isoformat() if row.fingerprint_at else ""})
    reasons = mf.validate_manifest(m, environment=a.environment, verify_image=a.verify_image,
                                   verify_contract_sha256=a.verify_contract_sha256, subscription_id_sha256=tg.SUBSCRIPTION_ID_SHA256)
    if reasons:
        raise TransitionRefused("manifest refused: " + "; ".join(reasons))
    data = mf.canonical_bytes(m)
    Path(a.out_file).write_bytes(data)
    return {"sha256": mf.sha256_hex(data), "generation": m["generation"]}


def cmd_manifest_verify(a) -> dict:
    """E-4/E-5 on the READ-BACK bytes: digest equals the protected row, content
    validates, and the generation/operation are this row's."""
    row = row_from_entity(a.environment, _load(a.current_row_json))
    data = _file(a.manifest_file)
    digest = mf.sha256_hex(data)
    if not row.manifest_sha256 or digest != row.manifest_sha256:
        raise TransitionRefused("MANIFEST_DIGEST_MISMATCH: the read-back bytes differ from the protected digest")
    m = json.loads(data)
    reasons = mf.validate_manifest(m, environment=a.environment, verify_image=a.verify_image,
                                   verify_contract_sha256=a.verify_contract_sha256, subscription_id_sha256=tg.SUBSCRIPTION_ID_SHA256)
    if str(m.get("generation")) != row.hibernation_generation:
        reasons.append("the manifest generation is not the protected generation")
    if reasons:
        raise TransitionRefused("manifest refused: " + "; ".join(reasons))
    return {"sha256": digest, "generation": m["generation"], "operationId": m["operationId"]}


def cmd_resume_parameters(a) -> dict:
    m = json.loads(_file(a.manifest_file))
    Path(a.out_file).write_text(json.dumps(mf.resume_parameters(m, stage=a.stage, revision_suffix=a.revision_suffix)))
    return {"written": True, "stage": a.stage}


def cmd_revision_check(a) -> dict:
    m = json.loads(_file(a.manifest_file))
    live_app = json.loads(a.live_app_json) if a.live_app_json not in (None, "", "ABSENT") else None
    revisions = json.loads(a.revisions_json) if a.revisions_json not in (None, "", "ERROR") else None
    verdict, reasons = mf.revision_check(m, a.app, stage=a.stage, live_app=live_app, live_revisions=revisions, phase=a.phase)
    if verdict in ("REVISION_CONFLICT", "APP_CONFIG_CONFLICT", "UNRECONCILED"):
        raise TransitionRefused(f"{verdict}: " + "; ".join(reasons))
    return {"verdict": verdict}


def cmd_attestation_predicate(a) -> dict:
    m = json.loads(_file(a.manifest_file))
    return {"predicate": mf.attestation_predicate(m, blob_name=a.blob_name, blob_version_id=a.blob_version_id),
            "predicateType": mf.PREDICATE_TYPE, "subjectName": f"azco-manifest-{m['environment']}-g{m['generation']}"}


def cmd_attestation_check(a) -> dict:
    row = row_from_entity(a.environment, _load(a.current_row_json))
    m = json.loads(_file(a.manifest_file))
    try:
        output = json.loads(_file(a.verify_output_file))
    except ValueError:
        output = None
    expected = mf.attestation_predicate(m, blob_name=row.manifest_blob_name or "", blob_version_id=row.manifest_blob_version_id or "")
    reasons = mf.evaluate_attestation(output, manifest_sha256=row.manifest_sha256 or "", expected_predicate=expected)
    if str(m.get("generation")) != row.hibernation_generation:
        reasons.append("ATTESTATION_MISMATCH: the attested generation is not the protected generation")
    if reasons:
        raise TransitionRefused("; ".join(reasons))
    return {"attested": True}


def cmd_access_restoration_check(a) -> dict:
    m = json.loads(_file(a.manifest_file))
    observed = json.loads(_file(a.observed_file))
    reasons = mf.evaluate_access_restoration(m, observed["assignments"], other_env_principals=observed.get("otherEnvironmentPrincipals") or [])
    if reasons:
        raise TransitionRefused("ACCESS_RESTORATION_MISMATCH: " + "; ".join(reasons))
    return {"verdict": "PASS", "evidenceSha256": hashlib.sha256(json.dumps(observed, sort_keys=True).encode()).hexdigest()}


def cmd_target_guard(a) -> dict:
    live = json.loads(a.live_json) if a.live_json not in (None, "", "ERROR") else None
    if a.resource_type == tg.CERT_TYPE:
        reasons = tg.guard_certificate(a.environment, live, workflow_environment=a.workflow_environment)
    else:
        reasons = tg.guard_target(a.environment, a.resource_type, a.name, live, workflow_environment=a.workflow_environment)
    if reasons:
        raise TransitionRefused("target guard: " + "; ".join(reasons))
    return {"resourceId": live["id"]}


def cmd_targets(a) -> dict:
    return {"targets": [{"type": t, "name": n} for t, n in tg.deletion_targets(a.environment)],
            "hostnames": tg.STABLE_HOSTNAMES[a.environment], "migrationAlert": tg.migration_alert_name(a.environment),
            "acr": tg.acr_name(a.environment), "inventoryIdentities": tg.inventory_reads(a.environment)["identities"]}


def cmd_dns_check(a) -> dict:
    obs = json.loads(_file(a.observed_file))
    hosts = tg.STABLE_HOSTNAMES[a.environment]
    asuid = obs.get("asuidExpected") or {}
    if a.mode == "detach":
        reasons = evaluate_dns_detach(obs, hostnames=list(hosts.values()), asuid_expected=asuid)
    else:
        reasons = evaluate_dns_attach(obs, targets=obs.get("targets") or {}, asuid_expected=asuid)
    if reasons:
        raise TransitionRefused("DNS gate: " + "; ".join(reasons))
    return {"verified": True}


# ---- E-10 inventory and the P-7 configuration check (erratum E97-2 s.4) ----------

def cmd_inventory_page(a) -> dict:
    """One raw ARM page on STDIN (never an argument, never a file) -> allowlisted rows."""
    try:
        page = json.loads(sys.stdin.read())
    except ValueError:
        raise mf.InventoryRefused("E10-INCOMPLETE: the page is not JSON") from None
    return mf.inventory_page_filter(a.kind, page)


def _inventory_parts(a) -> tuple[dict, dict]:
    return json.loads(_file(a.lifecycle_file)), json.loads(_file(a.hibernation_file))


def cmd_inventory_digests(a) -> dict:
    lifecycle, hibernation = _inventory_parts(a)
    d = mf.inventory_digests(a.environment, lifecycle, hibernation)
    return {"sha256": d["sha256"], "parts": d["parts"], "rowCount": d["rowCount"]}


def cmd_inventory_recompute(a) -> dict:
    """Resume entry and V5 (E97-2 s.4.6): fresh digests == the captured manifest digests."""
    m = json.loads(_file(a.manifest_file))
    lifecycle, hibernation = _inventory_parts(a)
    reasons = mf.inventory_recompute(m, a.environment, lifecycle, hibernation)
    if reasons:
        raise TransitionRefused("; ".join(reasons))
    return {"verified": True, "sha256": m["persistentInventory"]["sha256"], "rowCount": m["persistentInventory"]["rowCount"]}


def cmd_acr_locks_check(a) -> dict:
    """R14 at Resume entry: every manifest digest is still deleteEnabled=false and writeEnabled=false."""
    m = json.loads(_file(a.manifest_file))
    observed = json.loads(_file(a.observed_file))
    want = {f"{lk['repository']}@{lk['digest']}" for lk in m["acrLocks"]}
    locked = {k for k, v in observed.items() if v == {"deleteEnabled": False, "writeEnabled": False}}
    if want - locked or set(observed) - want:
        raise TransitionRefused(f"E-7: {len(want - locked)} manifest digest(s) are not locked or could not be read")
    return {"locked": len(want)}


def cmd_pg_config_check(a) -> dict:
    """E97-2 s.4.4 at RESUME_VERIFYING (PostgreSQL Ready, before db-verify and any app start)."""
    reasons = mf.evaluate_pg_configuration(json.loads(_file(a.observed_file)))
    if reasons:
        raise TransitionRefused("; ".join(reasons))
    return {"verdict": "PASS", "parameters": sorted(mf.PG_GOVERNED_CONFIGURATION)}


def cmd_probe_deployment_check(a) -> dict:
    """E97-2 O-5 (CDD-097 s.10.2(d)): the probe run is bound to THIS environment through
    the GitHub deployments API -- at least one deployment of the run's head SHA to
    `environment` carries a status pointing at the run, and none to the other one."""
    doc = json.loads(_file(a.deployments_file))
    if not re.fullmatch(r"[0-9]{1,20}", a.run_id or ""):
        raise TransitionRefused("the probe run ID must be numeric")
    marker = re.compile(rf"/actions/runs/{a.run_id}(/|$)")

    def bound(env: str) -> bool:
        return any(isinstance(u, str) and marker.search(u) for u in (doc.get(env) or []))
    other = "demo" if a.environment == "dev" else "dev"
    if not isinstance(doc.get(a.environment), list) or not isinstance(doc.get(other), list):
        raise TransitionRefused("the deployments of the probe run could not be listed")
    if not bound(a.environment) or bound(other):
        raise TransitionRefused(f"the probe run is not bound to exactly the {a.environment} environment (deployments API)")
    return {"bound": a.environment}


# ---- azco-status/v1 (CDD-097 s.11.3) --------------------------------------------

NEXT_ACTIONS = {
    "START_AWAITING_AUTH_ATTESTATION": "ATTEST_AUTHENTICATED_BROWSER_SESSION",
    "RESUME_AWAITING_AUTH_ATTESTATION": "ATTEST_AUTHENTICATED_BROWSER_SESSION",
    "HIBERNATE_AWAITING_DNS_DETACH": "DELETE_APPLICATION_CNAMES_THEN_RUN_DNS_GATE",
    "RESUME_AWAITING_DNS_ATTACH": "CREATE_APPLICATION_CNAMES_THEN_RUN_DNS_GATE",
    "RESUME_AWAITING_ACCESS_RESTORATION": "RESTORE_ACCESS_THEN_CONTINUE_RESUME",
}


PROBE_DEFERRABLE = ("P6-ownership-write", "P7", "P8")


def cmd_probe_verdict_check(a) -> dict:
    """CDD-097 s.10.2(d): the CDD-096 probe log carries exactly one VERDICT; PASS, or
    INCOMPLETE whose only deferred items are P7/P8 (and, in demo, the golden-restore start)."""
    text = _file(a.log_file).decode(errors="replace")
    verdicts = re.findall(r"VERDICT (PASS|INCOMPLETE|FAIL)\b", text)
    if len(verdicts) != 1:
        raise TransitionRefused(f"the probe log carries {len(verdicts)} VERDICT lines (exactly one required)")
    if verdicts[0] == "FAIL" or re.search(r"(^|\s)FAIL\s+[A-Za-z0-9]", text, re.MULTILINE):
        raise TransitionRefused("the probe reported FAIL")
    deferred = re.findall(r"(?:^|\s)DEFER\s+(\S+)", text, re.MULTILINE)
    allowed = [d for d in deferred if d.startswith(PROBE_DEFERRABLE) or (a.environment == "demo" and "golden" in d.lower())]
    if verdicts[0] == "INCOMPLETE" and (not deferred or len(allowed) != len(deferred)):
        raise TransitionRefused("INCOMPLETE with a deferral other than P7/P8 (or the demo golden restore)")
    return {"verdict": verdicts[0], "deferred": sorted(set(deferred))}


WHATIF_TYPES = {"microsoft.app/managedenvironments", "microsoft.app/containerapps", "microsoft.app/jobs", "microsoft.insights/diagnosticsettings"}


def cmd_whatif_check(a) -> dict:
    """The Resume deployment may only create, modify or leave unchanged the
    ephemeral tier of THIS environment; a delete or any other type refuses."""
    doc = json.loads(_file(a.whatif_file))
    reasons = []
    for ch in doc.get("changes") or []:
        rid = ch.get("resourceId") or ""
        kind = ch.get("changeType")
        if kind not in ("Create", "Modify", "NoChange", "Ignore", "Deploy"):
            reasons.append(f"{kind} on {rid.rsplit('/', 1)[-1]}")
        parts = rid.split("/providers/")
        rtype = "/".join(parts[-1].split("/")[:2]).lower() if len(parts) > 1 else ""
        if rtype not in WHATIF_TYPES or f"/resourceGroups/{tg.resource_group(a.environment)}/".lower() not in rid.lower():
            if not (rtype == "microsoft.operationalinsights/workspaces" and kind in ("NoChange", "Ignore")):
                reasons.append(f"{rtype or 'unknown'} is outside the ephemeral tier of {a.environment}")
    if doc.get("status") not in (None, "Succeeded") or not doc.get("changes"):
        reasons.append("what-if did not succeed")
    if reasons:
        raise TransitionRefused("what-if refused: " + "; ".join(reasons))
    return {"changes": len(doc["changes"])}


def cmd_i3_reconcile_verdict(a) -> dict:
    """Outcome of a PROTECTED intent that has no ownership intent (CDD-097 s.7.3 cell a/c)."""
    row = row_from_entity(a.environment, _load(a.current_row_json))
    pending = json.loads(row.protected_pending_mutation) if row.protected_pending_mutation else None
    if not pending:
        raise TransitionRefused("no protected intent to reconcile")
    e = json.loads(a.evidence_json)
    ev = own.ReconcileEvidence(e.get("priorRunCompleted"), _ts(e.get("priorRunCompletedAt")), _ts(e.get("firstAt")), e.get("first"),
                               _ts(e.get("secondAt")), e.get("second"), e.get("activityNonTerminalOps"), e.get("activityStartEvents"))
    pm = own.PendingMutation(pending["mutationId"], pending["kind"], pending["targetResourceId"], parse_timestamp(pending["issuedAt"]),
                             pending.get("expected"))
    verdict, detail = own.reconcile_outcome(pm, ev, _now())
    if verdict is own.Verdict.AMBIGUOUS:
        raise TransitionRefused(f"outcome still ambiguous: {detail}")
    return {"verdict": verdict.value, "detail": detail, "kind": pending["kind"], "target": pending["targetResourceId"],
            "mutationId": pending["mutationId"]}


def cmd_status_report(a) -> dict:
    data = _load(a.current_row_json)
    o = own.from_entity(_load(a.ownership_row_json))
    now = _now()
    report = {"schema": "azco-status/v1", "environment": a.environment, "correlationId": a.correlation_id or None,
              "runId": a.run_id, "runAttempt": int(a.run_attempt or 1), "observedAt": now.replace(microsecond=0).isoformat(),
              "state": "UNINITIALIZED", "operationId": None, "operationKind": None, "operationStep": None, "generation": None,
              "ownership": {"held": o.held, "kind": o.owner_kind.value if o.owner_kind else None, "condition": o.condition.value,
                            "pendingIntent": o.pending is not None, "protectedIntent": False,
                            "deadlineAt": o.operation_deadline_at.isoformat() if (o.held and o.operation_deadline_at) else None},
              "checkpoint": None, "fundraisingWindowUntil": None, "rowReadOk": True}
    if data:
        row = row_from_entity(a.environment, data)
        steady = row.state.value in ("DORMANT", "READY", "IN_USE", "HIBERNATED") or row.state.value.startswith("FAILED_")
        report.update(state=row.state.value, operationId=None if steady else row.operation_id,
                      operationKind=None if steady else row.last_operation_kind, operationStep=None if steady else row.state.value,
                      generation=int(row.hibernation_generation) if row.hibernation_generation else None,
                      fundraisingWindowUntil=row.fundraising_window_until.isoformat() if row.fundraising_window_until else None)
        report["ownership"]["protectedIntent"] = bool(row.protected_pending_mutation)
        if row.state in CHECKPOINT_STATES:
            report["checkpoint"] = {"name": row.state.value, "nextAction": NEXT_ACTIONS[row.state.value],
                                    "deadlineAt": report["ownership"]["deadlineAt"]}
    return {"line": "AZCO-STATUS-V1 " + json.dumps(report, sort_keys=True, separators=(",", ":"))}


def cmd_checkpoint_deadline(a) -> dict:
    data = _load(a.current_row_json)
    o = own.from_entity(_load(a.ownership_row_json))
    if not data:
        return {"exceeded": False}
    row = row_from_entity(a.environment, data)
    in_i3 = row.state in HIBERNATE_FAMILY | RESUME_FAMILY or row.state in CHECKPOINT_STATES
    exceeded = bool(in_i3 and o.held and o.operation_deadline_at and _now() > o.operation_deadline_at)
    return {"exceeded": exceeded, "state": row.state.value, "i3": row.state in HIBERNATE_FAMILY | RESUME_FAMILY}


def cmd_i3_failed_target(a) -> dict:
    row = row_from_entity(a.environment, _load(a.current_row_json))
    target = i3_failed_state(row.state)
    return {"target": target.value if target else None}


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
    # E97-1 s.9.2: the ONE integrity writer, widened to Resume (RESUME_VERIFYING ->
    # PASS or FAILED_RESUME). No other path may set an integrity failure.
    failure_target = {LifecycleState.STARTING_VERIFYING_DATA: LifecycleState.FAILED_START,
                      LifecycleState.RESUME_VERIFYING: LifecycleState.FAILED_RESUME}.get(row.state)
    if failure_target is None or row.operation_id != a.operation_id:
        raise TransitionRefused("verification is recorded only by the owning operation in STARTING_VERIFYING_DATA or RESUME_VERIFYING")
    if row.state == LifecycleState.RESUME_VERIFYING:
        _require_fence(row, a.fencing_token)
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
        new = apply_transition(row, failure_target, expected_etag=row.etag, new_etag="pending", actor=a.actor,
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
        "--workflow-run-id", "--error", "--ttl-expires-at", "--pg-stopped-at", "--fingerprint-evidence-json", "--verify-image", "--baseline-origin", "--verify-execution-name",
        "--i3-evidence-json", "--confirm")
    add("persist-metadata", cmd_persist_metadata, env, row, ("--actor", {"required": True}), "--workflow-run-id",
        ("--extend-hours", {"type": float, "default": None}), "--hold-until", "--pg-monitor-state",
        ("--pg-restopped", {"action": "store_true"}), "--last-error", "--reconciliation-json", "--fundraising-window-until")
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
    i3 = (env, row, ownrow, ("--operation-id", {"required": True}), ("--fencing-token", {"required": True}), ("--actor", {"default": "unknown"}))
    add("i3-fence", cmd_i3_fence, *i3)
    add("i3-protect-intent", cmd_i3_protect_intent, *i3, ("--mutation-kind", {"required": True}), ("--target", {"required": True}), "--facts-json",
        "--expected")
    add("i3-guard", cmd_i3_guard, *i3, ("--mutation-kind", {"required": True}), ("--target", {"required": True}), "--facts-json",
        "--expected")
    add("i3-protect-clear", cmd_i3_protect_clear, *i3, ("--mutation-id", {"required": True}))
    add("i3-record", cmd_i3_record, *i3, ("--field", {"required": True, "choices": sorted(I3_RECORD_RULES)}), "--value-json")
    add("manifest-build", cmd_manifest_build, env, row, ("--operation-id", {"required": True}), ("--observed-file", {"required": True}),
        ("--out-file", {"required": True}), ("--verify-image", {"required": True}), ("--verify-contract-sha256", {"required": True}), "--workflow-run-id")
    add("manifest-verify", cmd_manifest_verify, env, row, ("--manifest-file", {"required": True}), ("--verify-image", {"required": True}),
        ("--verify-contract-sha256", {"required": True}))
    add("resume-parameters", cmd_resume_parameters, ("--manifest-file", {"required": True}), ("--stage", {"required": True}),
        ("--revision-suffix", {"required": True}), ("--out-file", {"required": True}))
    add("revision-check", cmd_revision_check, ("--manifest-file", {"required": True}), ("--app", {"required": True, "choices": ["backend", "frontend"]}),
        ("--stage", {"required": True}), ("--phase", {"required": True, "choices": ["pre", "post"]}), "--live-app-json", "--revisions-json")
    add("attestation-predicate", cmd_attestation_predicate, ("--manifest-file", {"required": True}), ("--blob-name", {"required": True}),
        ("--blob-version-id", {"required": True}))
    add("attestation-check", cmd_attestation_check, env, row, ("--manifest-file", {"required": True}), ("--verify-output-file", {"required": True}))
    add("access-restoration-check", cmd_access_restoration_check, ("--manifest-file", {"required": True}), ("--observed-file", {"required": True}))
    add("target-guard", cmd_target_guard, env, ("--resource-type", {"required": True}), ("--name", {"required": True}), "--live-json",
        ("--workflow-environment", {"required": True}))
    add("targets", cmd_targets, env)
    add("dns-check", cmd_dns_check, env, ("--mode", {"required": True, "choices": ["detach", "attach"]}), ("--observed-file", {"required": True}))
    add("status-report", cmd_status_report, env, row, ownrow, "--correlation-id", ("--run-id", {"default": "local"}), "--run-attempt")
    add("checkpoint-deadline", cmd_checkpoint_deadline, env, row, ownrow)
    add("i3-failed-target", cmd_i3_failed_target, env, row)
    add("probe-verdict-check", cmd_probe_verdict_check, env, ("--log-file", {"required": True}))
    add("whatif-check", cmd_whatif_check, env, ("--whatif-file", {"required": True}))
    add("i3-reconcile-verdict", cmd_i3_reconcile_verdict, env, row, ("--evidence-json", {"required": True}))
    add("inventory-page", cmd_inventory_page, ("--kind", {"required": True, "choices": ["kv-secrets", "budgets", "role-assignments"]}))
    inv = (env, ("--lifecycle-file", {"required": True}), ("--hibernation-file", {"required": True}))
    add("inventory-digests", cmd_inventory_digests, *inv)
    add("inventory-recompute", cmd_inventory_recompute, *inv, ("--manifest-file", {"required": True}))
    add("acr-locks-check", cmd_acr_locks_check, ("--manifest-file", {"required": True}), ("--observed-file", {"required": True}))
    add("pg-config-check", cmd_pg_config_check, ("--observed-file", {"required": True}))
    add("probe-deployment-check", cmd_probe_deployment_check, env, ("--run-id", {"required": True}), ("--deployments-file", {"required": True}))
    add("verify-contract", cmd_verify_contract, ("--job-json", {"required": True}), ("--expected-contract-sha256", {"required": True}))
    add("verify-accept", cmd_verify_accept, ("--job-json", {"required": True}), ("--execution-json", {"required": True}),
        ("--evidence-json", {"required": True}), ("--expected-contract-sha256", {"required": True}),
        ("--activity-json", {"required": True}), ("--correlation-id", {"required": True}),
        ("--started-execution-name", {"required": True}), ("--executor-principal-id", {"required": True}))
    return p


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["json-eval"]:
        return json_eval_main(argv[1:])
    args = build_parser().parse_args(argv)
    try:
        result = args.func(args)
    except (TransitionRefused, LockConflict, Uninitialized, own.OwnershipRefused, ValueError, KeyError, TypeError,
            mf.ManifestRefused, tg.TargetRefused, OSError) as exc:
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
