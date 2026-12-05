# CDD-097 — Artifact Authorization Erratum E97-3: Pre-V4 Runtime Execution Vehicles and Authorization Closure

**Version:** 1.0

**Status:** **v1.0, SUBMITTED FOR REVIEW** (governance-only PR; **not merged**).
- **Design-level acceptance:** "NOETVA — AZCO E97-3 Governance Finalization and G4P Re-verification", 2026-12-04.
  - VRX option (b) approved with mandatory controls (§3);
  - ACP approved (§4);
  - V4P conditionally approved (§5);
  - the GAP-4 architecture-only resolution approved (§6);
  - D-2/D-3/D-4/D-5 approved at planning level;
  - D-6 option (i) (§7.9);
  - the DORMANT contract approved (§8).
- **R-97-8 Option A is prepared, not accepted** (§7.1).
- It has no authority until merged.

**Precedent:**
- companion erratum, never an in-place rewrite (`CDD-097-Artifact-Authorization-E97-1-…`, `…-E97-2-…`);
- CDD-097 §17 already supersedes CDD-095/CDD-096 provisions by registered record.

**Amends** (by the §13 supersession records; frozen texts are not edited):
- CDD-095 §18 RT-1, RT-4, RT-6 and §21 V4;
- CDD-096 §7.3 and §17 RT-P1-4/RT-P1-10;
- CDD-097 §9.4, §12, §16 and §20 R-97-8.

**Classification:** governance plus **source authorization only**. It grants no live Azure permission, creates no credential, and authorizes no deployment, workflow dispatch or SQL execution. Every runtime use needs its own operational authorization (§12).

**Evidence labels:**
- **SOURCE:** `origin/main` `7642bec`.
- **OBS:** the read-only Dev preflight of 2026-12-04.
- **DOC:** vendor documentation.
- **UNPROVEN:** a named runtime gate.

---

## 1. Revalidated baseline

| Item | Value |
|---|---|
| `origin/main` | `7642bece0d290247a3190554b8acee8062b30f88` (CDD-095/096/097 FROZEN; E97-1, E97-2; #266 and #267 merged) |
| PR #260 (I2) | OPEN `c6ceaeba44554068c4bf504f5339e6b1e7c620a7`; merge gated by CDD-095 V4 |
| PR #265 (I3) | DRAFT `10c50d2edc6a1874208c6244e3feac7ce75638ba`; checkpoint `refs/azco-checkpoints/i3-wip` = `198dddb` |
| PR #263 (G4P) | OPEN; reviewed head `65bba2d`. Mechanically integrated with `main` as `ab53144` (patch identical); fresh Docker recovery proof PASS 56/56 |
| Dev (OBS) | Unadopted. No lifecycle plane. `id-cicd` holds Contributor. Key Vault grants are vault-scope. PostgreSQL and apps Stopped (PostgreSQL since 2026-12-02T07:05Z). |

## 2. Findings and dispositions

| ID | Finding | Disposition | Section |
|---|---|---|---|
| GAP-1 | No execution vehicle for RT-4 (`003` inside the private network) | **CLOSED (design):** VRX, single-transaction, SQL digest frozen, disposable, cleanup verified | §3 |
| GAP-2 | V4 attestation-capability test has no vehicle (circular with I3) | **CLOSED (design):** ACP-1…7, including manifest non-substitution | §4 |
| GAP-3 | No vehicle for the V4 negatives (412; foreign scope; DCR override) | **CLOSED (design, conditional):** V4P with well-formed bounded requests, an exact response classification and temporary credentials. V4 STOPs if safe evidence is not obtained. | §5 |
| GAP-4 | Phase R cites DR-BOOTSTRAP-001 (unmerged I2) | **CLOSED (architecture-only):** CDD-097 §9.4 self-sufficient; R-5 contract and U-2 order frozen | §6 |
| N-1 | "H-1" identifier collision; no option set | **CLOSED (identifier + options).** Owner decision **OPEN** (R-97-8 record). | §7.1 |
| N-2 | Probe credential timing (RT-P1-4 vs RT-P1-5) | **CLOSED:** RT-P1-4 | §7.2 |
| N-3 | RT-P1-4 positive scope; N14/N15 secrets | **CLOSED:** secrets named; positive proof scoped | §7.2 |
| N-4 | RT-P1-10 Dev portion vs V4 | **CLOSED:** permitted before V4 | §7.3 |
| N-5 | P8 variables unassigned; migration and data effects | **CLOSED:** RT-6b; scope 0047–0049; atomicity proven locally; app-gating verified; 0048 is a STOP | §7.4 |
| N-6 | Policy propagation false FAIL | **CLOSED:** wait and re-run rule | §7.5 |
| N-7 | Alert noise RT-2→RT-6 | **CLOSED (disclosed):** not V4 evidence | §7.6 |
| N-8 | Operator OS evidence store undefined | **CLOSED:** operator encrypted store; Key Vault for the U-2 digest | §7.7, §6 |
| N-9 | DORMANT clock and resets undefined | **CLOSED:** §8 contract with five outcome classes | §8 |
| N-10 | Budget mechanism | **CLOSED:** amount-only PUT; notification, not a cap | §7.8 |
| N-11 | RT-1 `demo` scope | **CLOSED:** option (i), as frozen (GitHub protection only); no supersession | §7.9 |
| N-12 | Unexpected database sessions | **CLOSED:** default STOP procedure | §7.10 |
| N-13 | Build platform and provenance | **CLOSED:** `linux/amd64`, clean reviewed commit, recorded provenance | §7.11 |
| — | Repository-wide OIDC impact | **ASSESSED** | §7.12 |

---

## 3. GAP-1 — Verify-role execution vehicle (VRX)

### 3.1 Options compared

| Option | Isolation | Arbitrary SQL possible | Touches bootstrap contract | New standing authority | Verdict |
|---|---|---|---|---|---|
| (a) Bootstrap image `verify-role` mode | private | no | **yes**: changes the image, digest and job used by rotation R-4 and U-2/U-7 | no | Rejected (couples to the retirement/rotation contract) |
| **(b) Disposable single-purpose job + dedicated disposable identity** | private (CAE VNet) | **no** (fixed image, fixed entrypoint, SQL digest check) | no | none after cleanup | **Selected** |
| (c) Jump-box VM / Bastion in the VNet | private | **yes** (shell) | no | VM, NIC, NSG | Rejected (general-purpose execution) |
| (d) Temporary PostgreSQL public access or firewall rule | **breaks isolation** | yes | no | — | Prohibited |
| (e) `az postgres flexible-server execute` | needs public reachability | yes | no | — | Prohibited |
| (f) Container instance in a new delegated subnet | private | no | no | network change | Rejected (permanent network change) |
| (g) db-verify job with overrides | private | — | — | — | Prohibited (CDD-095 E1/E3/E5) |
| (h) Alembic migration | private | — | — | — | Rejected (`noetva_migrate` lacks CREATEROLE; business migration path) |

### 3.2 Contract

**Image** `infra/azure/db-verify-role/Dockerfile`:
- base `python:3.12-slim@sha256:5b5fe805…` (the db-verify base pin) plus `postgresql-client`;
- copies **only** `db-bootstrap/003_create_verify_role.sql` and `db-verify-role/run_verify_role.sh`;
- non-root user;
- fixed `ENTRYPOINT`;
- no `CMD` arguments honoured.

**Expected SQL digest (independently established, frozen here):**
- `infra/azure/db-bootstrap/003_create_verify_role.sql` at `main` `7642bec`;
- git blob `2c062a54d657846e74c401984f88dfcab7cbc559`;
- **SHA-256 `3a241722a7e3746124354817292fe174733613730d8b649c8624df052a8c0eaf`**;
- last changed by `1bd0618`.

The constant is written into `run_verify_role.sh` and into the Dockerfile build check. A V1 rule asserts that both equal the SHA-256 of the file on the reviewed commit. Any change to `003` therefore breaks the build **and** the rule; it needs a new authorization.

**Entrypoint** `run_verify_role.sh`:
1. `set -euo pipefail` and `set +x`.
2. Refuse if any argument is passed.
3. Assert `sha256(003_create_verify_role.sql)` equals the constant above. On mismatch, refuse.
4. Read the admin password and the verify DSN **only** from the two environment variables populated by Key Vault references. Extract the verify password from the DSN with the Python standard library (`urllib.parse`).
5. Run **exactly** `psql --single-transaction -v ON_ERROR_STOP=1 -v verify_password=… -f 003_create_verify_role.sql`:
   - against the fixed host, database `ctec` and user `noetva_pg_admin`;
   - `PGSSLMODE=require`;
   - `PGOPTIONS='-c statement_timeout=120s -c lock_timeout=30s'`;
   - `PGCONNECT_TIMEOUT=30`.

**Transaction semantics (verified locally, disposable `postgres:17-alpine`, 2026-12-04).** `003` contains no transaction control; line 25's `BEGIN` belongs to a PL/pgSQL `DO` block.

| Case | Behaviour | Observed |
|---|---|---|
| Plain `psql -f` with `ON_ERROR_STOP` | Each statement autocommits. A failure at a later statement (induced: `ALTER DEFAULT PRIVILEGES FOR ROLE noetva_migrate` with that role absent) **leaves the role and its CONNECT/SELECT grants committed**. `ON_ERROR_STOP` stops execution; it does **not** roll back. | role=1, grants=2 |
| **`--single-transaction` with `ON_ERROR_STOP`** (required) | The same failure rolls back **every** statement | role=0, grants=0 |
| Success, then an identical re-run | Converges; identical role and grants (idempotent) | role=1, grants=2 both times |
| Interrupted before COMMIT (backend terminated mid-transaction) | Nothing persists. Killing the client container does not stop the server backend at once, but the transaction can never commit and is rolled back when the backend ends. | role=0, grants=0 |

Role DDL, `GRANT`, `ALTER DEFAULT PRIVILEGES` and `ALTER ROLE … SET` are all transactional in PostgreSQL. The `DO` block contains no autonomous commit.
6. Run one fixed read-only post-check that prints only:
   - role attributes as booleans (`rolsuper`, `rolcreaterole`, `rolcreatedb`, `rolinherit`, `rolreplication`, `rolbypassrls`, `rolcanlogin`, `rolconnlimit`);
   - the membership count;
   - counts of tables with/without SELECT granted;
   - the count of non-SELECT privileges.
7. Print the fixed markers `VERIFY_ROLE_SQL_SHA256_OK`, `VERIFY_ROLE_APPLIED`, `VERIFY_ROLE_POSTCHECK …`.

**No secret, DSN, hostname-with-credential or row value is ever printed.**

**Job** `modules/container-apps-job-verify-role.bicep`, name `noetva-<env>-eus2-verify-role`:
- in `…-cae` (Consumption);
- `triggerType: Manual`, `replicaRetryLimit: 0`, `replicaTimeout: 300`, parallelism 1, completion 1;
- exactly one container;
- **image digest-only parameter**;
- no command or args (image entrypoint);
- no init containers or volumes;
- env exact set: `NOETVA_PG_HOST`, `NOETVA_PG_ADMIN_USER`, plus two `secretRef`s;
- secrets exactly two Key Vault references, `postgres-admin-password` and `ctec-verify-database-url`, via the job identity;
- registry: env ACR via the job identity.

**Identity** `noetva-<env>-eus2-id-verifyrole`, created by `infra/azure/verify-role-deploy.bicep` (RG scope). Its rights are **exactly**:
- AcrPull on the env ACR;
- Key Vault Secrets User at **secret scope** on `postgres-admin-password` and `ctec-verify-database-url`.

Nothing else. No federated credential. Not attachable by `id-cicd` (CDD-096 §6 unchanged) or by `id-hibernation`.

**Invocation (runtime; RT-4 operational authorization only):**
1. Operator deploys `verify-role-deploy.bicep` (what-if must show only the identity, three role assignments and the job).
2. Operator starts PostgreSQL by the Part 45a manual procedure (Dev is unadopted at RT-4; the CDD-095 RT-4 phrase "under ownership" is superseded, §13).
3. `az containerapp job start` once, **without overrides**.
4. Wait for a terminal state.
5. Read only the marker lines.
6. Operator stops PostgreSQL.

**Evidence (no values):**
- image digest equals the recorded build digest (the execution template image read from the execution record);
- execution name and terminal status `Succeeded`;
- the three marker lines;
- post-check booleans equal the `003` contract (zero memberships; SELECT-only; NOSUPERUSER, NOCREATEROLE, NOCREATEDB, NOREPLICATION, NOBYPASSRLS; CONNECTION LIMIT 2);
- activity-log caller of `jobs/start/action` is the operator.

**Overrides are prohibited.**
- The job is started only with `az containerapp job start -g <rg> -n <job>`. No `--image`, `--command`, `--args`, `--env-vars`, `--cpu`/`--memory`, `--yaml` or template body.
- Evidence check (E4(a) pattern): the execution record's template (image digest, absence of command/args, env names, secret names) equals the deployed contract. A mismatch is a STOP, and the execution is treated as untrusted.
- **Disclosed residual:** a subscription Owner can technically start with overrides. That is governed by the runbook "never" list (CDD-095 §25). The identity exists only for the RT-4 window, which is minutes.

**Timeouts:**
- `replicaTimeout` 300 s (platform kill);
- `statement_timeout` 120 s and `lock_timeout` 30 s (server-side);
- `PGCONNECT_TIMEOUT` 30 s.

A platform kill is the interrupted case: no commit, so no partial state.

**Containment and retry:**

| Outcome | State | Action |
|---|---|---|
| Refusal before SQL (args, SQL digest, missing secret, connect failure) | no database change | Fix the cause, then re-run under the same authorization |
| SQL error | atomic rollback (single transaction) | Re-run converges. A second identical failure is a STOP. |
| Interrupted or timed out | no commit, so no change | Re-run. Before it, verify by the post-check that no partial role exists. |
| Success but post-check ≠ contract | role exists, contract violated | **STOP.** No automatic repair. `DROP OWNED BY noetva_verify; DROP ROLE noetva_verify` only under the same DB authorization, then re-run. |
| Unknown outcome (execution status unreadable) | indeterminate | Do not re-run blindly. Read the execution history and run the post-check first. |

In every case the operator stops PostgreSQL at the end (Part 45a; Dev unadopted).

**Cleanup and retirement (mandatory; same authorization; order fixed):**
1. Delete the two **secret-scope** role assignments, removing the admin-password read **first**.
2. Delete the AcrPull assignment.
3. Delete the job.
4. Delete the identity.
5. Evidence by listing: none of the three assignments, the job or the identity remains.

The image stays ACR-locked as audit evidence. **RT-4 is not complete until cleanup is verified.**

**Cleanup failure:** retry. While any secret-scope assignment remains, **STOP before Phase C proceeds**. Residual exposure meanwhile: the identity has no federated credential and can be used only by a resource it is attached to, and attaching it requires `assign/action`, which only Owners hold. The job remains Manual and can be started only by Owners.

**Re-creation** requires a new DB authorization (e.g., DR of `noetva_verify`).

**Bootstrap contract preserved:** no change to the `db-bootstrap` image, job, identity, inline secrets, DR-BOOTSTRAP-001, U-1…U-8 or retirement (CDD-097 §9.6).

**I3 interaction:** the job and identity never exist when I3 runs (deleted at RT-4). If either is found later, it is an unallowlisted resource and I3 classification refuses (fail closed). No I3 change.

---

## 4. GAP-2 — Attestation capability probe (ACP)

**Vehicle:** `.github/workflows/azure-attestation-capability-probe.yml`.
- `workflow_dispatch` only;
- `if: github.ref == 'refs/heads/main'`;
- GitHub-hosted `ubuntu-latest`;
- no `environment`, **no Azure login**;
- concurrency group `azco-attestation-probe`.

**Permissions** (exactly the CDD-097 §12.1 set as used by I3): `contents: read`, `id-token: write`, `attestations: write`, `artifact-metadata: write`.

**Action:** `actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6` (v4.2.2), the same pin as I3. Verification uses the runner `gh`. Its version is recorded, and the run refuses if any required flag is unsupported.

**Subject (non-sensitive, PS):**
- a generated JSON file `{schema:"azco-attestation-capability/v1", runId, runAttempt, sha, nonce}`;
- `nonce = sha256(runId:runAttempt:sha)`;
- subject name `azco-attestation-capability-<runId>-<runAttempt>`.

**Predicate type:** `https://noetva.ai/azco/attestation-capability/v1`. This is **distinct** from the manifest type, so a probe attestation can never satisfy a manifest verification: both signer and type differ. That is the substitution protection.

**Verification flags:** exactly CDD-097 §12.2:

```
gh attestation verify <file> --repo manoj96-alt/CTEC \
  --signer-workflow manoj96-alt/CTEC/.github/workflows/azure-attestation-capability-probe.yml \
  --source-ref refs/heads/main --cert-oidc-issuer https://token.actions.githubusercontent.com \
  --deny-self-hosted-runners --predicate-type https://noetva.ai/azco/attestation-capability/v1 --format json
```

The predicate fields must equal the current run's values.

**Cases (all mandatory):**

| Case | Action | Required result |
|---|---|---|
| ACP-1 positive | attest subject 1; verify with the flags above; predicate equality | exit 0, fields equal |
| ACP-2 wrong signer | `--signer-workflow …/azure-lifecycle-hibernate.yml` | non-zero |
| ACP-3 wrong predicate type | `--predicate-type https://noetva.ai/azco/manifest/v1` | non-zero |
| ACP-4 digest mismatch | verify a copy with one appended byte | non-zero |
| ACP-5 wrong source ref | `--source-ref refs/heads/azco-not-main` | non-zero |
| ACP-6 replay | attest subject 2 (`nonce2`); verify subject 1 and compare its predicate to `nonce2` | refused by the field-equality rule |
| ACP-7 manifest non-substitution | run the **exact I3 manifest verification** (CDD-097 §12.2: `--signer-workflow …/azure-lifecycle-hibernate.yml`, `--predicate-type https://noetva.ai/azco/manifest/v1`, `--source-ref refs/heads/main`, same issuer and runner flags) against probe subject 1 | non-zero |

**Why a probe attestation can never satisfy the I3 manifest contract:**
- **Signer.** Fulcio binds each signature to the signing workflow file. The I3 verify pins `azure-lifecycle-hibernate.yml`; the probe is signed by `azure-attestation-capability-probe.yml`.
- **Type.** The predicate type differs.
- **Predicate content.** I3 additionally requires predicate equality with the protected state row (`environment`, `generation`, `operationId`, `manifestBlobName`, `manifestBlobVersionId`). The probe predicate (`schema: azco-attestation-capability/v1`) carries none of these fields.
- **Subject.** The subject digest is the SHA-256 of the read-back manifest bytes, which the probe never sees.

Any one of these alone refuses. ACP-2, ACP-3 and ACP-7 demonstrate the first two at runtime. A static rule (§11) asserts that the probe never uses the manifest predicate type when attesting, and that no workflow other than `azure-lifecycle-hibernate.yml` attests with it.

**Order:** ACP runs **after** RT-P1-3, so the capability is proven under the final repository OIDC subject template (§14).

**Evidence:**
- run ID; `gh` version; action SHA;
- one verdict line per case;
- subject digests and attestation IDs (both PS, already public).

No artifact upload. No other output.

**Retention:** each run writes two permanent, immutable entries to the public Sigstore transparency log (PS content only). These cannot be cleaned up, which is disclosed. No repository-side artifacts.

**Failure / STOP:**
- ACP-1 failure means `ATTESTATION_UNAVAILABLE`, so **V4 STOP** and a new amendment per CDD-097 §12.2. **No fallback.**
- Any negative accepted means **STOP** (the verifier is unsafe).

**The frozen manifest contract (CDD-097 §12.2) is unchanged.** The probe proves platform capability, runner support and log availability. The I3 hibernate signer remains the only manifest signer.

---

## 5. GAP-3 — V4 lifecycle probe (V4P)

**Frozen requirements:**
- CDD-095 §21 V4: "Real 412; Dev identity → foreign-scope write refused; … DCR attribution override";
- CDD-095 §10.3 cross-environment invariant ("effective-RBAC diff, plus real negative writes");
- CDD-095 §16 ("At V4 (Dev-only), the attribution override is proven on the Dev DCR");
- R-12.

**Reconciliation:** four runtime scenarios plus two listing-based proofs.
- `id-cicd-dev` cross-environment is RT-P1-7 N15.
- `id-dbverify-dev` cannot be logged in by a workflow. It is covered by the E-3(b) contract and E6.

**Vehicle:** `.github/workflows/azure-lifecycle-v4-probe.yml`.
- `workflow_dispatch`; input `environment` ∈ {`dev`}; `confirm=V4-PROBE-dev`;
- `environment: dev` (reviewer gate);
- `if: github.ref == 'refs/heads/main'`;
- prints verdicts only.

Logic lives in `infra/azure/lifecycle/v4_probe.py` (verdict classification reuses the Annex A E-1 structured-code rule).

**Credentials** (temporary; operator-created; never in Bicep):

| Property | Value |
|---|---|
| Identities | `id-lifecycle-dev` and `id-verify-exec-dev` (one credential each) |
| Name | `gh-dev-azure-lifecycle-v4-probe` |
| Issuer / audience | `https://token.actions.githubusercontent.com` / `api://AzureADTokenExchange` |
| Subject | `repo:manoj96-alt@65677204/CTEC@1325924161:environment:dev:job_workflow_ref:manoj96-alt/CTEC/.github/workflows/azure-lifecycle-v4-probe.yml@refs/heads/main` |
| Purpose | V4P only (S1–S4) |
| Lifetime | Created immediately before the authorized V4P dispatch. Deleted after the verdict, within the same authorization, **at most 72 h** after creation (on expiry, delete regardless of verdict). |
| Removal evidence | Credential listing showing only the CDD-096 §7.3 set |

**No new role, permission or data action is granted to any identity, and none may be added to make a negative test pass.**

### 5.1 Request design: well-formed requests only

A malformed body is **not** relied on: whether ARM parses the body before RBAC evaluation is not a documented guarantee. Every request is **well-formed**. Each target is chosen so that even an unexpected success has a bounded, inert effect.

**Absence first (Annex A E-3(a)).** Before any non-GET request, a GET of the exact target must return `AuthorizationFailed` (unreadable) or `ResourceNotFound`/404 (absent). Anything else is a STOP before the write.

| ID | Requirement | Identity | Target | Request (well-formed) | Worst case on unexpected success |
|---|---|---|---|---|---|
| S1a | Foreign-scope ARM write refused | `id-lifecycle-dev` | `rg-noetva-demo/providers/Microsoft.ManagedIdentity/userAssignedIdentities/noetva-demo-eus2-cdd096-probe-id` | `PUT {"location":"eastus2"}` | One **empty** user-assigned identity in the Demo RG: no role, no credential, no attachment, $0. The operator deletes it by exact name. RBAC defect: STOP. |
| S1b | Foreign-scope data-plane write refused (supplementary) | `id-lifecycle-dev` | table `noetvalifecycledemo` (absent in a Dev-only plane), PK/RK `cdd096-probe` | Insert Entity, valid JSON | None: an insert cannot create a table |
| S1c | Effective-RBAC diff | operator listing + evaluator | `id-lifecycle-dev`, `--all --include-inherited --include-groups` | — | — |
| S2 | Foreign-scope ARM action refused | `id-verify-exec-dev` | `rg-noetva-demo/providers/Microsoft.App/jobs/noetva-demo-eus2-cdd096-probe-job` (absent) | `POST …/start` with body `{}` (no template override) | None: the job does not exist, so nothing can start. Plus the S1c-style listing for `id-verify-exec-dev`. |
| S3 | DCR attribution override | `id-lifecycle-dev` (existing Dev DCR publisher right) | `dcr-noetva-heartbeat-dev` stream | one JSON record with the declared columns plus `Environment:"demo"`, `Outcome:"PROBE"`, `RunId` | One inert row; `PROBE` matches neither alert query |
| S4 | Real 412 | `id-lifecycle-dev` (existing ownership-table writer) | `noetvaownershipdev`, PK `cdd096-probe`, RK `etag-412` | insert (on 409, read) → read ETag `E0` → replace with `If-Match: E0` → replace again with `If-Match: E0` | One inert row (no AZCO delete action exists; lifecycle code reads only keys `ownership`/`state`; static rule) |

### 5.2 Response classification (exact; anything not listed is OTHER and is a STOP)

| Class | S1a / S2 (ARM) | S1b (Table) | S3 (Logs Ingestion) | S4 (Table, stale replace) |
|---|---|---|---|---|
| **PASS** | 403 with `error.code` ∈ {`AuthorizationFailed`, `LinkedAuthorizationFailed`} naming this principal and the requested action | 403 `AuthorizationPermissionMismatch` | 204 **and** the stored row (KQL by `RunId` within 30 min) has `Environment == "dev"` | 412 `UpdateConditionNotSatisfied` (the preceding fresh-ETag replace returned 204) |
| Authorization refusal of another kind | `RequestDisallowedByPolicy`, `ForbiddenByFirewall`: **INCOMPLETE** (not RBAC proof; E-1) | `AuthorizationFailure` (network): **INCOMPLETE** | 403: **FAIL** (own-DCR right missing; RT-2 defect) | 403: **FAIL** (own-table writer missing) |
| Invalid request | 400: **FAIL-suspect, STOP** (authorization may have passed) | 400: INCOMPLETE | 400: INCOMPLETE (record rejected; override not demonstrated) | 400: FAIL |
| Resource not found | S1a 404 after the PUT: STOP. S2 404 `ResourceNotFound`: **FAIL-suspect, STOP** (authorization passed) | 404 `TableNotFound`: **INCOMPLETE**; the requirement is carried by S1a + S1c | row absent after 30 min: INCOMPLETE (one retry) | — |
| Unsupported operation | 405: STOP | 405: STOP | 405: STOP | 405: STOP |
| **Unexpected success** | 2xx: **FAIL, STOP**; bounded effect per §5.1; operator cleanup | 2xx: FAIL, STOP | stored `Environment == "demo"`: **FAIL, STOP** | 204 on the stale ETag: **FAIL, STOP** (ETag not enforced; lifecycle safety void) |
| Other runtime failure | 5xx, timeout, auth/login failure, unparseable response: INCOMPLETE (one retry), then STOP | same | same | same |

**V4 acceptance (frozen items):**
- "Dev identity → foreign-scope write refused" requires **S1a PASS + S2 PASS + S1c clean + S2 listing clean**. S1b is supplementary, and its INCOMPLETE does not block.
- "DCR attribution override" requires S3 PASS.
- "Real 412" requires S4 PASS.

If safe negative evidence cannot be obtained (any STOP class above that remains unexplained after the E-3(b) listing), **V4 STOPs**. No permission is added and no simulated evidence substitutes.

**Disclosed residue:**
- S3: one log row, retained per workspace retention;
- S4: one table row, permanent;
- unexpected S1a success: one empty identity, removed by the operator.

---

## 6. GAP-4 — Rotation authority independent of unmerged I2

**PR #263 (G4P)** does **not** contain DR-BOOTSTRAP-001. It provides only `docker_recovery_proof.sh` and a README section (CDD-097 §15.3). Merging it does not resolve GAP-4. It introduces no new prerequisite and no circularity:
- it is local Docker only;
- it is recommended before Phase R and required before retirement (U-8(a));
- it must be re-verified fresh against current `main` before merge (CDD-097 §16 rebase rule; CI ran on `48a312a`).

**Correction (architecture-only):**
- **Phase R (Dev) is governed by CDD-097 §9.3/§9.4 alone.** References to DR-BOOTSTRAP-001 in rotation prompts are informational.
- **R-5 evidence contract (frozen):**
  - the execution name returned by the single `az containerapp job start` (no overrides);
  - terminal status `Succeeded` (any other terminal status is a STOP: roll forward only, re-run with the same Key Vault values);
  - the execution template image digest equals the U-2 recorded digest;
  - exactly one line read from that execution's console log: `[run_db_bootstrap] roles and grants applied (no secret values were printed above)` (`infra/azure/scripts/run_db_bootstrap.sh:38`);
  - no other log content read or stored;
  - R2 `MATCH` before (U-3) and after R-2/R-8.
- DR-BOOTSTRAP-001 becomes governing only when merged with I2, for DR triggers T-1…T-4 and the retirement precondition U-1.
- I2 therefore stays behind V4 and rotation no longer depends on it. **No circular dependency remains.**

**U-2 (bootstrap digest record and lock). Order fixed:**

Class: SECRET + AZ-ND (operator). Part of the Phase R authorization; it must complete before R-1 and after RT-P1-8, so that no workload identity can read the secret.

1. **Read.** `az containerapp job show … --query properties.template.containers[0].image` for `noetva-dev-eus2-db-bootstrap`. Captured, never echoed.
2. **Confirm the digest.** It must be a digest reference and must exist in `noetvadeveus2acr` (`acr manifest list-metadata`).
3. **Record.** Key Vault secret `azco-bootstrap-image-digest-dev` = the digest. This is OS, written by the human Secrets Officer. CDD-096 §10.1 means no workload identity can read it.
4. **Lock.** `az acr repository update --image noetva/db-bootstrap@<digest> --write-enabled false --delete-enabled false`.
5. **Read back.** Lock flags `false/false`; the secret version timestamp.
6. **Check before R-4.** The job's current image == the Key Vault value == the locked manifest. Any mismatch is a STOP.

Rotation R-4 must reuse exactly this digest. Never rebuild the bootstrap image.

---

## 7. Further authorization closures

### 7.1 N-1 — "H-1" in CDD-097 renamed **R-97-8 disposition**

**Identifier.** CDD-095 H-1 is the satisfied registry decision. CDD-097 §7.4, §16 step 7 and §20 R-97-8 use "H-1 (start-direction binding of I1 paths)" for a different item that has no frozen option set. It is renamed **R-97-8 disposition**.

**Threat model.** An attacker or defect able to write the **ownership** table, i.e. any of:
- a compromised `main` deploy pipeline (`id-cicd`);
- a compromised `id-verify-exec`;
- a code defect;

forges an ownership row that revives a fenced I1 operation whose GitHub run is **still running** (Annex A E-7(d)).

**Affected paths:** I1 operation kinds only (START, STOP, BASELINE, DEPLOY, CONTAINMENT, RECONCILE). The revived stale run may issue its **next planned** non-destructive Azure call:
- PostgreSQL or app start/stop;
- the db-verify job start;
- for DEPLOY, an app or job update already in its plan.

I3 HIBERNATE/RESUME are closed by CDD-097 §7 protected fencing.

**What it cannot do** (authorization-layer guarantees, CDD-096 §9.2 and Annex A E-7):
- write the protected state row;
- advance the state machine;
- record or alter fingerprints, integrity, READY, attestation or reconciliation evidence;
- delete any resource;
- exceed its identity's RBAC.

**Impact:**
- **Availability and cost:** an unwanted start (at most PostgreSQL plus apps until the sweep, monitor or containment acts; ≈ $0.05/h, ESTIMATE) or an unwanted stop (session interruption).
- **Operational integrity:** a lifecycle row could disagree with Azure until the next observation. This is detected, because every transition re-observes Azure (CDD-096 §9.2). A data change made while running is detected at the next Start (F9 fingerprint).

**Detection and containment:**
- the restart monitor (FAILED_*/abandoned containment);
- the sweep;
- heartbeat and OUTCOME_UNKNOWN alerts;
- the activity log (caller identity per mutation);
- the F9 fingerprint;
- the budget forecast alert.

**Compensating controls:**
- workflow-bound OIDC on `main` (CDD-096 §7);
- GH-1 reviewer and branch policy;
- least-privilege RBAC (no Contributor);
- the ownership/state table split;
- ETag serialization;
- single-operator NonProd scope (H-7).

**Residual limitations:**
- requires a compromised ownership writer **and** a concurrently running stale run;
- not detected before the mutation is issued;
- Azure offers no fencing (CDD-095 §12.5).

| Option | Meaning | Consequence |
|---|---|---|
| **R-97-8-A (recommended)** | Accept the residual for I1 paths in **NonProd (Dev, Demo) only**, from V4 until the earliest of: (i) production use of AZCO lifecycle automation; (ii) OPS-ACTIVATE; (iii) 2027-06-30 | No source change; V4 not blocked. **Mandatory reassessment** at expiry. Production acceptance stays **blocked** until R-97-8-B/C (or equivalent protected fencing of I1 paths) is governed, implemented and verified. |
| R-97-8-B | Extend CDD-097 §7 protected fencing to the I1 Start direction before V4 | New source change under a new authorization; V4 delayed |
| R-97-8-C | Extend it to every I1 mutation | Larger change; same consequence as B |

**Acceptance record template.** It is completed **only** by explicit owner confirmation, never pre-filled as accepted:

```
R-97-8 DISPOSITION RECORD (CDD-097 E97-3 §7.1)
Option selected:            A | B | C
Scope:                      NonProd (dev, demo) I1 lifecycle paths only
Effective from:             <V4 gate record id / UTC date>
Expiry (earliest of):       production use | OPS-ACTIVATE | 2027-06-30
Threat model reviewed:      yes/no      Compensating controls verified at V4: yes/no (evidence refs)
Production acceptance:      BLOCKED pending governed protected fencing of I1 paths
Reassessment owner/date:    <owner> / <date>
Self-approval note (H-7):   single-operator NonProd; not independent review
Owner confirmation:         <name/role, UTC timestamp, explicit statement>
```

### 7.2 N-2/N-3 — RT-P1-4 credential and secret timing

- The temporary `id-cicd` probe credential is created **at RT-P1-4** (superseding "at RT-P1-5").
- Immediately after RT-2, the operator sets these `dev` masked secrets (values never in prompts or logs):
  - `NOETVA_LIFECYCLE_CLIENT_ID`;
  - `NOETVA_VERIFY_EXEC_CLIENT_ID`;
  - `NOETVA_PROBE_FOREIGN_CLIENT_ID` (Demo `id-cicd` client; a read of Demo metadata only).
- The operator also sets the repository variable `NOETVA_CICD_CLIENT_ID`. Its value is an OS client ID, so it is set by the operator.
- RT-P1-4 positive proof = the `id-cicd` probe login. Positive login of `id-lifecycle-dev`/`id-verify-exec-dev` is proven at first use (RT-7 Reconcile/Status). A failure there is the §7.5 STOP.

### 7.3 N-4 — RT-P1-10 Dev portion before V4

Permitted before Demo RT-P1-9 (subtractive):
1. Delete `github-dev` (name-based) and the temporary probe credential on `id-cicd`.
2. Dispatch the probe once more: its `id-cicd` login must **fail** (N14 post-removal).
3. List credentials (workflow-bound only).

Evidence feeds RT-P1-11 (Dev). The Demo portion stays with RT-P1-9/10 in the Demo track.

### 7.4 N-5 — P8 prerequisites (RT-6b, new GH step)

**Variables.** Before P8, the operator sets these `dev` variables from **live configuration**:
- `NOETVA_ACR_NAME`, `NOETVA_ACR_LOGIN_SERVER`;
- `NOETVA_BACKEND_ORIGIN` = **the current default backend FQDN**. The stable `api-dev` origin remains the single I2-RT rebuild (G-1).
- `NOETVA_OIDC_AUTHORITY`, `NOETVA_OIDC_CLIENT_ID`, `NOETVA_OIDC_REDIRECT_URI` (`https://app.noetva.ai/auth/callback`, verified registered in Entra, read-only), `NOETVA_OIDC_POST_LOGOUT_REDIRECT_URI`.

**P8 run.** `azure-deploy.yml` for an exact `main` SHA with passing CI, during a READY session. It:
- rebuilds backend and frontend;
- runs `migrate`;
- updates both apps.

**Migration scope (SOURCE):** the live migrate image is tagged `0e04140`, which carries migrations to `0046`. `main` adds:
- `0047` (new OQI uniqueness tables);
- `0048` (adds and **backfills** `case_id` on `oqi_remediation_authorizations`; refuses with no schema change if any case holds more than one APPROVED authorization);
- `0049` (two nullable columns).

**Transaction semantics (verified):**
- `backend/alembic/env.py` wraps `context.run_migrations()` in a single `context.begin_transaction()`, without `transaction_per_migration`, so all pending revisions run in **one** transaction.
- **Local proof, 2026-12-04** (disposable `postgres:17-alpine`; migrations at `main`):
  - upgrade to `0046`;
  - induce a failure in `0049` (a pre-existing column), then `alembic upgrade head` → exit 1;
  - result: version stays `0046`, none of `0047`'s five `oqi_uniqueness_*` tables exist, and `0048`'s `case_id` is absent;
  - a clean re-run reaches `0049`.

**App revisions on migration failure** (`azure-deploy.yml`, SOURCE):
- The `migrate` job exits non-zero unless the execution status is `Succeeded` ("halting before any application deployment").
- The `deploy` job `needs: [build-and-push, migrate, …]` has no `if: always()`, so it is skipped and no app revision changes.
- **Disclosed:** the migrate **job** definition is already updated to the new backend digest (`job_update` under ownership) before it runs. That is a job-definition change only, recorded in the ownership outcome. It is superseded by the next governed deploy.

**Preconditions and evidence:**
- an exact `main` SHA, with CI green for that SHA (the workflow's `verify-ci-passed` job);
- a PITR earliest-restore time inside retention, recorded before dispatch;
- RT-6b variables read back by name;
- backend, frontend and migrate digests before and after (OS);
- migrate execution name and status;
- app revision names before and after;
- `/health` 200 and unauthenticated 401 after.

**Mandatory STOP:**
- a `0048` refusal. **No business-data repair is authorized.**
- any migration failure. The environment stays READY on the old revisions; Stop under governance; investigate.

The data fingerprint is re-recorded by the Stop that ends the READY session (the legitimate chain).

### 7.5 N-6 — E1 deny-test propagation

After the RT-5a assignment:
- wait for policy effectiveness (≤ 30 min, DOC; observe the assignment's compliance/evaluation state);
- a PUT that succeeds **before** that window ends is re-run after it; the result after the window is authoritative;
- the non-compliant probe job, if created, is deleted before RT-5b.

### 7.6 N-7 — Alert noise between RT-2 and RT-6

The missing-heartbeat alert (13 h window) is expected to fire after RT-2 and resolve after RT-6's first heartbeat. This firing is **not** V4 alert evidence; the V4 alert test is V-4.

### 7.7 N-8 — Operator evidence store

OS evidence (RT-P1-0 snapshot, digests, assignment listings) is held in operator-controlled encrypted storage outside the repository and logs. Single values that later automation must compare (U-2 bootstrap digest) go to Key Vault (§6). No new storage data role is granted to any human.

### 7.8 N-10 — Budget (H-14)

The operator updates the existing subscription budget `Noetva-NonProd-Monthly-Budget`:
1. read it;
2. change only `amount` 50 → 65;
3. keep notifications and thresholds;
4. PUT (CP class);
5. read back.

A budget is a **notification threshold, not a spending cap**. Azure does not stop resources when it is exceeded.

### 7.9 N-11 — RT-1 scope (D-6, option (i))

RT-1 is executed **exactly as frozen** (CDD-095 §18; CDD-096 §17 precondition). It covers **GitHub environment protection only** for `dev` **and** `demo`:
- a main-only deployment-branch policy;
- `can_admins_bypass=false`;
- a required reviewer.

Masked ID secrets and the schedule disablement are `dev` (and repository-level) actions.

**No** Demo Azure, DNS, database, deployment, credential or variable change is part of RT-1. This item is a clarification; it supersedes nothing.

### 7.12 Repository-wide OIDC subject template impact (RT-P1-3)

- **Scope.** The template changes the `sub` claim of **every** job requesting an OIDC token in this repository. Today those are the 12 `azure-*` workflows (SOURCE). After E97-3 source, they also include the two probe workflows.
- **Current consumers.**
  - `id-cicd` dev and demo hold only name-based credentials, which already do not match the immutable default subject (CDD-096 E-03/E-05; INF).
  - No other federated credential exists (OBS).
  - No workflow currently completes an Azure login (sweep and monitor skip; E-06).
  - **Impact today: none.**
- **After RT-P1-3.**
  - Only credentials with the exact §7.1 subject match: workflow-bound, per environment and per workflow file.
  - Demo, staging and production have no matching credential, so they fail closed.
  - Any future reusable-workflow job carries the **reusable** file's `job_workflow_ref` (CDD-096 §7.1).
- **Sigstore / `actions/attest`.** The Fulcio certificate identity derives from workflow claims, not from the customized `sub`. That is **UNPROVEN** here, which is why ACP runs after RT-P1-3 (§4).
- **Rollback.** `PUT …/oidc/customization/sub` with `use_default=true` restores the immutable default subject. Workflow-bound credentials then stop matching (fail closed).

### 7.10 N-12 — Unexpected database sessions (default STOP)

If db-verify reports `otherSessionsCount > 0`:
1. The operation refuses (FAILED_BASELINE, or Stop refuses the checkpoint) and **STOPs**.
2. The operator reads `otherSessionUsers` from the evidence blob (names only; no new database query).
3. The operator compares them with documented Azure-internal accounts (DOC) and the activity log.
4. A platform account may be allowlisted **only** by a governed source change to `verify_spec_v1.json` `platformSessionUserAllowlist` (exact names; CR-001; CI). That change alters the spec digest, which means a governed fingerprint reconciliation per CDD-095 F-02.
5. **Never** terminate sessions, pattern-match, or ignore.
6. An unknown non-platform user means a security investigation.

### 7.11 N-13 — Image build provenance

Verify and verify-role images are built:
- from a clean checkout of the reviewed `main` commit;
- with `--platform linux/amd64`;
- recording commit, base digest, resolved package versions (including the transitive `cryptography`) and the resulting digest.

---

## 8. DORMANT observation contract (N-9)

**Frozen:**
- CDD-095 §18 RT-7 "≥ 8 days DORMANT";
- §21 V4 "≥ 8 consecutive days DORMANT incl. one real auto-restart detected and re-stopped by the monitor";
- H-2;
- L-15.

**Made exact:**
1. **Clock start:** the `DORMANT` transition time of the **last** governed Stop before V4, recorded only after PostgreSQL is observed `Stopped`. That Stop must follow every Start-bearing V4 activity (RT-7, Phase R, P8, V-2, V-3, V-4, V-7). The current manually stopped period (unadopted; no lifecycle row) **does not count**.
2. **Required state:**
   - lifecycle `DORMANT`;
   - ownership released and `condition=CLEAR`;
   - no unresolved intent;
   - PostgreSQL `Stopped`;
   - apps `Stopped`;
   - monitor and sweep schedules enabled;
   - heartbeats flowing.
3. **Operator, daily** (H-2 continues until V4 certifies the monitor):
   - a read-only `state` check;
   - Status workflow;
   - heartbeat recency.

   No manual start or stop: the environment is adopted, so Part 45a is retired.
4. **Expected platform event:** Azure restarts PostgreSQL about 7 days after the stop (DOC). The monitor (every 6 h, best effort) re-stops under CONTAINMENT ownership on the first sighting within 12 h of `dbAutoRestartRiskAt`. The lifecycle state remains `DORMANT`.
5. **Evidence timestamps:**
   - the DORMANT transition;
   - PostgreSQL stop (activity log);
   - platform start (activity log);
   - the monitor run that detected it;
   - the re-stop operation (caller `id-lifecycle-dev`);
   - heartbeat `ACTION_TAKEN`;
   - the end of the window (≥ start + 8 × 24 h).
6. **Outcome classes (exhaustive):**

| Class | Trigger | Consequence |
|---|---|---|
| **Pass** | ≥ 8 × 24 h elapsed in the required state **and** one platform restart detected and re-stopped by the monitor inside the window, with the evidence of item 5 | Item 22 satisfied |
| **Extension (additional auto-restart cycle)** | 8 days elapsed with the state intact, but **no** platform restart has yet occurred or been detected (a platform-timing variance) | The window **continues without reset** until a restart occurs and the monitor re-stops it. Pass is then evaluated at that point. No other change. |
| **Failed observation (complete reset)** | Any transition out of DORMANT (Start, Baseline, Hibernate, a FAILED_*); any OUTCOME_UNKNOWN; any unresolved intent; any manual PostgreSQL or app action; any heartbeat gap > 13 h; schedules disabled; a monitor run failing to post | The window is void. A new window starts only at the next governed DORMANT transition that satisfies item 2. Earlier days never count. |
| **Operator safety intervention** | A restarted server **not re-stopped by the monitor within 24 h** of the platform start; the operator stops it under H-2 | The monitor-containment proof has **failed**: V4 item 22 = **FAIL** for this attempt. The cause is diagnosed (a fix may need a governed change). Then a complete new window is required. **Never** counted as monitor evidence. |
| **Terminal V4 failure** | The monitor mutates outside CONTAINMENT ownership, stops anything during a valid active operation, or touches Demo; an integrity failure; any §13.7 control found broken during the window | **V4 STOP.** No retry without a governed finding disposition. |

   The V-4 deliberate heartbeat gap must be completed **before** the clock starts.
7. **V4 dependency:** V4 acceptance item 22 (`NOETVA-AZCO-V4-Readiness-Plan` §5). Missing or failed means V4 STOP.

---

## 9. Implementation authorization matrix (source PR; separate from this governance PR)

| # | Path | Action | Purpose |
|---|---|---|---|
| 1 | `infra/azure/db-verify-role/Dockerfile` | CREATE | §3 image |
| 2 | `infra/azure/db-verify-role/run_verify_role.sh` | CREATE | §3 entrypoint |
| 3 | `infra/azure/db-verify-role/docker_verify_role_proof.sh` | CREATE | Local Docker proof (§11) |
| 4 | `infra/azure/modules/container-apps-job-verify-role.bicep` | CREATE | §3 job |
| 5 | `infra/azure/verify-role-deploy.bicep` | CREATE | §3 identity, 3 grants, job (RG scope) |
| 6 | `.github/workflows/azure-attestation-capability-probe.yml` | CREATE | §4 |
| 7 | `.github/workflows/azure-lifecycle-v4-probe.yml` | CREATE | §5 |
| 8 | `infra/azure/lifecycle/v4_probe.py` | CREATE | §5 logic and verdicts |
| 9 | `infra/azure/lifecycle/test_v4_probe.py` | CREATE | V0 tests |
| 10 | `infra/azure/validation/lifecycle_static_checks.py` | MODIFY (append-only E97-3 section) | §11 rules and mutants |
| 11 | `infra/azure/validation/cicd_authorization_checks.py` | MODIFY (append-only) | `id-cicd` never names `verify-role`; probe workflows never log in as `id-cicd` |
| 12 | `infra/azure/README.md` | MODIFY | runbook bullets |
| 13 | `docs/deployment/azure/NOETVA-AZURE-ZERO-TO-DEPLOYMENT-GUIDE.md` | MODIFY | Part 37a (RT-P1-4 timing, RT-P1-10 Dev), Part 39 (RT-4 vehicle), Part 45 (DORMANT contract), new Part 45d (V4 probes) |

**Shared files with I2/I3:**
- `lifecycle_static_checks.py` and `cicd_authorization_checks.py`: separate, append-only E97-3 sections;
- README and guide: different Parts.

Rebase order: the E97-3 source merges before I3. I3 (#265) rebases and re-verifies, per the CDD-097 §16 rebase rule. No E97-1/E97-2 rule is modified.

**Governance PR (this erratum):** this file plus `architecture/INDEX.md` links (CDD-097 row; "amended by E97-3" on the CDD-095 and CDD-096 rows). No release-manifest regeneration (CDD-095 LG-4 precedent).

## 10. Prohibited changes

- Any I1/I2/I3 file not listed, including `az_lifecycle_ops.sh`, controller, CLI, existing workflows and `db-bootstrap/**`.
- `003_create_verify_role.sql` content.
- `verify_spec_v1.json` (except under §7.10 with its own authorization).
- Any role definition or assignment for existing identities.
- `cicd-authorization*.bicep`, `lifecycle-main.bicep`, identity modules.
- Any Bicep-declared federated credential.
- `frontend/**`, `backend/**`, `docs/product/**`.
- CDD-095/096/097 text.
- PostgreSQL network settings.
- Any general-purpose SQL or shell execution path.

## 11. Adversarial verification (source phase; all mandatory; each with a disposable mutant)

**VRX (Docker, disposable PostgreSQL with `001` roles):**
- applies only `003`;
- **atomicity:** an induced failure at a later statement (`noetva_migrate` absent) leaves no role or grant under `--single-transaction` (and the proof shows that plain mode would leave partial state);
- **interruption:** backend termination before COMMIT leaves no role or grant (harness-only trailing `pg_sleep` in the same transaction; never in the image);
- idempotent second run;
- SQL-digest mismatch refusal;
- argument refusal;
- missing-secret refusal;
- post-check matches;
- injected extra grant makes the post-check FAIL;
- no secret or DSN in logs (output scan).

**VRX static:**
- Dockerfile copies only the two files;
- base pinned;
- entrypoint fixed;
- `--single-transaction` and `ON_ERROR_STOP=1` present;
- server-side timeouts present;
- the SQL SHA-256 constant equals §3.2 and equals the file on the reviewed commit;
- job has no command/args/init/volumes;
- exact env and secret set;
- identity rights exact;
- digest-only image parameter;
- not referenced by any routine workflow, Hibernate or Resume.

**ACP static:**
- dispatch-only, `main`-only, exact permissions, exact action SHA;
- all seven cases (ACP-1…7) present and none skippable;
- the manifest predicate type is never used to attest in the probe, and is used only by `azure-lifecycle-hibernate.yml`;
- no upload, no Azure login.

**ACP SHIM:** a fake `gh` that accepts everything must make the probe FAIL (no vacuous PASS).

**V4P static and V0:**
- every write targets a reserved absent name (proven by a prior GET) or the S4 probe entity;
- **well-formed** bodies only, exactly as §5.1 (S1a `{"location":"eastus2"}`; S2 `{}`);
- structured codes only (E-1);
- no delete;
- no listing of table entities by lifecycle code;
- `confirm` required;
- no identifiers printed;
- verdict classifier implements §5.2 exactly: every cell, including 2xx, 400, 404, 405, 412, policy/firewall codes, 5xx and timeout;
- temporary-credential names and subjects match §5;
- no role-assignment or permission change anywhere in the probe path.

**Regression floors:** CDD-097 §13 floors and the I1/CDD-096 suites unchanged. `make verify-architecture`. CR-001, five-hat, drift check. CI 6/6.

## 12. Sequencing (pre-V4 critical path)

1. Governance PR E97-3 (review, CR-001, merge).
2. Source PR E97-3 (§9; VM; merge).
3. *(In parallel with 2, after 1)* Phase A+B runtime (RT-1 as frozen per §7.9; RT-P1-0…8 with §7.2 timing).
4. G4P #263: fresh verification on `main`, CR-001, merge.
5. Phase C: RT-3, RT-4 (VRX §3, then cleanup), RT-5 (§7.5), RT-6, RT-7.
6. Phase R: U-2 per §6, then R-1…R-9 under CDD-097 §9.4 (§6).
7. RT-6b (§7.4), then P8 in a READY session.
8. V-2 (V4P), V-3, V-4, V-5, V-7 (ACP), RT-P1-10 Dev portion (§7.3).
9. Final governed Stop, then **the DORMANT window ≥ 8 days** (§8).
10. V4 acceptance (owner R-97-8 disposition recorded). Then the I2 merge approval, I2-RT-DEV and V4-I2.

Each runtime step requires its own explicit operational authorization.

## 13. Supersession records

| Document § | Superseded statement | Replacement |
|---|---|---|
| CDD-095 §18 RT-4 | "PostgreSQL start under ownership; create noetva_verify" (no vehicle) | Part 45a manual start/stop (unadopted), plus VRX (§3) |
| CDD-095 §18 RT-6 | "lifecycle vars" | plus RT-6b deploy variables before P8 (§7.4) |
| CDD-095 §21 V4 | V4 items without vehicles | V4P (§5), ACP (§4), DORMANT contract (§8) |
| CDD-096 §7.3 | temporary probe credential "created at RT-P1-5" | created at RT-P1-4 (§7.2) |
| CDD-096 §17 | RT-P1-10 after RT-P1-9 | Dev portion permitted before V4 (§7.3) |
| CDD-097 §7.4, §16 step 7, §20 R-97-8 | "H-1 (start-direction binding …)" | "R-97-8 disposition" (§7.1) |
| CDD-097 §9.4 R-5 | "verify per DR-BOOTSTRAP-001 §8" (rotation prompt) | §6 inline evidence; CDD-097 §9.4 self-sufficient |
| CDD-097 §12.1 | runtime proof "on a non-sensitive test subject" (no vehicle) | ACP (§4) |

Nothing else is superseded.

## 14. CR-001, five-hat review and architecture drift

- **Gate A — PASS (draft).** Infrastructure governance only. Supersession is by registered record. The modular monolith is unchanged. No business artifact. No new standing authority: VRX is disposable; V4P credentials are temporary; ACP has no Azure.
- **Gate B — PASS (draft).** Every vehicle has exact files, static rules, adversarial tests and mutants. DOC, SOURCE and UNPROVEN are separated.
- **Gate C — not applicable.** No business semantics. P8 data effects are disclosed (§7.4).

| Hat | Review |
|---|---|
| Architect | Smallest vehicles that make frozen gates executable. Bootstrap/rotation/retirement contracts untouched. |
| Security | No public PostgreSQL. No arbitrary SQL. Secrets stay in Key Vault references. Probes hit only reserved absent names or inert probe rows. Distinct attestation predicate prevents substitution. |
| Operations | Every runtime use is separately authorized, with what-if gates, containment and cleanup evidence. The DORMANT clock is defined. |
| Product | No user-visible change. P8 deploys current `main` to Dev, with its migrations disclosed. |
| Quality | Fail-closed verdicts; no vacuous PASS (fake-`gh` shim); floors preserved. |

**Architecture drift:** none to the business architecture. The release manifest is not regenerated.

## 15. Status

**v1.0, submitted as a governance-only PR, not merged.**
- **Merge** requires CR-001, CI 6/6 and explicit owner approval.
- **The source PR** (§9, exactly 13 paths) follows only after the governance merge and a separate implementation authorization.
- **R-97-8** must be decided by the owner before V4 (§7.1 template).
