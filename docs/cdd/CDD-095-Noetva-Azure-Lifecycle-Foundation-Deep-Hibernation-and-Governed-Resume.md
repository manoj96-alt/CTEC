# CDD-095 — Noetva Azure Lifecycle Foundation, Deep Hibernation and Governed Resume

Version: 1.0 FROZEN
Status: FROZEN (governance only; this document directly authorizes no implementation and no runtime action — every phase requires its own explicit authorization, §18)
Implementation state: NOT STARTED
Program phases: `NOETVA-AZCO-DR` (discovery) → `NOETVA-AZCO-G` (R0) → `NOETVA-AZCO-G-R1` → `NOETVA-AZCO-G-FINAL` (amendments F-01…F-07, this freeze)

**Publication note:** following the CDD-087 precedent, architecture freeze and Artifact Authorization are combined in this single document. No companion file is authorized.

**Evidence labels:**
- **SOURCE**: read from repository source.
- **RUNTIME**: read-only Azure or GitHub query.
- **COST-ACTUAL**: Azure Cost Management ActualCost.
- **CLI-SOURCE**: installed Azure CLI 2.84.0 package source.
- **ESTIMATE**: arithmetic or assumption.
- **UNPROVEN**: must be proven at a named runtime gate. No UNPROVEN control in this document is represented as proven.

---

## 1. Authoritative baseline and lineage

| Item | Value |
|---|---|
| `origin/main` at freeze | `a0711c22a5a36dd91b41e8ace8b94436605a7e58`, revalidated by `git fetch` at freeze time |
| Identifier revalidation | No `CDD-095`+ file on `origin/main` (highest CDD-094). None on any remote-tracking branch. No PR title referencing CDD-095+. |
| Architecture registry | `architecture/INDEX.md`. Baseline v1.11 manifest SHA-256 `ffa555af…41ea7ddd` verified; `make verify-architecture` passed at freeze. |
| Review authority | `docs/review/CR-001.md`, AGENTS.md playbook, CDS-001 |

```
CDD-067…CDD-076 (Azure DEV corrections)
 └─ CDD-077 Azure Deployment Closure — §19 deferred "R14 GitHub OIDC/lifecycle full wiring … requires its own governance"
     └─ CDD-087 Azure Golden Demo Parity — §23 DNS/TLS manual; §25 relies on the nightly sweep as safety net
         └─ CDD-090 Governed Authority Binding — Azure Golden Demo Deployment
             └─ CDD-095 (this document)
Unregistered precedent absorbed as evidence (not authority): lifecycle phases D0/R1/R2/R3 (commit cfe417f) and R4 (PR #197).
```

**Lineage decisions:**
- **LG-1.** The unregistered lifecycle phases are precedent only. From this freeze onward, lifecycle behaviour not restated here is non-authoritative.
- **LG-2.** This document amends CDD-087 §25, because its safety-net claim is false at runtime: 84/84 sweep runs and 84/84 monitor runs failed at login. It also amends CDD-087 §23, replacing manual one-time DNS with the governed DNS contract (§15). CDD-087 itself is not edited.
- **LG-3.** This document closes CDD-077 §19 (R14) through AZCO-I1.
- **LG-4.** It is registered as a work order in `architecture/INDEX.md` (H-1). The release manifest is not regenerated: a work-order row is not a released architecture artifact, and the registry states that "CDD gate state is distinct from architecture-artifact lifecycle status". Historical registry normalization (CDD-035…094 unregistered; registry version labels inconsistent) is out of scope and must be handled separately.

---

## 2. Mission and business objective

The goal is to reduce idle NonProd Azure cost by:
- making the existing lifecycle automation real and fail-closed (AZCO-I1); and
- adding Deep Hibernation, which deletes and recreates only the ephemeral Container Apps tier and environment (AZCO-I3).

Application functionality, data, security, identity, custom domains and investor-demo readiness must all be preserved. The existing lifecycle framework is extended. No competing framework is created. No OQI or business functionality changes.

| Figure (USD/month, 720 h) | Value | Label |
|---|---|---|
| November 2026 actual | 86.04 | COST-ACTUAL |
| PostgreSQL B1MS compute (2 servers, 24 h/day; never stopped before 2026-12-02 ~07:05 UTC) | 24.48 | COST-ACTUAL |
| Container Apps managed networking: Standard LB 2×18.00 + Standard PIP 2×3.60 (`ME_*` RGs) | 43.20 | COST-ACTUAL |
| Retained baseline: ACR 10.00 + PostgreSQL storage 7.36 + private DNS 0.96 + KV 0.03 | 18.35 | COST-ACTUAL components |

Revised steady-state estimates are in §22.

---

## 3. Governance decisions G-1 … G-8

| ID | Decision (final) | Rejected alternatives |
|---|---|---|
| **G-1 Stable backend origin** | Dev: `app.noetva.ai` (frontend) and `api-dev.noetva.ai` (backend). Demo: `demo.noetva.ai` and `api-demo.noetva.ai`. `api.noetva.ai` is **reserved** for production; no AZCO artifact creates it. In AZCO-I2, **one** frontend rebuild per environment with `NEXT_PUBLIC_CTEC_API_ORIGIN=https://api-<env>.noetva.ai` (build arguments only; no `frontend/` or `backend/` file change). Every Resume reuses recorded digests. | Same-origin proxy (product code change); rebuild per Resume (breaks the immutable-digest rule); pinning the default domain (impossible) |
| **G-2 Cloudflare** | **Manual-gated only** (H-6). No API token, no Global API Key, no automated DNS mutation. Workflows publish required records and verify against Cloudflare authoritative nameservers. Blast-radius analysis for any future automation: a zone-wide `DNS:Edit` token can alter MX, SPF/DKIM/DMARC, apex/www, CAA and ACME TXT. That is full-domain compromise, and per-record restriction is not assumed available. | Token automation (blast radius not accepted); NS delegation to Azure DNS (CNAME-at-apex restriction, cost) |
| **G-3 Identity isolation** | Separate **per-environment** identities: `id-lifecycle-<env>` (non-destructive, H-17), `id-verify-exec-<env>`, `id-dbverify-<env>`, and in I3 `id-hibernation-<env>`. No Dev identity holds any Demo scope, and vice versa. No production authority anywhere. | Shared lifecycle identity (fails B-02); extending the lifecycle role with deletes (fails A-02) |
| **G-4 Database bootstrap** | `…-db-bootstrap` is excluded from Resume and never recreated automatically. **Its deletion is blocked** until `DR-BOOTSTRAP-001` (documented recovery procedure; Key Vault secret *names* only) is delivered in I2 and approved by a human. Inline password values are never captured, persisted or printed. Rotation or remediation needs separate authorization. | Recreate on Resume; capture configuration into the manifest |
| **G-5 Private DB verification** | A dedicated VNet-integrated, read-only verification job with a dedicated identity and dedicated database role (§13). A separate executor may start **only** that job. Bootstrap, migration and golden-restore execution are prohibited during Start and Resume. | Reusing migrate/restore/bootstrap jobs; runner-side DB access (impossible: PostgreSQL is private) |
| **G-6 Lifecycle states** | Distinct Hibernate and Resume state families. DORMANT and HIBERNATED are distinct. No shared intermediate states between Start and Resume (§11). | Reusing STARTING_*/VERIFYING on the Resume path |
| **G-7 DNS safety** | Application CNAMEs are removed during hibernation (NXDOMAIN, H-5). `asuid.*` TXT records are protected. TTL-aware detach-before-delete and attach-after-create (§15). | Keeping a dangling CNAME; a holding page (deferred) |
| **G-8 CORS / Entra** | After V6 on the respective environment, under separate **ENTRA** authorization: remove stale default-FQDN CORS origins and Entra SPA redirect entries (list-preserving read-back); re-run the CDD-076 negative suite. No change to issuer, audience, scope claim, tenant claim or tenant-isolation semantics. | Changing them during Resume |

---

## 4. Owner decision register H-1 … H-17 (final)

| ID | Final decision | Binding consequence |
|---|---|---|
| H-1 | Register after identifier revalidation. No manifest regeneration unless the contract requires it. STOP on verification failure. | §1 LG-4 |
| H-2 | Operator-managed PostgreSQL checks and manual stops until **each environment's** monitor is certified (Dev at V4; Demo at V4-DEMO) | Runbook §25 item 10 |
| H-3 | Operator-attested authenticated browser verification for Dev and Demo. No stored human or synthetic password. Automation requires separate authorization. | `*_AWAITING_AUTH_ATTESTATION` states; `azure-lifecycle-attest.yml` |
| H-4 | Key Vault-backed dedicated read-only verification credentials | §13 |
| H-5 | NXDOMAIN while hibernated; no holding page | §15 |
| H-6 | Manual Cloudflare only | G-2 |
| H-7 | Single-operator NonProd governance accepted. **Self-approval is not independent review.** Enforceable controls required: main-only deployment branch policy, `can_admins_bypass: false`, required reviewer. | GH class (§18); recorded on every gate |
| H-8 | Defer repository OIDC `sub` customization | — |
| H-9 | Retire alert-suppression toggling. No new availability alerts in I1. Preserve PostgreSQL alerts. | L-18 closure; the live suppression rule remains deployed and disabled, never deleted |
| H-10 | Staging configuration preserved; excluded from AZCO authority and execution | `LIFECYCLE_MANAGED_ENVIRONMENTS={dev,demo}` |
| H-11 | `id-cicd` Contributor recorded as a security risk requiring separately governed remediation. **Escalated by F-04** to prerequisite **P-1** (§13.6). | §13.6, §23 |
| H-12 | Azure Policy protection for the verification job (aliases verified; runtime proof mandatory) | §13.5 |
| H-13 | Demo DORMANT (not HIBERNATED) during fundraising windows. ≥ 2 h planning lead time for Resume from HIBERNATED. | Runbook; Demo hibernate precondition |
| H-14 | NonProd budget $65 after I1, $25 after I3 operational activation; actual and forecast alerts; notifications, not caps | CP class |
| H-15 | Keep the Log Analytics destination; `workspaces/sharedKeys/action` at workspace scope for `id-hibernation-<env>` only (I3) | §10 |
| H-16 | Immutability **locked and verified before routine operational activation** (CP-LOCK) | §18 sequence |
| H-17 | **APPROVED:** separate Dev and Demo lifecycle identities, mandatory | §10 |
| R-17 / B-06 | **Mandatory STOP at V4** if the required policy and execution-security controls cannot be proven. No degraded fallback. | §13.7, §21 |

---

## 5. Amendments A-01 … A-12 (disposition)

| ID | Disposition | Section |
|---|---|---|
| A-01 Protected, versioned manifests, read-back, SHA-256, capture-once, replacement protection | Accepted | §14 |
| A-02 Separate Dev/Demo destructive identities | Accepted | §10 |
| A-03 Dedicated verification-job execution authority | Accepted | §13 |
| A-04 Bounded cost exposure and governed recovery for failed or interrupted operations | Accepted, as operating expectations, not guaranteed bounds | §12, §15, §22 |
| A-05 Safe reconciliation of manual state with absent rows | Accepted | §11.5 |
| A-06 GitHub capability verification | Accepted. Public repo. Single collaborator (H-7). Protection rule behaviour is UNPROVEN until V4. | §18 |
| A-07 Exact resource IDs, subscription and RG checks | Accepted | §10.5 |
| A-08 DNS dangling protection | Accepted | §15 |
| A-09 Digest protection from registry cleanup | Accepted (ACR manifest locks; Basic tier has no retention policy) | §14.4 |
| A-10 Monitor the monitor | Accepted | §16 |
| A-11 Alerts while ephemeral resources are absent | Accepted (migration-job alert disabled while HIBERNATED and re-enabled at Resume; suppression retired by H-9) | §11.6 |
| A-12 Separate authorization classes | Accepted | §18 |

---

## 6. Blocker closure B-01 … B-08

| ID | Closure | Runtime proof |
|---|---|---|
| B-01 | Minimum db-verify capability (image, script, spec, job module, identities, policy, role SQL) is authorized as I1 **source**. Role creation, secrets, image push and job deployment are separate runtime classes inside I1-RT. L-10 and L-12 count as closed only at V4. | V3, V4 |
| B-02 | Per-environment tables and containers. Table- and container-scope RBAC. `allowSharedKeyAccess:false`. Per-environment lifecycle identities (H-17). No migration needed (the shared table was never deployed). | V4, V4-DEMO |
| B-03 | Content fingerprint spec v1 (§13.3, as corrected by F-02) | V3, V4 |
| B-04 | Ownership protocol (§12, as corrected by F-03) | V2, V4 |
| B-05 | DNS/TLS contract (§15, as corrected by F-05) | V4-I2, V5, V6 |
| B-06 | Protected execution contract (§13.5, as corrected by F-04) plus prerequisite P-1 | V4 (STOP if not proven) |
| B-07 | Per-environment heartbeat (§16, as corrected by F-06) | V4, V4-DEMO |
| B-08 | Information classification (§17) | V1, V4 |

---

## 7. Final amendments F-01 … F-07 (closure)

| ID | Closure summary | Section |
|---|---|---|
| **F-01** | `pg_read_all_data` membership is **rejected**. It is broader than needed, conflicts with `NOINHERIT`, and its grantability on Azure Flexible Server is UNPROVEN. Instead the role gets explicit `SELECT` grants on schema `public` plus default privileges for objects owned by `noetva_migrate`. The role has **zero memberships**, so `NOINHERIT` is effective and harmless. `default_transaction_read_only` is **hygiene only, not a security boundary**: the role can `SET` it off, and the Docker test proves writes still fail via grants. No RLS exists in source; per-table RLS is asserted absent and any RLS is a fail-closed condition. Session count is visible without query texts (no `pg_read_all_stats`/`pg_monitor`). Docker negative tests cover INSERT, UPDATE, DELETE, TRUNCATE, COPY FROM, sequence `nextval`, persistent DDL (CREATE/ALTER/DROP TABLE, CREATE SCHEMA, CREATE FUNCTION) and TEMP. No production role creation is authorized by this document. | §13.2, §13.4 |
| **F-02** | The version-change waiver is **removed**. The business-content fingerprint is computed by **client-side typed canonicalization in a pinned image**, independent of server text formatting. Runtime metadata (server version, extension versions) is recorded separately and never waives content integrity. A major-version change, or any unprovable canonicalization compatibility, means **STOP for governed reconciliation**. Rows are hashed as an **order-independent multiset**, which resolves non-text ordering, no-PK tables and duplicates. Partitions are read leaf-by-leaf with `FROM ONLY`. The relationship digest binds **child identity to FK value**, so re-parenting and swaps change it. | §13.3 |
| **F-03** | Duration assumptions are **removed** as a safety basis. Write-ahead **mutation intent** is recorded before every Azure mutation. **`OUTCOME_UNKNOWN`** blocks all conflicting mutations; a cancelled or expired owner never releases authority while an intent is unresolved. A governed `RECONCILE_MUTATION` operation establishes the outcome. Azure-side fencing is unavailable, and that residual is disclosed. | §12 |
| **F-04** | An evidence-storage authentication path is permitted for `id-dbverify-<env>` only, storage audience only. The CI/CD claims are corrected from **effective RBAC**: `id-cicd` holds built-in Contributor (`*` minus `Microsoft.Authorization` write/delete), so it **can** write, start (including with overrides) and read secrets of any job in its RG, and attach identities. The protected execution contract covers job configuration, identity set, template and **execution-time overrides**. The degraded fallback is **removed**. Prerequisite **P-1** is identified. V4 STOPs without it. | §13.5–§13.7 |
| **F-05** | Detach drain = `max(observedPositiveTTL, 300 s) + 600 s` (900 s now). Sequence corrected to **CNAME attach → propagation → hostname add → certificate → SNI bind**, matching the CDD-077 R12 runtime-executed sequence (evidence, not platform guarantee). Deadlines are derived from gate needs, not the reverse. Human-wait states hold ownership under a 24 h operation deadline. PostgreSQL starts late in Resume. | §15 |
| **F-06** | Per-environment DCRs with **DCR transformation hard-setting `Environment`**, plus writer RBAC per DCR. The negative cross-environment test is defined. Detection, delivery and response are stated as operating expectations. | §16 |
| **F-07** | The attestation-waiver dispatch is **removed**. Any emergency provenance exception requires separate explicit governance authorization. Sequence is: controlled Dev → controlled Demo → V7 → **CP-LOCK** → locked-protection verification (V7-L) → operational activation → V8. | §14.3, §18, §21 |

---

## 8. Defect closure L-01 … L-20 (all in AZCO-I1)

| ID | Defect | Closure | Proof |
|---|---|---|---|
| L-01 | Active-revision lookup empty after deactivation | Canonical DORMANT app mechanism = **app-level `containerapp stop/start`** (matches live state). Revision deactivation removed from the governed path. Start verifies `runningStatus=Running` and `latestReadyRevisionName`. | V2, V4 |
| L-02 | Mechanism mismatch with runtime | Same, plus A-05 adoption | V4 |
| L-03 | No Table data RBAC | Table-scope data roles per environment (§10) | V4 |
| L-04 | Staging RG default breaks deployment | Dev/Demo only (H-10) | V1, V4 |
| L-05 | Missing `actions` permission | `actions: read` where runs are queried. `actions: write` nowhere (sweep runs Stop inline; deploy never dispatches). | V1 |
| L-06 | Deploy↔Start deadlock | Deploy refuses unless READY/IN_USE and acquires DEPLOY ownership; never dispatches Start | V1, V2 |
| L-07 | Deploy ensure-ready job lacks environment | Bound to `environment: <env>` | V1 |
| L-08 | Deployment check always false, fail-open | `run-name` with the environment. Exact token match. Queued/in-progress/waiting/pending considered. Any error refuses. | V2 |
| L-09 | Migration check fail-open, unordered `[0]` | All executions sorted by start time; non-terminal or unknown = running; error refuses. Result polling tracks the execution name returned by `start`. | V2 |
| L-10 | Runner DB session check unreachable and fail-open | Removed. The db-verify session report (§13.4) is required in the Stop path; unknown refuses. | V3, V4 |
| L-11 | HOLD parse fail-open | Unparseable refuses. ISO-8601 with timezone validated on write. | V0, V2 |
| L-12 | READY without verification | READY contract §13.8 | V4 |
| L-13 | Cleanup defaults to DORMANT on unreadable table | No inference. Fail loudly. Leave state for reconciliation. | V2 |
| L-14 | Sweep skips FAILED_*, DEV ignores TTL | FAILED_* alerting and containment (§12.6). TTL-respecting DEV policy frozen in the controller. | V0, V2 |
| L-15 | Restart monitor slow and fragile | Dedicated `pgMonitorState`/`pgMonitorObservedAt`. First-sighting re-stop after `dbAutoRestartRiskAt − 12 h`. Update risk timestamps after re-stop. Cover FAILED_*/HIBERNATED. 6-hourly schedule (best-effort). | V0, V2, V4 (8-day) |
| L-16 | Pending-run cancellation | Separate scheduled group `lifecycle-sched-<env>`. Ownership (§12) is the authority, not GitHub groups. | V2 |
| L-17 | `listkeys` over-privilege | Removed. Static check forbids `listkeys`/`listSecrets` in AZCO roles. | V1 |
| L-18 | Suppression covers nothing | **Retired** (H-9): toggling code and `actionRules/write` removed; the rule is left disabled | V1 |
| L-19 | Empty ETag gives unconditional replace (CLI-SOURCE) | Refuse an empty or `*` ETag on existing rows. Insert-only for absent rows. | V0, V2, V4 (real 412) |
| L-20 | Missing table read as missing row (CLI-SOURCE) | Distinguish `ResourceNotFound` (row) from `TableNotFound`/auth/other (fail). An absent row returns **UNINITIALIZED**, never DORMANT. | V2, V4 |

---

## 9. Drift D-01 … D-10 and the permanent/ephemeral boundary

| ID | Drift | Disposition | Phase |
|---|---|---|---|
| D-01 | Workload-profiles environment not pinned | Add `workloadProfiles` param (live parity default) and `workloadProfileName` | I1 (env), I2 (apps/jobs) |
| D-02 | Live digests only in Azure | Protected `recreation-<env>` blob (OS, §17). **No committed recreation JSON.** Only a schema is committed. | I2 |
| D-03 | Migrate digest ≠ backend digest | Per-resource image parameters in `app-tier-resume.bicep` | I2 |
| D-04 | OIDC/CORS/alertEmail only live | Captured to the protected recreation record. Parameter files reconciled with PS values only. | I2 |
| D-05 | Demo parameters do not describe live | Reconciled | I2 |
| D-06 | `main.bicep` lacks `customDomainCertificateName` | Add and forward | I1 |
| D-07 | `main.bicep` requires admin password and re-PUTs PostgreSQL | Unchanged. Resume uses RG-scoped `app-tier-resume.bicep` with **no PostgreSQL resource and no admin parameter** (static check). | I2 |
| D-08 | Manual revisions | Recorded. Resume revision suffix `azco-<generation>`. | I2/I3 |
| D-09 | db-bootstrap inline secrets | G-4 | I2/I3 |
| D-10 | Managed environment uses the Log Analytics shared key | H-15 | I3 |

| Class | Resources (dev shown; demo symmetric) | Allowed mutation |
|---|---|---|
| **PERMANENT** | RG; PostgreSQL server + `ctec` DB + configs; VNet + subnets; private DNS zone + link; Key Vault + secrets; ACR + manifests; identities (`id-frontend`, `id-backend`, `id-migration`, `id-cicd`, `db-bootstrap-identity`, `id-dbverify-<env>`); role assignments; workload Log Analytics workspace; action group; metric alerts; alert-processing rule; budget; `NetworkWatcherRG`; `rg-noetva-identity-dev` (CIAM); `rg-noetva-lifecycle` and contents | PostgreSQL start/stop only; ACR manifest-lock metadata; migration metric alert `enabled` toggle (I3) |
| **EPHEMERAL** (I3) | `…-frontend`, `…-backend`, `…-migrate`, `…-db-verify`, demo `…-golden-restore`, managed environment `…-cae` + child managed certificates + diagnostic setting | Exact-ID allowlisted delete/recreate |
| **CONDITIONAL** | `…-db-bootstrap` | Deleted only after G-4 approval; never recreated by Resume |
| **PLATFORM-MANAGED** | `ME_…` RG, `capp-svc-lb`, `capp-svc-lb-ip` | Never touched; disappearance observed as V5 evidence |
| **EXTERNAL** | Cloudflare application CNAMEs; `asuid.*` TXT (protected); Entra SPA URIs | Manual DNS per §15; Entra per G-8 |

---

## 10. State isolation and RBAC

### 10.1 Lifecycle data plane (`rg-noetva-lifecycle`)

**Storage account:** `allowSharedKeyAccess:false`, TLS 1.2, no public blob access, blob versioning.

**Per environment:**
- table `noetvalifecycle<env>`;
- containers `manifests-<env>` (I3; version-level immutability);
- `recreation-<env>` (I2; versioned);
- `verify-evidence-<env>` (I1; version-level immutability).

Immutability is **unlocked** during controlled verification. It is locked only under CP-LOCK (§18).

**Heartbeat:** workspace `noetva-lifecycle-log`, table `NoetvaLifecycleHeartbeat_CL`, DCR `dcr-noetva-heartbeat-<env>` (§16).

### 10.2 Identity × object matrix

All data roles are assigned at the exact table, container, DCR or secret scope. No blob or table delete data action is granted to any AZCO identity.

| Identity | Own table | Other env table | Own containers | Own DCR | Other env DCR | KV |
|---|---|---|---|---|---|---|
| `id-lifecycle-<env>` (I1) | R/W | — | R on `verify-evidence`, `manifests`, `recreation` (read-back) | data write | — | — |
| `id-verify-exec-<env>` (I1) | R/W | — | R `verify-evidence` | — | — | — |
| `id-dbverify-<env>` (I1; job runtime identity) | — | — | **create/write only** on `verify-evidence-<env>` | — | — | Secrets User on `ctec-verify-database-url` and `ctec-verify-fingerprint-key` (secret scope) only |
| `noetva-<env>-eus2-id-cicd` (existing) | R/W (DEPLOY ownership only) | — | — | — | — | (existing; unchanged by this CDD) |
| `id-hibernation-<env>` (I3) | R/W | — | W `manifests`, R/W `recreation`, R `verify-evidence` | — | — | — |

### 10.3 Control-plane roles (dev shown)

| Identity | Scope | Actions |
|---|---|---|
| `id-lifecycle-dev` | `rg-noetva-dev` | `Microsoft.App/containerApps/{read,start/action,stop/action}`, `…/revisions/read`, `Microsoft.App/jobs/read`, `…/executions/read`, `Microsoft.App/managedEnvironments/read`, `Microsoft.DBforPostgreSQL/flexibleServers/{read,start/action,stop/action}`, `Microsoft.Resources/subscriptions/resourceGroups/read`. **Not:** `listkeys`, revision activate/deactivate, `actionRules/*`, any delete or write. |
| `id-verify-exec-dev` | `…/jobs/noetva-dev-eus2-db-verify` (resource scope) | `Microsoft.App/jobs/{read,start/action}`, `…/executions/read` |
| `id-verify-exec-dev` | `rg-noetva-dev` | `flexibleServers/read`, `containerApps/read`, `Microsoft.Insights/eventtypes/values/read` (activity log, for §13.5 evidence) |
| `id-dbverify-dev` | `noetvadeveus2acr` | AcrPull |
| `id-hibernation-dev` (I3) | `rg-noetva-dev` plus exact resource scopes | App/job/managed-environment read/write/delete, certificate read/write/delete, `subnets/join/action` at subnet scope, `userAssignedIdentities/assign/action` **per identity resource** (frontend, backend, migration, dbverify only), deployments at RG scope, PostgreSQL read/start/stop, `metricAlerts/{read,write}` on the migration alert only, `workspaces/sharedKeys/action` at workspace scope (H-15), ACR manifest-metadata (exact data actions UNPROVEN until I3), `diagnosticSettings/{read,write}`. **Never:** `Microsoft.Authorization/*`, any delete on PostgreSQL/Network/KV/ACR/Identity/Storage/LA/RG, `jobs/start/action`, `*/listSecrets/action`, `flexibleServers/write`. |

**Cross-environment invariant.** No `*-dev` identity has a scope containing `rg-noetva-demo`, `noetvalifecycledemo`, `*-demo` containers or `dcr-noetva-heartbeat-demo`, and vice versa. Verified by a V1 template assertion and a V4/V4-DEMO effective-RBAC diff, plus real negative writes.

### 10.4 Reconciliation and recovery under isolation

Each environment's state, evidence and manifests are independently recoverable. Loss of a table means **UNINITIALIZED → reconcile/adopt**, never an inferred state.

### 10.5 Exact target allowlist (A-07)

`hibernation_targets.py` (I3) holds:
- `SUBSCRIPTION_ID_SHA256` (the ID itself is never committed);
- per environment: RG, required RG tags, the ordered list of `(type, exact name)`, and the conditional `db-bootstrap` entry.

Before every delete, a guard asserts:
- string-equal full resource ID;
- subscription hash;
- live tags;
- location;
- `managedEnvironmentId` membership;
- workflow-bound environment equality.

No regex or prefix matching. `prod`/`staging` are unrepresentable.

---

## 11. Lifecycle state machine

### 11.1 States

| Category | States |
|---|---|
| Steady | `DORMANT`, `READY`, `IN_USE`, `HIBERNATED` |
| Start | `START_REQUESTED`, `STARTING_DATABASE`, `STARTING_VERIFYING_DATA`, `STARTING_APPLICATION`, `VERIFYING`, `START_AWAITING_AUTH_ATTESTATION` |
| Stop | `DRAIN_REQUESTED`, `STOPPING_APPLICATION`, `STOPPING_VERIFYING_DATA`, `STOPPING_DATABASE` |
| Hibernate (I3) | `HIBERNATE_REQUESTED`, `HIBERNATE_CAPTURING_MANIFEST`, `HIBERNATE_MANIFEST_VERIFIED`, `HIBERNATE_AWAITING_DNS_DETACH`, `HIBERNATE_DNS_DRAINING`, `HIBERNATE_DELETING_APPLICATION_TIER`, `HIBERNATE_DELETING_ENVIRONMENT` |
| Resume (I3) | `RESUME_REQUESTED`, `RESUME_RECREATING_ENVIRONMENT`, `RESUME_RECREATING_APPLICATION_TIER`, `RESUME_AWAITING_DNS_ATTACH`, `RESUME_DNS_PROPAGATING`, `RESUME_BINDING_HOSTNAMES`, `RESUME_ISSUING_CERTIFICATES`, `RESUME_BINDING_CERTIFICATES`, `RESUME_STARTING_DATABASE`, `RESUME_VERIFYING`, `RESUME_AWAITING_AUTH_ATTESTATION` |
| Baseline (I1) | `BASELINE_REQUESTED`, `BASELINE_VERIFYING_DATA` |
| Failure | `FAILED_START`, `FAILED_STOP`, `FAILED_BASELINE`, `FAILED_HIBERNATE`, `FAILED_RESUME` |
| Not a state | **UNINITIALIZED** (no row): only reconcile/adopt may act. **OUTCOME_UNKNOWN** is an *ownership condition* (§12) that blocks all mutations in any state. |

### 11.2 Transitions

The existing START/STOP graph is retained, with the added data-verification and attestation steps (`STARTING_DATABASE → STARTING_VERIFYING_DATA → STARTING_APPLICATION → VERIFYING → START_AWAITING_AUTH_ATTESTATION → READY`; `STOPPING_APPLICATION → STOPPING_VERIFYING_DATA → STOPPING_DATABASE → DORMANT`). Each step can also go to its `FAILED_*`.

```
DORMANT (no fingerprint, adopted) → BASELINE_REQUESTED → BASELINE_VERIFYING_DATA → DORMANT | FAILED_BASELINE
DORMANT → HIBERNATE_REQUESTED → HIBERNATE_CAPTURING_MANIFEST → HIBERNATE_MANIFEST_VERIFIED
        → HIBERNATE_AWAITING_DNS_DETACH → HIBERNATE_DNS_DRAINING → HIBERNATE_DELETING_APPLICATION_TIER
        → HIBERNATE_DELETING_ENVIRONMENT → HIBERNATED                     (each → FAILED_HIBERNATE)
HIBERNATED → RESUME_REQUESTED → RESUME_RECREATING_ENVIRONMENT → RESUME_RECREATING_APPLICATION_TIER
        → RESUME_AWAITING_DNS_ATTACH → RESUME_DNS_PROPAGATING → RESUME_BINDING_HOSTNAMES
        → RESUME_ISSUING_CERTIFICATES → RESUME_BINDING_CERTIFICATES → RESUME_STARTING_DATABASE
        → RESUME_VERIFYING → RESUME_AWAITING_AUTH_ATTESTATION → READY      (each → FAILED_RESUME)
FAILED_HIBERNATE → HIBERNATE_REQUESTED (retry, same generation) | RESUME_REQUESTED (manifest verified only)
                 | DORMANT (abandon; only with live proof that no deletion occurred)
FAILED_RESUME    → RESUME_REQUESTED (retry) | HIBERNATE_REQUESTED (rollback; reuses manifest; skips capture)
FAILED_BASELINE  → BASELINE_REQUESTED
READY/IN_USE never → HIBERNATE_* directly.
```

### 11.3 Row fields (all non-secret)

- **Operation:** `operationId`, `operationKind`, `operationStartedAt`, `operationDeadlineAt`, `operationStep`, `lastOperationKind`.
- **Manifest:** `hibernationGeneration`, `manifestBlobName`, `manifestBlobVersionId`, `manifestSha256`, `manifestAttestationId`, `manifestVerifiedAt`.
- **PostgreSQL:** `pgStoppedAt`, `dbAutoRestartRiskAt`, `pgMonitorState`, `pgMonitorObservedAt`, `pgContainedAt`.
- **Data:** `contentFingerprint`, `schemaFingerprint`, `fingerprintSpecVersion`, `fingerprintRuntimeMetadataSha256`, `fingerprintAt`, `baselineOrigin`.
- **DNS:** `dnsExpected`, `detachVerifiedAt`, `attachVerifiedAt`.
- **Other:** `adoptionEvidenceSha256`, `fundraisingWindowUntil` (H-13), plus existing fields.

### 11.4 ETag rules

- Every write is ETag-conditional.
- An empty or `*` ETag on an existing row is refused (L-19).
- Absent rows are insert-only.
- 412/409 means abort, no retry.

### 11.5 Reconciliation and adoption (A-05)

`reconcile` is a read-only report. `adopt-dormant` requires the input `confirm=ADOPT-DORMANT-<env>` **and** every predicate observed true:
- row absent;
- PostgreSQL `Stopped`;
- both apps `runningStatus=Stopped`;
- no job execution non-terminal;
- managed environment present;
- all reads succeeded.

Any unknown means refusal and nothing is written. `pgStoppedAt` comes from activity-log evidence; otherwise `dbAutoRestartRiskAt = now` (pessimistic).

### 11.6 Alerts while ephemeral resources are absent (A-11)

The migration-job metric alert is disabled at `HIBERNATE_DELETING_APPLICATION_TIER` (its prior state recorded in the manifest) and re-enabled in `RESUME_VERIFYING`. PostgreSQL alerts stay enabled throughout.

---

## 12. Mutation ownership and concurrency (B-04, F-03)

### 12.1 Ownership row (per environment table, row `ownership`)

`ownerOperationId`, `ownerKind`, `ownerActor`, `ownerRunId`, `ownerRunAttempt`, `fencingToken` (monotonic, never reused), `acquiredAt`, `leaseExpiresAt`, `operationDeadlineAt`, `releasedAt`, `condition` ∈ {`CLEAR`, `OUTCOME_UNKNOWN`}, `pendingMutation` = {`mutationId`, `kind`, `targetResourceId`, `intent`, `issuedAt`, `asyncOperationRef?`} or null.

### 12.2 Protocol

1. **Acquire.** ETag-conditional. Permitted only if `condition=CLEAR` **and** `pendingMutation=null` **and** (no owner, or released, or the takeover rule in §12.4 holds). `fencingToken += 1`.
2. **Before every Azure mutation** (`mutate_with_ownership`), in order:
   - re-read and validate owner/token/lease;
   - write `pendingMutation` (ETag-conditional; **write-ahead intent**). If the intent write fails, no mutation is issued;
   - issue the mutation, capturing any ARM async-operation reference;
   - poll to a **terminal** Azure state for that target;
   - write the outcome and clear `pendingMutation` (ETag-conditional).
3. **Uncertainty.** If any step after the intent write cannot establish the outcome — CLI killed or cancelled, timeout, lease lost, outcome write failed — set `condition=OUTCOME_UNKNOWN` (or leave the intent in place, which is treated identically).
4. **Release** (`if: always()`) only when `pendingMutation=null`. A cancelled run with an unresolved intent **does not release**.
5. **Lease expiry alone transfers nothing.** Expiry only permits a `RECONCILE_MUTATION` takeover (§12.4).
6. **State transitions** require the valid token in the same CLI call.

### 12.3 `RECONCILE_MUTATION` (governed operation, operator dispatch or monitor-initiated *read-only* evaluation)

Prerequisites, all of which must be established:
- **(a)** the prior owner's GitHub run is `completed` (GitHub API; an error refuses). Runner termination kills the CLI process;
- **(b)** a settle period of ≥ 10 min after that run completed;
- **(c)** the Azure target is in a **terminal, stable** state on two reads ≥ 5 min apart. Transitional states such as PostgreSQL `Starting`/`Stopping`, or a `provisioningState` of `InProgress`/`Updating`/`Deleting`, are not terminal;
- **(d)** the activity log shows no non-terminal operation on that target by the prior owner's principal within its run window.

Then the outcome is recorded, `pendingMutation` cleared, `condition=CLEAR`, and ownership released.

**Until then no conflicting mutation is permitted by anyone, including containment.** `OUTCOME_UNKNOWN` older than 2 h raises an operator alert (heartbeat `Outcome=REFUSED` + `OwnershipCondition`, §16).

### 12.4 Takeover

Takeover requires `condition=CLEAR`, `pendingMutation=null` and `now > leaseExpiresAt + 120 s`. In addition:
- for START/RESUME/BASELINE/DEPLOY owners, only after `operationDeadlineAt` (CONTAINMENT or manual recovery);
- for STOP/HIBERNATE owners, manual retry or recovery only.

Takeover always re-reads actual Azure state and records `takeoverFrom`.

### 12.5 Residual limitation (disclosed)

**Azure does not fence these operations.** PostgreSQL start/stop, Container Apps start/stop/PUT and job start accept no conditional token tied to this protocol.

Exclusion therefore rests on:
- write-ahead intent;
- `OUTCOME_UNKNOWN` blocking;
- GitHub run completion (process termination);
- the settle period;
- terminal-state observation;
- activity-log evidence.

A request accepted by ARM but not yet visible in the activity log or provisioning state within the settle window is the residual risk. Mitigation: the settle period plus two-read stability. It is not eliminated.

Actors outside the protocol (the operator using Portal or CLI, and `id-cicd` outside `azure-deploy.yml`) are **not fenced**. That is governed by the runbook "never" list and P-1/H-11.

### 12.6 Monitors and deployment

- Read-only monitoring runs without ownership, concurrently.
- Any monitor mutation (re-stop, containment) must acquire CONTAINMENT ownership. During an authorized active START/RESUME/DEPLOY/BASELINE (lease valid, or `now ≤ operationDeadlineAt`), acquisition fails, so **the monitor cannot stop PostgreSQL**. `postgres_stop` is callable only via `mutate_with_ownership` (static check V1-S2).
- Deploy acquires DEPLOY ownership after verifying READY/IN_USE and holds it through migration-job polling.
- Containment actions are: stop apps, then stop PostgreSQL. Non-destructive. Never deletion.

---

## 13. Database verification contract (G-5, B-03, B-06, F-01, F-02, F-04)

### 13.1 Artifacts

- A dedicated minimal verify image (`infra/azure/db-verify/Dockerfile`: pinned base digest, pinned `psycopg` and `azure-identity`/`azure-storage-blob` versions).
- `verify_readonly.py` and `verify_spec_v1.json`.
- Job module (manual trigger, single container, no init containers, `replicaRetryLimit 0`, `replicaTimeout 900`).
- Role SQL `003_create_verify_role.sql`.

### 13.2 Role privilege contract (F-01)

```sql
CREATE ROLE noetva_verify LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS
       CONNECTION LIMIT 2;
ALTER ROLE noetva_verify WITH PASSWORD :'verify_password';          -- operator-supplied psql variable; never in file
GRANT CONNECT ON DATABASE ctec TO noetva_verify;                    -- PUBLIC already revoked (001 line 79): no TEMP
GRANT USAGE ON SCHEMA public TO noetva_verify;                      -- PUBLIC already revoked (001 line 89): no CREATE
GRANT SELECT ON ALL TABLES IN SCHEMA public TO noetva_verify;
ALTER DEFAULT PRIVILEGES FOR ROLE noetva_migrate IN SCHEMA public GRANT SELECT ON TABLES TO noetva_verify;
ALTER ROLE noetva_verify SET default_transaction_read_only = on;    -- HYGIENE ONLY — not a security boundary
ALTER ROLE noetva_verify SET statement_timeout = '10min';
```

- **Zero role memberships.** `pg_read_all_data` is rejected (broader than needed; its effect would be nullified by `NOINHERIT` under PG16+ inherit semantics unless the grant used `INHERIT TRUE`; Azure grantability UNPROVEN). `pg_read_all_stats` and `pg_monitor` are rejected because they expose other sessions' query texts.
- **The security boundary is the grant set.** `default_transaction_read_only` can be changed by the role itself and is not relied on.
- **RLS.** No `ROW LEVEL SECURITY`, `CREATE POLICY` or `BYPASSRLS` exists in source (SOURCE). The job asserts `relrowsecurity=false` and `relforcerowsecurity=false` for every covered table. Otherwise `RLS_COVERAGE_UNPROVEN`, which is fail-closed and requires a governed spec change.
- **Coverage.** The job enumerates covered tables from `pg_class` (visible without privileges) and asserts `has_table_privilege(…,'SELECT')` for each. Any missing → `COVERAGE_PRIVILEGE_MISSING` (fail; e.g. a table owned by a non-`noetva_migrate` role).
- **Privilege self-attestation** (each must hold; otherwise FAIL):
  - role attributes as created;
  - `pg_auth_members` has no row with member = `noetva_verify`;
  - for every covered table, no INSERT/UPDATE/DELETE/TRUNCATE/REFERENCES/TRIGGER;
  - for every sequence, no USAGE/UPDATE;
  - no CREATE on schema `public` or database `ctec`; no TEMP on `ctec`;
  - no executable `SECURITY DEFINER` function in non-system schemas;
  - no ownership of any object.
- **Write authority for any business table: none.** Proven locally at V3 and on Azure at V4.

### 13.3 Content fingerprint specification v1 (F-02)

**Coverage.** Every relation in schema `public` with `relkind='r'`, including partitions, read with `SELECT … FROM ONLY <table>`, so each row is read exactly once. Partitioned parents (`relkind='p'`) have no own rows and are represented only in the schema fingerprint. `alembic_version` is included.

**Supported column types** (others mean `UNSUPPORTED_TYPE`, fail):

| Type | Canonical encoding |
|---|---|
| int2/int4/int8 | Decimal string |
| numeric | Sign/digit-tuple/exponent encoding preserving scale; NaN/±Infinity tokens |
| float4/float8 | `float.hex()`; NaN/±Infinity tokens |
| bool | `t`/`f` |
| text/varchar/bpchar/name | UTF-8 bytes as returned |
| uuid | Lowercase canonical form |
| date/time/timetz/timestamp | ISO-8601 with microseconds |
| timestamptz | Converted to UTC, ISO-8601 microseconds |
| interval | Server text under `IntervalStyle=iso_8601`. Compatibility-sensitive; covered by the major-version rule. |
| bytea | Raw bytes |
| json | Exact stored text |
| jsonb | Parsed with `Decimal` numbers; canonical JSON (sorted keys, minimal separators, UTF-8), numbers rendered by the numeric rule |
| Arrays of supported types | Recursive, with dimensions |
| Enums | Label text |

**Row canonical bytes.** Columns in `attnum` order. Each field is `type_tag ‖ length ‖ bytes`; NULL is a distinct tag. `row_digest = SHA-256(row bytes)` (in memory only).

**Canonical digest-list notation (normative for every use of `sorted(…)` in this section).**

- **Rows.** `sorted(…)` means a bytewise-ascending list of raw 32-byte digests, one element per row including duplicates.
- **Other inputs.** The same rule applies wherever the input is something other than a row: one element per child row for `fk_hmac`, and one element per FK constraint for `relationship_digest`.
- **Prohibited.** Deduplication and mathematical set semantics are prohibited.
- **Canonical byte encoding.** The sorted list is encoded as the plain concatenation of the sorted fixed-width raw digests: element *i* occupies bytes `[32·i, 32·i+32)`. There are no separators or length prefixes inside the list; the element count is implied by `length / 32`.
- **Unchanged HMAC contract.** The domain-separation prefixes and the HMAC contract are as stated in each formula below. The list encoding is appended after them.
- **Consequences.** Physical row order never affects the result. A change in the multiplicity of any element always does, including a change in duplicate distribution while the total row count stays the same.

**Table digest (order-independent).** `table_hmac = HMAC-SHA256(K_env, spec_version ‖ schema.table ‖ row_count ‖ sorted(row_digest₁…row_digestₙ))`. The list has exactly `n = row_count` elements, duplicates retained, so no server ordering, collation or PK is required. No-PK tables and duplicate rows are handled. For example, `{A,A,B} → {A,B,B}` changes `table_hmac` even though `row_count` is unchanged.

A per-table ceiling of 5,000,000 rows applies to spec v1; above it → `TABLE_TOO_LARGE_FOR_SPEC_V1` (fail).

**Relationship digest (re-parenting-sensitive).** For each FK constraint: `fk_hmac = HMAC(K_env, constraint ‖ sorted( SHA-256(child_identity ‖ fk_value_tuple) for each child row ))`.
- `child_identity` is the child's canonical PK tuple, or its `row_digest` when it has no PK. `fk_value_tuple` is canonicalized by the column-type rules above. Both are unchanged by this notation.
- **One digest element per child row.** Duplicate elements are retained, and duplicate multiplicity contributes to `fk_hmac`.
- **A child table without a primary key must not lose duplicate-row multiplicity.** Identical duplicate child rows produce identical elements, and each is kept. For example, `{r1,r1,r2} → {r1,r2,r2}` changes `fk_hmac`.
- Re-parenting changes `fk_value_tuple` for that child.
- Swapping two children's parents changes two pairs.
- Both change the digest.
- `relationship_digest = HMAC(K_env, sorted(fk_hmac…))`: one element per FK constraint, with the same list semantics.

**Schema fingerprint.** HMAC over ordered column definitions (`information_schema.columns`), constraints (`pg_get_constraintdef`), partition tree (`pg_inherits`) and RLS flags.

**Business-content fingerprint.**

```
content_fingerprint = HMAC(K_env, canonical_json({spec_version, alembic_head, relationship_digest,
                                                  tables:[{name,row_count,table_hmac}]}))
```

**Runtime metadata (separate, never part of content).** `server_version_num`, extension versions, the psycopg version, image digest. It is recorded as `fingerprintRuntimeMetadataSha256` plus plaintext fields in OS storage.

**Consistency.** One transaction, `ISOLATION LEVEL SERIALIZABLE, READ ONLY, DEFERRABLE`. Server-side cursors.

**Comparison (no waiver):**

| Condition | Result |
|---|---|
| `content_fingerprint` and `schema_fingerprint` both equal | PASS. A runtime metadata change is recorded. |
| Any content or schema difference | `DATA_FINGERPRINT_MISMATCH` → `FAILED_*`. Never READY. **A version change never waives content integrity.** |
| PostgreSQL **major** version change, verify-image change, or any canonicalization-compatibility question | **STOP for governed reconciliation**, a separate authorization. No automated acceptance. |

**Emission.**
- Only to blob `verify-evidence-<env>/<operationId>.json`: HMACs, counts, type inventory hash, metadata.
- Stdout: `{operationId, content_fingerprint_prefix8, status}` only.
- **Never** row or column values, query texts, credentials or DSNs.

**Key.** `K_env` = `ctec-verify-fingerprint-key` (Key Vault, operator-created).

### 13.4 Session visibility (F-01)

The job counts `pg_stat_activity` rows with `datname='ctec'`, `backend_type='client backend'`, `pid <> pg_backend_pid()` and `usename NOT IN <platform allowlist>`. Without `pg_read_all_stats`, other roles' `query` reads `<insufficient privilege>` and `state` is NULL; the count remains visible.

The platform allowlist (e.g. Azure-internal accounts) is **empty in source**. Its runtime values are discovered at V4 and added only through a governed source change. An unknown user means refusal.

### 13.5 Protected execution contract (B-06, F-04)

**Contract** (`VERIFY_CONTRACT_SHA256` over canonical JSON):
- job: `environmentId`, `workloadProfileName`, `triggerType=Manual`, `replicaTimeout`, `replicaRetryLimit=0`, parallelism and completion count;
- `registries` = {env ACR, identity `id-dbverify-<env>`};
- `secrets` = {`verify-dsn` → KV URL, `fingerprint-key` → KV URL; identity `id-dbverify-<env>`};
- `identitySettings`;
- **attached identity set = {`id-dbverify-<env>`}**;
- template: exactly one container (image digest, command, args, env exact set, resources, no probes, no volume mounts);
- no `initContainers`, no `volumes`;
- **execution-time template = contract** (no start overrides).

**Enforcement layers** (all required; V4 STOP if any is not proven):

| # | Control | Covers | Status |
|---|---|---|---|
| E1 | Azure Policy `deny` on PUT for `Microsoft.App/jobs` named `noetva-<env>-eus2-db-verify` | Image, command, args, env, secrets (`keyVaultUrl`, `identity`), registries, init containers, volumes, trigger type (aliases verified RUNTIME) | Exact-equality expressions UNPROVEN until V4 |
| E2 | **Prerequisite P-1** (§13.6) | Only governed principals can PUT/DELETE the job or change its **attached identity set** (not policy-addressable: no alias for `identity.userAssignedIdentities`). Only `id-verify-exec-<env>` can start it. | Separately governed; UNPROVEN |
| E3 | Executor code | Never passes start overrides (static check); pre-start contract and identity check | Source, V1 |
| E4 | Evidence acceptance | Evidence is accepted only if **(a)** the execution record's template equals the contract; **(b)** the activity-log `jobs/start/action` caller for that execution is `id-verify-exec-<env>`; **(c)** the evidence blob was created by `id-dbverify-<env>` (storage logs or blob metadata of the job-written object, checked against the executor's expectations); **(d)** the job definition hash equals the contract before and after the execution. | (a)/(b) visibility UNPROVEN until V4 |
| E5 | Credential confinement | Pinned code acquires exactly one token: `ManagedIdentityCredential(client_id=<id-dbverify-<env>>)` for audience `https://storage.azure.com/.default`, used only to create the evidence blob. Database access uses only the pinned `verify-dsn` secret. Static check: no other credential class, audience or IMDS call. | Source; V1 |
| E6 | `id-dbverify-<env>` effective RBAC | Only AcrPull (env ACR), Secrets User on the two verify secrets (secret scope), blob create/write on `verify-evidence-<env>`. **It cannot obtain business-data write credentials**: no access to `ctec-database-url`, `ctec-migration-database-url` or any other secret. Requires the vault to be in RBAC authorization mode (an access-policy-mode vault is a STOP). | Effective-RBAC listing at all scopes including inherited, plus vault mode: UNPROVEN until V4 |

**Corrected claims:**
- **Not claimed:** that transient identity tampering (attach → execute → detach) is detectable. Execution records are not proven to capture the identity set.
- **Not claimed:** that Contributor cannot start jobs.
- **Claimed:** E2 (P-1) makes identity-set changes and job starts structurally unavailable to every non-governed principal. E1 pins code and secret bindings at PUT. E4 rejects any evidence from an overridden or foreign-started execution. E5 and E6 confine the job's only credentials to read-only DB access and evidence-blob creation. All of this is **UNPROVEN until V4**, and V4 STOPs if any element is not demonstrated.

### 13.6 Prerequisite P-1 — CI/CD least privilege for the verification job (separately governed)

**Effective RBAC (RUNTIME, read-only at freeze preparation):** `noetva-dev-eus2-id-cicd` and `noetva-demo-eus2-id-cicd` hold built-in **Contributor** on `rg-noetva-dev` / `rg-noetva-demo`. Contributor's definition is `actions: ["*"]` with `notActions` limited to `Microsoft.Authorization/*/Write|Delete`, `elevateAccess`, Blueprint, gallery share, Purview consents, `deploymentStacks/manageDenySetting/action` and subscription cancel/enable.

`id-cicd` can therefore:
- PUT and DELETE any job;
- `jobs/start/action` with template overrides;
- `jobs/listSecrets/action` and `containerApps/listSecrets/action`, which includes reading the db-bootstrap job's inline credentials;
- `userAssignedIdentities/assign/action` within its RG.

**Required outcome of P-1 (minimum):** in each environment RG, no principal other than the governed verify-job deployer and `id-hibernation-<env>` may write or delete `…-db-verify` or change its identity set, and no principal other than `id-verify-exec-<env>` may start it. All of this must be demonstrated by effective RBAC (and any deny mechanism) at V4.

**Candidate mechanisms, decided in P-1's own CDD, not here:**
- replace `id-cicd`'s RG Contributor with a least-privilege custom role (resource-scoped write/start on the migrate job, and golden-restore for demo);
- and/or a Deployment Stack with `denyWriteAndDelete` and explicit excluded principals for the verify job. Contributor cannot manage deny settings. Deny settings do not cover `start/action`, so the start restriction still needs an RBAC change.

**Ordering.** P-1 must complete before I1-RT RT-5 security certification (V4). It also remediates H-11 for the scope above. **Not authorized by CDD-095.**

### 13.7 V4 security STOP rule

V4 STOPs, records the finding, and proceeds no further on that environment if any of the following is not demonstrated:
- E1 deny of a non-compliant PUT;
- E2/P-1 effective RBAC;
- E4(a)/(b) execution-record and activity-log evidence;
- E6 effective RBAC and vault mode;
- §13.2 privilege self-attestation on Azure;
- the §13.4 session-visibility behaviour.

There is no degraded mode.

### 13.8 READY contract (L-12, final)

All of the following under a valid ownership lease:
- db-verify PASS (content + schema fingerprint equal to the recorded value, coverage, privilege attestation, session count 0) **before apps start**;
- backend `/health` 200;
- frontend 200;
- unauthenticated OQI 401;
- HTTPS valid on custom hostnames (once G-1 is live);
- operator authentication attestation (H-3).

### 13.9 When fingerprints are taken

| Path | Rule |
|---|---|
| Stop | Apps stopped → db-verify (session count 0, else refuse) → record → PostgreSQL stop |
| Start / Resume | PostgreSQL ready → db-verify must equal the recorded value → apps start → remaining READY checks |
| BASELINE (adopted manual-stopped environments) | Acquire → assert apps Stopped and no job running → PostgreSQL start → db-verify → record with `baselineOrigin=ADOPTED_MANUAL` → PostgreSQL stop. This certifies the state at baseline time only, and that limitation is recorded. |

---

## 14. Recovery manifest and protection (A-01, A-09, F-07)

### 14.1 Schema

JSON Schema 2020-12 with `additionalProperties:false` everywhere. Fields as in R0 §11.1 (environment, generation, capture metadata, `subscriptionIdSha256`, managed environment config, apps, jobs, `excluded` db-bootstrap, certificates' subject names, DNS expectations, alerts' prior state, ACR locks, fingerprint references).

Secret references are `{name, envName, keyVaultUrl, identityId}` only. **No value field exists.**

### 14.2 Validation

Refuse on any failure:
- schema valid;
- digest-only images that exist in the environment's ACR;
- secret-value scanner (credential patterns, `://…:…@`, `AccountKey=`, `sig=`);
- env-variable name allowlist;
- no inline secrets;
- environment equality;
- no prod or staging;
- pinned backend command;
- migrate and db-verify contract hashes equal source constants.

### 14.3 Protection

| Threat | Control |
|---|---|
| Overwrite or delete | Version-level immutability; no delete data actions; locked under CP-LOCK before operational activation (H-16) |
| Replacement of manifest + row hash by one compromised identity | GitHub artifact attestation bound to `azure-lifecycle-hibernate.yml@refs/heads/main`. Resume runs `gh attestation verify --signer-workflow … --source-ref refs/heads/main --cert-oidc-issuer https://token.actions.githubusercontent.com --deny-self-hosted-runners --predicate-type https://noetva.ai/azco/manifest/v1`. Availability on this public repository is UNPROVEN until V4. |
| Tampered bytes | Independent read-back by `id-lifecycle-<env>` (a different identity) by `versionId`; SHA-256 must equal the row and the attestation |
| Re-capture after partial deletion | Capture-once per generation |
| Attestation unavailable at Resume | **Fail closed** (`ATTESTATION_UNAVAILABLE`). **There is no waiver dispatch.** Any emergency provenance exception requires separate explicit governance authorization. |

**Scope of attestation.** It proves **provenance only**. Authorization is proven by the environment approval record, ownership token and transition history. Correctness is proven by validation, guards, `what-if` parity and post-Resume verification.

### 14.4 ACR digest protection

`az acr repository update --image <repo>@<digest> --delete-enabled false --write-enabled false` for every referenced digest before `HIBERNATE_MANIFEST_VERIFIED`, with read-back. No AZCO code calls `acr repository delete` or `acr purge`.

---

## 15. DNS and certificate contract (B-05, F-05)

**Invariants:**
- **DNS-1.** No resource that is or was an application-hostname target is deleted before `now ≥ detachVerifiedAt + max(observedPositiveTTL, 300 s) + 600 s`. That is **900 s** at the current TTL of 300 s (RUNTIME). `detachVerifiedAt` is the first time both Cloudflare authoritative nameservers return no record.
- **DNS-2.** A CNAME is attached only after its target app exists in this environment.
- **DNS-3.** READY requires valid HTTPS on every custom hostname (CN/SAN match, trusted chain, `notAfter > now + 30 d`), an `SniEnabled` binding and the authentication attestation.
- **Disclosure.** Resolvers that ignore TTLs are outside any guarantee. The residual exposure is clients reaching an Azure NXDOMAIN, or an unbound or unready endpoint in this environment, never a foreign-tenant endpoint, because `asuid` TXT binding blocks foreign binding.

**Hibernate:** publish detach list → operator deletes CNAMEs (manual, H-6) → continuation verifies authoritative absence and `asuid.*` byte-equality → `HIBERNATE_DNS_DRAINING` until DNS-1 → deletion.

### 15.1 Resume sequence

This is **corrected** to match the sequence executed at runtime under CDD-077 R12 (deployment guide Part 27.1): DNS records → resolution → `hostname add` → managed certificate → binding. That is evidence in this subscription, **not a documented platform guarantee**.

| Step | State | Action / verification | Planned bound (not shortened to fit any deadline) |
|---|---|---|---|
| 1 | `RESUME_RECREATING_ENVIRONMENT`, `…APPLICATION_TIER` | RG-scoped deployment; apps without custom-domain bindings; PostgreSQL **still stopped** | ≤ 60 min (ESTIMATE; managed environment creation) |
| 2 | — | Assert live `customDomainVerificationId` == manifest == authoritative `asuid` TXT. Mismatch → `FAILED_RESUME VERIFICATION_ID_CHANGED`. Evidence: identical across two environments in this subscription; not documentation-guaranteed. | — |
| 3 | `RESUME_AWAITING_DNS_ATTACH` | Publish exact CNAMEs; operator creates them, DNS-only | Human |
| 4 | `RESUME_DNS_PROPAGATING` | Authoritative NS returns the exact targets → `attachVerifiedAt`. Wait `≥ attachVerifiedAt + negativeTTL (1800 s, RUNTIME) + 120 s`, **and** 1.1.1.1, 8.8.8.8 and 9.9.9.9 return the exact target. | ≥ 32 min |
| 5 | `RESUME_BINDING_HOSTNAMES` | `hostname add` per hostname | ≤ 15 min |
| 6 | `RESUME_ISSUING_CERTIFICATES` | Managed certificate (CNAME validation), idempotent; poll ≤ 45 min per attempt; **max 2 attempts**. Before attempt 2: re-verify DNS, DNS-only mode, CAA absent or permits `digicert.com`. A failed certificate may be deleted (allowlist predicate: child of this environment's managed environment with `subjectName` in the environment's hostname set). | ≤ 100 min |
| 7 | `RESUME_BINDING_CERTIFICATES` | Bind `SniEnabled`; read back | ≤ 10 min |
| 8 | `RESUME_STARTING_DATABASE` | PostgreSQL start (late, to minimize human-wait cost) | ≤ 20 min |
| 9 | `RESUME_VERIFYING` | db-verify, health, 401, HTTPS (DNS-3), migration alert re-enabled | ≤ 30 min |
| 10 | `RESUME_AWAITING_AUTH_ATTESTATION` | Operator (H-3) | Human |

**Deadlines.**
- Automated segments total ≤ ~4.5 h (ESTIMATE).
- The **Resume operation deadline is 24 h** to accommodate the two human steps. Leases (20 min) are renewed by each continuation run.
- The Hibernate operation deadline is also 24 h (human detach + 900 s drain + deletion).
- Deadlines bound cost containment only. **They never shorten a DNS or certificate gate.** If a gate cannot complete before the deadline, the operation enters containment, not a shortened gate.

**Failure containment.** On a certificate failure or deadline:
- `FAILED_RESUME`;
- stop apps (non-destructive, under ownership);
- PostgreSQL stays or is stopped;
- the managed environment remains (≈ $0.030/h, ESTIMATE), with an operator alert;
- CNAMEs stay attached to live, unready targets, which is not dangling.

Recovery is a retry (from step 4) or a rollback (detach → DNS-1 drain → delete).

**TXT records.**
- `asuid.app` and `asuid.demo` exist and are protected: no AZCO writes, and they are byte-compared at every DNS gate.
- `asuid.api-dev` and `asuid.api-demo` are created once by the operator in I2-RT and then protected.

---

## 16. Monitor heartbeat (A-10, B-07, F-06)

| Element | Specification |
|---|---|
| Producer | Each restart-monitor run posts one record via the Logs Ingestion API to `NoetvaLifecycleHeartbeat_CL` through **its own environment's DCR** `dcr-noetva-heartbeat-<env>` |
| Attribution | The **DCR transformation hard-sets `Environment`** (e.g. `source \| project TimeGenerated, RunId, Outcome, PgState, LifecycleState, OwnershipCondition, Environment = "dev"`). Any client-supplied environment value is discarded. |
| Writer isolation | `id-lifecycle-<env>` has `Microsoft.Insights/dataCollectionRules/data/write` (Monitoring Metrics Publisher) **only on its own DCR**. A Dev writer can neither post through the Demo DCR (403) nor label a record as Demo (the transformation overrides). |
| Alert | Per-environment log search alert: count of `Outcome in ("OK","ACTION_TAKEN")` for `Environment=="<env>"` over **13 h** < 1; frequency 1 h; severity 1 → `ag-noetva-lifecycle`. Plus an alert on `OwnershipCondition=="OUTCOME_UNKNOWN"` older than 2 h. Auto-resolve. |
| Status | Status workflow prints `monitor OK / STALE` from the latest heartbeat (Log Analytics Reader on the lifecycle workspace only) |
| Negative tests | Dev writer → Demo DCR gives 403. Dev writer submitting `Environment="demo"` → stored as `dev`. Executed at V4-DEMO (requires the Demo DCR). At V4 (Dev-only), the attribution override is proven on the Dev DCR. |
| Operating expectations (not guarantees) | GitHub schedules are best-effort and auto-disable after 60 days of inactivity in public repositories. Expected detection ≤ ~14 h after the last good heartbeat. Expected operator response within 24 h via the H-2 manual procedure. Expected exposure per unmanaged PostgreSQL restart ≈ $0.017/h until stopped. **None of these is a guaranteed upper bound.** Escalation: heartbeat alert → operator; operator unavailable → budget forecast alert (H-14); Azure Monitor degraded → GitHub run-failure email and the weekly operator status review. |

The R0 storage-account transaction dead-man alert is withdrawn.

---

## 17. Information classification (B-08)

| Class | Definition | Allowed location |
|---|---|---|
| **PUBLIC-SAFE (PS)** | Already public by necessity, or of no security value | Repository, PR text, public workflow logs, attestations |
| **OPERATIONALLY-SENSITIVE (OS)** | Not a credential, but aids reconnaissance, targeting or identification | Protected per-environment Azure storage, Log Analytics. Masked in logs. Never in repo, logs or artifacts. |
| **SECRET (S)** | Credentials, keys, DSNs with passwords, HMAC keys, tokens | Key Vault (GitHub *secrets* only for masked IDs). Never read by the agent. |

| Field | Class |
|---|---|
| Environment and resource names, RG names, ACR login server, hostnames, custom CORS origins, `asuid` values, plain non-secret env flags, state names, timestamps, operation kinds, fencing tokens, GitHub run IDs | PS |
| Default `*.azurecontainerapps.io` FQDNs | PS today (public CNAME targets); stored OS after hibernation |
| Image digests (except the pinned verify-image digest committed as an integrity anchor) | OS |
| Subscription ID (committed only as SHA-256), tenant IDs, full resource IDs, subnet IDs, principal/client/object IDs, OIDC issuer/JWKS/audience, KV secret names/URLs, alert recipients (PII), fingerprints/HMACs/counts, zone exports, recreation records, manifests | OS |
| Secret values, DSNs, passwords, HMAC keys | S |
| Manifest SHA-256 (attestation subject; enters the public transparency log) | PS by design (hash of a high-entropy OS document) |

**Mandatory rules (static-checked at V1):**
- no committed recreation JSON;
- `az` output `-o none` or captured, never echoed;
- `::add-mask::` for subscription ID, tenant ID and resource IDs;
- no `set -x`;
- no `actions/upload-artifact` in `azure-*` workflows;
- status output limited to PS fields;
- subscription and tenant IDs stored as GitHub **secrets** for `dev` (RT-1).

**Existing exposure R-19.** The demo environment stores them as unmasked **variables**. Remediation happens in the Demo-track GH class.

---

## 18. Phase graph and authorization classes (A-12, F-07)

| Class | Scope |
|---|---|
| SRC | Repository source in an isolated worktree off `origin/main` |
| CP | Control-plane deploy/modify (`rg-noetva-lifecycle`, identities, roles, policy, DCR/alerts, budget) |
| **CP-LOCK** | Lock immutability policies (irreversible) |
| GH | GitHub environments, branch policies, protection, variables/secrets, workflow enable/disable |
| DNS | Operator Cloudflare change |
| DB | Database role creation/grants (`noetva_verify`) |
| SECRET | Operator creation of Key Vault secrets (values never seen by the agent) |
| AZ-ND | Non-destructive Azure mutations |
| AZ-ND-DEP | Additive deployments (verify job, image push) |
| AZ-ND-OPS | Lifecycle operations (adopt, baseline, start/stop, monitor) |
| AZ-D-DEV / AZ-D-DEMO | Destructive hibernation per environment |
| ENTRA | G-8 |
| **OPS-ACTIVATE** | Enable routine (non-controlled) hibernation and scheduled lifecycle operation |
| MERGE | Human merge of a specific PR |
| **P-1** | Separate CDD (§13.6) |

```
CDD-095 FREEZE PR → human MERGE
 → I1-SRC (SRC) → PR → CR-001 → human MERGE
 → P-1 (separate CDD; may run in parallel with I1-SRC; must complete before V4 security certification)
 → I1-RT-DEV: RT-1 GH (main-only branch policy, no admin bypass, reviewer, masked ID secrets, disable schedules)
              RT-2 CP (dev lifecycle plane, identities, roles, policy, DCR/alerts, budget $65)
              RT-3 SECRET (verify DSN + fingerprint key, dev KV)
              RT-4 AZ-ND + DB (PostgreSQL start under ownership; create noetva_verify; PostgreSQL stop)
              RT-5 AZ-ND-DEP (verify image push + job deploy; policy deny test)
              RT-6 GH (lifecycle vars; re-enable schedules)
              RT-7 AZ-ND-OPS (reconcile → adopt → BASELINE → Start → READY → Stop; ≥ 8 days DORMANT)
   → V4 (STOP on any §13.7 failure)
 → I2-SRC (after I1 merge) → MERGE → I2-RT-DEV (DNS, cert, one frontend rebuild, ACR locks, what-if parity) → V4-I2
 → I3-SRC → MERGE → I3-RT-DEV (CP, GH, AZ-D-DEV, DNS) → V5 → V6 (2 cycles; ≥ 8 days HIBERNATED)
 → Demo track (each separately authorized): I1-RT-DEMO → V4-DEMO → I2-RT-DEMO → I3-RT-DEMO → V7
 → CP-LOCK (separate) → V7-L locked-protection verification → OPS-ACTIVATE (separate; budget $25) → V8
```

**Controlled testing with unlocked immutability** is permitted only inside the explicitly authorized I1-RT/I3-RT Dev and Demo controlled-verification authorizations. It is bounded to those authorizations' gates (V4…V7), documented in each gate record, and ends at CP-LOCK.

Pushing branches or opening PRs triggers only `ci.yml`, which has no OIDC and no environment (SOURCE). Static check V1-S1 forbids push/PR triggers on `azure-*` workflows.

---

## 19. Exact Artifact Authorization

**No business Entities, Services, Value Objects or Enums are authorized.** Infrastructure and engineering artifacts only. No `frontend/**`, `backend/**`, OQI, `keycloak/**` or `docs/product/**` changes.

**Each phase list below becomes actionable only under its own separate authorization prompt.** This document does not itself authorize execution.

### 19.1 AZCO-I1 (SRC)

**MODIFY:**
- `infra/azure/lifecycle/lifecycle_controller.py`
- `infra/azure/lifecycle/lifecycle_cli.py`
- `infra/azure/lifecycle/test_lifecycle_controller.py`
- `infra/azure/lifecycle/az_lifecycle_ops.sh`
- `infra/azure/lifecycle-main.bicep`
- `infra/azure/modules/lifecycle-identity.bicep`
- `infra/azure/modules/lifecycle-role-assignment.bicep`
- `infra/azure/modules/lifecycle-state-storage.bicep`
- `infra/azure/main.bicep`
- `infra/azure/resources.bicep`
- `infra/azure/modules/container-apps-environment.bicep`
- `infra/azure/validation/lifecycle_static_checks.py` (build output outside the repository)
- `.github/workflows/azure-lifecycle-start.yml`, `-stop.yml`, `-status.yml`, `-extend.yml`, `-hold.yml`, `-nightly-sweep.yml`, `-restart-monitor.yml`
- `.github/workflows/azure-deploy.yml`
- `.github/workflows/azure-golden-demo-restore.yml` (execution-name tracking + DEPLOY-style ownership only)
- `infra/azure/README.md`
- `docs/deployment/azure/NOETVA-AZURE-ZERO-TO-DEPLOYMENT-GUIDE.md` (Parts 8, 38–45, 51; H-2 interim procedure)

**CREATE:**
- `.github/workflows/azure-lifecycle-reconcile.yml`
- `.github/workflows/azure-lifecycle-attest.yml`
- `infra/azure/lifecycle/ownership.py`
- `infra/azure/lifecycle/test_ownership.py`
- `infra/azure/db-verify/Dockerfile`
- `infra/azure/db-verify/verify_readonly.py`
- `infra/azure/db-verify/verify_spec_v1.json`
- `infra/azure/db-verify/test_verify_readonly.py`
- `infra/azure/db-verify/docker_verify_proof.sh`
- `infra/azure/db-bootstrap/003_create_verify_role.sql`
- `infra/azure/modules/container-apps-job-db-verify.bicep`
- `infra/azure/db-verify-deploy.bicep` (RG scope; verify job only)
- `infra/azure/modules/dbverify-identity.bicep`
- `infra/azure/modules/verify-exec-identity.bicep`
- `infra/azure/modules/verify-job-policy.bicep`
- `infra/azure/modules/lifecycle-heartbeat.bicep`
- `infra/azure/lifecycle/recreation_schema.json` (schema only; used in I2)

**Not in I1:**
- hibernation states and code, deletions, manifests;
- DNS automation, Cloudflare;
- stable domains, frontend rebuild, `app-tier-resume.bicep`;
- hibernation identities;
- `id-cicd` RBAC (P-1);
- staging, prod;
- `architecture/**`.

### 19.2 AZCO-I2 (SRC, prospective)

**CREATE:**
- `infra/azure/app-tier-resume.bicep` (RG scope; no PostgreSQL/network/KV/ACR/identity; no admin parameter)
- `docs/deployment/azure/DR-BOOTSTRAP-001.md`

**MODIFY:**
- `infra/azure/modules/container-app.bicep` (`workloadProfileName`, custom-domain binding type)
- `infra/azure/modules/container-apps-job-migration.bicep`, `…-golden-restore.bicep` (`workloadProfileName`)
- `infra/azure/environments/{dev,demo}/main.parameters.json` (PS values only)
- static checks; documentation (Part 27.1 as a reconciliation contract)

### 19.3 AZCO-I3 (SRC, prospective)

**CREATE:**
- `infra/azure/lifecycle/manifest_schema.json`
- `infra/azure/lifecycle/hibernation_targets.py`
- `.github/workflows/azure-lifecycle-hibernate.yml`, `azure-lifecycle-resume.yml`, `azure-lifecycle-dns-gate.yml`
- `infra/azure/modules/hibernation-identity.bicep`
- `infra/azure/modules/manifest-storage.bicep`

**MODIFY:**
- controller, CLI, ops, tests, static checks
- sweep/monitor/status workflows
- `lifecycle-main.bicep`
- documentation

---

## 20. Rollback and disaster recovery

| Scenario | Procedure |
|---|---|
| Failure before deletion | Re-attach DNS if detached (operator); abandon → DORMANT only with live proof all ephemeral resources exist |
| Failure mid-deletion | Retry (ensure-absent) or Resume from the verified manifest |
| Failure mid-Resume | Retry or rollback; containment per §15 |
| `OUTCOME_UNKNOWN` | `RECONCILE_MUTATION` (§12.3); no other mutation |
| Manifest unreadable or hash mismatch, or attestation unavailable | **STOP.** Fail closed. Exceptions only under separate governance authorization. |
| Image digest missing | STOP (prevented by ACR locks); a rebuild needs separate authorization |
| Certificate failure | §15 retries and containment |
| Subnet still linked | Bounded wait, then `FAILED_RESUME` (UNPROVEN platform behaviour) |
| Data fingerprint mismatch | `FAILED_*`; never READY; investigation; PITR restore only under separate DB authorization |
| Bootstrap needed after deletion | `DR-BOOTSTRAP-001` (G-4) |

---

## 21. Verification gates V0 … V8

| Gate | Class | Acceptance (all RUNTIME items UNPROVEN until executed) |
|---|---|---|
| V0 | SRC | Transition enumeration; ownership acquire/renew/expiry/takeover/OUTCOME_UNKNOWN matrix; fencing monotonicity; canonicalization per type; HMAC multiset (canonical digest-list encoding per §13.3); **duplicate-distribution test with unchanged total row count (e.g. `{A,A,B} → {A,B,B}`) must change `table_hmac`, `fk_hmac` for a child table without a PK, and `content_fingerprint`**; **physical row-order permutation with identical content and multiplicity must leave `table_hmac`, `fk_hmac` and `content_fingerprint` unchanged**; FK swap; manifest schema and scanner; guards incl. negative prod/staging/cross-env/lookalike IDs; L-11/14/15/19/20; `make lint typecheck test` |
| V1 | SRC | Static: every L-xx; V1-S1 (no push/PR triggers); V1-S2 (mutations only via `mutate_with_ownership`); no `job start` except `verify_job_start`; no start overrides; no `listkeys`/`listSecrets`; no `alert_suppression_set`; no staging/prod in AZCO paths; no Cloudflare tokens; credential-class/audience restriction in `verify_readonly.py`; log hygiene (§17); policy JSON validity; static-check output outside the repository; `make verify-architecture` |
| V2 | SRC | ETag-faithful shim (empty-ETag refusal, 412/409, TableNotFound vs ResourceNotFound). **Interleaving suite:** monitor vs START/RESUME/DEPLOY/BASELINE; **cancelled CLI mid-mutation → OUTCOME_UNKNOWN, no release**; **delayed ARM completion after lease expiry → no takeover until §12.3 prerequisites**; stale actor after takeover → no mutation; intent-write failure → no mutation; outcome-write failure → OUTCOME_UNKNOWN. Property: no conflicting PostgreSQL/app mutation without a valid token and a resolved prior intent. |
| **V3** | SRC + local Docker | Using the verify image against local compose Postgres with the 001 bootstrap roles plus 003: (1) SELECT coverage of all tables; (2) **INSERT, UPDATE, DELETE, TRUNCATE, COPY FROM, `nextval`, CREATE/ALTER/DROP TABLE, CREATE SCHEMA, CREATE FUNCTION, CREATE TEMP TABLE all rejected (SQLSTATE 42501) on disposable test data, including after `SET default_transaction_read_only=off`**; (3) the privilege self-attestation passes, and fails when a write grant is injected; (4) two runs give an identical fingerprint; (5) a single non-key attribute change changes `table_hmac` and `content_fingerprint`; (6) an FK re-parent and a parent swap change `relationship_digest`; (7) duplicate rows in a no-PK table are counted with full multiplicity. Two required tests: (a) **changing duplicate distribution with unchanged total row count (e.g. `{A,A,B} → {A,B,B}`) changes `table_hmac`, the `fk_hmac` of an applicable no-PK child table, and `content_fingerprint`**; (b) **changing only physical row order (e.g. re-insertion in a different order or `CLUSTER`), with content and multiplicity unchanged, leaves all three unchanged**; (8) a partitioned table is covered once per row; (9) an unsupported type fails closed; (10) `other_sessions_count` detects a second session while the query text is `<insufficient privilege>`; (11) the output scan shows no row values. Local images, containers and volumes are removed afterwards. I2 adds the stable-origin frontend proof and the golden OQI smoke test. |
| V4 | I1-RT-DEV | Real 412; Dev identity → foreign-scope write refused; reconcile → adopt; BASELINE; Start → READY → Stop with fingerprints; **§13.7 security set** (STOP rule); P-1 effective RBAC; real concurrent monitor-vs-Start; real cancelled-mutation → OUTCOME_UNKNOWN → RECONCILE_MUTATION; heartbeat ingestion, DCR attribution override, alert fire/resolve, cost meters; reviewer gate and branch policy observed; attestation capability on a non-sensitive test subject; **≥ 8 consecutive days DORMANT incl. one real auto-restart detected and re-stopped by the monitor** |
| V4-I2 | I2-RT-DEV | `api-dev` certificate + HTTPS; single frontend rebuild (bundle scan); `what-if` of `app-tier-resume.bicep` vs live: no changes |
| V4-DEMO | I1-RT-DEMO | V4 set on Demo, plus **cross-environment negative tests** (Dev ↔ Demo table, containers, DCR) |
| V5 | I3-RT-DEV | Manifest attested, read back, verified; ACR locks; DNS-1 timestamps; allowlisted deletions only; `ME_*` RG/LB/PIP absent; permanent inventory hash equal; ownership held throughout |
| V6 | I3-RT-DEV | §15 step evidence; same digests; HTTPS; operator auth attestation; CDD-076 negative suite; tenant isolation; fingerprint equality; zero migrate/bootstrap/restore starts; two cycles; **≥ 8 days HIBERNATED incl. one real auto-restart re-stopped** |
| V7 | Demo track | V5/V6 on Demo; H-13 respected; golden thread read-only; golden restore not executed |
| **V7-L** | after CP-LOCK | Immutability policies `Locked`; an overwrite/delete attempt of an existing version is denied; read-back verified |
| V8 | after OPS-ACTIVATE (read-only) | ≥ 1 full billing month + 5 days; Cost Management by UsageDate; no `ME_*` meters on hibernated days; residual within the §22 band ±10%; heartbeat reliability ≥ 95%; runbook complete |

**Truth rule.** Unit, shim, static and Docker results are never reported as Azure-runtime-proven.

---

## 22. Cost estimates (ESTIMATE unless marked)

| Line (USD/month) | Nov actual | After I1 (Dev automated; Demo operator-managed) | After I3 operational (both HIBERNATED) |
|---|---|---|---|
| DR subtotal (COST-ACTUAL components) | 86.04 | 61.56 (requires the operator also to keep Demo PostgreSQL stopped) | 18.35 |
| Lifecycle storage (tables, versioned blobs, evidence) | — | 0.05–0.30 | 0.05–0.30 |
| Heartbeat log alerts (1 → 4 rules incl. OUTCOME_UNKNOWN) + ingestion | — | 1.0–3.0 | 2.0–6.0 |
| Policy assignment, budget alerts | — | 0.00 | 0.00 |
| db-verify executions (Consumption; within free grant) and verify image storage | — | ~0.00 | ~0.00 |
| PostgreSQL restart exposure (operating expectation, **not a bound**) | — | ~0.5 (dev) + Demo operator-dependent | ~1.0 |
| Verification and baseline PostgreSQL minutes | — | ~0.05 | ~0.05 |
| **Idle steady-state band** | **86.04** | **~63.2–65.0** | **~21.5–25.7** |

- Budgets: $65 after I1 and $25 after operational activation (H-14). The post-I3 upper band touches $25; the forecast alert is therefore expected to be informative, and V8 reconciles the real alert meters.
- Realistic idle annual savings: **≈ $724–$774** = (86.04 − 25.7) × 12 to (86.04 − 21.5) × 12. The gross target of $812.28 is not attainable once mandatory monitoring is included.
- Active hibernation-cycled usage adds ≈ $0.047 per environment-hour.

---

## 23. Risk register

| ID | Risk | Control / status |
|---|---|---|
| R-2 | PostgreSQL auto-restart (next ≈ 2026-12-09 07:05 UTC) before monitors are certified | H-2 operator procedure, per environment |
| R-9 | Subnet service-association link lingers | Bounded wait; UNPROVEN |
| R-10 | Certificate latency or failure | §15 |
| **R-11** | `id-cicd` Contributor: job write/start/override, `listSecrets` (incl. db-bootstrap inline credentials), identity assignment, resource deletion | **P-1 prerequisite** for the verify-job guarantee; the broader remediation remains separately governed (H-11). Not accepted silently. |
| R-12 | Real Table semantics differ from the shim | V4 |
| R-16 | No Azure-side fencing (§12.5) | Disclosed residual; V2/V4 |
| R-17 | Policy, P-1 or execution-evidence controls not provable | **V4 STOP** (no fallback) |
| R-18 | Manual Cloudflare error | Authoritative verification; `asuid` byte-compare |
| R-19 | Demo IDs stored as unmasked GitHub variables | Demo-track GH remediation |
| R-20 | Public scheduled workflows auto-disable after 60 days of inactivity | Heartbeat alert |
| R-21 | Canonicalization compatibility across versions | Client-side typed canonicalization; major-version or image change means STOP for reconciliation |
| R-22 | BASELINE certifies post-manual-stop state only | Recorded |
| R-23 | Single-operator self-approval | Accepted (H-7); recorded per gate |
| R-24 | Verification-ID scope assumption | Fail-closed check |
| R-25 | State and ownership share a per-environment table | UNINITIALIZED recovery; per-environment blast radius |
| R-26 | Operator or other out-of-protocol actors not fenced | Runbook "never" list; P-1 |
| R-27 | Azure platform-internal DB sessions unknown | Allowlist discovered at V4 via governed source change; unknown means refuse |

---

## 24. Architecture-drift assessment

- **Business architecture:** no change. Constitution, RFC, logical and physical model, attribute dictionary and OQI semantics are untouched. RFC-011 terminology is not applicable (no cognitive records).
- **Modular monolith:** unchanged. No microservice. db-verify is an infrastructure executor with a dedicated minimal image, following the `db-bootstrap` image precedent.
- **Infrastructure:** the existing lifecycle framework (controller → CLI → ops script → workflows; Bicep modules) is **extended, not replaced**. Additions: per-environment isolation, the ownership protocol, the verify capability, the heartbeat workspace and DCR, and (I3) hibernation.
- **Governance drift recorded:** an unregistered lifecycle precedent (absorbed by LG-1); registry normalization pending (out of scope, H-1); CDD-087 §23/§25 amended by reference (LG-2).

---

## 25. Operator runbook requirements

The deployment guide (Parts 8, 27.1, 38–45, 51) and `infra/azure/README.md` must provide the items below. Each must be labelled SOURCE-PROVEN or RUNTIME-PROVEN and carry its authorization class.

1. States, UNINITIALIZED, `OUTCOME_UNKNOWN`, adoption, abandon.
2. Start / Stop / Baseline / Hibernate / Resume, with expected durations. Resume can take up to the 24 h deadline including human steps. H-13 lead time ≥ 2 h.
3. DNS gates: DNS-only mode; never touch `asuid.*`, apex, `www` or MX; drain and propagation waits.
4. Failure playbooks per state and per §20.
5. Heartbeat, `OUTCOME_UNKNOWN` and budget alert responses (operating expectations).
6. Cost verification by UsageDate and ingestion latency.
7. `DR-BOOTSTRAP-001` and the PostgreSQL PITR reference.
8. Reviewer-gate use, with the self-approval acknowledgement (H-7).
9. The "never" list:
   - no Portal or CLI manual deletes or app starts/stops outside workflows;
   - no `ME_*` edits;
   - no ACR unlocks;
   - no Cloudflare proxying of application records;
   - no API tokens;
   - no attestation waivers.
10. **H-2 interim procedure:** a daily `az postgres flexible-server show --query state` for each non-certified environment, plus a manual stop.

---

## 26. Process attestation (freeze phase) and final status

**Repository changes in this freeze:**
- one new document (this file);
- one row added to `architecture/INDEX.md` "Governed implementation work orders".

**Nothing else was touched:** no release manifest regeneration; no infra, workflow, application or OQI change; no Azure, GitHub settings, Cloudflare, credential or database change; no workflow dispatch.

Read-only evidence gathered across DR, G, G-R1 and G-FINAL included Azure resource, RBAC and policy-alias queries, Cost Management queries, GitHub API reads and public DNS queries. No secret values were retrieved.

**Final status:** CDD-095 v1.0 **FROZEN**. Implementation **NOT STARTED**. The next actions each require separate authorization:
- human merge of this governance PR;
- AZCO-I1 (SRC);
- P-1 (its own CDD).
