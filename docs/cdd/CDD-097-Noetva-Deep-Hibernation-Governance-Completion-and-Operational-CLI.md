# CDD-097 — Noetva Deep Hibernation Governance Completion and Operational CLI

Version: 1.0 FROZEN
Status: FROZEN (governance and Artifact Authorization). This document authorizes **source implementation only**: phases I3-SRC, CLI-SRC and G4P-SRC (§15). It authorizes **no runtime action**: no CP, CP-LOCK, GH, DNS, DB, SECRET, ENTRA, AZ-ND*, AZ-D*, OPS-ACTIVATE or MERGE class step. Every runtime step needs its own explicit authorization.
Implementation state: NOT STARTED
Program phases: `NOETVA-AZCO-I3-DRG` (discovery and package) → `NOETVA-AZCO-I3-G` (owner decisions; refinements AM-R1…AM-R6; this freeze)
Depends on:
- CDD-095 v1.0 FROZEN;
- CDD-096 v1.0 FROZEN.

This document **amends** both by the explicit matrix in §17. Their texts are not edited.

**Publication note.** Following the CDD-087/095/096 precedent, the architecture freeze and the Artifact Authorization are combined in this single document. **Annex A** (CDD-096 Errata ER-1) is normative and part of this document. No companion file is authorized.

**Evidence labels.**
- **OBS:** read-only observation of the repository, the GitHub API or Azure, 2026-12-02/03.
- **DOC:** vendor documentation, cited.
- **INF:** an inferred requirement.
- **UNPROVEN:** must be proven at a named runtime gate.

No UNPROVEN control is represented as proven. Unit, shim, static and Docker results are never reported as Azure-runtime proof (CDD-095 §21 truth rule).

---

## 1. Authoritative baseline

| Item | Value |
|---|---|
| `origin/main` at freeze | `853de82c5de70e3357e0ebe04fb776d09c0a604d` (PR #259 merge; P-1 source on top of I1 `f79b4a6` and CDD-096 `965429a`) |
| I2 | PR #260: head `d3060f32ec8c121cccf467dfd84eb6f228ae34c8`, base `main`, merge-base `853de82`. 10 files: 2 created, 8 modified. CI 6/6 SUCCESS; CLEAN. **Open; merges only after CDD-095 V4.** |
| Identifier revalidation | No `CDD-097` file on `origin/main` (highest CDD-096). None on any remote-tracking branch. No PR title referencing CDD-097. Number approved by the owner (I3-G §1). |
| Registry | `architecture/INDEX.md`. `make verify-architecture` passed (205 artifacts) at freeze. |
| Review authority | `docs/review/CR-001.md`, AGENTS.md playbook, CDS-001 |

**Fresh evidence at DRG** (on the I2 head, which contains `853de82`):

| Gate | Result | Label |
|---|---|---|
| V0 | 253 | LOCAL |
| I1 static | 71 | STATIC |
| V2 | 84 | SHIM |
| I2 static | 26 | STATIC |
| I2 local | 38 | LOCAL |
| CDD-096 static | 43/43 | STATIC |
| Architecture | 205 | |

**Carried forward:** V3 Docker 36 and backend 2425 (P1-VM at `853de82`; I2 touches neither the backend nor db-verify); the stable-origin frontend Docker proof (I2 report).

## 2. Mission and scope

**Mission.** Close every governance gap that blocked AZCO-I3 (Deep Hibernation / governed Resume) and the operator CLI, without weakening any frozen safety, integrity or security control.

**In scope:**
- revision naming;
- I3 mutation fencing;
- the bootstrap recovery and retirement dependency;
- credential-rotation gating;
- the durable Resume access-restoration checkpoint;
- the operator CLI contract;
- manifest attestation prerequisites;
- CDD-096 ER-1;
- exact artifact authorization and sequencing.

**Out of scope:**
- every runtime action;
- business, OQI, frontend and backend behaviour;
- Cloudflare automation (G-2/H-6 unchanged);
- the `db-bootstrap` redesign (H-11 remainder);
- staging and production.

**No business Entities, Services, Value Objects or Enums are authorized.**

## 3. Owner decisions (I3-G, 2026-12-03)

| ID | Decision |
|---|---|
| O-1 | The governance direction of AZCO-I3-DRG is approved. The number is CDD-097. |
| O-2 | ER-1 is included as normative **Annex A**; there is no separate errata PR. |
| O-3 | AM-1…AM-10 are approved, subject to the refinements AM-R1…AM-R6 (§6–§11). |
| O-4 | Early I3 and CLI **source** implementation is permitted after this document merges. All runtime certification requirements and implementation **merge** gates are preserved. |
| O-5 | D1: keep deterministic `azco-<generation>` revision naming. |
| O-6 | D2: preserve both existing bootstrap jobs until a separately authorized retirement. Hibernate refuses while one exists and never deletes it. |
| O-7 | D3: every deferred runtime dependency is preserved. No DNS, certificate, registry, credential, database or application deployment action is authorized. |
| O-8 | Credential rotation is a **mandatory pre-V4 security gate**, under separate authorization (§9.4). |

## 4. Amendment closure AM-1 … AM-10

| ID | Decision | Final rule | Closed by |
|---|---|---|---|
| AM-1 | Revision naming | `azco-<generation>`, with integrity per AM-R1 | §6 |
| AM-2 | Access-restoration state | `RESUME_AWAITING_ACCESS_RESTORATION`, made durable per AM-R4 | §5, §10 |
| AM-3 | db-verify recreation | The operator redeploys `db-verify-deploy.bicep` at the AM-2 checkpoint (the template declares role assignments). `id-hibernation-<env>` has no `assign/action` on `id-dbverify-<env>` and **no** `Microsoft.Authorization/*` action. | §10, §14 |
| AM-4 | Table rights of `id-hibernation` | Ownership table R/W; state table **R** only. Every state write is made under the `id-lifecycle-<env>` login (CDD-096 §9.1/§9.4). | §7, §14 |
| AM-5 | Bootstrap | Hibernate refuses `BOOTSTRAP_JOB_PRESENT` and never deletes the job. Retirement is a separate operator AZ-D action after §9 prerequisites. | §9 |
| AM-6 | Destructive binding | Superseded and strengthened by AM-R2: the protected fencing protocol | §7 |
| AM-7 | Sequencing | Early I3-SRC and CLI-SRC; merge gates unchanged | §16 |
| AM-8 | AZCO-CLI | Authorized with the AM-R5 contract | §11, §15 |
| AM-9 | Status marker | Replaced by the versioned status schema `azco-status/v1` (AM-R5) | §11.3 |
| AM-10 | Checkpoint probes | CDD-096 §12(c) means §11 **as corrected by Annex A** | §10, Annex A |

## 5. State machine delta

**New state:** `RESUME_AWAITING_ACCESS_RESTORATION` (category Resume, human checkpoint).

```
HIBERNATED → RESUME_REQUESTED → RESUME_RECREATING_ENVIRONMENT → RESUME_RECREATING_APPLICATION_TIER
  → RESUME_AWAITING_ACCESS_RESTORATION
  → RESUME_AWAITING_DNS_ATTACH → RESUME_DNS_PROPAGATING → RESUME_BINDING_HOSTNAMES
  → RESUME_ISSUING_CERTIFICATES → RESUME_BINDING_CERTIFICATES → RESUME_STARTING_DATABASE
  → RESUME_VERIFYING → RESUME_AWAITING_AUTH_ATTESTATION → READY          (each → FAILED_RESUME)
```

**Human-checkpoint states:**
- Hibernate: `HIBERNATE_AWAITING_DNS_DETACH`.
- Resume: `RESUME_AWAITING_ACCESS_RESTORATION`, `RESUME_AWAITING_DNS_ATTACH`, `RESUME_AWAITING_AUTH_ATTESTATION`.
- Start (I1): `START_AWAITING_AUTH_ATTESTATION`.

**Unchanged:**
- every other CDD-095 §11 state, transition and recovery edge;
- "READY/IN_USE never → HIBERNATE_* directly";
- F1–F9 and the CDD-096 §9 ownership/integrity separation.

**New protected state-row fields** (non-secret; written only by `id-lifecycle-<env>`):

| Field | Purpose |
|---|---|
| `protectedFenceToken` | §7 |
| `protectedPendingMutation` = {`mutationId`, `kind`, `targetResourceId`, `step`, `generation`, `issuedAt`} or null | §7 |
| `appTierRecreatedAt` | §10 |
| `accessRestoration` = {`verifiedAt`, `evidenceSha256`, `probeRunId`, `operator`} | §10 |
| `checkpointName`, `checkpointEnteredAt` | §10 |
| `manifestAttestationVerifiedAt` | §12 |

## 6. AM-R1 — Deterministic revision integrity

### 6.1 Platform constraints (DOC; full-name limit UNPROVEN)

**Suffix rules** ([Container Apps revisions](https://learn.microsoft.com/en-us/azure/container-apps/revisions)):
- lower-case alphanumerics and `-` only;
- starts with a letter;
- ends with an alphanumeric;
- no `--`;
- at most 64 characters.

**Uniqueness** ([ARM template specification](https://learn.microsoft.com/azure/container-apps/azure-resource-manager-api-spec)): `revisionSuffix` "must be unique as the runtime rejects any conflicts with existing revision name suffix values". Changes to `properties.template` are revision-scope (they create a revision). Changes to `properties.configuration` are application-scope (no revision).

**Full name.** The revision name is `<app>--<suffix>`. No full-name length limit is documented, so it is **UNPROVEN**. The design budget is ≤ 54 characters: the longest AZCO name, `noetva-demo-eus2-frontend--azco-999999`, is 38.

### 6.2 Rules

| Rule | Specification |
|---|---|
| Format | `revisionSuffix = "azco-" + str(g)`, with `g` an integer in 1…999999 and no leading zero; regex `^azco-[1-9][0-9]{0,5}$`. Apps only (`…-backend`, `…-frontend`); jobs have no revisions. |
| Generation | `hibernationGeneration` is monotonic per environment. It is assigned as previous + 1 at `HIBERNATE_REQUESTED` from DORMANT, never reused for a new capture, and kept by every retry and rollback of the same generation. |
| Exhaustion | At `g = 999999`, `HIBERNATE_REQUESTED` is refused (`GENERATION_EXHAUSTED`). There is no wrap, reuse or reset. Continuing needs a governance amendment. |
| Expected configuration | The controller derives, from the attested manifest only: (a) the **approved revision-scoped configuration** — the normalized complete `properties.template` (`revisionSuffix`, `containers[]` with name, image, command, args, env name/value/secretRef, resources, probes; `initContainers[]`; `scale` incl. rules; `volumes`; `serviceBinds`); and (b) the **approved application-scope configuration**: identity set, `workloadProfileName`, `activeRevisionsMode`, registries (server + identity), secrets (name, `keyVaultUrl`, identity), and ingress except `customDomains`, which is checked per Resume stage. Normalization sorts maps by key, keeps array order where it is semantic, and drops read-only fields. Its SHA-256 is the expected template digest and app-config digest. |
| Pre-deploy check (every attempt) | App absent → deploy. App present → its revision list must be **exactly** `{<app>--azco-<g>}`, and that revision's full template digest **and** the app-config digest must equal the expected values. Then a re-PUT is permitted, and is a revision no-op (same template). Any other revision, a different name, image or any revision-scoped field → **`REVISION_CONFLICT`**. Any application-scope drift → **`APP_CONFIG_CONFLICT`**. Both lead to FAILED_RESUME with **no deployment issued**. |
| Post-deploy reconciliation | Terminal success only when: deployment `Succeeded`; `latestRevisionName` == active revision == `<app>--azco-<g>`; revision `provisioningState=Provisioned`; template digest == expected; app-config digest == expected (with the stage's `customDomains`). Anything else is unknown, which goes to RECONCILE_MUTATION (§7). |
| Retry | Deterministic: the same manifest gives the same template and the same suffix. A platform rejection of the suffix is recorded verbatim (structured code), and the result is FAILED_RESUME. **No automatic fallback suffix**, and no `-r<n>` variant. A changed suffix scheme needs a governance amendment. |
| Rollback reuse | FAILED_RESUME → HIBERNATE_REQUESTED (same `g`) deletes the apps. A later Resume of the same `g` recreates them with the same suffix. Acceptance on a recreated app is **UNPROVEN**; it is tested at V6 as an explicit cycle. A rejection results in FAILED_RESUME (fail closed). |
| Compatibility | `modules/container-app.bicep`: `param revisionSuffix string = ''`, emitted as `template.revisionSuffix` only when non-empty. `main.bicep`/`resources.bicep` never pass it (V1). `app-tier-resume.bicep`: `param revisionSuffix string = ''`, guarded by `fail()` to `''` or the regex. Resume always passes `azco-<g>`; the V4-I2 what-if parity run passes `''`. `azure-deploy.yml` is unchanged (platform suffixes); the next generation captures what is live. |

## 7. AM-R2 — Protected fencing for every I3 mutation

### 7.1 Why a protected-state read alone is insufficient

A state read is a check, not a fence. Between the check and the mutation:
- another actor can advance;
- a forged ownership write (CDD-096 §9.2 / Annex A E-7(d)) can revive a fenced run.

I3 therefore adds two **unforgeable**, ETag-serialized records in the protected state row:
- `protectedFenceToken`, a mirror of the ownership fencing token;
- `protectedPendingMutation`, a protected write-ahead intent.

Only `id-lifecycle-<env>` can write either (CDD-096 §9.1). The CI/CD identity, the ownership-writing identities and the hibernation identity cannot.

### 7.2 Protocol (I3 operation kinds HIBERNATE and RESUME, and every I3 mutation)

**Acquire, continue and takeover.**
1. Ownership acquire, continue or takeover (ETag; token `n`).
2. **Then** state write `protectedFenceToken = n` (ETag on the state row) under the lifecycle login.

Until step 2 succeeds, no I3 mutation may be issued.

**Per mutation, in order.** Any failure before step 5 means nothing is issued.

1. **Lifecycle login:**
   - read the state row and require all of:
     - `operationId` == own;
     - `operationKind` == own;
     - `state` == the mutation's expected state;
     - `operationStep` == the mutation's step;
     - `hibernationGeneration` == own;
     - `manifestSha256` == own (Resume, and Hibernate after capture);
     - `protectedFenceToken` == own token;
     - `protectedPendingMutation` == null;
     - no unresolved integrity failure.
   - Then write `protectedPendingMutation` (ETag on the state row). A 412/409 aborts.
2. **Hibernation (or lifecycle) login:**
   - read ownership and validate (CDD-095 §12.2): owner, token == own == `protectedFenceToken`, lease, `condition=CLEAR`, no pending intent;
   - re-read the state row and require `protectedPendingMutation.mutationId` == own and every step-1 predicate.
3. Write the ownership `pendingMutation` (ETag on the ownership row). A 412/409 aborts; the protected intent is left for reconciliation.
4. Allowlist guard (CDD-095 §10.5) and, for deployments, the AM-R1 pre-deploy check.
5. Issue the mutation; capture any async reference.
6. Poll to a terminal state.
7. Write the ownership outcome and clear (ETag).
8. **Lifecycle login:** clear `protectedPendingMutation`, recording the outcome (ETag).

### 7.3 Race and failure matrix

| Hazard | Result |
|---|---|
| Check-to-mutation race (another actor advances between steps 1 and 5) | Any legitimate advance needs ownership (changes the ownership ETag: step 3 fails) or a state write (changes the state ETag: step 1's write fails, or step 2's re-read differs). Two I3 mutations can never both hold a protected intent: the state-row ETag serializes them. |
| Stale actor (fenced token `n−1`) | The protected `protectedFenceToken` is `n`, so step 1 refuses. A forged ownership row cannot change the protected token. |
| Forged revival (Annex A E-7(d)) | Closed for I3 paths: the forger cannot write `protectedFenceToken` or `protectedPendingMutation`. |
| Abandoned or cancelled workflow | Its intent(s) remain. `if: always()` release happens only with both intents null. A remaining intent blocks everything until RECONCILE_MUTATION. |
| Cross-table partial writes | (a) Protected intent written, ownership intent failed: nothing issued. Reconciliation observes the target and records a verdict, then clears it. (b) Both written, outcome unknown: OUTCOME_UNKNOWN in ownership, protected intent kept, then reconcile. (c) Ownership cleared, protected clear failed: a rerun observes the target terminal, idempotently APPLIED, and clears. (d) A protected clear before the ownership clear never occurs (fixed order 7→8). |
| Unknown Azure outcome | `condition=OUTCOME_UNKNOWN`. No takeover and no acquire while **either** intent is unresolved (CDD-095 §12.2/§12.3, extended to `protectedPendingMutation`). RECONCILE_MUTATION (CDD-095 §12.3 prerequisites: prior run completed, settle ≥ 10 min, two terminal reads ≥ 5 min apart, activity log) writes the CDD-096 §9.3 reconciliation record and clears the protected intent **first**, then the ownership intent. |
| Idempotence | Every I3 mutation is idempotent by construction: ensure-absent deletes (404 is success only for an allowlisted ID); deterministic deployments (AM-R1); certificate create-if-absent with the predicate; lock set to an exact value; alert toggle to an exact value. A duplicate issue never produces a different end state. |

### 7.4 Ownership kinds

`OwnerKind.HIBERNATE` and `OwnerKind.RESUME`, each with a 24 h operation deadline (CDD-095 §15.1).

| Kind | Takeover rule |
|---|---|
| RESUME | Added to `DEADLINE_PROTECTED`. Takeover only after the deadline, by CONTAINMENT or RECONCILE_MUTATION, and only with the CDD-095 §12.4 takeover evidence. |
| HIBERNATE | Also added to `DEADLINE_PROTECTED`. Before the deadline, only a continuation of the **same** operation may act (a lapsed lease at a human checkpoint never permits takeover). After the deadline, only HIBERNATE (manual retry, same generation), CONTAINMENT or RECONCILE_MUTATION may take over, each with the §12.4 takeover evidence. CONTAINMENT issues no Azure mutation unless apps are running. |

**Invariants.** I1 operation kinds, their V2 scenario setups and F1–F9 are **unchanged**. H-1 (start-direction binding of I1 paths) remains a separate decision before V4.

**Feasibility.** The protocol uses only existing primitives: ETag-conditional single-row writes, the per-step login switching already used by `azure-lifecycle-start.yml`, and the CDD-095 §12 reconciliation. No cross-table atomicity is assumed (CDD-096 §9.4). The safety contract is therefore preservable, and **no STOP is required**.

## 8. Hibernate destructive-evidence contract

**Rule.** No delete is issued unless every item is present, unambiguous and current. "Current" means recorded in this operation and generation, and re-validated inside §7 step 1/2. Otherwise the result is `FAILED_HIBERNATE` with no deletion.

| # | Evidence | Check |
|---|---|---|
| E-1 | DORMANT start with an adopted row and a trusted fingerprint; Demo `fundraisingWindowUntil` passed or absent (H-13); `…-db-bootstrap` **absent** (§9) | Read by `id-lifecycle` |
| E-2 | HIBERNATE ownership plus `protectedFenceToken` (§7) | §7 |
| E-3 | Manifest captured **once** for `g` into `manifests-<env>` (version-level immutability policy present) | Blob and version exist |
| E-4 | CDD-095 §14.2 validation. Secret references `{name, envName, keyVaultUrl, identityId}` only. | Refuse on any failure |
| E-5 | Independent read-back by `id-lifecycle` by `versionId`; SHA-256 == state row == attestation subject; attestation verified (§12) **before** `HIBERNATE_MANIFEST_VERIFIED` | Mismatch or unavailable → STOP |
| E-6 | Exact target IDs (CDD-095 §10.5 guard) | String-equal |
| E-7 | Every referenced digest locked (`deleteEnabled=false`, `writeEnabled=false`) and read back | Refuse on any unlocked or absent digest |
| E-8 | Original identity attachments, exactly one per resource, equal to the template mapping | Refuse on mismatch |
| E-9 | Access-restoration set captured by `id-lifecycle` (`roleAssignments/read`) **and** equal to the declared contract (§10.2) at capture time | Refuse on any extra or missing assignment |
| E-10 | Persistent-inventory hash (sorted PERMANENT IDs + `provisioningState`) | Recomputed at V5 and at Resume |
| E-11 | Trusted fingerprint, `dataVerifiedOperationId`, no integrity failure | F9 |
| E-12 | DNS drain: authoritative absence on both Cloudflare nameservers; `asuid.*` byte-equal; DNS-1 (`detachVerifiedAt + max(TTL, 300) + 600 s`) | Never shortened |
| E-13 | Explicit operator authorization: environment reviewer approval of the deletion run and input `confirm=HIBERNATE-<env>-g<g>` | Exact match |

**Deletion order:**
1. migration metric alert disabled (prior state recorded);
2. apps;
3. jobs: migrate, db-verify, golden-restore (Demo);
4. managed certificates (allowlist predicate);
5. the managed environment.

## 9. AM-R3 — Bootstrap recovery, retirement and credential security

### 9.1 Environment-deletion dependency

**DOC.** The managed-environment delete operation deletes "a Managed Environment if it does not have any container apps" ([ManagedEnvironmentsOperations](https://learn.microsoft.com/en-us/python/api/azure-mgmt-appcontainers/azure.mgmt.appcontainers.operations.managedenvironmentsoperations?view=azure-python)). Reports show refusal while an app remains ([Q&A](https://learn.microsoft.com/en-us/answers/questions/1660320/cannot-delete-container-app-environment)).

**UNPROVEN** for jobs. Either way, a job bound to the environment either blocks deletion or is lost with it. **Therefore:**
- Hibernate refuses `BOOTSTRAP_JOB_PRESENT`;
- Hibernate never deletes the job;
- there is no "partial Hibernate" state;
- G-4 retirement is a mandatory prerequisite of the **first full Hibernate per environment**.

Routine Start, Stop, Hibernate and Resume never execute bootstrap, migrate or golden restore (I1 V1, `I2-A04`, extended by I3 V1).

### 9.2 DR-BOOTSTRAP-001 prerequisite classification

| ID | Prerequisite | Class | Closure |
|---|---|---|---|
| U-1 | Human approval of DR-BOOTSTRAP-001 (G-4 CP-0) | **Mandatory before retirement** | Owner approval record |
| U-2 | Bootstrap digest recorded (OS, protected storage) and ACR-locked with read-back | **Mandatory before retirement** | Operator evidence. A rebuild is not an acceptable substitute for retirement. |
| U-3 | Credential consistency `MATCH` (R2) and a valid admin password | **Mandatory before runtime use** (any DR or rotation) **and before retirement** | Operator R2 output |
| U-4 | Credential rotation (app, migrate, admin) | **Mandatory before V4** (O-8) and before retirement | §9.4 |
| U-5 | Inline job secrets | **Deferred, with safety justification.** After P-1 no automated identity holds `listSecrets` or any action on `db-bootstrap` (CDD-096 §6). U-4 invalidates every previously exposed value. Retirement removes the secrets. Bounded by U-4, so **not** safety-critical after rotation. | Recorded residual |
| U-6 | DR ordering while HIBERNATED | **Resolved here** (§9.3). Mandatory in the I3 runbook. | I3-SRC documentation |
| U-7 | Stand-alone deployment of `container-apps-job-db-bootstrap.bicep` | **Mandatory before retirement** | Proven at runtime by the rotation run (§9.4 R-4, what-if plus update of the existing job) |
| U-8 | Role and grant validation | **Mandatory before retirement**, in two parts: (a) LOCAL: the §9.5 Docker exercise runs `002_validate_role_privileges.sql`; (b) RUNTIME: `noetva_app` through the H-3 attestation after rotation, `noetva_migrate` through the first governed deploy (CDD-096 P8 at V4) | Docker log; V4 evidence |

No safety-critical prerequisite is deferred.

### 9.3 Recovery window (resolves U-6; no circular dependency)

**Observation (SOURCE).**
- Backend `/health` returns a constant and touches no database (`backend/app/api/health/router.py`).
- db-verify uses the separate `noetva_verify` role.
- An unauthenticated OQI request returns 401 before any data access.

Therefore no automated Resume or Start gate depends on `noetva_app` or `noetva_migrate`. Broken application roles surface only at the human H-3 attestation.

**Rule.** Database role/grant recovery and credential rotation run only inside a **recovery window**: an environment in `START_AWAITING_AUTH_ATTESTATION` or `RESUME_AWAITING_AUTH_ATTESTATION`, where:
- the START/RESUME ownership is held and deadline-protected, so no governed actor can mutate until the deadline;
- PostgreSQL is Ready;
- the managed environment exists;
- data integrity was already verified (db-verify fingerprint equality);
- no job execution is non-terminal.

This **replaces** DR-BOOTSTRAP-001 §5's unspecified "operator holds lifecycle ownership".

**Exits:**
- After recovery, the operator attests (H-3), giving READY.
- If the deadline passes, containment gives FAILED_*. A retry (Start, or Resume from FAILED_RESUME) re-enters the window.

**Circularity.** Resume needs only the managed environment, PostgreSQL and `noetva_verify` to reach the window. Database recovery needs only the window. If Resume fails **before** the window (environment, application tier, access restoration, DNS or certificates), the cause is never an application-role defect, so recovery is not needed. Fix the cause and retry. **No circular dependency exists.**

### 9.4 Credential rotation (mandatory pre-V4 gate; separately authorized; not authorized here)

**Classes:** SECRET + DB + AZ-ND-DEP + AZ-ND-OPS (operator).

**Preconditions:**
- RT-P1-6 (Contributor removed) and RT-P1-8 (named-secret Key Vault) complete;
- U-3 `MATCH`;
- Dev first;
- the environment in a §9.3 recovery window;
- a PITR point inside retention.

**Values** travel operator → Key Vault only. The agent never reads, prints or handles a value.

| Step | Action | Rollback boundary |
|---|---|---|
| R-1 | Generate new `noetva_app` and `noetva_migrate` passwords locally (`0700` temp dir) | Discard |
| R-2 | Set new Key Vault versions **together**: `postgres-app-password` + `ctec-database-url`; `postgres-migrate-password` + `ctec-migration-database-url`. R2 check `MATCH`. | **Reversible:** re-set the previous versions' values as new versions; no database change yet |
| R-3 | Verify the bootstrap image digest is locked (U-2 evidence) | — |
| R-4 | What-if, then **update** the existing `…-db-bootstrap` job (inline secure values = new values; admin unchanged). The what-if must show only that job's update (proves U-7). | Reversible: redeploy with the previous values |
| R-5 | Run the job once (DB); verify per DR-BOOTSTRAP-001 §8 log lines | **Point of no return.** Roll forward only: R2 must `MATCH`; re-run converges. |
| R-6 | Exactly one backend revision restart (CDD-096 RT-P1-8 precedent); `/health` 200; unauthenticated 401 | — |
| R-7 | H-3 attestation (authenticated browser) gives READY, proving `noetva_app` | Failure: retry R-5/R-6; never change Key Vault to match an unknown value |
| R-8 | Admin rotation: `az postgres flexible-server update --admin-password` (new value), then set `postgres-admin-password`, then update the job's inline admin value (R-4 again). R2 check. | Before Key Vault update: re-run the update with the previous value. After: roll forward. |
| R-9 | Evidence (no values): Key Vault version timestamps, R2 `MATCH`, job execution status, READY. Then Stop; next governed deploy (P8) proves `noetva_migrate`. | — |

The bootstrap job is **preserved** (updated with the new values). Its deletion (DR-BOOTSTRAP-001 R8) is **retirement**, which needs its own authorization (§9.6).

### 9.5 Mandatory disposable local Docker recovery exercise (G4P-SRC artifact)

`infra/azure/db-bootstrap/docker_recovery_proof.sh` runs the real `run_db_bootstrap.sh` / `001` from the repository bootstrap image against a disposable `postgres:17-alpine`, on a temporary Docker network. Test passwords are random and never printed. Everything is removed afterwards.

**It must prove:**
1. Fresh run: roles exist with the declared attributes; `002_validate_role_privileges.sql` passes as `noetva_app`.
2. **Idempotency:** a second identical run gives identical role attributes, an identical privilege catalog snapshot (`pg_roles`, `information_schema.role_table_grants`, default ACLs) and no new objects.
3. **Data preservation:** business tables are seeded with representative rows. A content hash of every table is identical before and after both runs.
4. `noetva_verify` grants (`003`) are unchanged.
5. **Failure handling:** an interrupted run (container killed mid-script) and an induced statement failure; a re-run with the same values converges to the snapshot of (2).
6. **Rollback / roll-forward:**
   - a run with a wrong app password makes `noetva_app` authentication fail;
   - a re-run with the correct value restores it;
   - data hash unchanged.
7. Output scan: no test password, DSN or row value in any log.

**Result: PASS or FAIL. A PASS is required before any retirement authorization, and before rotation (recommended).**

### 9.6 Retirement (separately authorized operator AZ-D action)

**Preconditions:**
- U-1, U-2, U-3, U-4, U-7 and U-8(a) closed;
- the §9.5 exercise PASS on the reviewed `main` commit;
- the DR-BOOTSTRAP-001 job module reproducible (U-7).

**Action.** DR-BOOTSTRAP-001 R8 (`containerapp job delete`) by the operator. Never a workflow, never `id-hibernation`. Then evidence that the job is absent and the identity is retained.

**Order.** Dev before Demo. Each before that environment's first Hibernate.

## 10. AM-R4 — Durable human checkpoints and access restoration

### 10.1 Durable checkpoint state (all human-checkpoint states, §5)

- **Ownership.** Ownership is **held**, never released at a checkpoint. The lease may lapse.
- **Takeover.** Takeover is refused before `operationDeadlineAt` (RESUME and HIBERNATE are both deadline-protected, §7.4).
- **Preserved in the protected state row:**
  - `operationId`, `operationKind`, `hibernationGeneration`;
  - `manifestSha256`, `manifestBlobVersionId`;
  - `protectedFenceToken`;
  - `operationDeadlineAt`;
  - `checkpointName`, `checkpointEnteredAt`;
  - the integrity evidence (trusted fingerprint fields).
- **Continuation.** A new workflow run of the **same** operation:
  1. calls ownership `continue_operation` (bumps the token; refused after the deadline);
  2. writes `protectedFenceToken` (§7.2);
  3. re-reads the manifest by `versionId` and checks the SHA-256 against the row;
  4. re-verifies the attestation (§12);
  5. then proceeds.

  The continuation input carries `confirm=<ACTION>-<env>-g<g>`. A mismatch refuses.
- **Cancellation.** `action=abort` with `confirm=ABORT-<KIND>-<env>-g<g>` (same operation):
  - **Resume:** containment gives FAILED_RESUME (apps stopped; PostgreSQL stays or is stopped; environment retained);
  - **Hibernate before deletion:** FAILED_HIBERNATE; the operator re-attaches DNS if detached; abandon → DORMANT only with live proof (CDD-095 §11.2).
  - The release follows only with both intents null.
- **Timeout without a running workflow.**
  - **Hard backstop:** `continue_operation` refuses after the deadline, so the operation cannot advance.
  - The scheduled restart monitor observes `now > operationDeadlineAt` in a checkpoint state, posts the heartbeat `Outcome="DEADLINE_EXCEEDED"`, and, where the takeover rules allow, acquires CONTAINMENT and contains (FAILED_*).
  - A per-environment log alert on `DEADLINE_EXCEEDED` notifies the operator (`lifecycle-heartbeat.bicep`).
  - Schedules are best-effort (CDD-095 §16). While no workflow runs, the cost exposure is the managed environment only (≈ $0.030/h, ESTIMATE); apps scale to zero and PostgreSQL stays stopped until step 8.
- **Reconciliation.** An interrupted continuation follows §7.3.

### 10.2 Access-restoration checkpoint (`RESUME_AWAITING_ACCESS_RESTORATION`)

**Entry.** `RESUME_RECREATING_APPLICATION_TIER` succeeded per AM-R1. `appTierRecreatedAt` is recorded.

**Exact assignment set per `<env>`** (from `cicd-authorization-main.bicep` and CDD-095 Bicep):

| Principal | Role | Exact scope |
|---|---|---|
| `id-cicd-<env>` | R-APP Noetva CICD App Deployer | `…/containerApps/noetva-<env>-eus2-backend` |
| `id-cicd-<env>` | R-APP | `…/containerApps/noetva-<env>-eus2-frontend` |
| `id-cicd-<env>` | R-JOB Noetva CICD Job Runner | `…/jobs/noetva-<env>-eus2-migrate` |
| `id-cicd-demo` | R-START Noetva CICD Job Starter | `…/jobs/noetva-demo-eus2-golden-restore` (Demo only) |
| `id-cicd-<env>` | C-1 R-JOIN | `…/managedEnvironments/noetva-<env>-eus2-cae`, **iff** present at capture (E-9) |
| `id-cicd-<env>` | C-3 R-SECREF | `…-backend` and `…-migrate`, **iff** present at capture |
| `id-verify-exec-<env>` | CDD-095 verify-executor role | `…/jobs/noetva-<env>-eus2-db-verify` |

**Not re-applied** (permanent scopes; verified unchanged by E-10 and the probe):
- R-READ, AcrPush and the table roles;
- C-2;
- app-identity AcrPull and named-secret grants;
- `id-dbverify` secret grants;
- the `id-lifecycle`, `id-verify-exec` and `id-hibernation` RG roles.

**Operator actions** (Owner; inside the 24 h deadline):
1. **`db-verify-deploy.bicep`** with `verifyImageReference = NOETVA_VERIFY_IMAGE` (digest). The what-if must show only: the job create, the `executorAtJob` create, and no change to `dsnReader`/`keyReader`.
2. **`cicd-authorization-main.bicep`** for this environment only. The what-if must show only creates of the CI/CD rows above.
3. **The CDD-096 probe** for this environment (Annex A rules).

Anything else in a what-if → STOP (no deployment).

**Mandatory machine verification** (continuation run; the operator attestation does **not** substitute for it). `id-lifecycle-<env>` gains read-only `Microsoft.Authorization/roleAssignments/read`, `Microsoft.Authorization/roleDefinitions/read` and `Microsoft.ManagedIdentity/userAssignedIdentities/read` at RG scope (§14). The run checks:
- (a) for every ephemeral scope, the set of assignments **at exactly that scope**, as (role-definition ID, principal ID, principal type), equals the expected set. Role IDs are resolved from the declared role names; principal IDs come from E-9 and are re-read from the identity resources. **There are no other assignments at those scopes, for any principal.**
- (b) no expected principal belongs to the other environment;
- (c) every scope is a string-equal full ID of this environment (CDD-095 §10.5);
- (d) the probe run named by the operator is:
  - `azure-cicd-permission-probe.yml` on `refs/heads/main` for this environment;
  - created after `appTierRecreatedAt` and completed;
  - its log carries exactly one `VERDICT PASS`, or `VERDICT INCOMPLETE` whose only deferred items are P7/P8 and, for Demo, the golden-restore start (Annex A E-2/E-8);
- (e) `id-verify-exec-<env>` reads `…-db-verify` successfully.

**Record.** The checkpoint evidence (`accessRestoration` fields, evidence SHA-256) is recorded by `id-lifecycle`, followed by `RESUME_AWAITING_DNS_ATTACH`.

**Failure and retry:**
- Any mismatch → **STOP**: the state stays; nothing automated follows. A removal of an unexpected assignment is a separate operator authorization, by exact assignment ID.
- A retry is idempotent (deterministic assignment names).
- The deadline leads to containment (§10.1).

**Never:**
- role-assignment authority for any lifecycle, hibernation, verify or CI/CD identity;
- an assignment outside the set;
- a cross-environment assignment;
- READY before every CDD-095 §13.8 and DNS-3 check passes.

### 10.3 DNS and certificates (unchanged; binding on I3)

- Four stable hostnames: `app.noetva.ai`, `api-dev.noetva.ai`, `demo.noetva.ai`, `api-demo.noetva.ai`. `api.noetva.ai` is reserved.
- Cloudflare is manual only, with no zone credential (G-2/H-6).
- CDD-095 §15 and §15.1 steps 2–10 apply unchanged after the access checkpoint: verification-ID equality, DNS-1/attach waits, at most 2 certificate attempts, `SniEnabled`, DNS-3.
- Bindings reference certificates **by name on the recreated environment**. There is no dependency on old default FQDNs, environment IDs or certificate resource IDs. CNAME targets are read from the recreated apps.

## 11. AM-R5 — Operational CLI contract

### 11.1 Authority
- **The scripts:** `infra/azure/cli/start-dev.sh`, `start-demo.sh` and `stop-all.sh`, plus the supporting artifacts in §15.2.
- **What they may call:** only `gh`:
  - `auth status`;
  - `workflow run --ref main` against the allowlist: status, start, stop, resume, hibernate, dns-gate;
  - `run list`, `run view`, `run watch`.
- **What they must never call:**
  - `az`, or any Azure or Cloudflare HTTP;
  - `gh run cancel`, `gh secret`, `gh variable`, or `gh api` with a write method;
  - a dispatch of attest, deploy, golden restore, reconcile or probe.
- **Static rules (V1)** enforce all of the above. A Docker proof (§13) runs the scripts with no `az` binary present.

### 11.2 Run correlation (never "latest run")
- Each dispatchable workflow gains an optional input `correlation_id`, validated in the first step (before any login) against the UUIDv4 regex `^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$`. The workflows are the start, stop and status workflows (I1, modified by I3), and the resume, hibernate and dns-gate workflows (I3).
- Each sets `run-name: "<stem> ${{ inputs.environment }} ${{ inputs.correlation_id || 'manual' }}"`.
- Inputs are passed to `run:` steps only through `env:` (no expression interpolation in shell; V1).
- **Binding.** The CLI generates a fresh UUIDv4 and dispatches. It binds the run whose `displayTitle` equals the expected run name **exactly**, on workflow path X, branch `main`, event `workflow_dispatch`, created ≥ T0 − 5 s:
  - exactly one match → bound;
  - none within 120 s → `RUN_NOT_IDENTIFIED`, exit 1, **no re-dispatch** (the operator checks the Actions UI);
  - more than one → `RUN_AMBIGUOUS`, exit 1.

### 11.3 Status schema `azco-status/v1`

**Artifacts:**
- `infra/azure/lifecycle/status_schema_v1.json` (JSON Schema 2020-12, `additionalProperties:false`);
- produced by `lifecycle_cli.py status-report`;
- printed by `azure-lifecycle-status.yml` as exactly one log line per requested environment: `AZCO-STATUS-V1 <compact JSON>`.

**Fields (PUBLIC-SAFE only):**

| Field | Values |
|---|---|
| `schema` | `"azco-status/v1"` |
| `environment` | `dev` or `demo` |
| `correlationId` | |
| `runId`, `runAttempt` | |
| `observedAt` | UTC |
| `state` | CDD-095 §11 / §5 state, or `UNINITIALIZED` |
| `operationId`, `operationKind`, `operationStep` | Nullable |
| `generation` | Nullable |
| `ownership` | {`held`, `kind`, `condition`, `pendingIntent`, `protectedIntent`, `deadlineAt`} |
| `checkpoint` | null, or {`name`, `nextAction`, `deadlineAt`} |
| `fundraisingWindowUntil` | Nullable |
| `rowReadOk` | Boolean |

`nextAction` is a fixed enum key mapped by the CLI to exact operator instructions.

**Rejection rules** (CLI; any one gives `STATUS_INVALID`, exit 1, no dispatch):
- the line is missing;
- there is more than one line per environment;
- the JSON is malformed;
- the schema validation fails, or a field is unknown;
- the environment is not the requested one;
- `correlationId` or `runId` does not equal the bound run;
- `observedAt` is older than 15 min at receipt, or more than 2 min in the future;
- the state is outside the enum;
- **contradictions:**
  - a checkpoint is present but the state is not a checkpoint state, or the reverse;
  - `generation` is null in a Hibernate/Resume/HIBERNATED state;
  - `operationId` is null while the state is non-steady;
  - `ownership.held` is true while `ownership.kind` is null, or the reverse;
  - `protectedIntent` or `pendingIntent` is true while `condition` is absent;
- `rowReadOk=false`.

### 11.4 Behaviour

**`start-dev.sh` / `start-demo.sh`:**

| State | Action |
|---|---|
| DORMANT | Start |
| HIBERNATED | Refused unless `--resume`. Demo prints the H-13 ≥ 2 h notice. |
| READY / IN_USE | No-op; prints the G-1 URLs |
| Human checkpoint | Prints the exact next operator action; exit 3 |
| In progress | Report; exit 3; no dispatch |
| FAILED_*, UNINITIALIZED, or any intent or OUTCOME_UNKNOWN | Exit 1 with the runbook pointer. `--retry` is permitted only for FAILED_START/FAILED_RESUME without an integrity failure. |

The CLI **never attests**. After a Start or Resume it states that READY needs the operator's H-3 attestation.

**`stop-all.sh`:**
- Dev, then Demo, sequentially.
- Default `--mode dormant` (Stop workflow; DORMANT/HIBERNATED is a no-op).
- `--mode hibernate` requires `--confirm HIBERNATE-dev` and/or `--confirm HIBERNATE-demo`. It reaches DORMANT first, then dispatches Hibernate, which pauses at the DNS-detach checkpoint (exit 3).
- Demo Hibernate is refused during the fundraising window (the workflow also refuses).
- A Dev failure does not skip Demo (stopping is the fail-safe direction).

**Exit codes:**

| Code | Meaning |
|---|---|
| 0 | Target reached |
| 1 | Failure or refusal |
| 2 | Partial |
| 3 | Human checkpoint |
| 4 | Watch timeout |
| 130 | Interrupted |

**Timeout and interrupt.** `--timeout` (default 90 min) bounds watching only. On timeout or SIGINT the CLI detaches and prints the run URL. It **never cancels** (cancellation mid-mutation would cause OUTCOME_UNKNOWN).

**Idempotency.** Every invocation re-derives its action from a fresh, validated status. The workflows' concurrency groups serialize dispatches.

**Output.** PUBLIC-SAFE only; `set +x`. Resume is described as **operator-gated** (access restoration, DNS attach, attestation), never as unattended.

## 12. AM-R6 — Manifest attestation

### 12.1 Documented capability (DOC) versus runtime proof (UNPROVEN)

**DOC:**
- [`actions/attest`](https://github.com/actions/attest) (v4) supports `subject-digest`, `subject-name`, a custom `predicate-type` and `predicate`. Required permissions: `id-token: write`, `attestations: write`, `artifact-metadata: write`. Public repositories sign with the Sigstore **public-good** instance.
- [Artifact attestations](https://docs.github.com/en/actions/concepts/security/artifact-attestations): for public repositories, bundles are written to a publicly readable, immutable transparency log.
- [`gh attestation verify`](https://cli.github.com/manual/gh_attestation_verify) supports `--signer-workflow`, `--source-ref`, `--predicate-type`, `--deny-self-hosted-runners`, `--cert-oidc-issuer` and `--repo`.

**UNPROVEN:**
- availability on this repository and plan;
- runner `gh` version support;
- transparency-log availability.

Runtime proof is CDD-095 V4 ("attestation capability on a non-sensitive test subject"), and then **each Hibernate self-verifies before any deletion** (E-5).

### 12.2 Contract

| Element | Value |
|---|---|
| Action | `actions/attest` pinned by full commit SHA (recorded at I3-SRC; V1-checked) |
| Subject | name `azco-manifest-<env>-g<g>`; digest `sha256:<hex>` of the **read-back bytes** (by `versionId`, read by `id-lifecycle`) |
| Predicate type | `https://noetva.ai/azco/manifest/v1` |
| Predicate (PS only; it enters the public log) | {`schema`: `"azco-manifest-attestation/v1"`, `environment`, `generation`, `operationId`, `manifestBlobName`, `manifestBlobVersionId`, `capturedAt`}. No OS field. |
| Signer | `manoj96-alt/CTEC/.github/workflows/azure-lifecycle-hibernate.yml`, `refs/heads/main`, GitHub-hosted runner, issuer `https://token.actions.githubusercontent.com` |
| Verification (Hibernate after attest; Resume at begin and every continuation) | `gh attestation verify <read-back file> --repo manoj96-alt/CTEC --signer-workflow manoj96-alt/CTEC/.github/workflows/azure-lifecycle-hibernate.yml --source-ref refs/heads/main --cert-oidc-issuer https://token.actions.githubusercontent.com --deny-self-hosted-runners --predicate-type https://noetva.ai/azco/manifest/v1 --format json`. The predicate fields must equal the state row (environment, generation, `operationId` of the capturing Hibernate, blob name and version); this rejects the replay of an older generation's valid attestation. |
| Failure | `ATTESTATION_UNAVAILABLE` / `ATTESTATION_MISMATCH` → STOP, fail closed. **No unsigned fallback; no operator waiver; no waiver dispatch.** |
| Capability unavailable at V4 | **STOP**, and propose a governed alternative under a new amendment (for example a Key Vault-held signing key used by a dedicated signing identity). It is not pre-authorized. |

## 13. Verification requirements

**Floors** (no regression; **fresh** at each implementation phase unless marked carried-forward):

| Gate | Floor |
|---|---|
| V0 | ≥ 253 |
| I1 static | 71 |
| V2 shim | ≥ 84 |
| CDD-096 static | 43 |
| I2 static | 26 |
| I2 local | 38 |
| V3 Docker | 36 |
| Backend | 2425 (disposable local PostgreSQL) |
| Stable-origin frontend | Docker proof |
| `make verify-architecture` | 205 |

All existing regression and mutation coverage is retained.

**Permanent adversarial tests (new; V0/V2 SHIM unless stated):**

| Ref | Tests |
|---|---|
| AM-R1 | suffix regex and the bounds 1/999999; exhaustion refusal; existing revision with a different image, command, env, probe, scale or volume → REVISION_CONFLICT; an extra revision → REVISION_CONFLICT; app-config drift → APP_CONFIG_CONFLICT; identical retry → no-op; no fallback suffix anywhere (V1); `main.bicep` never passes the suffix (V1); compile of both suffix states |
| AM-R2 | check-to-mutation race; stale token vs protected fence; forged ownership revival → refused; abandoned run → blocked until reconcile; each cross-table partial-write cell (a)–(c); unknown outcome → no takeover; I1 V2 setups byte-unchanged |
| AM-R3 | `BOOTSTRAP_JOB_PRESENT` refusal; no delete path for `db-bootstrap` (V1); no bootstrap/migrate/golden reference in routine paths (V1); **Docker:** `docker_recovery_proof.sh` complete (§9.5) |
| AM-R4 | checkpoint keeps ownership; lease lapse does not permit takeover; continuation after the deadline refused; monitor `DEADLINE_EXCEEDED` → containment; abort paths; assignment-set mismatch (extra, missing, cross-env, wrong principal or role) → STOP; attestation-only evidence rejected; READY impossible before all checks |
| AM-R5 | status-schema rejection matrix; correlation ambiguity and timeouts; no cancel; exit codes; dispatch allowlist; `--ref main`; no `az` (V1 + Docker); `--resume` and confirm requirements; fundraising refusal; Dev-fail-Demo-continue |
| AM-R6 | attestation missing, wrong signer workflow, wrong ref, wrong predicate type, predicate replay (older generation), digest mismatch → STOP; no waiver input exists (V1) |
| Earlier scenarios | The DRG adversarial set: interrupted deletion, manifest tampering, image loss, identity substitution, stale ownership, partial recreation, DNS failure, certificate timeout, fingerprint mismatch, failed-Resume containment |

**Mutation gate:** every new guard has a disposable mutant that the suite must detect.

**Review:** CR-001 Gates A/B/C, the five-hat review, the architecture-drift check and CI 6/6 at every phase. **Fresh** Docker verification (V3 36 + the CLI proof + the recovery proof) is mandatory in the phase that changes those paths.

## 14. Identity and role deltas (designed; deployed only under I3-RT CP)

| Identity | Delta | Amends |
|---|---|---|
| `id-hibernation-<env>` | CDD-095 §10.3 role **minus** `userAssignedIdentities/assign/action` on `id-dbverify-<env>` (it keeps it on frontend, backend and migration). Ownership table R/W; state table R; `manifests-<env>` W; `recreation-<env>` R/W; `verify-evidence-<env>` R. Workflow-bound immutable federated credentials (CDD-096 §7.3) for `azure-lifecycle-hibernate.yml` and `azure-lifecycle-resume.yml` only. **Never** `Microsoft.Authorization/*`. | CDD-095 §10.2/§10.3 |
| `id-lifecycle-<env>` | **Plus** read-only `Microsoft.Authorization/roleAssignments/read`, `Microsoft.Authorization/roleDefinitions/read`, `Microsoft.ManagedIdentity/userAssignedIdentities/read` at `rg-noetva-<env>`. Federated credentials for the new I3 workflows. | CDD-095 §10.3 |
| `id-cicd-<env>` | **None**. CDD-096 §6 is unchanged; never any action on `id-hibernation-*`. | — |

## 15. Exact Artifact Authorization

**AUTHORIZED ARTIFACTS:** no business Entities, Services, Value Objects or Enums. Infrastructure, validation, workflow, test and documentation artifacts only. **No directory-level authorization.** Every path is exact.

### 15.1 I3-SRC

**CREATE:**
1. `infra/azure/lifecycle/manifest_schema.json`
2. `infra/azure/lifecycle/status_schema_v1.json`
3. `infra/azure/lifecycle/manifest.py`
4. `infra/azure/lifecycle/hibernation_targets.py`
5. `infra/azure/lifecycle/test_manifest.py`
6. `infra/azure/lifecycle/test_hibernation_targets.py`
7. `infra/azure/lifecycle/test_hibernation_protocol.py`
8. `.github/workflows/azure-lifecycle-hibernate.yml`
9. `.github/workflows/azure-lifecycle-resume.yml`
10. `.github/workflows/azure-lifecycle-dns-gate.yml`
11. `infra/azure/modules/hibernation-identity.bicep`
12. `infra/azure/modules/manifest-storage.bicep`

**MODIFY:**
- `infra/azure/lifecycle/lifecycle_controller.py`
- `infra/azure/lifecycle/lifecycle_cli.py`
- `infra/azure/lifecycle/az_lifecycle_ops.sh`
- `infra/azure/lifecycle/ownership.py`
- `infra/azure/lifecycle/test_lifecycle_controller.py`
- `infra/azure/lifecycle/test_ownership.py`
- `infra/azure/validation/lifecycle_static_checks.py`: an append-only I3 section; existing checks and scenarios unchanged
- `infra/azure/validation/cicd_authorization_checks.py`: **append-only** rules covering the hibernation identity. The existing rules stay byte-unchanged. The new rules:
  - scan **all** Bicep: no state-table writer other than `id-lifecycle-<env>`;
  - the `id-hibernation` table roles are exactly ownership-writer and state-reader;
  - no `Microsoft.Authorization/*` action in the hibernation role;
  - the hibernation credentials equal the `HIBERNATION` login matrix;
  - no state writer runs under a `HIBERNATION` login.

  The `id-hibernation` table assignments are declared in `hibernation-identity.bicep`, never in `lifecycle-state-storage.bicep`, so the existing exact-equality rule on that file is unchanged.
- `.github/workflows/azure-lifecycle-status.yml` (status v1 + correlation)
- `.github/workflows/azure-lifecycle-start.yml` and `azure-lifecycle-stop.yml`: **correlation input and `run-name` only**
- `.github/workflows/azure-lifecycle-nightly-sweep.yml`
- `.github/workflows/azure-lifecycle-restart-monitor.yml` (deadline enforcement)
- `.github/workflows/azure-lifecycle-reconcile.yml` (I3 mutation kinds, protected intent)
- `.github/workflows/azure-lifecycle-attest.yml` (`RESUME_AWAITING_AUTH_ATTESTATION → READY`)
- `infra/azure/lifecycle-main.bicep` (wire the hibernation identity and manifest storage)
- `infra/azure/modules/lifecycle-identity.bicep`: §14 read actions only; I3 workflow credentials
- `infra/azure/modules/lifecycle-heartbeat.bicep` (`DEADLINE_EXCEEDED` alert only)
- `infra/azure/modules/container-app.bicep` (AM-R1 `revisionSuffix` only)
- `infra/azure/app-tier-resume.bicep` (AM-R1 `revisionSuffix` only; an I2 artifact, modified only by this explicit I3 authorization after stacking)
- `docs/deployment/azure/DR-BOOTSTRAP-001.md` (an I2 artifact: align §5 and §12 with §9.2/§9.3 of this document only)
- `infra/azure/README.md`
- `docs/deployment/azure/NOETVA-AZURE-ZERO-TO-DEPLOYMENT-GUIDE.md` (Hibernate/Resume runbook, checkpoints, recovery window, G-4 ordering, H-13)

### 15.2 CLI-SRC

**CREATE:**
1. `infra/azure/cli/start-dev.sh`
2. `infra/azure/cli/start-demo.sh`
3. `infra/azure/cli/stop-all.sh`
4. `infra/azure/cli/azco_cli_lib.sh`
5. `infra/azure/cli/azco_status.py` (status v1 validator, run with `python3 -I`)
6. `infra/azure/cli/test_azco_cli.py` (fake `gh` on PATH)
7. `infra/azure/cli/docker_cli_proof.sh`

**MODIFY:**
- `infra/azure/validation/lifecycle_static_checks.py` (an append-only CLI section)
- `infra/azure/README.md`
- `docs/deployment/azure/NOETVA-AZURE-ZERO-TO-DEPLOYMENT-GUIDE.md` (CLI part)

### 15.3 G4P-SRC (bootstrap recovery proof; local only)

- **CREATE:** `infra/azure/db-bootstrap/docker_recovery_proof.sh`
- **MODIFY:** `infra/azure/README.md` (one section)

### 15.4 Not authorized

- `main.bicep`, `resources.bicep`
- `db-verify-deploy.bicep`, `cicd-authorization-main.bicep`, `modules/cicd-authorization.bicep`, `role-assignments.bicep`
- the job modules
- `azure-deploy.yml`, `azure-golden-demo-restore.yml`, `azure-cicd-permission-probe.yml`
- `infra/azure/cicd/**`, `infra/azure/modules/lifecycle-state-storage.bicep`
- the db-bootstrap SQL, Dockerfile and script
- environment parameter files
- any Cloudflare API code
- `architecture/**` (except this freeze's registry edit), `frontend/**`, `backend/**`, `keycloak/**`, `docs/product/**`
- the release manifest
- any expansion of I2's own authorization (CDD-095 §19.2) beyond the two I2 files named in §15.1

**Governance commit only (this freeze):** this document, plus `architecture/INDEX.md` (one CDD-097 row; "amended by CDD-097" annotations on the CDD-095 and CDD-096 rows).

## 16. Dependency and sequencing

| # | Step | Class | Prerequisite |
|---|---|---|---|
| 1 | CDD-097 merge (this freeze; Annex A satisfies CDD-096 **Gate 0** before RT-P1-4) | GOV / MERGE | CR-001 + CI |
| 2 | I3-SRC: worktree stacked on the **reviewed I2 head** (`d3060f3`, or its successor); **draft** PR | SRC | 1 |
| 3 | CLI-SRC: worktree stacked on the I3 head; **draft** PR | SRC | 1, with I3's workflow names and status schema |
| 4 | G4P-SRC: worktree from `origin/main`; may merge after CR-001 + CI (a local-only artifact with no runtime effect) | SRC / MERGE | 1 |
| 5 | Dev runtime phase A (RT-1, RT-P1-0…4), B (RT-P1-5…8), C (RT-3…RT-7) | runtime | 1, each separately authorized |
| 6 | **Credential rotation (Dev)** in a §9.3 recovery window | SECRET + DB | 5 (after RT-P1-8 and an attestation-capable Start), §9.5 PASS recommended |
| 7 | **V4** (includes P8, P-1 effective RBAC, the attestation capability test, rotation evidence, H-1 disposition) | runtime | 5, 6 |
| 8 | I2 MERGE → I2-RT-DEV → **V4-I2** | MERGE / runtime | 7 |
| 9 | I3 MERGE (rebased on merged I2; fresh full verification) | MERGE | 8 |
| 10 | CLI MERGE (rebased on merged I3; fresh full verification) | MERGE | 9 |
| 11 | **G-4 retirement (Dev)** | AZ-D (operator) | §9.6 |
| 12 | I3-RT-DEV: CP (hibernation identity, lifecycle read actions, manifest storage, heartbeat alert), GH, ACR locks, AZ-D-DEV, DNS → **V5 → V6** | runtime | 9, 11 |
| 13 | Demo track (rotation Demo, G-4 Demo, I1-RT-DEMO … V7) → CP-LOCK → V7-L → OPS-ACTIVATE → V8 | runtime | unchanged order |

**Rebase rule.** Whenever an upstream reviewed head changes (I2 → I3 → CLI), the downstream branch rebases and re-runs the complete applicable verification before any merge. Source completion authorizes no runtime deployment and no destructive operation.

## 17. Supersession matrix (CDD-095 and CDD-096 texts unchanged)

| Document § | Superseded statement | Replacement |
|---|---|---|
| CDD-095 §9 D-08 | "Resume revision suffix `azco-<generation>`" (unspecified) | §6 |
| CDD-095 §9 CONDITIONAL / §10.5 | `db-bootstrap` "Deleted only after G-4 approval"; conditional allowlist entry | Hibernate never deletes it; it refuses while present; retirement is operator AZ-D (§9) |
| CDD-095 §10.2 `id-hibernation` | own table R/W | ownership R/W, state R (AM-4, §14) |
| CDD-095 §10.3 `id-hibernation` | `assign/action` incl. dbverify | without dbverify (AM-3, §14) |
| CDD-095 §10.3 `id-lifecycle` | read set | plus the §14 read-only actions |
| CDD-095 §11.1/§11.2 | Resume chain | plus `RESUME_AWAITING_ACCESS_RESTORATION` (§5) |
| CDD-095 §11.3 | row fields | plus the §5 protected fields |
| CDD-095 §12.2/§12.4 | ownership-only fencing for I3 | plus protected fencing and intent (§7); RESUME and HIBERNATE deadline-protected |
| CDD-095 §14.3 | attestation bound to the hibernate workflow | made exact (§12) |
| CDD-095 §16 | heartbeat outcomes | plus `DEADLINE_EXCEEDED` and its alert (§10.1) |
| CDD-095 §18 | `… V4-I2 → I3-SRC → MERGE` | I3-SRC/CLI-SRC start after CDD-097; merge gates unchanged (§16) |
| CDD-095 §19.3 | I3 list | §15.1; new CLI §15.2 and G4P §15.3 |
| CDD-095 §25 item 7 | DR reference | recovery window, rotation and retirement (§9) |
| CDD-096 §11, §16, §17 RT-P1-7 | as listed in Annex A §A.1 | Annex A |
| CDD-096 §9.2 | coordination forgery = "availability" | Annex A E-7 (coordination-safety residual); closed for I3 paths by §7 |
| CDD-096 §10.4 | rotation "recommended" | **mandatory pre-V4** (§9.4) |
| CDD-096 §12(b)/(c) | operator re-application; §11 probe set | exact set and machine verification (§10.2); Annex A probes |
| DR-BOOTSTRAP-001 (I2, unmerged) §5, §12 | "operator holds lifecycle ownership"; U-statuses | §9.3 recovery window; §9.2 classification (normative here; the text is aligned in I3-SRC) |

Nothing else in CDD-095 or CDD-096 is superseded.

## 18. Rollback

| Area | Procedure |
|---|---|
| Governance | Revert this document's merge; I3/CLI/G4P source must not start. |
| I3 runtime | Per CDD-095 §20, with §7 reconciliation |
| Rotation | §9.4 rollback boundaries |
| Retirement | Irreversible for the job; recovery by DR-BOOTSTRAP-001 R4 from the locked digest (U-2) |

## 19. Information classification

CDD-095 §17 applies unchanged.
- The status schema and attestation predicates are PUBLIC-SAFE only.
- Principal IDs, assignment IDs and the E-9 evidence are OPERATIONALLY-SENSITIVE (protected storage; masked).
- Secret values are never seen by any agent.

## 20. Risk register

| ID | Risk | Treatment |
|---|---|---|
| R-97-1 | I3 is built on unmerged I2 | Stacking; rebase plus full re-verification; merge gates |
| R-97-2 | Suffix reuse on a recreated app; full-name limit | UNPROVEN; V6; fail closed; no fallback |
| R-97-3 | Job-blocks-environment-deletion behaviour | UNPROVEN; moot (§9.1) |
| R-97-4 | Attestation availability | V4 capability test; self-verify before deletion; STOP otherwise |
| R-97-5 | Best-effort schedules for deadline enforcement | Hard continuation backstop; alert; bounded cost |
| R-97-6 | Credential exposure before the audit window | Mandatory pre-V4 rotation |
| R-97-7 | Single-operator self-approval (H-7) | Recorded at every gate |
| R-97-8 | I1 forged-revival residual (Annex A E-7(d)) for I1 paths | H-1 decision before V4; closed for I3 paths by §7 |
| R-97-9 | `id-lifecycle` gains role-assignment **read** (operationally sensitive metadata) | Read-only; RG-scoped; masked; no write |

## 21. CR-001, five-hat review and architecture drift

- **Gate A (Repository and Architecture): PASS.** Infrastructure governance only. Explicit, registered supersession of CDD-095/096. No silent edit. Modular monolith and dependency direction unchanged. No business artifact.
- **Gate B (Code Quality): PASS** (governance). Exact paths; every control has a named test; floors declared; DOC vs UNPROVEN separated.
- **Gate C (Business Workflow): PASS.** No business semantics. Deploy, migration, golden restore and the Demo fundraising policy are preserved. Resume is honestly operator-gated.

| Hat | Review |
|---|---|
| Architect | One authority chain is extended, not replaced. The new state, fields and kinds are minimal and registered. |
| Security | No identity gains write authority over authorization. The protected fence closes revival for I3. Rotation is mandatory pre-V4. Attestation has no fallback. |
| Operations | Durable checkpoints; deadline backstops; idempotent mutations; a defined recovery window with no circularity; the CLI never cancels. |
| Product | No user-visible change; stable hostnames; the Demo policy is kept. |
| Quality | An adversarial test for every refinement; the mutation gate; fresh versus carried-forward evidence separated. |

**Architecture drift:** none to the business architecture. Infrastructure is extended through the §17 matrix. The release manifest is not regenerated (CDD-095/096 precedent: a work-order row is not a released architecture artifact).

## 22. Final status

CDD-097 v1.0 is **FROZEN** on the merge of its governance PR. It authorizes **source implementation only** (§15). Every runtime step requires separate explicit authorization. CDD-095 V4 remains the gate for the I2 merge, and V4-I2 for the I3 merge.

---

## Annex A (normative) — CDD-096 Errata ER-1: authorization-probe safety and evidence validity

**Status.** Normative from the merge of CDD-097. **It satisfies CDD-096 Gate 0**: it must be in force before RT-P1-4.

**Effect.** Text only. The P-1 source (`853de82`) already implements it; no CDD-096 §14 artifact changes.

**Precedence.** CDD-096 §11 "Never attempted" (the safety rule) prevails over every probe it contradicts.

### A.1 Superseded CDD-096 provisions

| Provision | Disposition |
|---|---|
| §11 evidence class 1: "A schema-invalid body returning `400` proves authorization **without** mutation" | Superseded by E-1 |
| §11 class 2 (isolated disposable resources) | Made exact by E-5 |
| §11 P3 (schema-invalid PUT on `backend`, `frontend`, `migrate`) | **Deleted** (E-2) |
| §11 P4 (schema-invalid start on `migrate` / `golden-restore`) | **Deleted** (E-2) |
| §11 P6 (ownership insert/replace; state read) | Reclassified (E-2) |
| §11 N1 ("afterwards schema-invalid" on live `db-verify`), N2, N3 (incl. "`listSecrets` … safe"), N5, N6, N7 (incl. "secret GET … safe"), N8, N9 (incl. "`listCredentials` … safe"), N10, N11, N15-write | Replaced by E-3/E-4 |
| §11 N12 and the N15 table inserts | Reclassified by E-9 |
| §16 P1-V1 rule "no `job start` without schema-invalid body" | Replaced by E-8 |
| §17 RT-P1-7 preconditions / "all pass" | Replaced by E-8 |
| §9.2 "availability" | Reclassified by E-7 |
| §8 (verify image) | Extended by E-6 |

### A.2 Errata

**E-1 — A 400 is not proof of authorization.**
- Only a **structured** RBAC denial code proves denial: `AuthorizationFailed`, `LinkedAuthorizationFailed`, `AuthorizationPermissionMismatch` or `ForbiddenByRbac`.
- These never prove denial:
  - a bare 400/403/404;
  - a timeout or an unparseable response;
  - an authentication failure;
  - a policy refusal (`RequestDisallowedByPolicy`);
  - a network or firewall refusal (`ForbiddenByFirewall`, storage `AuthorizationFailure`).
- A 400 is *consistent with* authorization but is never proof of it.
- Verdicts are PASS, INCOMPLETE (deferred or unrun proof; never reported as PASS) or FAIL.

**E-2 — Positive tests.**
- P3 and P4 are deleted: a malformed body that is ignored or defaulted would start a live job, and for `golden-restore` that is a destructive restore.
- **Positive write proof:**
  - P7 (the confirm-gated same-image update);
  - P8 (the first governed deploy at CDD-095 V4: `migrate` start and DEPLOY ownership);
  - for Demo, the first governed golden restore, under its own authorization.
- Until P7/P8 run, the start and write rights are **INCOMPLETE**, never PASS.
- P6: the ownership insert is supporting evidence deferred to P8; the state-table check is a read-only query.

**E-3 — Negatives on protected resources.**
- **(a) Absent-sibling probe.** Any non-GET request goes to a reserved `cdd096` name in the same resource group, first proven absent (404) or unreadable (403). It is never sent to an existing resource. The sibling shares every inherited scope.
- **(b) Exact effective-assignment contract.** Collected with `az role assignment list --assignee <id> --all --include-inherited --include-groups`; only the declared (role, scope) pairs are allowed (C-* only when enabled). Any assignment at a protected scope, by any path, is a FAIL, as is a conditional assignment.
- **(c) Permission listings** are supporting evidence only.
- Together, (a) + (b) establish the effective denial.
- **Disclosed residual:** this proof is derived from authoritative RBAC configuration, not observed against the live resource.

**E-4 — Secret-returning probes.**
- `listSecrets`/`listCredentials` only against reserved absent names.
- A secret **value** read only of `cdd096-absent-secret`.
- A metadata-only `list-versions` of `postgres-admin-password`.
- (b) at secret scope.

**E-5 — Class 2 and session binding.**
- **The disposable `noetva-<env>-eus2-cdd096-probe-job`**
  - Required: manual trigger, a public no-op image, and no identity, secret, registry credential, volume or secret-backed environment variable.
  - The evaluator verifies this before any class-2 request.
  - For N4i, R-JOB is granted on this job only; the operator deletes the job afterwards.
- **The probe session**
  - The probe runs only on `main`.
  - `az account clear` runs before the CI/CD login.
  - The active principal must be exactly the configured CI/CD client.

**E-6 — Verification image.**
- The verify job must reference exactly `NOETVA_VERIFY_IMAGE` (digest) for every container and init container.
- This is checked before the start and after the execution, in `verify_job_run`.
- A Bicep-level digest assertion in `db-verify-deploy.bicep` is defense in depth (class C), a CDD-095 follow-up.

**E-7 — §9.2 reclassification.**
- "Availability" becomes a **coordination-safety residual (fail-safe)**.
- **A compromised ownership writer can:**
  - (a) abort runs through fencing;
  - (b) induce containment;
  - (c) have a substituted intent adjudicated, never re-issued;
  - (d) by forging a revival, let a *still-running* stale I1 run issue its next planned non-destructive start or stop.
- **It cannot:**
  - advance the state machine;
  - alter trust, integrity, READY, attestation or reconciliation evidence;
  - perform a destructive operation;
  - exceed CI/CD RBAC.
- Data changes are detected at the next Start (F9).
- **Binding on I3:** satisfied by CDD-097 §7.

**E-8 — §16 and §17.**
- **§16 V1:**
  - no non-GET request to an existing resource, except E-9;
  - no secret-returning probe except on reserved absent names;
  - reserved names never declared in Bicep;
  - only structured codes as evidence;
  - the session bound to CI/CD on `main`.
- **§17 RT-P1-7 preconditions:**
  - (i) the operator confirms, with Owner rights, that no `cdd096` resource exists except the disposable job;
  - (ii) the verdict is PASS, or INCOMPLETE only for the items deferred to P8 and the Demo golden restore, each closed before RT-P1-11.

**E-9 — Table-insert probes** (N12 state table; N15 other-environment ownership; the P6 ownership insert).
- The data-plane `insert` uses the reserved key `cdd096#probe`. `#` is a disallowed key character, and insert is create-only: an existing key returns 409, and insert never replaces, merges or deletes.
- These probes are therefore non-destructive **by API semantics**, not by reliance on malformed input. Worst case: one inert row under a reserved key that no reader consumes, removable by the operator.
- Denial evidence still requires a structured code (`AuthorizationPermissionMismatch`), plus the (b) contract at table scope.
- After RT-P1-7, the operator confirms by read that no `cdd096` row exists.
