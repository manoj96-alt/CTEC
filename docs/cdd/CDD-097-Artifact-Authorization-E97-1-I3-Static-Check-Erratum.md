# CDD-097 — Artifact Authorization Erratum E97-1: I3 Static-Check Authorization

Version: 1.0
Status: APPROVED IN PRINCIPLE (owner decision NOETVA-AZCO-E97-1 §1). FROZEN on the merge of its governance PR.
Precedent: companion erratum for a defect disclosed after publication, never an in-place rewrite of a frozen CDD (`CDD-046-QualityRule-Ownership-Erratum.md`, `CDD-028-Ontology-Modeling-Read-Authority-Artifact-Authorization-Amendment.md`).
Amends: `CDD-097-Noetva-Deep-Hibernation-Governance-Completion-and-Operational-CLI.md` §15.1 (one bullet) and §8 E-11 (one clarification). The CDD-097 text is not edited.
Classification: **AUTHORIZATION CORRECTION ONLY.**
- It authorizes no source change in this phase and no runtime action.
- It grants no new Azure, Entra, database or GitHub permission.
- It reopens no other CDD-095, CDD-096 or CDD-097 decision.

**Evidence labels.**
- **SOURCE:** read from the repository at `origin/main` `48a312a` and the I2 head `d3060f3`.
- **DOC:** vendor documentation.
- **UNPROVEN:** must be proven at a named runtime gate.

---

## 1. Defect

**Frozen text.** CDD-097 §15.1 authorizes `infra/azure/validation/lifecycle_static_checks.py` only as "an append-only I3 section; existing checks and scenarios unchanged".

**The two conflicting checks (SOURCE).** Both are closed lists that **any** I3 Hibernate/Resume implementation necessarily violates:

| Existing check | Closed list | Why I3 cannot satisfy it unchanged |
|---|---|---|
| I1 `[STATIC] V1-S2-ops-mutations-only-in-wait-functions` | The literal `allowed_ops` set of 8 I1 wait functions | Every I3 Azure mutation needs a new wait function in `az_lifecycle_ops.sh`: allowlisted deletes, the app-tier deployment, certificate and hostname steps, ACR locks and the alert toggle. |
| I2 `[STATIC] I2-A04-no-routine-path-executes-bootstrap-or-resume-template` | The strings `app-tier-resume` and `db-bootstrap` in any workflow, the ops script, `lifecycle_cli.py`, `lifecycle_controller.py` or `ownership.py` | Resume must deploy `app-tier-resume.bicep` (CDD-097 §6, §15.1). Hibernate must observe `…-db-bootstrap` absent (CDD-097 §8 E-1, §9.1). The check's own message anticipates this: "(I3 wires Resume)". |

**Rejected workarounds.**
- Editing the checks without authorization would silently exceed CDD-097.
- Evading them would hollow out a safety control. Examples: template paths passed through Python; mutating functions defined in workflow YAML; renamed or aliased commands.

The NOETVA-AZCO-I3 run therefore stopped before any source change.

## 2. Revalidation (performed for this erratum)

**Baseline:**
- `origin/main` `48a312a` (CDD-097 merged, PR #261).
- PR #260 (I2) open at `d3060f3`.
- CDD-095, CDD-096 and CDD-097 resolve as FROZEN through `architecture/INDEX.md`.
- The local I3 worktree (`infra/azco-i3-deep-hibernation`) holds only the baseline merge and is unpushed.

**Every existing I1, P-1 (CDD-096) and I2 static check was re-read.** Only the two checks in §1 conflict:
- the CDD-096 login-matrix and state-writer rules ignore logins other than CICD/LIFECYCLE/VERIFY_EXEC;
- `B-02` counts only `lifecycle-state-storage.bicep`, which I3 does not modify;
- L-17 does not scan `hibernation-identity.bicep`;
- the F9 writer audit is unaffected (§9.2);
- `ops-arm-start-only-in-the-db-verify-start` is unaffected because I3 uses no `az rest` POST.

**Corrections to the I3-run draft of this erratum:**

| # | Draft statement | Finding | Disposition |
|---|---|---|---|
| D-1 | A separate wrapper `i3_mutate` calls `mutate_with_ownership`. | The unchanged sibling I1 check `V1-S2-mutation-functions-only-called-through-mutate_with_ownership` rejects every call line of a mutating function that lacks the text `mutate_with_ownership`. A separate wrapper would need a **third** check amendment. | **Withdrawn.** The I3 guard is enforced **inside** `mutate_with_ownership` (§5). Call lines keep the I1 form, so the sibling check stays unchanged and keeps applying to I3. |
| D-2 | The compensating rule relied on F1 (`\|\| return 2`). | The I1 mutation detector (`MUTATION` regex) recognizes neither `containerapp env delete`, `containerapp env certificate create\|delete`, `containerapp hostname add`, `acr repository update` nor `monitor metrics alert update`. A lexical allowlist alone therefore cannot establish the property. | **Replaced** by a default-deny structural classifier plus adversarial mutants (§7). |
| D-3 | (not addressed) | CDD-097 §8 E-11 requires `dataVerifiedOperationId`. The frozen I1 contract (`apply_transition`, SOURCE) **clears** it at every transition to DORMANT, so a literal implementation refuses every Hibernate. | **Separately disclosed clarification E97-1(c)** (§10). |

## 3. Exact authorization correction

Replace the CDD-097 §15.1 MODIFY bullet for `infra/azure/validation/lifecycle_static_checks.py` with:

> `infra/azure/validation/lifecycle_static_checks.py`, consisting of:
>
> **(a)** an append-only I3 section containing at least the compensating controls of CDD-097 E97-1 §7;
>
> **(b)** exactly two in-place amendments of existing checks. No other existing check, helper or V2 scenario changes; the check names are unchanged.
> 1. **I1 `V1-S2-ops-mutations-only-in-wait-functions`.** `allowed_ops` is extended by exactly the seven function names of E97-1 §4. Every original I1 entry and the detection logic are unchanged.
> 2. **I2 `I2-A04-no-routine-path-executes-bootstrap-or-resume-template`.** It is narrowed exactly as in E97-1 §6. Every other file and line remains forbidden; `run_db_bootstrap` and `001_create_roles` remain forbidden everywhere.

Nothing else in CDD-097 §15 changes. No new file, identity, role or workflow is authorized.

## 4. Seven-function authorization matrix

These are the **only** functions added to `allowed_ops`. Each has the following properties:
- It is defined once in `infra/azure/lifecycle/az_lifecycle_ops.sh`.
- Its **first** statement is the runtime self-check `_i3_require_guard <kind>` (§5).
- It contains **exactly** the permitted Azure write command(s) below. Each such line ends `|| return 2` (unknown outcome).
- It receives its target as an argument that the guard has already compared with the protected intent.
- It uses no `az rest`, no `curl` and no command whose path or verb is built from a variable.

| # | Exact name | Mutation kind (1:1) | Authorized purpose | Permitted Azure write (only) | Terminal observation (rc 0) | Permitted invocation path (only) |
|---|---|---|---|---|---|---|
| 1 | `hibernation_delete_wait` | `i3_delete` | Ensure-absent delete of **one** allowlisted ephemeral resource (CDD-097 §8 deletion steps 2, 3, 5) | One of: `az containerapp delete --resource-group <rg> --name <app> --yes`, `az containerapp job delete --resource-group <rg> --name <job> --yes`, `az containerapp env delete --resource-group <rg> --name <cae> --yes`. The sub-command is selected by a closed `case` on the kind argument (`app`, `job`, `env`). | Two consecutive reads return ResourceNotFound for the exact resource | `mutate_with_ownership` from `azure-lifecycle-hibernate.yml` only, in `HIBERNATE_DELETING_APPLICATION_TIER` / `HIBERNATE_DELETING_ENVIRONMENT`, under the **HIBERNATION** login |
| 2 | `app_tier_deploy_wait` | `i3_deploy` | RG-scoped deployment of `app-tier-resume.bicep` (Resume step 1; binding stage `SniEnabled` at step 7) | `az deployment group create --resource-group <rg> --name <deterministic azco-resume-<env>-g<g>-<stage>> --template-file infra/azure/app-tier-resume.bicep --parameters @<file> --output none` | Deployment `Succeeded` **and** the CDD-097 §6.2 post-deploy reconciliation | `mutate_with_ownership` from `azure-lifecycle-resume.yml` only, in `RESUME_RECREATING_ENVIRONMENT`, `RESUME_RECREATING_APPLICATION_TIER`, `RESUME_BINDING_CERTIFICATES`, under the **HIBERNATION** login |
| 3 | `managed_certificate_create_wait` | `i3_cert_create` | Create-if-absent managed certificate for one G-1 hostname (Resume step 6) | `az containerapp env certificate create --resource-group <rg> --name <cae> --hostname <h> --validation-method CNAME --certificate-name <name> --output none` | Certificate `provisioningState=Succeeded` with `subjectName` == `<h>` | `mutate_with_ownership` from `azure-lifecycle-resume.yml` only, in `RESUME_ISSUING_CERTIFICATES`, HIBERNATION login; at most two attempts (CDD-095 §15.1) |
| 4 | `managed_certificate_delete_wait` | `i3_cert_delete` | Delete one managed certificate matching the allowlist predicate: a child of this environment's managed environment with `subjectName` in its hostname set. Used at Hibernate deletion step 4, and for a failed certificate before Resume attempt 2. | `az containerapp env certificate delete --resource-group <rg> --name <cae> --certificate <name> --yes` | Two reads: the certificate is absent | `mutate_with_ownership` from `azure-lifecycle-hibernate.yml` (`HIBERNATE_DELETING_APPLICATION_TIER`) or `azure-lifecycle-resume.yml` (`RESUME_ISSUING_CERTIFICATES`), HIBERNATION login |
| 5 | `hostname_add_wait` | `i3_hostname_add` | Add one G-1 hostname to its app with binding `Disabled` (Resume step 5). This is the runtime-observed CDD-077 R12 order and must precede the managed certificate. | `az containerapp hostname add --resource-group <rg> --name <app> --hostname <h> --output none` | The app's `customDomains` contains `<h>` with `bindingType=Disabled` | `mutate_with_ownership` from `azure-lifecycle-resume.yml` only, in `RESUME_BINDING_HOSTNAMES`, HIBERNATION login |
| 6 | `acr_digest_lock_wait` | `i3_acr_lock` | Lock one manifest-referenced digest against deletion and overwrite (CDD-095 §14.4; CDD-097 §8 E-7) | `az acr repository update --name <noetva<env>eus2acr> --image <repo>@sha256:<digest> --delete-enabled false --write-enabled false --output none`. **The literal values are fixed `false`; no unlock path exists.** | Read-back shows `deleteEnabled=false` and `writeEnabled=false` | `mutate_with_ownership` from `azure-lifecycle-hibernate.yml` only, in `HIBERNATE_CAPTURING_MANIFEST`, HIBERNATION login |
| 7 | `migration_alert_set_wait` | `i3_alert_set` | Set the `enabled` flag of exactly `noetva-<env>-eus2-alert-migration-job-failed` (CDD-095 §11.6): disable at Hibernate (prior state recorded in the manifest); restore the recorded prior state at `RESUME_VERIFYING` | `az monitor metrics alert update --resource-group <rg> --name noetva-<env>-eus2-alert-migration-job-failed --enabled <true\|false> --output none` | Read-back `enabled` == requested | `mutate_with_ownership` from `azure-lifecycle-hibernate.yml` (`HIBERNATE_DELETING_APPLICATION_TIER`) or `azure-lifecycle-resume.yml` (`RESUME_VERIFYING`), HIBERNATION login |

The Azure permissions behind these commands are exactly those already frozen for `id-hibernation-<env>` (CDD-095 §10.3 as amended by CDD-097 §14). This erratum adds none. Whether each CLI command maps to exactly those actions is **UNPROVEN until I3-RT V5**.

## 5. The guarded I3 wrapper (CDD-097 §7.2, made exact)

**The guarded wrapper is `mutate_with_ownership` itself.** Its I3 guard is mandatory whenever **either** of these holds:
- the ownership row's `ownerKind` (as read inside the call, not from an environment variable) is `HIBERNATE` or `RESUME`;
- the mutation kind is one of the seven `i3_*` kinds.

An `i3_*` kind under any other `ownerKind` is refused.

**When mandatory, the guard performs, before the existing renew → intent → mutation → outcome sequence:**
1. Read the **protected state row** and require:
   - `protectedPendingMutation` {`mutationId`, `kind`, `targetResourceId`, `step`, `generation`} equal to this call's kind, the full target ID (from `hibernation_targets.py`), `operationStep` and `hibernationGeneration`;
   - `protectedFenceToken` == the caller's fencing token;
   - `operationId` / `operationKind` equal to the caller's;
   - no unresolved integrity failure.
2. Adopt the protected `mutationId` as the ownership intent's mutation ID.
3. Export the runtime guard context `MUT_I3_GUARDED=<mutationId>` and `MUT_KIND=<kind>` for the duration of the call only.
4. For `i3_deploy`, require a fresh read of PostgreSQL `Stopped` (§9.1 R-ISO-1).

**Required order** (CDD-097 §7.2 steps 1 and 8):
- The protected intent is written beforehand by `i3_protect_intent` in a workflow step under the **LIFECYCLE** login.
- It is cleared afterwards by `i3_protect_clear` under the **LIFECYCLE** login.
- The mutation step runs under the login named in §4.

**Function self-check.** `_i3_require_guard <kind>` returns 1 **before any Azure call** unless all of these hold:
- `MUT_I3_GUARDED` is set and equals `MUT_ID`;
- `MUT_KIND` equals the function's declared kind.

A direct call, a call through another wrapper, or a call with the wrong kind therefore never reaches Azure.

**I1 kinds in I3 operations.** I1 kinds (`pg_start`, `pg_stop`, `app_start`, `app_stop`) issued during a HIBERNATE or RESUME operation pass through the same guard. I1 operations (START, STOP, BASELINE, DEPLOY, CONTAINMENT, ADOPT, ATTEST, VERIFY, RECONCILE_MUTATION) are unaffected: the guard is inactive and every V2 setup is byte-unchanged.

## 6. Exact I2-A04 narrowing

| String | Permitted occurrences (only) | Forbidden everywhere else in the I2-A04 scan set (all workflows, the ops script, `lifecycle_cli.py`, `lifecycle_controller.py`, `ownership.py`) |
|---|---|---|
| `app-tier-resume` | `azure-lifecycle-resume.yml`; and in the ops script exactly two functions: `app_tier_whatif` (read-only: `az deployment group what-if`) and `app_tier_deploy_wait` | yes, including the Start, Stop, attest, sweep, monitor, reconcile, deploy and golden-restore workflows and every other ops function |
| `db-bootstrap` | exactly one ops function, `bootstrap_job_present`, whose body is a single `az containerapp job show … --query id` read. Exit 3 + ResourceNotFound gives `absent`; any other error gives `unknown`, which is a refusal. | yes. Target constants live in `hibernation_targets.py` / `manifest.py`, outside the I2-A04 scan set, and only as **excluded** entries (§7 C-6) |
| `run_db_bootstrap`, `001_create_roles` | nowhere | yes (unchanged) |

**Explicitly prohibited** in every I3 path, directly or indirectly:
- executing, starting, creating, deploying, updating, restarting, deleting or exec-ing the bootstrap job, its image or its SQL;
- passing `bootstrap_job_present` (or its output) as a target to any write;
- deploying `app-tier-resume.bicep` from any routine path (Start, Stop, sweep, monitor, deploy, golden restore, attest, reconcile).

## 7. Mandatory compensating controls (append-only I3 section; frozen)

Each control is a named `[STATIC]` or `[SHIM]` check. Lexical matching is used only where it is sufficient. Structural parsing, AST analysis and adversarial mutants establish the property otherwise.

**Scope.** The **I3 corpus** is `az_lifecycle_ops.sh`, every `azure-lifecycle-*.yml` (run blocks and step structure), and the production Python modules in `infra/azure/lifecycle/`.

| ID | Control | Method |
|---|---|---|
| C-1 | **Default-deny Azure write classifier.** Every `az` invocation in the I3 corpus is parsed (line continuations joined; command path up to the first option; final path token = verb). READ verbs are a closed set: `show`, `list`, `query`, `download`, `list-versions`, `what-if`. `az rest` is READ only with `--method get`. Every other invocation is a WRITE. A WRITE may occur **only** inside: the 8 I1 wait functions; the 7 §4 functions; or the closed data-plane evidence writers `lifecycle_row_write` (`storage entity insert\|replace`), `heartbeat_post` (`az rest --method post --resource https://monitor.azure.com`) and `manifest_blob_upload` (`storage blob upload` to `manifests-<env>` only; capture-once; CDD-097 §8 E-3). The classifier must pass on the **unmodified I1 corpus**. A prototype run at E97-1 freeze found every existing WRITE inside an allowed function and none inline in any lifecycle workflow. If the implemented classifier does not pass on that corpus, I3 STOPs. | Structural parse |
| C-2 | **Per-function write set.** For each §4 function: its parsed WRITE set equals exactly its permitted command(s); its first statement is `_i3_require_guard <its kind>`; every WRITE line maps failure to `return 2`; it contains no `az rest`, `curl` or `gh`. | Structural parse |
| C-3 | **Invocation-path binding.** Each §4 function name occurs only (i) in its definition and (ii) as the 4th argument of `mutate_with_ownership` with its 1:1 kind, in the workflow(s) and states of §4. It is never invoked directly, from another function, from a non-I3 workflow, or with a different kind. | Token/AST-level scan of ops + YAML |
| C-4 | **Workflow step structure.** In `azure-lifecycle-hibernate.yml` / `-resume.yml`: every step that calls `mutate_with_ownership` with an I3 operation is preceded in the same job by an `i3_protect_intent` step under a LIFECYCLE login, and followed by an `i3_protect_clear` step under a LIFECYCLE login. The mutation step's active login is the §4 login. No other workflow references `i3_protect_intent`, `i3_protect_clear` or any `i3_*` kind. | YAML structure (step order and active login), as in the CDD-096 login-matrix rules |
| C-5 | **No indirection or alias bypass.** The I3 corpus contains no: `eval`; `alias`; `source <(`; `bash -c`/`sh -c`; `xargs`; `command az`/`builtin`/`exec az`/`env … az`; `az` reached through a variable or command substitution in command position; heredoc-generated scripts executed at runtime; `curl` with `-X`/`--request`/`-d`/`--data`/`-T` or any `management.azure.com` URL; `gh api` with a non-GET method or `-f`/`-F` fields; or a function defined in a workflow `run` block that contains a WRITE. The only variable-dispatch sites are `"$fn"` in `mutate_with_ownership` and `"$getter"` in `_wait_for_state`. Every `_wait_for_state` getter argument must be a declared read function. | Structural parse |
| C-6 | **Python cannot reach Azure.** The production modules (`lifecycle_controller.py`, `lifecycle_cli.py`, `ownership.py`, `manifest.py`, `hibernation_targets.py`) import none of `subprocess`, `os`, `socket`, `urllib`, `http`, `requests`, `ctypes`, `importlib`, `shutil`, `asyncio`, and call no `eval`, `exec`, `compile` or `__import__`. In `hibernation_targets.py` / `manifest.py`, `db-bootstrap` appears only in the `EXCLUDED` constants and the refusal predicate; no target-producing function can return it. | AST |
| C-7 | **Bootstrap inertness.** In the I3 corpus, every line containing `db-bootstrap` is inside `bootstrap_job_present`. That function's only `az` call is the read in §6. It is never passed to `mutate_with_ownership`, and its output is consumed only by the E-1 refusal. The existing I1 `bootstrap-job-never-started` check is unchanged and still applies. | Structural + AST |
| C-8 | **Resume template confinement.** `app-tier-resume` occurs only per §6. `app_tier_deploy_wait` is reached only through C-3's path. No routine workflow references `app_tier_whatif` or `app_tier_deploy_wait`. | Structural |
| C-9 | **Adversarial mutants (permanent).** Each disposable mutant of the I3 corpus must be **rejected** by C-1…C-8, or by the unchanged I1/I2 checks:<br>1. a direct call of each §4 function;<br>2. a §4 function called with the wrong kind;<br>3. a §4 function called from `azure-lifecycle-start.yml`;<br>4. an eighth unlisted write function;<br>5. an `alias`;<br>6. `eval "az containerapp delete …"`;<br>7. `bash -c`;<br>8. `$AZ containerapp delete`;<br>9. `az resource delete --ids`;<br>10. `az rest --method delete`;<br>11. `curl -X DELETE https://management.azure.com/…`;<br>12. `gh api -X DELETE`;<br>13. a `subprocess` import in `manifest.py`;<br>14. an inline write in a workflow `run` block;<br>15. a workflow-defined mutating function;<br>16. `db-bootstrap` in a delete line;<br>17. `bootstrap_job_present` passed to `mutate_with_ownership`;<br>18. `app-tier-resume` in `azure-lifecycle-start.yml`;<br>19. a removed `_i3_require_guard` line;<br>20. a removed `\|\| return 2`;<br>21. an unlock `--delete-enabled true`;<br>22. an alert name other than the migration alert. | Mutation testing |
| C-10 | **Runtime refusal (SHIM).** Against the existing fake `az`: a direct call of each §4 function issues **no** `az` call; a wrong kind is refused; a missing or mismatched protected intent or `protectedFenceToken` issues nothing; an `i3_*` kind under a non-I3 owner is refused; `i3_deploy` with PostgreSQL `Ready` is refused. **All existing V2 scenarios run unchanged and must still pass** (the shim floor is not reduced). | SHIM |

## 8. Original versus revised guarantees

| Guarantee | Before E97-1 | After E97-1 |
|---|---|---|
| Ops Azure mutations confined to named wait functions | 8 I1 functions; enforced only for commands matching the I1 regex | The same 8 plus exactly 7 named I3 functions. **Strengthened:** C-1 classifies **every** `az` call by default-deny, closing the regex gaps (D-2) for the whole I3 corpus. |
| Mutation functions called only through `mutate_with_ownership` | I1 sibling check | **Unchanged**, and it now also covers the I3 functions (D-1). Plus C-3 kind, workflow and state binding, and the C-10 runtime self-check. |
| Every mutation failure is OUTCOME_UNKNOWN | F1 for regex-matched lines | F1 unchanged; C-2 extends it to every I3 WRITE line |
| No routine path executes the resume template | Absolute ban | Ban unchanged for every routine path. The Resume path is permitted only as §6 and C-8. |
| No path references, executes or mutates bootstrap | Absolute string ban | Execution, mutation and deletion remain **absolutely** prohibited (§6, C-7, the unchanged `bootstrap-job-never-started`). Exactly one read-only presence probe is permitted, because Hibernate's safety precondition requires it. |
| Integrity-failure writer is unique | F9 audit | **Unchanged** (§9.2) |
| Protected-state fencing | — | CDD-097 §7, enforced inside `mutate_with_ownership` (§5) |
| Floors | I1 static 71; I2 static 26 | Unchanged: both amended checks keep their names. New I3 checks are additional. |

**No I1 or I2 prohibited behaviour becomes possible.** Each relaxation is confined to named functions, named workflows and named states. Each is guarded at runtime (§5) and statically (C-1…C-8), and tested adversarially (C-9, C-10).

## 9. Resume implementation invariants (recorded and validated; no new authority)

### 9.1 Application isolation

Validated against CDD-095 §13.8 ("db-verify PASS … **before apps start**"), §13.9 ("Start / Resume: PostgreSQL ready → db-verify must equal → apps start") and §15.1 (step 1: "PostgreSQL **still stopped**"; step 8: late PostgreSQL start).

| ID | Invariant | Enforcement |
|---|---|---|
| R-ISO-1 | Every `i3_deploy`, `i3_hostname_add` and `i3_cert_*` mutation of a Resume happens with PostgreSQL observed **Stopped** by a fresh read inside the guard. If PostgreSQL is Ready (for example on a retry after a failure past step 8), the guard refuses. Recovery is containment (PostgreSQL stopped), then retry. | Guard (§5); C-10 |
| R-ISO-2 | In `RESUME_STARTING_DATABASE`, **before** `pg_start`, both apps are observed **Stopped** (`app_stop` through the guard if they are Running), and no job execution is non-terminal. | Controller precondition; SHIM |
| R-ISO-3 | Apps start only in `RESUME_VERIFYING`, after `record-start-verification` recorded PASS for **this** operation (`dataVerifiedOperationId == operationId`), mirroring the I1 `STARTING_APPLICATION` guard. | Guard on `app_start` under RESUME; V0 |
| R-ISO-4 | Containment never starts an app and leaves PostgreSQL stopped or stops it. | Existing containment + V2 |

**Result: no transient application-to-database window exists.**
- Before step 8 PostgreSQL is stopped, so there is no listener.
- Between `pg_start` and db-verify, the apps are stopped and cannot be woken by traffic. The I1 Stop mechanism already depends on this.
- `migrate` and `golden-restore` are manual-trigger jobs that no I3 path starts. Deploy and golden restore need DEPLOY-style ownership, which is refused while RESUME ownership is held.

**Residual.** Actors outside the protocol (the operator through the Portal/CLI) are not fenced (CDD-095 R-26; unchanged).

**Authority.** `app_stop` and `app_start` are existing `id-lifecycle` actions and existing I1 wait functions. The ordering is a controller rule within CDD-097 §15.1. **No new frozen authorization is required.**

### 9.2 Integrity-failure authority

- **One writer.** Resume reuses the existing `record-start-verification` path (`lifecycle_record_start_verification` → `cmd_record_start_verification`), widened **inside that function** to the following pairs:
  - (`STARTING_VERIFYING_DATA`, START operation) → PASS or `FAILED_START`;
  - (`RESUME_VERIFYING`, RESUME operation) → PASS or `FAILED_RESUME`.
- **F9 audit still holds.** The SOURCE check `F9-integrity-failure-set-only-by-start-verification-never-cleared` slices exactly that function and still holds. `F9-start-verification-persisted` and `F9-fingerprint-writers-exhaustive` are unaffected: Resume records no trusted fingerprint and uses no `compare-fingerprint`.
- **Blocked transitions.** `guard_fingerprint_transition` additionally blocks `HIBERNATE_REQUESTED` and `RESUME_REQUESTED` under an unresolved integrity failure. This is a controller rule within CDD-097 §15.1.
- **No second writer** is introduced. **No new frozen authorization is required.**

## 10. E97-1(c) — CDD-097 §8 E-11 clarification (separately disclosed)

**CDD-097 §8 E-11 reads:** "Trusted fingerprint, `dataVerifiedOperationId`, no integrity failure — F9".

**SOURCE.** The frozen I1 contract sets `dataVerifiedOperationId = None` on every transition to `START_REQUESTED` or `DORMANT` (`lifecycle_cli.cmd_apply_transition`). A DORMANT row (the only Hibernate start state, E-1) therefore never carries it.

**Clarified E-11:**
- the trusted fingerprint fields `contentFingerprint`, `schemaFingerprint`, `fingerprintSpecVersion`, `fingerprintAt` and `baselineOrigin` are present;
- `dataVerifiedOperationId` **is null** (required: a non-null value at DORMANT is an inconsistency, so refuse);
- no unresolved integrity failure.

The literal reading would refuse every Hibernate (fail-closed, never unsafe). The clarification restores the frozen intent, the F9 trusted-fingerprint presence, and adds no authority.

## 11. Unaffected boundaries

- **CLI-SRC (CDD-097 §15.2) is unaffected.** `infra/azure/cli/**` is outside the I2-A04 scan set and the I3 corpus. Its own static section remains append-only.
- **G4P-SRC (CDD-097 §15.3) is unaffected.** `infra/azure/db-bootstrap/docker_recovery_proof.sh` is outside both sets and runs locally only.
- **Other text.** CDD-095, CDD-096, CDD-097 §1–§14 and §16–Annex A are unchanged, apart from the §8 E-11 clarification (§10).
- **No-change list:** runtime sequence, merge gates, regression floors, release manifest.

## 12. Registry

`architecture/INDEX.md`: the CDD-097 row gains "· [Erratum E97-1](…)". There is no new row, the release manifest is not regenerated (CDD-095/096/097 precedent: a work-order annotation is not a released architecture artifact), and nothing else changes.

## 13. CR-001, five-hat review and architecture drift

- **Gate A: PASS.** A companion erratum per precedent; frozen text untouched; exact scope; no business artifact.
- **Gate B: PASS.** Every relaxation is named, bounded and paired with a structural or adversarial control. The draft's defects (D-1, D-2, D-3) are disclosed and corrected.
- **Gate C: PASS.** No business semantics. Resume remains operator-gated. Bootstrap execution remains impossible from automation.

| Hat | Review |
|---|---|
| Architect | Closed lists are extended by name, never by pattern. The guard lives in the single existing ownership choke point. |
| Security | Default-deny write classification; runtime self-checks; bypass mutants; no new permission. |
| Operations | Resume app isolation is explicit. Integrity authority is unchanged. |
| Product | No change. |
| Quality | Floors and names are preserved. Coverage only grows; every new rule has a mutant. |

**Drift:** none to the business architecture. Infrastructure governance only.

## 14. Final status

E97-1 is FROZEN on the merge of its governance PR, after explicit owner approval. It is a mandatory prerequisite of I3-SRC and authorizes no source change by itself. The I3 implementation prompt may then be reissued unchanged in scope, with this erratum governing the two static-check amendments, the guard design and E-11.
