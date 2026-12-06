# Noetva Azure Production Architecture — Deployment Foundation

This directory implements (as reviewable, non-deployed code) the architecture frozen in `NOETVA-AZURE-PRODUCTION-ARCHITECTURE-D0`, extended by `NOETVA-AZURE-COST-LIFECYCLE-G-R2`/`I-R2` with a governed, cost-aware start/stop lifecycle for DEV/STAGING/DEMO. **Nothing in this directory has been deployed.** No Azure resource exists as a result of any phase to date. See the I0-R1 and I-R2 final reports for the complete audit trail.

## Operator runbook (CDD-095 AZCO-I1)

**Status: SOURCE-PROVEN only.** Lifecycle automation becomes RUNTIME-PROVEN for an environment only after its separately authorized I1-RT steps and the V4 gate. Until then, operate PostgreSQL by hand using the interim procedure (deployment guide Part 45, H-2).

Everything below is a GitHub Actions "Run workflow" click. Only `dev` and `demo` are selectable (H-10); staging and production are structurally excluded.

| I want to... | Workflow | Inputs |
|---|---|---|
| See facts / adopt a manually stopped environment / record its first fingerprint / resolve an unknown outcome / release an abandoned ownership on a steady environment | `Reconcile Noetva Environment` | `action` = report / adopt-dormant / baseline / reconcile-mutation / release-abandoned, plus the exact `confirm` string |
| Start | `Start Noetva Environment` | `environment` (ends awaiting attestation; prints `operationId`) |
| Declare READY after a real browser login | `Attest Noetva Environment Authentication` | `operation_id`, `ttl_hours`, `confirm=ATTEST-AUTH-<env>-<operationId>` |
| Stop (or recover an interrupted Stop) | `Stop Noetva Environment` | `environment`; for recovery also `recover_interrupted=true`, `confirm=RECOVER-STOP-<env>` |
| Extend / Hold / Status | `Extend…` / `Hold…` / `Check… Status` | as prompted |

**Guarantees enforced in source:**
- Every Azure change runs under per-environment **ownership** with a write-ahead intent. Any failed, timed-out or interrupted change is an unknown outcome and blocks everything until reconciled from kind-specific evidence. Nothing is re-issued.
- Expired ownership is taken over only with proof that the previous run completed and settled.
- Start refuses unless the read-only **db-verify** content fingerprint equals the last trusted one.
- A mismatch is kept as an unresolved integrity failure. No Stop, retry, recovery, containment, adoption or baseline can turn it into trust, but Stop still shuts the environment down safely. Resolving it needs a separately authorized governed reconciliation (guide Part 39a).
- The restart monitor (every 6 h) posts a per-environment heartbeat and contains abandoned Start/Baseline or failed operations. It never stops a READY/IN_USE environment, and never contains an abandoned Stop.
- Environments not yet adopted use the interim manual procedure in the deployment guide, Part 45a. It is retired at adoption.
- **CI/CD least privilege (CDD-096):** no Contributor anywhere. `id-cicd` has resource-scoped rights only on the backend/frontend apps, the migrate job (Demo: start-only on golden restore) and push on its registry. It can never touch the verification job, other identities, Key Vault, PostgreSQL or role assignments.
- Every GitHub login is bound to the immutable repository subject and the exact workflow file on `main`.
- The protected **state** table is written only by `id-lifecycle-<env>`; CI/CD and the verification executor use the separate **ownership** table. Guide Part 37a.
- The nightly sweep calls Stop for expired environments.

**Layout of the AZCO-I1 additions:**
- `lifecycle/`: `lifecycle_controller.py` (state graph, pure decisions), `ownership.py` (fencing protocol), `lifecycle_cli.py`, `az_lifecycle_ops.sh` (the only `az` surface), tests, `recreation_schema.json` (I2 schema only).
- `db-verify/`: read-only verification image, script, frozen spec, unit tests, and `docker_verify_proof.sh` (V3, local Docker only).
- `db-bootstrap/003_create_verify_role.sql`: SELECT-only role. **Creating it in Azure is a separate DB authorization.**
- `lifecycle-main.bicep` (control plane, Dev-only default), `db-verify-deploy.bicep` (RT-5b), `modules/verify-job-policy.bicep` (RT-5a), `modules/lifecycle-heartbeat.bicep`, `modules/{lifecycle-identity,verify-exec-identity,dbverify-identity,lifecycle-state-storage}.bicep`.

**AZCO-I2 additions (SOURCE; never deployed by I2):**
- `app-tier-resume.bicep`: RG-scoped recreation of the ephemeral application tier only (managed environment, backend, frontend, migrate, Demo golden-restore). It has no persistent resource, no admin parameter, no role assignment and no federated credential; one digest per workload; the stable domains are fixed (G-1). Contract: guide Part 27.1R. The I2 section of `validation/lifecycle_static_checks.py` evaluates it offline with `bicep snapshot` and rejects adversarial mutations.
- `docs/deployment/azure/DR-BOOTSTRAP-001.md`: separately authorized recovery of the database roles and grants. The lifecycle never runs bootstrap. The bootstrap jobs stay until G-4 approval and the prerequisites listed in that document are closed.

**AZCO-I3 additions (SOURCE; never deployed by I3) — deep hibernation and governed Resume (CDD-097 + errata E97-1, E97-2):**

| I want to... | Workflow | Inputs |
|---|---|---|
| Hibernate a DORMANT environment (deletes only the ephemeral tier) | `Hibernate Noetva Environment` | `action=begin`; after the DNS gate `action=delete`, `operation_id`, `confirm=HIBERNATE-<env>-g<generation>` |
| Pass the DNS checkpoints (detach before deletion, attach before binding) | `DNS Gate Noetva Environment` | `mode=detach\|attach`, `operation_id` |
| Resume a HIBERNATED environment (operator-gated, never unattended) | `Resume Noetva Environment` | `action=begin`; then `continue-access` (`confirm=CONTINUE-RESUME-<env>-g<generation>`, `probe_run_id`); then `bind`; READY only through `Attest…` |
| Abort / abandon / reconcile an interrupted I3 mutation | `Hibernate…` / `Resume…` | `action=abort\|abandon\|reconcile-mutation` with the exact `confirm` |
| Set or clear the Demo fundraising window (H-13) | `Hibernate Noetva Environment` | `action=fundraising-window`, `fundraising_until` (empty clears), `confirm=FUNDRAISING-demo` |

**Guarantees enforced in source (I3):**
- Exactly seven new mutation functions (E97-1 §4), each first refusing unless it runs under the I3 guard inside `mutate_with_ownership`; every I3 mutation is a three-step guarded unit (LIFECYCLE protected intent, the mutation under its login, LIFECYCLE clear) fenced by the protected `protectedFenceToken`. A default-deny classifier, structural checks and 38 permanent adversarial mutants keep it that way (`validation/lifecycle_static_checks.py`, I3 section).
- Nothing is deleted before E-1…E-13 hold: a capture-once manifest, independent read-back, GitHub artifact attestation (no unsigned fallback), locked digests, the DNS drain and the explicit confirm. The bootstrap job is never a target; Hibernate refuses while it exists.
- **E-10 permanent inventory (E97-2 §4):** a 24-row evidence contract — existence for every PERMANENT resource of `rg-noetva-<env>`, the named configuration and access fields, never database contents (the F9 fingerprint) — captured into the manifest as digests only and recomputed at Resume entry before anything is deployed. Missing, unreadable, incomplete, unclassified, throttled or changed evidence refuses.
- **Key Vault:** secret *metadata* only (`id`, `enabled`, `updated`) through the ARM control plane; a response carrying a value refuses with `E10-KV-VALUE-PRESENT` and is never printed or stored. No Key Vault data action exists in any AZCO role.
- **PostgreSQL configuration (P-7):** `require_secure_transport = on` and `azure.extensions = pgcrypto` are verified at `RESUME_VERIFYING`, after PostgreSQL is Ready and before db-verify; db-verify cannot start without that record, and apps start only after this Resume's data verification passed.
- `lc_json` is a restricted tree-walking evaluator (E97-2 G-3): no `eval`, `exec` or `compile` path.

**Inventory read permissions for `id-lifecycle-<env>` (E97-2 §4.2; granted live only at a separately authorized I3-RT):**

| ID | Operation | Exact scope |
|---|---|---|
| P-1 | `Microsoft.Resources/subscriptions/resourceGroups/resources/read` | `rg-noetva-<env>` (lifecycle operator role) |
| P-2 | `Microsoft.Network/virtualNetworks/subnets/read` | the `snet-postgres` subnet |
| P-3 | `Microsoft.Network/privateDnsZones/virtualNetworkLinks/read` | the `…-pg-dns-link` link (fallback, only on an ARM rejection at I3-RT: its zone) |
| P-4 | `Microsoft.KeyVault/vaults/secrets/read` | the environment Key Vault |
| P-5 | `Microsoft.Consumption/budgets/read` | `rg-noetva-<env>` (lifecycle operator role) |
| P-6 | `Microsoft.Authorization/policyAssignments/read` | `rg-noetva-<env>` (lifecycle operator role) |
| P-7 | `Microsoft.DBforPostgreSQL/flexibleServers/configurations/read` | the environment PostgreSQL server |

**I3-RT / V5 verification of these permissions (positive and negative, non-destructive; never in a source phase):**
1. Positive: run `Resume…` `action=begin` up to its E-10 step only in an authorized V5 run, or the equivalent read commands under the LIFECYCLE login; every P-row read succeeds and the captured row count equals the expected set.
2. Negative, by inspection only: `az rest --method get --url "https://management.azure.com<scope>/providers/Microsoft.Authorization/permissions?api-version=2022-04-01"` as `id-lifecycle-<env>` at each P-scope, plus an effective-RBAC diff. Required: no `dataActions` at the vault (no `getSecret/action`, no `readMetadata/action`), no write/delete/`*/action` beyond the frozen I1 start/stop actions, no scope beyond the table above.
3. Never demonstrate a denial with a destructive call or a data-plane secret call. Documentation, Bicep builds, static checks and shim runs are **not** evidence of live authorization.

**Operator evidence outside `rg-noetva-<env>` (E97-2 §4.7; procedural, not equivalent to automated verification):** at V5 and at every Resume access-restoration checkpoint, before applying any assignment, the environment Owner records one normalized JSON document (sorted keys, no whitespace) of `az group show` for `NetworkWatcherRG`, `rg-noetva-identity-<env>` and `rg-noetva-lifecycle`, `az resource list` and `az role assignment list --all` restricted to those groups, and `az policy definition show` for the H-12 definition, with its SHA-256, the `operationId`, generation and correlation ID. Any difference from the V5 baseline: do not restore access; the Resume then fails at its deadline with containment. Identifiers never go into GitHub.

**Layout of the AZCO-I3 additions:** `lifecycle/{manifest.py, hibernation_targets.py, manifest_schema.json, status_schema_v1.json, test_manifest.py, test_hibernation_targets.py, test_hibernation_protocol.py}`; `.github/workflows/azure-lifecycle-{hibernate,resume,dns-gate}.yml`; `modules/{hibernation-identity,manifest-storage,lifecycle-inventory-access}.bicep`. Operator runbook: guide Parts 45b-45c.

**Verification (local only):**
```bash
python3 -m pytest -p no:cacheprovider infra/azure/lifecycle infra/azure/db-verify   # V0 (+ V2 interleavings)
python3 infra/azure/validation/lifecycle_static_checks.py                          # V1 static + V2 shim + I2 + I3 (C-1..C-10, mutants)
python3 infra/azure/validation/cicd_authorization_checks.py                        # CDD-096 static (+ I3 append-only rules)
infra/azure/db-verify/docker_verify_proof.sh                                       # V3 (Docker; disposable)
```

## Status legend used throughout this document

- **IMPLEMENTED AS CODE** — a real, compiled, validated file exists in this directory.
- **CONFIGURED BUT NOT DEPLOYED** — the Bicep/parameter file fully specifies the resource; `az deployment` has never been run against it.
- **REQUIRES AZURE EXECUTION** — can only be verified once a real Azure resource exists.
- **REQUIRES MANUAL FOUNDER/ADMIN INPUT** — a real-world value only a human can supply (see Manual Input Register below).
- **DEFERRED** — intentionally out of scope for this phase, with a stated reason.

## Layout

```
infra/azure/
  main.bicep                          -- subscription-scoped entry point (creates the RG)
  resources.bicep                     -- resource-group-scoped composition of everything
  modules/                            -- one file per resource concern
  environments/{dev,staging,prod,demo}/main.parameters.json
  db-bootstrap/                       -- PostgreSQL role/grant SQL, adversarially tested locally
  validation/                         -- static + connector-security checks, runnable with no Azure dependency
  scripts/                            -- operator wrapper scripts (never print secret values)
.github/workflows/azure-deploy.yml    -- manual-only deployment workflow, OIDC federation, gated on CI
```

No competing/duplicate infrastructure tree was created — the repository's existing `deployment/` directory (Docker-only, `compose/`+`docker/` subfolders, both empty `.gitkeep` placeholders) and `scripts/`/`tools/` (governance/CDD tooling) were left untouched; this is a new, additive `infra/azure/` tree.

## D0 assumption re-verification (Section 7)

Every load-bearing D0 fact was re-read directly from this worktree's files before any code was written, not assumed from memory:

| Fact | Re-verified how | Result |
|---|---|---|
| Next.js standalone frontend | `frontend/next.config.ts` (`output: "standalone"`), `frontend/Dockerfile` | Confirmed |
| FastAPI/uvicorn backend, single process | `backend/docker-entrypoint.sh` final line | Confirmed |
| PostgreSQL 17 | `docker-compose.yml` `image: postgres:17-alpine` | Confirmed |
| No persistent application filesystem | grep for file writes in `backend/app` (excl. tests) | Confirmed, none found |
| Provider-neutral OIDC | `backend/app/core/config.py`, `backend/app/api/supplier_risk/authentication.py`, `frontend/lib/auth/config.ts` | Confirmed |
| DB composite-FK tenant isolation | migration `0038` read directly | Confirmed |
| Migration-at-startup entrypoint behavior | `backend/docker-entrypoint.sh` | Confirmed |
| DB pool defaults (5 / +10 overflow) | `backend/app/core/config.py` | Confirmed |
| Connector SSRF/metadata-address hardening | `backend/app/infrastructure/connectors/rest_connector.py` | Confirmed, and re-tested live (see AL) |
| Health endpoint is liveness-only | `backend/app/api/health/router.py` | Confirmed |

No material D0 assumption was found false. No STOP condition triggered at this gate.

## Runtime component inventory — production-safety classification of every seeder (Section P)

`docker-entrypoint.sh` runs exactly two seeders on every container start today: `OntologySeeder` and `BlueprintSeeder`. Both are classified **PRODUCTION REQUIRED**, evidence-based, not assumed:

| Seeder | Classification | Evidence |
|---|---|---|
| `OntologySeeder` (`ontology_seed.py`) | **PRODUCTION REQUIRED** | Seeds the canonical, tenant-independent governed vocabulary (EntityType/RelationshipType/InstitutionalConcept) every tenant needs to function at all. Deterministic (`uuid5`), idempotent by its own docstring. |
| `BlueprintSeeder` (`blueprint_seed.py`) | **PRODUCTION REQUIRED** | Seeds the canonical Supply Chain Blueprint, references only the already-governed ontology, fails explicitly rather than silently skipping on a missing reference. Deterministic, idempotent. |
| `demo_oqi_seeder.py` | **DEMO DATA — NOT SAFE FOR PRODUCTION** | Its own docstring: *"Never invoked by normal production bootstrap... Refuses to seed any tenant other than the labeled demo tenant."* Not called by `docker-entrypoint.sh`; CI invokes it as a separate, explicit step. |
| `demo_ontology_copilot_seeder.py`, `demo_field_value_evidence_seeder.py`, `demo_gate_f_seeder.py`, `demo_semantic_mapping_seeder.py`, `demo_entity_resolution_seeder.py` | **DEMO DATA — NOT SAFE FOR PRODUCTION** | Named and precedent-referenced identically to `demo_oqi_seeder.py` (its docstring explicitly says it follows `demo_gate_f_seeder.py`'s exact precedent). |

**Consequence for the migration Job** (`modules/container-apps-job-migration.bicep`): its command runs `alembic upgrade head` + `OntologySeeder` + `BlueprintSeeder` only — an exact, truncated reproduction of `docker-entrypoint.sh`'s own first two phases. No `demo_*` seeder is ever wired into any environment's automatic migration path, including DEMO's own environment (which the operator would seed manually and deliberately, matching every `demo_*` seeder's own designed invocation model).

## Full 46-migration safety review (Section R) — empirically verified, not just read

Every migration was reviewed; risk patterns (`DROP`, `RENAME`, `alter_column`, `add_column` with `nullable=False`, raw `op.execute`, `create_index`) were triaged across all 46 files and the flagged ones read in full. Beyond static review, **all 46 migrations were actually run, twice, against a real local PostgreSQL 17 container** — once to prove the chain applies cleanly at all, and a second time connected as the exact `noetva_migrate` role this architecture defines, to prove that role has sufficient (and only sufficient) privilege for the entire chain. Both runs produced exactly 126 tables (matching the product's own CI expectation) and left `alembic_version` at `0046_oqi5_remediation_tenancy`.

**Classification: ROLLING COMPATIBLE for the deployment scenario these 46 migrations will actually face** — replay, in full, against a fresh/empty Azure Flexible Server database during initial provisioning. No `DROP`/`RENAME` was found outside of a migration's own `downgrade()` cleanup path; every `add_column(..., nullable=False)` uses the safe `server_default`-then-drop, or data-driven fail-closed backfill (see `0011`, `0012`), or a constant fallback default (`0030`) pattern — never a bare NOT NULL against a populated table. `0037`'s `VARCHAR(8)`→`VARCHAR(16)` widen is a metadata-only operation in PostgreSQL (no rewrite). The tenant-isolation FK migrations (`0038`, `0041`–`0044`, `0046`) use single-phase `ADD CONSTRAINT` (not `NOT VALID`+`VALIDATE`) — harmless against the empty tables these 46 migrations will actually run against at initial deployment, but **flagged as forward-looking discipline for any future migration (0047+)** that adds a similar constraint to an already-populated production table: use `NOT VALID` + a separate `VALIDATE CONSTRAINT` to avoid a blocking table-level lock at scale.

### Real defect found and fixed: `pgcrypto` extension

Running the chain as `noetva_migrate` (a plain, non-superuser login) failed on migration `0001` with `permission denied to create extension "pgcrypto"` — `gen_random_uuid()`, used as the default for nearly every UUID primary key, requires it. This is now handled as a narrow, disclosed, one-time exception (see `db-bootstrap/001_create_roles_and_grants.sql` and `modules/postgresql.bicep`'s `azure.extensions` allow-list configuration, independently confirmed against current Microsoft documentation) — the ADMIN authority creates the extension once per environment; `noetva_migrate` and `noetva_app` never need or receive that privilege.

## Database role bootstrap — adversarially verified locally (Section 21/N)

`db-bootstrap/001_create_roles_and_grants.sql` was tested against a real PostgreSQL 17 container, iterated until correct:

- An initial draft used `:'app_password'` psql-variable substitution inside a `DO $do$...$do$` block — **failed** (`syntax error at or near ":"`), because psql's variable substitution does not reach inside dollar-quoted text. Fixed by creating the role with no password inside the `DO` block and setting the real password via a plain top-level `ALTER ROLE`, outside any dollar-quoting.
- Re-run twice consecutively with no error — confirmed idempotent.
- `db-bootstrap/002_validate_role_privileges.sql` was run for real as `noetva_app` against the fully-migrated 126-table schema: `CREATE TABLE` → **permission denied for schema public**; `ALTER`/`DROP` on an existing table → **must be owner of table** (both correctly rejected); a real `SELECT` → succeeds. A live-INSERT probe of the tenant-isolation FK was replaced with a `pg_constraint` catalog check (a live INSERT would have failed for an unrelated, non-tenant FK on an unseeded database, which would have looked like a false failure) — confirmed all 4 sampled composite tenant-qualified FKs exist with the correct `(tenant_id, entity_id)` column pairs.
- Confirmed empirically, not just by design: `noetva_app` automatically receives `SELECT`/`INSERT`/`UPDATE`/`DELETE` on every table `noetva_migrate` creates, with zero manual re-grant step, via `ALTER DEFAULT PRIVILEGES`.

## Bootstrap recovery proof (CDD-097 §9.5, G4P) — local Docker only

**Status: DOCKER-PROVEN only.** `db-bootstrap/docker_recovery_proof.sh` runs the real, unmodified bootstrap image (this directory's `db-bootstrap/Dockerfile` → `scripts/run_db_bootstrap.sh` → `001`) against a disposable `postgres:17-alpine` with TLS on, on a temporary Docker network. It never touches Azure, Key Vault, a real credential or a real database. Every password is random, kept in `0600` files in a `0700` temp directory, and never printed. Everything named `azco-g4p-*` is removed at the end.

```bash
infra/azure/db-bootstrap/docker_recovery_proof.sh   # prints DOCKER RECOVERY PROOF: PASS (n/n) or FAIL with the failing cases
```

| Case | What it proves |
|---|---|
| G4P(1) | Fresh run succeeds; `noetva_app` / `noetva_migrate` have the declared attributes; `002_validate_role_privileges.sql` passes as `noetva_app` over TLS |
| G4P(2) | A second identical run gives a byte-identical snapshot of role attributes, table/usage grants, database/schema/relation/default ACLs and the object list |
| G4P(3) | The per-table content hash (ordered, all columns) of the real migration head plus seeders is unchanged after **every** run, failed or not |
| G4P(4) | `noetva_verify` (`003`) attributes and grants are unchanged |
| G4P(R) | A dropped `noetva_app` and revoked `noetva_migrate` grants are restored by one run |
| G4P(5a) | The bootstrap container is killed while blocked mid-script; a re-run with the same values converges |
| G4P(5b) | An induced statement failure (lock timeout mid-script) stops the run; a re-run with the same values converges |
| G4P(6) | A wrong app value breaks `noetva_app` login and the synthetic application DSN; a re-run with the correct value restores both; data and privileges unchanged |
| G4P(N) | Missing input, a non-admin authority and a wrong admin value are each refused and change nothing |
| G4P(W) | With the application role broken, `noetva_verify` still logs in and the real db-verify image returns PASS with the trusted fingerprints (the §9.3 recovery window has no circular dependency) |
| G4P(7) | No test password, DSN or row value appears in any captured output |
| G4P(8) | Containers, network, images and temp directory removed; no `azco` container remains |

**What it does not prove (RUNTIME-UNPROVEN):**
- **Admin semantics.** Locally the admin is a PostgreSQL superuser; the Flexible Server administrator is not. On stock PostgreSQL 17, a non-superuser `CREATEROLE` admin gets only `ADMIN` (not `INHERIT`/`SET`) on roles it creates (`createrole_self_grant` empty), and `001` then fails at `ALTER DEFAULT PRIVILEGES FOR ROLE noetva_migrate` and, on a populated database, at `GRANT … ON ALL TABLES` (tables owned by `noetva_migrate`). Azure's first Dev bootstrap succeeded on an empty database, so Azure's admin differs from that stock case, but a re-run on a **populated** Azure database (rotation R-5, DR) has never been observed. Before rotation, confirm the admin's effective membership in `noetva_migrate` (a separately authorized read-only DB check).
- Key Vault delivery, the Container Apps job, VNet connectivity, the `azure.extensions` allow-list and Flexible Server TLS.

**Server-log exposure (observation).** PostgreSQL logs the text of a failed statement (`log_min_error_statement = error`). `001` passes passwords as literals in `ALTER ROLE … WITH PASSWORD`, so a **failed** `ALTER ROLE` writes the password to the server log. The proof shows this for the refused non-admin run and reports it as an observation; client-side outputs stay clean. In Azure, treat any value used in a failed bootstrap run as exposed, and rotate it.

A PASS on the reviewed `main` commit is required before any G-4 retirement authorization, and is recommended before credential rotation (CDD-097 §9.5, §9.6).

## Entra External ID — tenant_id claim mechanism (Section 27, hard gate)

Independently verified against current Microsoft documentation (`custom-extension-tokenissuancestart-configuration`, external-tenant tab present and current): a **custom authentication extension** on the **`TokenIssuanceStart`** event, attached to the **resource (API) application registration** — not merely the client/SPA app — **can** inject a custom claim (mapped to any `JwtClaimType` name, including exactly `tenant_id`) into the **access token** the backend actually validates. This is real, current, and applies to external tenants. **Not a STOP.**

**Newly disclosed prerequisite, not hidden:** the mechanism requires a real, callable HTTPS endpoint (Microsoft's own guide backs it with an Azure Function) that computes and returns the tenant_id value for the authenticating user at token-issuance time — this endpoint, and the underlying question of *where the user→tenant mapping itself is sourced from* (today there is exactly one hardcoded demo tenant; no real multi-customer user-to-tenant directory exists yet), is genuinely new infrastructure this R1 phase does **not** build. It is out of this phase's authorized artifact ledger (Section E) and must be scoped as its own small, explicit piece of work before the first non-demo Entra-authenticated tenant can be onboarded. This is disclosed here precisely so it is never silently assumed solved.

## Frontend build-time OIDC vs. immutable-digest promotion (Section 28/W) — resolved, no application change

`frontend/Dockerfile` bakes `NEXT_PUBLIC_OIDC_*` into the compiled JS bundle via Docker build `ARG`s (re-confirmed directly against the file). Since `redirect_uri` (and often `client_id`) necessarily differs by environment hostname, **the same frontend image cannot be byte-for-byte promoted across DEV→STAGING→PROD**, directly conflicting with a naive reading of "promote the same digest everywhere."

**Resolution (Option A from D0's three choices — no code change):** the **backend** image (whose OIDC config is entirely runtime/env-var driven, confirmed in `config.py`) is still built once and promoted as the same digest across environments, exactly as D0 intended. The **frontend** is instead built once **per environment**, from the identical git commit SHA, each build producing its own immutable, digest-pinned, git-SHA-traceable image (see `.github/workflows/azure-deploy.yml`'s `build-and-push` job: the frontend image tag includes `-${{ inputs.environment }}`). This is a build-pipeline/promotion-model refinement only — zero lines of frontend or backend source were touched to reach this resolution.

## Manual Input Register (Section 52) — required before any real Azure execution

| Item | Why it can't be invented here |
|---|---|
| Azure subscription ID | No Azure session is authenticated in this phase (`az account show` → not logged in, confirmed) |
| Real Azure AD/Entra tenant ID | Founder-controlled, doesn't exist in this repository |
| Real Entra External ID (CIAM) tenant, its custom domain, and the `TokenIssuanceStart` custom-extension backing Function | Requires the founder to provision a real Entra External ID tenant and decide the user→tenant sourcing design (see above) |
| Production domain name(s) for `app.<domain>`/`api.<domain>` | D0/I0-R1 explicitly must not invent a production domain |
| `alertEmail` (on-call recipient) | Not in this repository |
| `postgresAdminPassword`, `NOETVA_PG_APP_PASSWORD`, `NOETVA_PG_MIGRATE_PASSWORD` | Must be generated and stored in Key Vault by an operator, never committed |
| GitHub Environment protection rules (required reviewers) for `dev`/`staging`/`production`/`demo` | A GitHub repository setting; this phase does not mutate GitHub settings (Section 41 also applies: GitHub secret scanning is currently **disabled** on this repo per the GitHub API, and enabling it is the same category of out-of-scope GitHub-setting mutation) |
| `NOETVA_CICD_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`, `NOETVA_ACR_*`, `NOETVA_OIDC_*` GitHub Actions variables | Populated only after the identities/registry actually exist |
| Desired Azure region, if overriding the frozen default (`eastus2`) | Only the founder can supply real customer-geography requirements |
| `NOETVA_LIFECYCLE_CLIENT_ID`, `NOETVA_LIFECYCLE_STORAGE_ACCOUNT` GitHub Actions variables (I-R2) | Populated only after `lifecycle-main.bicep` is deployed and its outputs are known |
| Budget `monthlyAmount` + `contactEmail` for `modules/budget.bicep`, per environment (I-R2 Section 28) | No real Azure pricing evidence exists yet; the module has no default and refuses to compile a fabricated number |
| `NOETVA_PG_ADMIN_PASSWORD` GitHub secret used by lifecycle workflows' DB-session-safety check (I-R2 Section 24) | Same admin credential class as R1's `postgresAdminPassword` — generated and stored by an operator, never committed |
| **Deployment order** (I-R2 Section 9/11): `lifecycle-main.bicep` must be deployed AFTER `main.bicep` has already created `rg-noetva-dev`/`rg-noetva-staging`/`rg-noetva-demo` | Its role assignments target those resource groups by name via cross-scope modules, which requires the target to already exist — disclosed explicitly in `lifecycle-main.bicep`'s own parameter description, not hidden |
| **Lifecycle identity federation** (Noetva R4-DRG D2 / R4-I): `lifecycle-main.bicep`'s `githubEnvironmentNames` parameter (default `['dev', 'staging', 'demo']`) drives one federated credential per name under the single shared `id-lifecycle` identity — deploy it once with this default; do not override it to a single shared name (e.g. `'lifecycle'`), which would produce a federated-credential subject that matches none of the real lifecycle workflows' GitHub Environment contexts | Corrects a root-caused defect: the identity previously received exactly one credential, scoped to a GitHub Environment no workflow actually runs under, so `azure/login@v2` could never have succeeded for any real lifecycle workflow run |

## Known residual risks (disclosed, not hidden)

1. ~~Alert metric names/dimensions in `modules/monitoring-alerts-only.bicep` were not independently re-verified against a real deployed resource.~~ **RESOLVED (CDD-069).** The real AZURE-DEV-APPLICATION-TIER-R7-EXECUTION deployment independently proved `storage_percent`/`active_connections` (PostgreSQL) correct (both alerts deployed successfully), and proved `JobExecutionCount`/`executionStatus` (the original migration-Job alert) wrong — `Microsoft.App/jobs` exposes no such metric, and Azure rejected it with `BadRequest`. CDD-069 (`docs/cdd/CDD-069-Azure-DEV-Migration-Job-Monitoring-Correction.md`) queried the real deployed resource's own metric definitions and corrected the migration-Job alert to the real metric `Executions` with dimension `state` (value `Failed`), independently corroborated against Microsoft's published `JobExecutionRunningState` REST API enum. Bicep's compiler still does not validate metric-name strings — this item is closed by real-Azure evidence, not by Bicep tooling.
2. `/health` remains liveness-only (no DB check), matching today's Docker behavior exactly (Noetva D0 Section K/BR) — used for the backend Container App's liveness and startup probes. A DB-aware `/ready` endpoint is explicitly **NOT IMPLEMENTED** here — that would be an application code change, outside this phase's authorization, and is not silently added.
3. ~~The Key Vault secret-reference `name` was reused as the literal container environment-variable name, and the shared Container App module hardcoded the backend's `/health` path for every consumer.~~ **RESOLVED (CDD-070).** Real Azure execution proved both defects: the migration Job's first real trigger failed connecting to `localhost` (traced to Alembic's own static `alembic.ini` fallback firing because `CTEC_DATABASE_URL` was never actually set — the container only ever received the literal, un-prefixed `ctec-database-url`), and the frontend Container App never left `Activating` because its probe targeted a `/health` route that only ever existed on the backend. `modules/container-app.bicep` and `modules/container-apps-job-migration.bicep` now render each secret's container environment-variable name from an explicit, separately-declared `envName` field (never derived from the Key Vault/Container-Apps secret name algorithmically — `container-apps-job-db-bootstrap.bicep`'s own pre-existing `NOETVA_PG_*` naming already proved this explicit pattern necessary and correct). `container-app.bicep`'s `healthProbePath` is now a required parameter with no default; the frontend has its own truthful, dependency-free route at `frontend/app/health/route.ts`, and the backend continues using its own unchanged `/health`. See `docs/cdd/CDD-070-Azure-DEV-Runtime-Contract-Correction.md` for full evidence.
4. ~~The two live Azure Key Vault PostgreSQL DSNs (`ctec-database-url`, `ctec-migration-database-url`) used a bare `postgresql://` scheme.~~ **RESOLVED (CDD-071).** A real migration execution reached `ModuleNotFoundError: No module named 'psycopg2'` — SQLAlchemy resolves a bare `postgresql://` scheme to the legacy `psycopg2` dialect, but this project depends only on `psycopg[binary]>=3.2,<4` (`backend/pyproject.toml`) and references `psycopg2` nowhere. Every other DSN producer in this repository (`docker-compose.yml`, `.github/workflows/ci.yml`, `backend/alembic.ini`, and this very deployment guide's own Part 17 command) already used the correct, driver-qualified `postgresql+psycopg://` scheme — only the two live secret *values* deviated, introduced when they were manually populated during an earlier real-Azure bootstrap phase, not a defect in any documented procedure. Corrected via a pure scheme-prefix replacement on the existing Key Vault values (username/password/host/port/database/query untouched). See `docs/cdd/CDD-071-Azure-DEV-PostgreSQL-DSN-Driver-Correction.md` for full evidence.
5. ~~The frontend's OIDC scope-request string used bare backend-capability scope names (e.g. `oqi:read`) with no resource-URI qualification.~~ **RESOLVED (CDD-074).** The first real Microsoft Entra External ID login attempt failed with `AADSTS650053` — Entra's own sign-in logs showed `resourceId: 00000003-0000-0000-c000-000000000000` (Microsoft Graph), confirming unqualified custom-API scopes default to Graph on the v2.0 endpoint (Microsoft Learn, "Scopes and permissions in the Microsoft identity platform"). Local Keycloak needs no such qualification and was unaffected. `frontend/lib/auth/config.ts` now qualifies each of the ten backend capability scopes with the new, optional, non-secret `NEXT_PUBLIC_OIDC_API_RESOURCE_URI` build value when set (Azure/Entra builds), leaving them bare when unset (local/CI) — a single canonical scope-name list is preserved either way. The backend's own authorization code was independently traced and confirmed to already expect bare scope values in the token's `scp` claim regardless of how the scope was requested, so no backend change was required. See `docs/cdd/CDD-074-Azure-Entra-OIDC-Fully-Qualified-Resource-Scope-Correction.md` for full evidence.
6. The Entra `tenant_id` custom-claims-provider backing Function and the underlying user→tenant sourcing design (above) are real, disclosed prerequisites, not solved by this phase.
7. ACR "immutable tags" are achieved procedurally (git-SHA tagging discipline + content-addressed digests), not via a separate ARM policy resource — no such declarative property was found/verified to exist, and one was not fabricated (see `modules/acr.bicep`'s comment history).
8. **Lifecycle state persistence (Noetva R4-DRG D1 / R4-I).** `lifecycle_table_write`/`lifecycle_table_insert` were previously defined but never invoked by any workflow — every lifecycle state transition (Start/Stop/Extend/Hold, and the restart-monitor's bounded-recheck memory) is now durably persisted through the governed `lifecycle_apply_transition`/`lifecycle_persist_metadata` wrappers, proven end-to-end against a fake Azure Table Storage backend (`validation/lifecycle_static_checks.py`'s orchestration checks) with no real Azure dependency. `lifecycle_table_read`'s exact distinction between a genuinely-missing row (safe, expected on first-ever Start) and every other read failure (fail closed) relies on Azure's documented `ResourceNotFound` error signal — the exact error text this fallback matches against has not yet been reconfirmed against a live Storage Table; do so at first real Azure execution, per Section 32's local-vs-Azure-runtime distinction.
