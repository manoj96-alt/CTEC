# CDD-097 — Erratum E97-6: NonProd Operating Model Container Apps command correction

**Version:** 1.0

**Status:** **SUBMITTED FOR REVIEW** (governance-only PR; **not merged**).
- **Business decision:** "NOETVA — Option A Runtime Defect Correction and Final Acceptance", 2026-12-06. It accepts the root-cause investigation of the failed Option A live acceptance of the same date.
- It has no authority until it is merged.

**Precedent:** a companion erratum, never an in-place rewrite (E97-1 … E97-5).

**Corrects** (by the §6 records; frozen texts are not edited):
- E97-5 §4, the "Application start/stop" row only;
- E97-5 §12 and §15, narrowly, to authorize correction of three existing artifacts and of four command lines in guide Part 45a.

**Classification:** governance plus **source authorization only**.
- No runtime action is authorized. Live diagnostic and acceptance runs are owner-executed under separate authorization.
- No Azure, GitHub, DNS, identity, permission, credential or budget change is authorized.
- No new capability, resource, workflow or monitoring service is introduced.

**Evidence labels:**
- **SOURCE:** `origin/main` `3452094`;
- **RUNTIME-RO:** read-only inspection on 2026-12-06;
- **CLI:** the installed Azure CLI 2.84.0 with the `containerapp` extension 1.3.0b6 (latest available), inspected locally;
- **OWNER:** the owner's live acceptance record of 2026-12-06.

---

## 1. Defects

### D1 — the authorized application start/stop commands do not exist (authorization defect)

| Item | Evidence |
|---|---|
| Authorized command | E97-5 §4: `az containerapp start` and `stop`. Guide Part 45a uses the same commands |
| Installed CLI (CLI) | `az containerapp` has no `start` or `stop` command. Only `az containerapp job start|stop` exist. The command is rejected by the CLI parser ("'start' is misspelled or not recognized"), exit 2, before any request is sent |
| Live acceptance (OWNER) | Dev twice and Demo once: PostgreSQL reached `Ready`, then "Backend did not reach Running (last state: Stopped)". Containment stopped PostgreSQL |
| Activity log (RUNTIME-RO) | 0 `Microsoft.App` operations from 2026-12-06 16:00 UTC; 6 successful PostgreSQL start/stop operations in the same window |
| Azure capability (RUNTIME-RO) | The `Microsoft.App` provider exposes `containerApps/start/action` and `containerApps/stop/action`. The 2026-12-02 application stops used `containerApps/stop/action` |

The E97-5 §4 closed set forbids `rest` and every command it does not list. No authorized command can start or stop a container app. This is a genuine authorization blocker, corrected in §2.

### D2 — the guard's activity-log query covers only 6 hours (implementation defect)

- `az monitor activity-log list --start-time X` without `--end-time` queries only `[X, X + 6 h]` (CLI default; confirmed in the request filter).
- The guard therefore cannot see a start event days after the stop, contrary to E97-5 §8 ("start events … since `SINCE`").
- **Authority:** the fix (an explicit end time, fail-closed result handling) uses the already-authorized `az monitor activity-log list` and is within E97-5 source authority. It is recorded here; this erratum adds no authority for it.

## 2. Correction to E97-5 §4 (normative)

The "Application start/stop" row of the E97-5 §4 table is replaced by:

| Class | Exact command | Used by |
|---|---|---|
| Application start/stop | `az resource invoke-action --action <start\|stop> -g rg-noetva-<env> -n noetva-<env>-eus2-<app> --resource-type Microsoft.App/containerApps --api-version 2025-07-01` | start, stop |

**Every token is fixed except the three placeholders:**

| Placeholder | Allowed values |
|---|---|
| `<start\|stop>` | the literal `start` or the literal `stop` |
| `<env>` | `dev` or `demo`, only while unadopted (E97-5 §10) |
| `<app>` | `backend` or `frontend` |

**Permitted additions:** only `-o none` (to suppress the response body). The scripts also discard stdout and stderr.

**Not authorized by this row:**
- any other action, resource type, resource group, resource name or API version;
- `--ids`, `--namespace`, `--parent`, `--request-body`, `--no-wait` or `--latest-include-preview`;
- any other `az resource` command (`create`, `delete`, `update`, `patch`, `tag`, `move`, `wait`, …);
- `az rest`, which stays forbidden.

**Unchanged:** every other row of E97-5 §4, the Forbidden list, and the rule that resource names derive only from `<env>`. The identity, adoption, lock, intent and containment rules of E97-5 §5–§10 apply to this command exactly as they applied to the command it replaces.

**Command contract (CLI, verified 2026-12-06):**
- `az resource invoke-action` POSTs `…/providers/Microsoft.App/containerApps/<name>/<action>?api-version=2025-07-01`.
- It waits for the long-running operation to finish by default.
- `2025-07-01` is a listed stable `Microsoft.App/containerApps` API version.
- The start and stop actions are listed provider operations.
- **Not proven:** the live behaviour of this command on Noetva resources. The Dev-only diagnostic (§4) establishes it.

## 3. Exact artifact authorization (NPOM-FIX)

Source may be corrected **only after this erratum is merged**, under a separate implementation authorization. The worktree is created off `origin/main`.

**MODIFY (exactly 3 paths):**

1. **`infra/azure/nonprod/nonprod_lib.sh`**
   - **D1:** replace only the application start/stop command, with the §2 form.
   - **D2:** add an explicit `--end-time` to the guard query. Fail closed (`AMBIGUOUS`, no action) on:
     - a query failure;
     - a non-numeric result;
     - a possibly truncated result (returned events reach `--max-events`);
     - a `SINCE` older than the 90-day activity-log retention.
   - **Error reporting:** classify failed mutations without printing raw CLI output, IDs, credentials or secrets, as one of: CLI command rejection, authorization failure, Azure operation failure, timeout, unexpected state, or unknown outcome.
   - **Unchanged:** state polling, health and authentication checks, identity and adoption protection, lock, intent records and containment, unless the diagnostic demonstrates a specific defect.
2. **`infra/azure/nonprod/test_nonprod_scripts.py`:** the §5 regression additions.
3. **`docs/deployment/azure/NOETVA-AZURE-ZERO-TO-DEPLOYMENT-GUIDE.md`:**
   - replace the four `az containerapp start|stop` lines of Part 45a with the §2 form (adding `-o none`);
   - append a dated corrective note to Part 45b.

   No other guide text changes.

**Not authorized:**
- any other path;
- the plist template;
- static-check, CI, workflow, Bicep or `infra/azure/cli/*` changes;
- any new Azure, GitHub or monitoring resource;
- any live execution.

## 4. Dev-only live diagnostic (owner-executed; separately authorized)

After this erratum is merged, the corrected Part 45a commands are the authorized manual procedure.

**Scope of the diagnostic:**
- **Dev only.** Demo is not touched.
- At most 45 minutes.
- It proves the §2 command and the backend's runtime health before NPOM-FIX is accepted.

**Order:** PostgreSQL, backend, frontend; then frontend, backend, PostgreSQL.

**Rules:**
- **Cleanup:** uses the corrected Part 45a Stop commands directly, not `stop-all.sh`.
- **Unknown outcome:** a request with an unknown outcome must settle (a stable state read) before any conflicting mutation.
- **Never:** deployments, migrations, restores, SQL, DNS or configuration changes.

## 5. Verification additions (at NPOM-FIX)

**In addition to E97-5 §14:**

*Real-CLI contract:*
- For every E97-5 §4 command form, as corrected, `az <group> <command> --help` succeeds on the installed CLI.
- The §2 parameters (`--action`, `--resource-type`, `--api-version`, `-g`, `-n`) are accepted.
- This test may skip only where `az` is absent (CI). On the owner's Mac it must run and pass; a skip there does not satisfy the gate.

*Mocked CLI:*
- The fake CLI rejects unknown commands with exit 2, reproducing the 2026-12-06 failure. A start then fails with exit 1 and restores the intent.
- Every `invoke-action` call matches §2 exactly: action, resource type, API version, resource group and name.

*Guard:*
- The fake honours `--start-time` and `--end-time`, with a 6-hour default window.
- A start event 6 days after the stop makes the guard report `AMBIGUOUS` and not act.
- A failed, non-numeric or possibly truncated query, and a `SINCE` beyond retention, all make the guard report `AMBIGUOUS` and not act.

*Unchanged:*
- containment;
- preservation of previously running components;
- unknown-outcome handling;
- bash 3.2 and bash 5;
- pinned ShellCheck;
- `pytest infra/azure`, the lifecycle and CDD-096 static checks, `make verify-architecture`, CI.

Mocked results are never presented as live Azure verification.

## 6. Supersession records

| Affected text | Disposition |
|---|---|
| E97-5 §4, "Application start/stop" row | Superseded by §2 |
| E97-5 §3, "Part 45a … reused command for command" | Holds against Part 45a as corrected by §3, item 3 |
| E97-5 §12, "Not authorized: any other path" | Narrowly extended by §3 to the corrective modification of three paths: two existing NPOM artifacts, and four lines of Part 45a plus an appended note in Part 45b |
| E97-5 §14 | Extended by §5 |
| E97-5 §15, "Guide Parts 45 and 45a: unchanged" | Superseded only for the four Part 45a command lines (§3, item 3) |
| All other E97-5 text, CDD-095/096/097 gates, frozen controls, R-97-8 | Unchanged |

## 7. CR-001, five-hat review and architecture drift

- **Gate A — PASS.** Governance only. It replaces one non-functional command row with the minimal working equivalent. No business entity, service or value object. No change to adopted-environment controls.
- **Gate B — PASS (design).** The replacement is closed: fixed action, type, API version and names. D2 strengthens fail-closed guard behaviour.
- **Gate C — not applicable.** No business workflow changes.

| Hat | Review |
|---|---|
| Architect | Same Azure operation as the 2026-12-02 manual stop; no new mechanism |
| Security | No generic mutation, no `rest`, no new identity or permission; owner sign-in only |
| Operations | Restores the three-script objective and the manual fallback |
| Product | No change |
| Quality | Real-CLI contract test closes the mock gap that let D1 through |

**Drift:** none to the business architecture. The release manifest is not regenerated.

## 8. Status

**SUBMITTED FOR REVIEW.** On merge, E97-6 authorizes NPOM-FIX (§3) under a separate prompt. The Dev-only diagnostic (§4) and the final owner acceptance each need their own authorization.
