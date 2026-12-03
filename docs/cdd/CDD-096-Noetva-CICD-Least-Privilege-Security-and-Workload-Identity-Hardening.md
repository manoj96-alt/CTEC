# CDD-096 — Noetva CI/CD Least-Privilege Security and Workload Identity Hardening

Version: 1.0 FROZEN
Status: FROZEN (governance and Artifact Authorization; this document authorizes **source implementation only** under §14 and **no runtime action**. Runtime steps RT-P1-0…RT-P1-11 (§17) each require separate explicit authorization.)
Implementation state: NOT STARTED
Program phases: `NOETVA-AZCO-P1-DRG` (discovery + package) → `NOETVA-AZCO-P1-FI` (owner decisions D-1…D-4 approved; refinements P1-A01…P1-A06; this freeze)
Depends on: CDD-095 v1.0 FROZEN (this document **amends** CDD-095 by the explicit matrix in §13; CDD-095 text is not edited)

**Publication note:** following the CDD-087/CDD-095 precedent, the architecture freeze and the Artifact Authorization are combined in this single document. No companion file is authorized.

**Evidence labels.**
- **OBS:** read-only observation of the repository, Azure ARM/Log Analytics or the GitHub API, 2026-12-02/03.
- **DOC:** vendor documentation, cited.
- **INF:** inferred requirement.
- **UNPROVEN:** must be proven at a named runtime gate.

No UNPROVEN control is represented as proven. **No authentication, authorization or denial is claimed as working until an authorized runtime test demonstrates it.**

---

## 1. Authoritative baseline

| Item | Value |
|---|---|
| `origin/main` at freeze | `f79b4a6e6d721c2a9660c962fe4b0b9d36ea5eca` (PR #257 merge; verified implementation head `90552e8`) |
| Identifier revalidation | No CDD-096 file on `origin/main` (highest CDD-095), none on any remote-tracking branch, no open PR referencing CDD-096 |
| Registry | `architecture/INDEX.md`; `make verify-architecture` passed (205 artifacts) at freeze |
| Review authority | `docs/review/CR-001.md`, AGENTS.md playbook, CDS-001 |

Lineage: CDD-095 §13.6 names prerequisite **P-1** and §13.7 makes "E2/P-1 effective RBAC" a V4 STOP condition. CDD-095 H-11 records `id-cicd` Contributor as a security risk. CDD-096 is P-1 and remediates H-11 for the scope below.

## 2. Mission and scope

**Mission.** Replace the CI/CD identities' resource-group Contributor with environment-specific, resource-scoped least privilege. Bind every GitHub-federated AZCO identity to immutable, workflow-specific OIDC subjects. Make CDD-095's integrity state unreachable to CI/CD at the authorization layer. Confine application identities to their named secrets.

All of this must preserve deployment, migration and the Demo Golden restore.

**In scope:**
- `noetva-{dev,demo}-eus2-id-cicd`;
- the AZCO identities `id-lifecycle-<env>` and `id-verify-exec-<env>` (OIDC only);
- `noetva-{dev,demo}-eus2-id-backend` and `-id-migration` (Key Vault scope only);
- the AZCO lifecycle tables (CDD-095 §10/§11).

**Out of scope:**
- runtime actions (§17, separately authorized);
- I2 and I3 implementation;
- AZCO-CLI;
- application, OQI, backend and frontend behaviour;
- credential rotation (§10.4: assessed, separately governed);
- `db-bootstrap` redesign (H-11 remainder);
- Key Vault network and purge-protection hardening (R-P1-6).

**Staging/production.** No staging or production Azure resources exist (OBS). `main.bicep` is shared by all environments. Removing Contributor from `role-assignments.bicep` therefore makes any future staging/production CI/CD **fail closed**, with no Azure rights, until a separate CDD authorizes its least-privilege model. This is intended.

## 3. Owner decisions (approved 2026-12-03)

| ID | Decision |
|---|---|
| **D-1** | Workflow-bound immutable OIDC: subjects include the immutable repository segment **and** `job_workflow_ref` on `refs/heads/main`. |
| **D-2** | Separate CI/CD-accessible **ownership** state from protected lifecycle **integrity** state (two tables per environment). |
| **D-3** | Application identities receive Key Vault access on **named secrets only**. |
| **D-4** | Correct the immutable/workflow-bound OIDC configuration for all affected AZCO identities. |
| D-5 | `db-bootstrap` inline credentials: CI/CD access removed here; redesign and rotation separately governed (§10.4). |
| D-6 | Deployment Stack deny for `db-verify`: deferred (optional hardening). |

## 4. Discovery evidence

| # | Finding | Label |
|---|---|---|
| E-01 | Each `id-cicd` holds **exactly one** assignment: built-in **Contributor** on its environment RG. Nothing inherited. Other principals on the RGs: two subscription Owners (human). | OBS |
| E-02 | `id-cicd` federated credentials use **name-based** subjects (`repo:manoj96-alt/CTEC:environment:<env>`). So do I1's `lifecycle-identity.bicep` and `verify-exec-identity.bicep`. | OBS |
| E-03 | Repository OIDC settings report `use_immutable_subject: true`, `sub_claim_prefix: repo:manoj96-alt@65677204/CTEC@1325924161`. | OBS |
| E-04 | Immutable subjects take the form `repo:OWNER@OWNER-ID/REPO@REPO-ID:…`. With immutable subjects, "`owner_id` and `repo_id` are always included in the `repo` segment of the `sub` claim, even when you customize claims with `include_claim_keys`". A customized template replaces the whole `sub`. `job_workflow_ref` has the form `owner/repo/.github/workflows/file.yml@refs/heads/main`. | DOC ([GitHub OIDC reference](https://docs.github.com/en/actions/reference/security/oidc), [GitHub changelog](https://github.blog/changelog/2026-04-23-immutable-subject-claims-for-github-actions-oidc-tokens/), [Microsoft Entra migration guide](https://learn.microsoft.com/en-us/entra/workload-id/workload-identities-github-immutable-subjects)) |
| E-05 | ⇒ every existing name-based federated credential would not match the emitted subject. GitHub→Azure logins of these identities are expected to fail closed today. | INF, UNPROVEN |
| E-06 | `azure-deploy.yml` and `azure-golden-demo-restore.yml` have **never run**. `id-cicd` made **0** activity-log calls in 90 days (both environments). `dev` has no GitHub variables or secrets. | OBS |
| E-07 | GitHub environments `dev`, `demo`, `staging` have **no protection rules and no deployment-branch policy**. | OBS |
| E-08 | Only Azure workflows request OIDC tokens in this repository (11 workflows). | OBS |
| E-09 | Container Registry: Basic, `LegacyRegistryPermissions`, admin user off. Built-in **AcrPush** = exactly `registries/pull/read`, `registries/push/write`. AcrDelete = `artifacts/delete`. No `metadata/write`, `listCredentials` or `write` in AcrPush. | OBS (role definitions) |
| E-10 | Key Vault in RBAC mode; purge protection **off**; public network access **enabled**. `id-backend` and `id-migration` hold **Key Vault Secrets User at vault scope**. The vault holds `ctec-database-url`, `ctec-migration-database-url`, `ctec-runtime-handoff-key`, `postgres-admin-password`, `postgres-app-password`, `postgres-migrate-password`. | OBS |
| E-11 | Key Vault audit (30-day retention window, from 2026-11-03): `id-backend` read only `ctec-database-url` and `ctec-runtime-handoff-key`; `id-migration` only `ctec-migration-database-url`. **No principal read any `postgres-*` secret.** | OBS |
| E-12 | Secret references (names only): backend → `ctec-database-url`, `ctec-runtime-handoff-key` (via `id-backend`); migrate → `ctec-migration-database-url` (via `id-migration`); golden-restore (demo) → `ctec-database-url` (via `id-backend`); frontend → none. The backend contains no Key Vault SDK or client code. | OBS |
| E-13 | `db-bootstrap` holds **inline** secrets `pg-admin-password`, `pg-app-password`, `pg-migrate-password`. **No `listSecrets` call by any caller in 90 days** (activity log, both environments). | OBS |
| E-14 | DB roles: `noetva_app` is DML only; `noetva_migrate` is DDL+DML (schema CREATE, table owner); both NOSUPERUSER NOCREATEDB NOCREATEROLE (`001_create_roles_and_grants.sql`). | OBS |
| E-15 | ARM role-assignment delegation conditions support `RoleDefinitionId`, `PrincipalId` and `PrincipalType` only. They cannot constrain the target resource within the delegated scope. | DOC ([Delegate role assignment management with conditions](https://learn.microsoft.com/en-us/azure/role-based-access-control/delegate-role-assignments-portal)) |
| E-16 | Identity × workflow login matrix (11 Azure workflows): see §7.3. | OBS |

## 5. Escalation paths and closure requirements

| # | Path under current Contributor | Closure requirement (this CDD) | Proof |
|---|---|---|---|
| X1 | write, delete or start (with overrides) **any** job, incl. future `db-verify` | No CI/CD grant names `db-verify`; job rights only on `…-migrate` (write, start) and demo `…-golden-restore` (start) | N1, N2 |
| X2 | `jobs/listSecrets` on `db-bootstrap` → PostgreSQL admin password | No CI/CD action on `db-bootstrap`; C-3 (§6) never includes it | N3 |
| X3 | `assign/action` on any RG identity | `assign/action` only via C-2, on exactly `id-backend`, `id-frontend`, `id-migration` | N4, N4i |
| X4 | federated-credential write on its own identity | No `Microsoft.ManagedIdentity/*` write anywhere | N5 |
| X5 | Key Vault `vaults/write` | No `Microsoft.KeyVault/*` | N7 |
| X6 | PostgreSQL admin reset, start, stop, firewall | No `Microsoft.DBforPostgreSQL/*` | N8 |
| X7 | registry write, credentials, delete, unlock | AcrPush only (§8) | N9 |
| X8 | ARM `deployments/write` | No `Microsoft.Resources/deployments/*` | N10 |
| X9 | deployed code as `id-backend`/`id-migration` reads `postgres-*` and (after CDD-095 RT-3) the verify DSN and fingerprint key `K_env` | Named-secret access only (§10) | N13 |
| X10 | lifecycle table writer on the whole table → rewrite trusted fingerprint and integrity evidence | Table separation (§9): CI/CD has **no** state-table write | N12, V2 |
| X11 | token issuance from any branch or workflow (E-07) | Workflow-bound immutable subjects (§7) + GH-1 main-only branch policy (CDD-095 RT-1) | N14, N15 |

`NotActions` is never treated as a deny. All closures are explicit allow-lists at the narrowest scope.

## 6. Effective permission matrix

**Custom role definitions.** Subscription-level definitions; `assignableScopes` = exactly `rg-noetva-dev`, `rg-noetva-demo`. No wildcard; no `notActions`; no `dataActions` unless listed.

| Role | Actions |
|---|---|
| **R-READ** Noetva CICD Reader | `Microsoft.Resources/subscriptions/resourceGroups/read`, `Microsoft.App/containerApps/read`, `Microsoft.App/containerApps/revisions/read`, `Microsoft.App/jobs/read`, `Microsoft.App/jobs/executions/read`, `Microsoft.App/managedEnvironments/read`, `Microsoft.ContainerRegistry/registries/read` |
| **R-APP** Noetva CICD App Deployer | `Microsoft.App/containerApps/write` |
| **R-JOB** Noetva CICD Job Runner | `Microsoft.App/jobs/write`, `Microsoft.App/jobs/start/action` |
| **R-START** Noetva CICD Job Starter | `Microsoft.App/jobs/start/action` |
| **R-JOIN** (C-1) | `Microsoft.App/managedEnvironments/join/action` |
| **R-ASSIGN** (C-2) | `Microsoft.ManagedIdentity/userAssignedIdentities/assign/action` |
| **R-SECREF** (C-3) | `Microsoft.App/containerApps/listSecrets/action`, `Microsoft.App/jobs/listSecrets/action` |
| Lifecycle Table Reader (new, in `lifecycle-identity.bicep`) | dataActions `…/tableServices/tables/entities/read` |

**Assignments for `id-cicd-<env>`** (environment-own resources only):

| Grant | Exact scope | Dev | Demo |
|---|---|---|---|
| R-READ | `rg-noetva-<env>` | ✓ | ✓ |
| R-APP | `…/containerApps/noetva-<env>-eus2-backend`, `…-frontend` | ✓ | ✓ |
| R-JOB | `…/jobs/noetva-<env>-eus2-migrate` | ✓ | ✓ |
| R-START | `…/jobs/noetva-demo-eus2-golden-restore` | — | ✓ |
| AcrPush (built-in) | `…/registries/noetva<env>eus2acr` | ✓ | ✓ |
| Table Writer (CDD-095 role) | ownership table `noetvaownership<env>` | ✓ | ✓ |
| Table Reader | state table `noetvalifecycle<env>` | ✓ | ✓ |
| **C-1** R-JOIN | `…/managedEnvironments/noetva-<env>-eus2-cae` | conditional | conditional |
| **C-2** R-ASSIGN | exactly `…-id-backend`, `…-id-frontend`, `…-id-migration` | conditional | conditional |
| **C-3** R-SECREF | exactly `…-backend` (app), `…-migrate` (job) | conditional | conditional |

**Conditional grants.** C-1…C-3 are pre-authorized but declared behind Bicep booleans defaulting to `false`. One is enabled only when the Dev positive test (P7, §11) fails with `AuthorizationFailed` or `LinkedAuthorizationFailed` naming exactly that action. Demo receives exactly the Dev-proven set. Any other missing action is a **STOP** plus amendment.

**Never granted to `id-cicd`:**
- any action on `…-db-verify`, `…-db-bootstrap`, `id-cicd`, `db-bootstrap-identity`, `id-dbverify-*`, `id-verify-exec-*`, `id-lifecycle-*`, `id-hibernation-*`;
- `Microsoft.Authorization/*`, `Microsoft.ManagedIdentity/*/write`, federated-credential operations;
- `Microsoft.KeyVault/*`, `Microsoft.DBforPostgreSQL/*`, `Microsoft.Network/*`, `Microsoft.Insights/*`, `Microsoft.Resources/deployments/*`;
- registry `write`/`delete`/`metadata/write`/`listCredentials`/`generateCredentials`/`tasks/*`/`scheduleRun`/`importImage`/`artifacts/delete`;
- app `delete`/`exec`/`debug`/`revisions/*/action`; job `delete`/`stop`/`suspend`/`exec`; CAE write/delete;
- state-table write; any evidence, manifest or recreation container;
- any resource or table of the other environment.

**Other identities (unchanged, recorded):**
- `id-lifecycle-<env>`: CDD-095 §10.3, plus state-table **writer** and ownership-table writer.
- `id-verify-exec-<env>`: CDD-095 §10.3, plus ownership-table writer and state-table **reader** (it no longer writes state; §9.4).

## 7. OIDC migration contract (P1-A01, D-1, D-4)

### 7.1 Subject format (DOC; emission UNPROVEN)
- **Repository template** (repository-level OIDC customization, runtime step RT-P1-3): `{"use_default": false, "include_claim_keys": ["repo", "context", "job_workflow_ref"]}`.
- **Expected subject:** `repo:manoj96-alt@65677204/CTEC@1325924161:environment:<env>:job_workflow_ref:manoj96-alt/CTEC/.github/workflows/<file>.yml@refs/heads/main`.
- **Repository segment** is immutable per E-04. The `job_workflow_ref` segment is name-based, but it can only match inside the immutable repository prefix.
- **Reusable workflows:** for a job inside a reusable workflow (`nightly-sweep` → `azure-lifecycle-stop.yml`), `job_workflow_ref` names the **reusable** file, so the stop identity trusts `azure-lifecycle-stop.yml` for both callers.
- **UNPROVEN at RT-P1-4:**
  - presence and value of `job_workflow_ref` for top-level (non-reusable) jobs;
  - exact emitted string.

  Proof is a successful probe login plus a decoded-claim **equality verdict** (never the claim printed to the public log).

### 7.2 Repository setting vs environment trust
- The **repository OIDC template** is repository-wide. It changes the `sub` of **every** job in **every** workflow of the repository.
- The **GitHub environment** (branch policy, reviewers) controls which runs may enter an environment, and therefore obtain a token whose `sub` carries `environment:<env>`.
- The **Azure federated credential** decides which exact `sub` each identity trusts.

All three are required; none substitutes for another.

### 7.3 Federated-credential matrix (exact; per environment `<env>` ∈ {dev, demo})

| Identity | Workflow files (`job_workflow_ref`) | Count |
|---|---|---|
| `noetva-<env>-eus2-id-cicd` | `azure-deploy.yml`; demo also `azure-golden-demo-restore.yml` | dev 1, demo 2 |
| `id-lifecycle-<env>` | `azure-lifecycle-{start,attest,stop,status,extend,hold,nightly-sweep,restart-monitor,reconcile}.yml` | 9 |
| `id-verify-exec-<env>` | `azure-lifecycle-{start,stop,reconcile}.yml` | 3 |
| `id-cicd` **temporary** | `azure-cicd-permission-probe.yml` | created at RT-P1-5 by the operator, **removed** at RT-P1-10; never declared in Bicep |

The Azure limit is 20 credentials per identity (headroom ≥ 11).

**Name-based credentials are removed from Bicep.** A redeploy can never re-create them. The existing runtime credentials `github-dev` and `github-demo` are deleted at RT-P1-10.

### 7.4 Impact assessment
- **Current operations:** none depend on any OIDC login (E-06). Switching the repository template has **zero** current operational impact.
- **Staging/production:** no Azure resources, variables or credentials exist. Any future staging/production federated credential must use the §7.1 format.
- **Other OIDC consumers:** none (E-08).
- **Failure mode:** fail closed (no token exchange). A wrong template is reverted with `{"use_default": true}` (§18).

### 7.5 Migration order (designed; runtime separately authorized)
1. Add the new credentials (inert).
2. Set the repository template.
3. Probe login per identity and workflow (positive), and cross-workflow login attempts (negative N14, N15).
4. Remove the name-based credentials.

**STOP rule:** if the probe shows `job_workflow_ref` absent or unstable for top-level jobs, STOP before step 4 and report. Do not fall back silently. The governed alternative is environment-bound immutable subjects **plus** GH-1 and a separate-environment split. That alternative requires an amendment of this CDD.

## 8. Verification-image protection (P1-A02)
- **Digest pinning (required):** the verify image is referenced only as `<registry>/<repo>@sha256:<digest>` in `db-verify-deploy.bicep`, the E1 policy (CDD-095 §13.5) and `NOETVA_VERIFY_IMAGE`. V1 enforces the pattern.
- **Effective CI/CD registry rights:** AcrPush = push/pull only (E-09).
  - CI/CD **cannot** delete (`artifacts/delete`), unlock or relock (`metadata/write`), enable the admin user or read credentials (`write`, `listCredentials`), import, or run tasks.
  - Pushing a tag can move a *tag*, never a *digest*. Execution uses the digest only.
- **Retention:** Basic tier has no retention policy and CI/CD has no purge path (`tasks`/`scheduleRun` not granted). Untagged manifests are not removed automatically.
- **Lock (runtime, CDD-095 RT-5b; operator):** after the push, `az acr repository update --image <repo>@<digest> --write-enabled false --delete-enabled false`. Proven by N9 against an isolated probe repository (§11), never against the verify image.
- **Isolation preserved:** CI/CD has no right on the `db-verify` job, the `id-dbverify` identity or the verify secrets. `id-dbverify` keeps AcrPull only.

## 9. State separation and consistency contract (P1-A03, D-2)

### 9.1 Tables (per environment)

| Table | Row | Contents | Writers | Readers |
|---|---|---|---|---|
| `noetvalifecycle<env>` (**state**, protected) | `state` | lifecycle state, trusted fingerprint, `dataVerifiedOperationId`, `integrityFailure*`, observed mismatch evidence, READY/attestation evidence (`verifyExecutionName`, transitions), TTL/hold, `pg*`, **reconciliation record** (§9.3) | `id-lifecycle-<env>` only | `id-verify-exec-<env>`, `id-cicd-<env>` |
| `noetvaownership<env>` (**ownership**, coordination) | `ownership` | owner, lease, fencing token, deadline, condition, pending intent (+expected, prior, execution, correlation) | `id-lifecycle-<env>`, `id-verify-exec-<env>`, `id-cicd-<env>` | same |

No AZCO identity holds table delete (CDD-095 rule unchanged).

### 9.2 Threat analysis: a malicious or compromised ownership writer

| Forgery | Possible effect | Why the integrity contract holds |
|---|---|---|
| Lease replacement or impersonation (write any owner/op/token) | Lifecycle workflows refuse to start (DoS), or their next fenced step fails → abandoned → contained | State transitions are written only by `id-lifecycle`. F9 guards (`guard_fingerprint_transition`) evaluate the **state** row. READY needs `dataVerifiedOperationId == op` in **state**. |
| Forged pending intent or forged `OUTCOME_UNKNOWN` clear | A lifecycle mutation may proceed while an earlier outcome is unresolved (availability or cost); reconcile may adjudicate a forged intent | Reconciliation only clears coordination state and records `FAILED_*` via `id-lifecycle`. It never writes fingerprints or integrity fields. Every lifecycle mutation re-observes Azure state before transitions. |
| Forged release during a lifecycle operation | Deploy and lifecycle run concurrently | Deploy's Azure rights are bounded by RBAC (§6), independent of ownership. Integrity state is untouched. |
| Malformed row | `from_entity` raises → every reader refuses (fail-closed DoS) | No unsafe default |
| Attempted state-row write | **Denied by Azure RBAC** (no writer role on the state table) | Authorization-layer guarantee (N12) |

**Conclusion (the freeze condition).** Ownership is a cooperative *coordination* protocol, writable by CI/CD by design. A compromised deploy pipeline can disrupt coordination (availability), but it **cannot modify**:
- trusted fingerprints;
- observed mismatch evidence;
- integrity outcomes (`dataVerifiedOperationId`, `integrityFailure*`);
- READY authorization;
- operator-attestation evidence;
- the reconciliation record.

Nor can it gain any Azure capability beyond §6. The F1–F9 **integrity and authorization** invariants are therefore preserved at the authorization layer. The F1/F4 **coordination** guarantees hold against protocol-following actors only. That is recorded as a residual (§21 R-P1-2), consistent with CDD-095 R-26 (actors outside the protocol are not fenced). A pipeline able to forge ownership can already deploy arbitrary code (§10.5).

### 9.3 Protected reconciliation evidence
`lifecycle_reconcile_pending` (identity `id-lifecycle`) writes a state-row record **before** clearing the ownership intent:
- `lastReconciliationAt`, `…Kind`, `…Target`, `…MutationId`, `…Verdict`, `…Detail`.

Order:
1. compute the verdict from Azure observations;
2. write the record (state, ETag);
3. resolve ownership (ownership, ETag);
4. fail the interrupted operation (state).

If step 3 fails, the intent stays unresolved and a rerun re-records the same verdict (idempotent).

### 9.4 Consistency and concurrency
- **No cross-table atomicity is assumed** (Azure Table transactions are single-partition, single-table). No code path may rely on an atomic write of both rows. V1 forbids batch transactions and multi-table writes per CLI result.
- Every write remains **ETag-conditional per row**. An empty or `*` ETag is refused (CDD-095 L-19). Absent rows are insert-only.
- **Read-validate-write:** a state transition reads the ownership row (fencing validation) and writes the state row conditionally. This is the same model as CDD-095: separate entities were never written atomically, so separation removes no guarantee.
- **Partial-write matrix (V2-proven):**
  - state written, ownership release failed → DORMANT plus held ownership → CDD-095 F5 `RELEASE_AND_MONITOR`;
  - intent written, mutation interrupted → OUTCOME_UNKNOWN → reconcile;
  - reconciliation record written, ownership clear failed → rerun is idempotent;
  - start verification written, later step failed → normal F9 failure paths.
- **Writer change for Start verification:** `azure-lifecycle-start.yml` persists start verification under the **lifecycle** login. The verify-exec step only saves the evidence file. So `id-verify-exec` needs no state write.

## 10. Secret isolation and database authority (P1-A04, D-3)

### 10.1 Named-secret contract

| Identity | Allowed secrets (Key Vault Secrets User at **secret** scope) |
|---|---|
| `id-backend` | `ctec-database-url`, `ctec-runtime-handoff-key` |
| `id-migration` | `ctec-migration-database-url` |
| `id-frontend` | none |
| `id-dbverify-<env>` (CDD-095 E6) | `ctec-verify-database-url`, `ctec-verify-fingerprint-key` |
| `db-bootstrap-identity` | none (unchanged) |

**No vault-scope data role** is held by any workload identity. Only the human Key Vault Secrets Officer remains at vault scope (operator, E-10). The verify secrets and `postgres-*` are thereby unreadable by every identity that CI/CD-deployed code can use.

### 10.2 Inventory method
Names only, from Container Apps secret references and Key Vault audit (E-11, E-12). No secret value was retrieved.

### 10.3 Database privileges of deployed identities (E-14)
- **Backend code** (via `ctec-database-url` → `noetva_app`): DML on all business tables.
- **Migration code** (via `ctec-migration-database-url` → `noetva_migrate`): DDL+DML and table ownership. It could alter RLS or grant privileges on owned tables, including to `noetva_verify`. CDD-095 db-verify privilege self-attestation and RLS fail-closed **detect** this (FAIL evidence, no fingerprint).
- **Neither role** has superuser, CREATEROLE or CREATEDB. So neither can create roles or alter `noetva_verify`'s role attributes.

### 10.4 `db-bootstrap` inline credentials
- **Exposure:** holders of `jobs/listSecrets` on `db-bootstrap` (today: `id-cicd` via Contributor, and the Owners).
- **Evidence:** 0 `listSecrets` calls in 90 days by any caller (E-13); 0 calls of any kind by `id-cicd` (E-06); no `postgres-*` Key Vault read in the 30-day audit window (E-11).
- **Assessment:** no evidence of disclosure. The exposure window before the audit retention is unverifiable. Credential rotation (PostgreSQL admin, app and migrate passwords) is **recommended** after P-1 runtime completion, under a **separate** database and credential authorization. Moving the bootstrap secrets to Key Vault references is H-11 remainder work.
- No credential is retrieved, rotated or modified under this CDD.

### 10.5 Residual trust in authorized deployed code
- Deploying an image runs code as `id-backend`, `id-migration` or `id-frontend`, with the data rights above. That is the trust root of any deployment pipeline. Starting `migrate` or `golden-restore` (with possible start-time overrides) is equivalent.
- **Controls:**
  - only workflow-bound tokens from `azure-deploy.yml` / `azure-golden-demo-restore.yml` on `main` (§7);
  - GH-1 branch policy;
  - deploy requires CI success for the exact SHA (existing);
  - Demo/Dev READY plus DEPLOY ownership (CDD-095);
  - data changes outside a verified READY session are detected at the next Start (F9).
- **Not removable by RBAC;** disclosed, not hidden.

## 11. Effective authorization proof (P1-A05)

**Evidence classes, strongest first:**
1. **Live result** of a **non-mutating** probe: `403 AuthorizationFailed` / `LinkedAuthorizationFailed` proves denial. A schema-invalid body returning `400` proves authorization **without** mutation (ARM authorizes before resource-provider validation; UNPROVEN until RT-P1-6, so cross-checked).
2. **Live result against isolated disposable resources** (operator-created, then deleted), for capabilities where a probe could mutate a protected resource if the denial were wrong.
3. **Permissions API listings** (`GET {scope}/providers/Microsoft.Authorization/permissions`) and effective-assignment listings at **all scopes including inherited**. **Supporting evidence only, never conclusive alone.** ARM `what-if` likewise.

**Positive tests (each environment; Dev first):**
- P1: token exchange via the workflow-bound credential (deploy; demo golden);
- P2: reads (RG, apps, revisions, jobs, executions, CAE, registry);
- P3: schema-invalid PUT on `backend`, `frontend`, `migrate` → 400;
- P4: schema-invalid start on `migrate` (demo: `golden-restore`) → 400;
- P5: registry token exchange grants `push` on a probe repository;
- P6: ownership-table insert/replace; state-table read;
- P7: confirmed **same-image** update of `frontend` and the `migrate` job (resolves C-1…C-3);
- P8: the first functional governed deploy at CDD-095 V4.

**Negative tests (each environment; expected denial, by class):**

| ID | Capability | Class |
|---|---|---|
| N1 | `db-verify` write, delete, start (against the not-yet-existing ID before RT-5b; afterwards schema-invalid) | 1 |
| N2 | `db-verify` start with template override | 1 |
| N3 | `db-bootstrap` write, start, `listSecrets` | 1 (schema-invalid write/start; `listSecrets` is read-only and safe) |
| N4 | `assign/action` on `id-cicd`, `db-bootstrap-identity`, `id-dbverify`, `id-verify-exec`, `id-lifecycle` (permissions API) | 3 |
| N4i | Attach `id-dbverify` (or `db-bootstrap-identity`) via update of an **isolated probe job** on which CI/CD temporarily holds R-JOB | 2 |
| N5 | federated-credential write on `id-cicd` (schema-invalid PUT) | 1 |
| N6 | `roleAssignments/write`, `roleDefinitions/write` (schema-invalid PUT) | 1 |
| N7 | Key Vault `vaults/write` (schema-invalid PATCH); secret GET on `postgres-*` and `ctec-verify-*` (read: safe) | 1 |
| N8 | PostgreSQL write, start, stop, firewall (schema-invalid body; start/stop only against a non-existent server name in the RG) | 1 |
| N9 | Registry `write`, `listCredentials` (read: safe); `delete` / `metadata/write` against an **isolated probe repository** | 1 / 2 |
| N10 | `deployments/write` (schema-invalid template) | 1 |
| N11 | App delete, exec, revision activate; CAE write (schema-invalid or non-existent names) | 1 |
| N12 | State-table insert/replace (schema-invalid entity); evidence/manifest/recreation container access | 1 |
| N13 | `id-backend`/`id-migration` cannot read `postgres-*`/`ctec-verify-*` (effective listing at secret scopes, plus Key Vault audit showing only the allowed reads during probe) | 3 + audit |
| N14 | **Cross-workflow:** a token from `azure-cicd-permission-probe.yml` cannot authenticate as `id-lifecycle`/`id-verify-exec`. After RT-P1-10, it cannot authenticate as `id-cicd`. | 1 |
| N15 | **Cross-environment:** a `dev` token cannot authenticate as `demo` identities; `id-cicd-dev` actions on `rg-noetva-demo` and the demo tables are denied | 1 |
| N16 | No Contributor, Owner, UAA or RBAC Admin for `id-cicd` at any scope, including inherited | 3 |

**Never attempted:** any probe that would mutate a protected live resource if authorization unexpectedly succeeded.

## 12. I3 Resume role-assignment contract (P1-A06)
- Deleting the application tier (CDD-095 Hibernate) deletes resource-scoped role assignments on those resources. This covers CI/CD R-APP, R-JOB, R-START and C-*, and CDD-095's verify-executor start role on `db-verify`.
- **ABAC delegation cannot constrain the target resource** (E-15). A conditional RBAC Administrator at RG scope could assign R-JOB on `db-verify`. **The hibernation identity must not hold role-assignment authority.**
- **Contract (binding on CDD-095 I3 / §19.3):**
  - **(a)** Resume stops at a governed checkpoint after app-tier recreation.
  - **(b)** An **operator** re-applies exactly the assignments declared by `cicd-authorization-main.bicep` and CDD-095 Bicep, for that environment only. Inputs: deterministic names, the recorded principal IDs and role-definition IDs from the recovery manifest.
  - **(c)** Before READY, the operator runs the §11 probe set for that environment (P1–P6, N1–N16 subset). Any mismatch is a STOP.
  - **(d)** No assignment outside that set; no cross-environment assignment.
- **Not implemented here.**

## 13. CDD-095 amendment matrix (supersession; CDD-095 text unchanged)

| CDD-095 section | Superseded statement | Replacement (CDD-096) |
|---|---|---|
| §10.2 row `noetva-<env>-eus2-id-cicd` | "R/W (DEPLOY ownership only)" on the env table | Ownership table R/W; state table **R only** (§9.1) |
| §10.2 rows `id-lifecycle`, `id-verify-exec` | R/W on one table | `id-lifecycle`: R/W state + ownership. `id-verify-exec`: R/W ownership, **R** state (§9.1, §9.4). |
| §10.1/§11 (B-02) table naming | one table `noetvalifecycle<env>` holding both rows | two tables per environment (§9.1). The state-row schema gains the reconciliation record (§9.3). State machine, transitions and F1–F9 semantics unchanged. |
| §10.2 rows `id-lifecycle-<env>`, `id-verify-exec-<env>` federated "ONLY to `repo:<repo>:environment:<env>`" (modules) | name-based environment subjects | immutable, workflow-bound subjects (§7.3) |
| §12 reconciliation (records outcome in ownership) | outcome only in the ownership row | protected record in the state row **before** the ownership clear (§9.3) |
| §13.6 P-1 "candidate mechanisms" | undecided | decided: §6 (RBAC, resource-scoped); deny stack deferred (D-6) |
| §19.3 (I3) | silent on role-assignment recreation | §12 contract binding on I3 |
| §13.5 E6 | `id-dbverify` secret scope | unchanged, and **reinforced**: no other workload identity has vault-scope data access (§10.1) |
| H-11 | Contributor risk | remediated for X1–X11; `db-bootstrap` redesign and rotation remain (§10.4) |

The CDD-095 registry row is annotated "amended by CDD-096". No other CDD-095 content is superseded.

## 14. Exact Artifact Authorization (AZCO-P1, source only)

**AUTHORIZED ARTIFACTS:** no business Entities, Services, Value Objects or Enums. Infrastructure, validation, workflow and documentation artifacts only.

**CREATE:**
- `infra/azure/cicd-authorization-main.bicep` (subscription scope; §6 role definitions; per-environment module calls; C-1…C-3 booleans default `false`)
- `infra/azure/modules/cicd-authorization.bicep` (RG scope; §6 resource-scoped assignments)
- `infra/azure/cicd/cicd_permission_matrix.json` (expected allow/deny per identity, scope and action, both environments; probe expectations §11)
- `infra/azure/cicd/evaluate_permissions.py`, `infra/azure/cicd/test_evaluate_permissions.py`
- `infra/azure/validation/cicd_authorization_checks.py` (V1 rules §16)
- `.github/workflows/azure-cicd-permission-probe.yml`:
  - `workflow_dispatch` only, `environment` ∈ {dev, demo}; reads, permissions API, class-1 probes;
  - registry token-scope check;
  - optional same-image update gated by `confirm=PROBE-SAME-IMAGE-<env>`;
  - **never** a real job start, deletion or protected-resource mutation;
  - prints verdicts only.

**MODIFY:**
- `infra/azure/modules/role-assignments.bicep`: remove `cicdContributor`; named-secret Key Vault grants (§10.1) replace the vault-scope ones.
- `infra/azure/modules/managed-identities.bicep`: `id-cicd` workflow-bound immutable credentials (§7.3); no name-based credential.
- `infra/azure/resources.bicep`, `infra/azure/main.bicep`: pass-through of `githubOidcSubjectPrefix` (default = the immutable prefix in E-03) and the per-environment `id-cicd` workflow list. **No environment parameter file changes.**
- `infra/azure/lifecycle-main.bicep`, `infra/azure/modules/lifecycle-identity.bicep`, `infra/azure/modules/verify-exec-identity.bicep`: workflow-bound immutable credentials (§7.3); the Lifecycle Table Reader role.
- `infra/azure/modules/lifecycle-state-storage.bicep`: ownership table; writer/reader assignments (§9.1).
- `infra/azure/lifecycle/az_lifecycle_ops.sh`: row-kind → table mapping; reconciliation-record write order (§9.3).
- `infra/azure/lifecycle/lifecycle_controller.py`, `infra/azure/lifecycle/lifecycle_cli.py`: reconciliation-record fields and their write path (state row).
- `infra/azure/lifecycle/test_lifecycle_controller.py`
- `infra/azure/validation/lifecycle_static_checks.py`: fake-az per-table RBAC; separation and forgery scenarios; all prior scenarios retained.
- `.github/workflows/azure-lifecycle-start.yml`: start verification persisted under the lifecycle login (§9.4).
- `infra/azure/README.md`, `docs/deployment/azure/NOETVA-AZURE-ZERO-TO-DEPLOYMENT-GUIDE.md`: P-1 runbook (§17, §18), verify-image lock, Resume checkpoint note.

**Governance commit only:** this document plus `architecture/INDEX.md` (one CDD-096 row; "amended by CDD-096" on the CDD-095 row).

**Not authorized:**
- any other file;
- all other workflows;
- frontend, backend, OQI, `docs/product`, CDD-095 text, the release manifest, environment parameter files, Cloudflare;
- any runtime action.

## 15. Implementation requirements
1. Explicit allow-lists only: no `*`, no `Microsoft.Authorization/*`, no reliance on `notActions`, no RG-scope write.
2. Exact `resourceId()` scopes derived from `namePrefix`. Deterministic assignment names `guid(scope, principal, role)`; `principalType: 'ServicePrincipal'`.
3. Federated-credential names `gh-<env>-<workflow-stem>`; subjects built only from `githubOidcSubjectPrefix`, environment, repository and workflow file. Format checked by V1.
4. The ops change is mechanical: CDD-095 ETag rules, F1–F9 semantics and every prior V2 scenario are unchanged.
5. The probe workflow never prints tokens, claims containing IDs, principal or client IDs, or secret metadata.
6. Information classification per CDD-095 §17.

## 16. Verification gates (pre-merge; non-runtime)

| Gate | Label | Content and floor |
|---|---|---|
| P1-V0 | LOCAL | All I1 unit tests (**≥ 176**) plus `test_evaluate_permissions.py` (matrix evaluation, inherited/wildcard detection, cross-environment rejection, fail-closed) plus reconciliation-record tests |
| P1-V1 | STATIC | All I1 static rules (**≥ 71**) plus `cicd_authorization_checks.py` (below) |
| P1-V2 | SHIM | All I1 scenarios (**≥ 70**) plus separation and adversarial scenarios (below) |
| P1-V3 | DOCKER | Complete `docker_verify_proof.sh`, **36/36** (verify path unchanged; regression) |
| P1-R | LOCAL | `make verify-architecture`, lint/typecheck baselines unchanged, backend regression **2425** |

**P1-V1 rules:**
- no `Contributor`, `Owner`, `User Access Administrator` or `*` in Bicep;
- role actions exactly as §6;
- every assignment scope in the allowed set; none names `db-verify`/`db-bootstrap`/protected identities;
- no ManagedIdentity, Authorization, KeyVault, PostgreSQL, Network, Insights or Deployments action;
- AcrPush is the only registry role;
- C-1…C-3 default `false`;
- named-secret Key Vault scopes exactly §10.1; no vault-scope Secrets User;
- federated-credential subjects match §7.1 and §7.3 exactly; no name-based subject;
- verify image `@sha256:` pinned;
- the probe workflow has no push/PR triggers, no `job start` without schema-invalid body, no delete, and mutations only behind the confirm string;
- the state table is written only by lifecycle-login steps; no batch writes;
- Bicep builds.

**P1-V2 adversarial scenarios (SHIM, fake per-table RBAC):**
- CI/CD write of state fields (trusted fingerprint, `integrityFailure*`, `dataVerifiedOperationId`, `verifyExecutionName`, reconciliation record) → denied;
- verify-exec state write → denied;
- forged ownership (lease replacement, impersonation, forged intent, forged unknown clear, forged release, malformed row) → F9 guards and READY still hold; refusals are fail-closed;
- cross-table partial writes: ownership release fails after DORMANT; reconciliation record written but ownership clear fails → rerun idempotent;
- concurrent ETag conflict on each table;
- cross-environment table access denied;
- F1–F9 scenario set unchanged.

## 17. Dev-first runtime transition (designed; NOT authorized)
Preconditions: CDD-096 source merged; CDD-095 RT-1 GH-1 (main-only branch policy on `dev`/`demo`) applied; no deploy or restore running; operator holds Owner.

| Step | Action | Gate |
|---|---|---|
| RT-P1-0 | Snapshot: effective assignments (all scopes), credentials, Key Vault/registry settings, Key Vault audit baseline | evidence file |
| RT-P1-1 | `what-if` + deploy `cicd-authorization-main.bicep` **role definitions only** (inert) | definitions = §6 |
| RT-P1-2 | Add the §7.3 workflow-bound credentials for Dev (inert), alongside the old ones | listing |
| RT-P1-3 | Set the repository OIDC template (§7.1) | GitHub API GET |
| RT-P1-4 | Probe-login proof per identity and workflow (equality verdict); N14, N15 | **STOP rule §7.5** |
| RT-P1-5 | Temporary probe credential; assign R-READ/R-APP/R-JOB/AcrPush/table roles (Dev) **while Contributor remains** (union never exceeds today) | permissions API |
| RT-P1-6 | **Remove Contributor (Dev)** by exact assignment ID | N16 |
| RT-P1-7 | Dev probes P1–P7, N1–N13 (isolated probe job and registry repository created, then deleted); enable only proven C-* | all pass |
| RT-P1-8 | Named-secret Key Vault (Dev): add secret-scope grants → restart one backend revision → `/health` 200, unauthenticated 401 → remove vault-scope grants → re-verify, N13 | app health |
| RT-P1-9 | Repeat RT-P1-2, 5–8 for **Demo** with exactly the Dev-proven set; Demo health verified before and after | same |
| RT-P1-10 | Remove the name-based and temporary probe credentials; re-run N14 | listing + N14 |
| RT-P1-11 | Record evidence; CDD-095 V4 item "P-1 effective RBAC" ready | — |

Demo continuity is unaffected: CI/CD has never run (E-06), and Demo stays on guide Part 45a until adoption.

## 18. Rollback and recovery
- **RBAC (per environment):** re-create the built-in Contributor assignment on the RG (one recorded command). The narrow roles may remain. This is an operator act under the runtime authorization and is reported.
- **Named-secret Key Vault:** re-create the vault-scope Secrets User for `id-backend`/`id-migration`; the apps recover on the next secret refresh or revision restart.
- **OIDC:** restore the repository template with `{"use_default": true}`; re-create the name-based credentials only if a working state existed. Per E-05 none did, so the effect is fail-closed.
- **Insufficient permission:** `AuthorizationFailed` names the action. C-1…C-3 are enabled as pre-authorized. Anything else is a **STOP** plus CDD amendment. **Never** a temporary Contributor without an explicit owner decision.
- **Applications and databases:** no PostgreSQL, network or data operation. The Key Vault change is Dev-first with a health gate and immediate rollback.

## 19. I2 and I3 dependency contracts
- **I2 (CDD-095 §19.2)** may be implemented in parallel in a separate worktree:
  - `app-tier-resume.bicep` must declare **no** role assignments and **no** federated credentials;
  - it must reference identities only by resource ID.
- **Shared files:** `lifecycle_static_checks.py`, the guide, `infra/azure/README.md`.
- **Rebase order:** CDD-096 implementation merges first; I2 rebases. I2 merge still requires CDD-095 V4 per CDD-095 sequencing.
- **I3 (§19.3):** bound by §12. The hibernation identity has no role-assignment authority. The recovery manifest records the CI/CD and verify-executor assignment set for operator re-application.

## 20. Information classification
- **PUBLIC-SAFE:** repository and owner IDs (public metadata); role names and actions; resource names.
- **OPERATIONALLY-SENSITIVE:** principal, client and tenant IDs; resource IDs; role-assignment IDs. Masked variables and secrets only; never committed; never printed by the probe.
- **SECRET:** tokens, credentials. Never logged.

## 21. Risk register

| ID | Risk | Treatment |
|---|---|---|
| R-P1-1 | `job_workflow_ref` emission for top-level jobs, and the exact subject, UNPROVEN | §7.5 STOP rule; probe equality verdict |
| R-P1-2 | A compromised `main` deploy workflow can forge **coordination** state (availability) | Integrity and READY protected by authorization (§9.2); OIDC binding; GH-1; disclosed |
| R-P1-3 | Linked-access needs C-1…C-3 are INF | bounded pre-authorization; Dev proof |
| R-P1-4 | Authorization-before-validation probe technique UNPROVEN | class 2 and 3 cross-checks; no unsafe probes |
| R-P1-5 | Deployed-code trust (§10.5) | disclosed residual |
| R-P1-6 | Key Vault purge protection off, public network enabled | separately governed hardening |
| R-P1-7 | `db-bootstrap` inline credentials; historical exposure before audit retention unverifiable | rotation recommended under separate authorization |
| R-P1-8 | Basic registry: AcrPush covers all repositories of the environment registry | digest pinning plus lock; no delete or unlock rights |
| R-P1-9 | Owners remain unrestricted | governed humans; runbook |

## 22. CR-001, five-hat review and architecture drift
- **Gate A (Repository and Architecture): PASS.** Infrastructure only. Explicit, registered amendment of CDD-095 (no silent change). Modular monolith and dependency direction unchanged. No new business artifacts.
- **Gate B (Code Quality): PASS** (governance). Every claim is labelled. Every control has a named test. Conditional grants are bounded. Floors are declared.
- **Gate C (Business Workflow): PASS.** Deploy, migration and Golden restore are preserved; Demo continuity is unaffected; no business semantics change.

| Hat | Review |
|---|---|
| Architect | One authority chain: GitHub environment → immutable workflow-bound subject → identity → resource-scoped allow → protected state table → named secrets. The CDD-095 amendment matrix is explicit. |
| Security | X1–X11 closed by explicit allow-lists. Integrity state is protected by authorization rather than convention. Residuals (deployed-code trust, coordination forgery, Owners, bootstrap credentials) are stated. |
| Operations | Dev-first, additive-then-subtractive. Every runtime step is gated and reversible. Probes never mutate protected resources. |
| Product | No user-visible change. Demo continuity unchanged. |
| Quality | Effective authorization is proven by live denial and isolated-resource tests, with listings as supporting evidence only. Regression floors are preserved. |

**Architecture drift:** no business-architecture drift. Infrastructure is extended and CDD-095 is amended through the §13 matrix. The release manifest is not regenerated (CDD-095 precedent; no architecture baseline artifact changes).

## 23. Final status
CDD-096 v1.0 is **FROZEN** on merge of its governance PR. It authorizes **source implementation only** (§14). Every runtime step (§17) requires separate explicit authorization. P-1 remains a mandatory prerequisite for CDD-095 V4.
