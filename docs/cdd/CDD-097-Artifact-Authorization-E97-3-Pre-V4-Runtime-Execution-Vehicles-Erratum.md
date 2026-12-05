# CDD-097 — Artifact Authorization Erratum E97-3: Pre-V4 Runtime Execution Vehicles and Authorization Closure

**Version:** 0.9

**Status:** **DRAFT. NOT SUBMITTED.** Prepared under "NOETVA — AZCO Pre-V4 Architectural Gap Closure and Operational Authorization Finalization", 2026-12-04, for owner review. It has no authority until it is approved, submitted, CR-001-reviewed and merged.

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
| PR #263 (G4P) | OPEN `65bba2d2c82842d67c609f90e6384f6d28ee1271`; base `48a312a`, 9 commits behind `main`; merges cleanly with `main`, #260 and #265; CI 6/6 on the old base |
| Dev (OBS) | Unadopted. No lifecycle plane. `id-cicd` holds Contributor. Key Vault grants are vault-scope. PostgreSQL and apps Stopped (PostgreSQL since 2026-12-02T07:05Z). |

## 2. Findings closed by this erratum

| ID | Finding | Section |
|---|---|---|
| GAP-1 | No execution vehicle for RT-4 (`003_create_verify_role.sql` inside the private network) | §3 |
| GAP-2 | V4 attestation-capability test has no vehicle on `main` (circular with I3) | §4 |
| GAP-3 | No vehicle for the V4 runtime negatives (real 412; foreign-scope write refusal; DCR attribution override) | §5 |
| GAP-4 | Phase R cites DR-BOOTSTRAP-001, which exists only on unmerged #260 | §6 |
| N-1 | CDD-097 "H-1 (start-direction binding of I1 paths)" collides with CDD-095 H-1 (registry decision) and has no frozen option set | §7.1 |
| N-2 | CDD-096 §7.3 creates the temporary probe credential "at RT-P1-5", but RT-P1-4 needs it (guide Part 37a creates it at RT-P1-4) | §7.2 |
| N-3 | RT-P1-4 "per identity" positive login is impossible before RT-6 secrets; N14 needs the lifecycle client-ID secrets | §7.2 |
| N-4 | RT-P1-10 follows RT-P1-9 (Demo), but V4 (Dev) needs RT-P1-11 evidence | §7.3 |
| N-5 | P8 needs `dev` deploy variables that no RT step authorizes; migration scope and data effect unstated | §7.4 |
| N-6 | RT-5a: Azure Policy assignment propagation delay can produce a false E1 FAIL | §7.5 |
| N-7 | The RT-2 missing-heartbeat alert fires while Dev is unconfigured (RT-2 → RT-6) | §7.6 |
| N-8 | "Protected storage" for operator-held OS evidence (U-2 digest, RT-P1-0 snapshot) is undefined; the operator has no lifecycle-storage data role | §7.7 |
| N-9 | DORMANT observation: clock start, interruptions and H-2 interplay are undefined | §8 |
| N-10 | Budget change mechanism (H-14) | §7.8 |
| N-11 | RT-1 `demo` scope (D-6) | §7.9 |
| N-12 | Unexpected database sessions (§13.4 platform allowlist empty) | §7.10 |
| N-13 | Local image builds on non-amd64 workstations; build provenance | §7.11 |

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

**Entrypoint** `run_verify_role.sh`:
1. `set -euo pipefail` and `set +x`.
2. Refuse if any argument is passed.
3. Assert `sha256(003_create_verify_role.sql)` equals the constant `VERIFY_ROLE_SQL_SHA256` baked at build from the reviewed `main` blob. On mismatch, refuse.
4. Read the admin password and the verify DSN **only** from the two environment variables populated by Key Vault references. Extract the verify password from the DSN with the Python standard library (`urllib.parse`).
5. Run **exactly** `psql -v ON_ERROR_STOP=1 -v verify_password=… -f 003_create_verify_role.sql` against the fixed host, database `ctec` and user `noetva_pg_admin`, with `PGSSLMODE=require`.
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

**Containment:**
- **Failure before SQL** (digest/args/secret refusal): no database change. Fix the cause and re-run.
- **SQL failure:** `ON_ERROR_STOP` aborts. `003` is idempotent, so a re-run converges.
- **Unexpected post-check:** STOP; `DROP ROLE noetva_verify` only under the same DB authorization.
- In every case PostgreSQL is stopped at the end.

**Cleanup and retirement (mandatory, same authorization):**
- Delete the job.
- Delete the identity (its role assignments are removed by name first).
- Evidence by listing: none of the three remains.
- The image stays ACR-locked as audit evidence.
- **Re-creation** requires a new DB authorization (e.g., DR of `noetva_verify`).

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

**Credentials:** temporary, operator-created federated credentials `gh-dev-azure-lifecycle-v4-probe` on `id-lifecycle-dev` and `id-verify-exec-dev`.
- Subject: the §7.1 format for this workflow file.
- **Never in Bicep.**
- Removed after V4 acceptance; removal is evidenced by listing.

**No new role, permission or data action is granted to any identity.**

| ID | Requirement | Identity | Target | Request | Expected | Max side effect if wrongly authorized | Containment / cleanup |
|---|---|---|---|---|---|---|---|
| S1a | Foreign-scope write refused (ARM) | `id-lifecycle-dev` | `rg-noetva-demo/…/containerApps/noetva-demo-eus2-cdd096-probe`, first proven absent (404) or unreadable (403) | PUT with an **unparseable** body | `AuthorizationFailed` | none: an unparseable body cannot create. A 400 means FAIL-suspect, so **STOP**. | — |
| S1b | Foreign-scope write refused (data plane) | `id-lifecycle-dev` | table `noetvalifecycledemo` (absent in a Dev-only plane), key `cdd096-probe` | insert (create-only) | `AuthorizationPermissionMismatch`; `TableNotFound` gives INCOMPLETE, closed by S1c | none (table absent) | — |
| S1c | Effective-RBAC diff | operator listing | `id-lifecycle-dev`, `--all --include-inherited --include-groups` | evaluator | no scope containing `rg-noetva-demo`, `noetvalifecycledemo`, `*-demo` or `dcr-noetva-heartbeat-demo` | — | — |
| S2 | Foreign-scope write refused | `id-verify-exec-dev` | `rg-noetva-demo/…/jobs/noetva-demo-eus2-cdd096-probe-job` (absent, proven) | `start` | `AuthorizationFailed`; a 404 means FAIL-suspect, so **STOP** | none (job absent) | — + S2 listing as S1c |
| S3 | DCR attribution override | `id-lifecycle-dev` (existing Dev DCR publisher right) | `dcr-noetva-heartbeat-dev` | one record with `Environment="demo"`, `Outcome="PROBE"`, `RunId` | stored row has `Environment == "dev"`, by an operator KQL query on `RunId` | one inert log row. `PROBE` satisfies neither alert query. | retention expiry |
| S4 | Real 412 | `id-lifecycle-dev` (existing ownership-table writer) | `noetvaownershipdev`, entity PK `cdd096-probe`, RK `etag-412` | insert (create-only; on 409, read) → read ETag `E0` → replace with `E0` (2xx, new ETag) → replace with `E0` again | HTTP 412 `UpdateConditionNotSatisfied` | one inert row. No AZCO identity has delete (CDD-095 §10.2); lifecycle code accesses only keys `ownership`/`state` (static rule). | permanent inert row, recorded |

**STOP:**
- any 2xx, or any unexpected non-structured response, on S1a/S1b/S2;
- an S3 row stored as `demo`;
- S4 returns anything but 412.

Each STOP triggers investigation by the E-3(b) listing, and **V4 STOP**.

---

## 6. GAP-4 — Rotation authority independent of unmerged I2

**PR #263 (G4P)** does **not** contain DR-BOOTSTRAP-001. It provides only `docker_recovery_proof.sh` and a README section (CDD-097 §15.3). Merging it does not resolve GAP-4. It introduces no new prerequisite and no circularity:
- it is local Docker only;
- it is recommended before Phase R and required before retirement (U-8(a));
- it must be re-verified fresh against current `main` before merge (CDD-097 §16 rebase rule; CI ran on `48a312a`).

**Correction (architecture-only):**
- **Phase R (Dev) is governed by CDD-097 §9.3/§9.4 alone.** References to DR-BOOTSTRAP-001 in rotation prompts are informational.
- **R-5 evidence** is defined here:
  - execution terminal status `Succeeded`;
  - exactly the `run_db_bootstrap.sh` line `[run_db_bootstrap] roles and grants applied (no secret values were printed above)`;
  - no other log content read.
- DR-BOOTSTRAP-001 becomes governing only when merged with I2, for DR triggers T-1…T-4 and the retirement precondition U-1.
- I2 therefore stays behind V4 and rotation no longer depends on it. **No circular dependency remains.**

**U-2 (bootstrap digest record and lock):**
- The operator records the live bootstrap digest as Key Vault secret `azco-bootstrap-image-digest-dev` (OS; written by the human Secrets Officer; readable by no workload identity under CDD-096 §10.1).
- The operator locks it with `az acr repository update … --write-enabled false --delete-enabled false` and reads back.
- Class: SECRET + AZ-ND (operator); part of the Phase R authorization, before R-1.

---

## 7. Further authorization closures

### 7.1 N-1 — "H-1" in CDD-097 renamed **R-97-8 disposition**

CDD-095 H-1 is the satisfied registry decision. CDD-097 §7.4, §16 step 7 and §20 R-97-8 use "H-1" for the **I1 forged-revival residual** (Annex A E-7(d)): a compromised ownership writer could revive a still-running stale I1 run, letting it issue its next planned **non-destructive** start or stop. It cannot:
- advance state;
- alter trust, integrity, READY or evidence;
- delete anything.

F9 detects data change at the next Start. CDD-097 §7 closes this for I3 paths only.

| Option | Meaning | Consequence |
|---|---|---|
| **R-97-8-A (recommended)** | Accept the residual for I1 paths through V4…V8 in NonProd, recorded at V4 with this rationale. Re-decide before any production use. | No source change; V4 unblocked |
| R-97-8-B | Extend I3 §7 protected fencing to the I1 Start direction before V4 | New source change (controller/ops/start workflow) under a new authorization; V4 delayed |
| R-97-8-C | Extend it to every I1 mutation | Larger change; same consequence as B |

The owner decides. This erratum only defines the options.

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

All pending revisions run in **one** transaction (`backend/alembic/env.py`). A failure rolls back atomically, the deploy job never updates the apps, and the previous images keep running.

**Preconditions:**
- a PITR restore point inside retention, recorded;
- the 0048 refusal is a **STOP** (data repair needs separate governed authorization);
- the new digests are recorded (OS).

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

### 7.9 N-11 — RT-1 scope

RT-1 applies to `dev` only. The `demo` GH-1 settings move to the Demo track, before RT-P1-9.

**Rationale:** after RT-P1-3, Demo identities hold only name-based credentials that cannot match the emitted subject (CDD-096 E-05), so no Demo token exchange exists to protect.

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
6. **Interruptions:**
   - **These reset the clock:** any transition out of DORMANT (Start, Baseline, Hibernate or a FAILED_*), any OUTCOME_UNKNOWN, any manual PostgreSQL or app action, or a heartbeat gap > 13 h.
   - **Operator stop of a restarted server.** If the monitor has not re-stopped a restarted server within 24 h, the operator stops it under H-2. The window then fails item "re-stopped by the monitor". It may continue only until the next auto-restart, so ≥ 15 days in total.
   - The V-4 deliberate heartbeat gap must be completed **before** the clock starts.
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
- job has no command/args/init/volumes;
- exact env and secret set;
- identity rights exact;
- digest-only image parameter;
- not referenced by any routine workflow, Hibernate or Resume.

**ACP static:**
- dispatch-only, `main`-only, exact permissions, exact action SHA;
- all six cases present and none skippable;
- no upload, no Azure login.

**ACP SHIM:** a fake `gh` that accepts everything must make the probe FAIL (no vacuous PASS).

**V4P static and V0:**
- every write targets a reserved absent name or the S4 probe entity;
- unparseable bodies;
- structured codes only (E-1);
- no delete;
- no listing of table entities by lifecycle code;
- `confirm` required;
- no identifiers printed;
- verdict classifier matrix (2xx, 400, 404, `AuthorizationFailed`, `AuthorizationPermissionMismatch`, timeout).

**Regression floors:** CDD-097 §13 floors and the I1/CDD-096 suites unchanged. `make verify-architecture`. CR-001, five-hat, drift check. CI 6/6.

## 12. Sequencing (pre-V4 critical path)

1. Governance PR E97-3 (review, CR-001, merge).
2. Source PR E97-3 (§9; VM; merge).
3. *(In parallel with 1–2)* Phase A+B runtime (RT-1 Dev-only per §7.9; RT-P1-0…8, with §7.2 timing).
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
| CDD-095 §18 RT-1 | "`dev`/`demo` main-only branch policy …" at RT-1 | `dev` at RT-1; `demo` in the Demo track before RT-P1-9 (§7.9) |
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

**DRAFT v0.9.**
- Not submitted.
- Owner review required for §3 (option b), §5, §7.1 (R-97-8 option), §7.4 (P8 scope), §7.9 and §8.
- After approval: finalize v1.0, then the governance-only PR (no merge without explicit approval), then the source PR per §9.
