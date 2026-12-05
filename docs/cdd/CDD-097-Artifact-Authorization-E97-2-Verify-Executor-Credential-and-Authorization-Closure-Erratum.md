# CDD-097 — Artifact Authorization Erratum E97-2: Verify-Executor Credential and I3 Authorization Closure

Version: 1.0
Status: **APPROVED FOR SUBMISSION** (governance-only PR). Owner decisions: NOETVA-AZCO E97-2 Final Governance Resolution §1, and E97-2 Final Permission Authorization §1.
- **Approved:**
  - E97-2(a);
  - E97-2(b), including the G-3 restricted evaluator;
  - E97-2(c), expanded Option A with **P-1…P-7 (P-7 mandatory)**;
  - E97-2(d);
  - all 38 adversarial mutants (22 from E97-1, 16 from E97-2).
- **Rejected:** Option B.
- **Scope:** this is **governance authorization only.** It grants no live Azure permission and authorizes no deployment.

Precedent: companion erratum, never an in-place rewrite (`CDD-046-QualityRule-Ownership-Erratum.md`; `CDD-097-Artifact-Authorization-E97-1-I3-Static-Check-Erratum.md`).
Amends:
- `CDD-097` §15.1 (one added MODIFY bullet);
- E97-1 C-5 (clarified and strengthened);
- `CDD-097` §8 E-10 (evidence contract);
- `CDD-097` §14 (`id-lifecycle` read-only delta P-1…P-7, §4.2) and §15.1 (implementation files, §4.9);
- `CDD-097` §17 (two supersession records for CDD-096 tables that CDD-097 §14 already changed).

Frozen texts are not edited.
Classification: **AUTHORIZATION CORRECTION ONLY.** No runtime action. The only new Azure permissions are the seven read-only operations P-1…P-7 for `id-lifecycle-<env>`, each at the exact scope of §4.2. Their live grant happens only at a separately authorized runtime phase.

**Evidence labels.**
- **SOURCE:** `origin/main` `029270b` and the preserved I3 work-in-progress checkpoint.
- **DOC:** vendor documentation.
- **UNPROVEN:** a named runtime gate.

---

## 1. Revalidated baseline

| Item | Value |
|---|---|
| `origin/main` | `029270b28b48ca596d46cbf060c9faf1b2e0c7df` (PR #262, E97-1) |
| PR #260 (I2) | OPEN, head `d3060f32ec8c121cccf467dfd84eb6f228ae34c8` |
| I3 worktree | `../CTEC-azco-i3`, branch `infra/azco-i3-deep-hibernation`, HEAD `1f8eebb`. 16 modified + 8 untracked files, preserved in the local checkpoint `refs/azco-checkpoints/i3-wip` = `198dddb`, never pushed (§8). |
| E97-2 governance branch | `governance/azco-cdd-097-e97-2` (worktree `../CTEC-azco-e972`). Earlier local drafts: `50e4e06`, `0e41b3f`. |
| Registry | CDD-095, CDD-096 and CDD-097 FROZEN; E97-1 linked on the CDD-097 row |

## 2. E97-2(a) — verify-executor credential for Resume (approved)

### 2.1 Exact authorization

Add to CDD-097 §15.1 MODIFY:

> `infra/azure/modules/verify-exec-identity.bicep`: add exactly the string `'azure-lifecycle-resume.yml'` to `verifyWorkflowFiles`, with only the mechanically necessary syntax. **Nothing else in this module may change:**
> - no role;
> - no role assignment;
> - no scope;
> - no wildcard;
> - no other workflow;
> - no change to the existing credential subjects, issuer, audience, name pattern or `@batchSize(1)`.

### 2.2 Resulting credential (per `<env>` ∈ {dev, demo})

| Field | Value |
|---|---|
| Name | `gh-<env>-azure-lifecycle-resume` |
| Issuer | `https://token.actions.githubusercontent.com` (unchanged contract) |
| Audience | `api://AzureADTokenExchange` (unchanged contract) |
| Subject | `repo:manoj96-alt@65677204/CTEC@1325924161:environment:<env>:job_workflow_ref:manoj96-alt/CTEC/.github/workflows/azure-lifecycle-resume.yml@refs/heads/main` (CDD-096 §7.1 format) |
| Credential count on `id-verify-exec-<env>` | 3 → **4** (Azure limit 20) |

### 2.3 Trust-boundary analysis

- **RBAC.** The new credential **expands the authentication trust boundary** of `id-verify-exec-<env>` to every job of `azure-lifecycle-resume.yml` that runs on `refs/heads/main` inside GitHub environment `<env>`. GitHub OIDC binds a workflow file, not a job. Its **Azure authority is unchanged:**
  - start/read of the db-verify job (job-scope role, re-applied by the operator at the access checkpoint);
  - read-only RG facts;
  - ownership-table write;
  - state-table read;
  - evidence read.
- **Uses inside Resume.** Exactly two:
  - (i) the `verify_job_start` unit at `RESUME_VERIFYING`. The I3 guard requires the protected intent, fence, RESUME owner and state.
  - (ii) the CDD-097 §10.2(e) read of db-verify.

  A C-4 structural check pins the `VERIFY_EXEC` login to the jobs containing exactly those two operations (implementation obligation, §6.2). In each such job, that operation is the only `VERIFY_EXEC` use, and no other job of the file may contain the login step.
- **What the static check is, and is not.** It is a **repository-side control**. It constrains what reviewed `main` code does. It is **not** an identity-provider-enforced job-level trust boundary: Entra ID accepts a token from **any** job of `azure-lifecycle-resume.yml` on `main` in environment `<env>`. The authentication trust boundary is therefore **workflow-level**, and this erratum states that expansion explicitly. The static check reduces the *used* surface; it does not reduce the *accepted* surface.
- **Enforcement holds:**
  - the immutable repository prefix (CDD-096 E-04);
  - `job_workflow_ref` bound to `refs/heads/main`;
  - environment binding behind the RT-1 main-only branch policy with a required reviewer;
  - workflow code changes only through reviewed PRs.
- **Residual (unchanged class).** A compromised `main` Resume workflow could use the verify executor's authority. That equals the existing exposure of the Start/Stop/Reconcile credentials (CDD-096 R-P1-5), and nothing new is granted.
- **UNPROVEN until RT-P1-4.** GitHub OIDC claim compatibility, including emission of `job_workflow_ref` for top-level jobs and subject matching, is unproven until RT-P1-4 actually passes (CDD-096 §7.5 STOP rule applies unchanged). No document may state otherwise before then.
- **CDD-095 G-5 preserved.** Only the verify executor starts db-verify; the hibernation identity never holds `jobs/start`.
- **CDD-096 login-matrix guarantee preserved.** `P1-verify-exec-credentials-match-login-matrix` passes unchanged once the list entry exists.

**Result:** the existing credential design enforces the intended **Azure authority** boundary unchanged. The **authentication** boundary is explicitly widened to workflow level, with a repository-side usage constraint. No architectural STOP arises from (a).

## 3. E97-2(b) — inline-Python and interpreter safety (approved, including G-3; frozen)

### 3.1 Clarified and strengthened rule (replaces the "heredoc-generated scripts" clause of E97-1 C-5)

**Scope.** In the I3 corpus (`az_lifecycle_ops.sh`, every `azure-lifecycle-*.yml` run block, the production Python modules):

1. **No executable script generated at runtime.**
   - No unquoted (expanding) heredoc fed to any interpreter or shell.
   - No script written to a file and then executed.
   - No `bash -c`/`sh -c` (unchanged).
2. **Inline Python.** Every inline Python program is permitted **only if its AST passes the deny rules**. This covers `python3 -I -c '…'` and quoted heredocs `python3 -I - <<'X'`. The deny rules forbid:
   - imports or `__import__` of `subprocess`, `os`, `sys` (except `sys.argv`), `socket`, `urllib`, `http`, `requests`, `ctypes`, `importlib`, `shutil`, `asyncio`, `multiprocessing`, `pty`, `pathlib` (writing), `builtins`;
   - calls to `eval`, `exec`, `compile`, `open` in write mode, `getattr`/`setattr` with non-literal names;
   - attribute access to dunder names;
   - any string literal containing an `az` or `gh` command line.
3. **The `lc_json` evaluator (closure finding G-3).** `lc_json` is the frozen I1 helper. Today it executes `eval(sys.argv[2])`, an **arbitrary-code channel** that an expression such as `__import__('os').system(…)` could use to bypass the C-1 classifier (SOURCE: `az_lifecycle_ops.sh:34`; the I3 work-in-progress used `__import__` through it).
   - **Rule (frozen).** `lc_json` evaluates its expression with a **tree-walking interpreter** over `ast.parse(expr, mode="eval")`. It never calls `eval`, `exec` or `compile`, and it never builds a code object. Validation is **default-deny**: any node type, name, attribute or call not listed below is refused **before** evaluation, with a non-zero exit and nothing printed.
   - **Permitted grammar.** This is exactly the union required by the I1 call sites on `main`, plus the I3 needs that fit inside it:
     - literals (`str`, `int`, `float`, `bool`, `None`) and tuple, list and dict displays;
     - the name `d` and comprehension target names (plain names only);
     - subscripts with constant or name index and slices;
     - `BoolOp` `and`/`or`, `UnaryOp` `not`/`-`, and `IfExp`;
     - `Compare` with `== != < <= > >= in not in is is not`;
     - generator, list and set comprehensions with plain-name targets and `if` filters;
     - calls **only** to `len str int float bool sorted list tuple set sum min max any all` (builtins taken from a fixed table, never from `__builtins__`);
     - the method `.get(k[, default])` on any value;
     - the methods `.join(iterable)`, `.lower()`, `.upper()`, `.startswith(s)`, `.endswith(s)` and `.split(s)` on a `str` value;
     - the methods `.keys()`, `.values()` and `.items()` on a `dict` value.
   - **Refused (non-exhaustive; default-deny governs):**
     - any attribute not named above, and any name or attribute beginning with `_`;
     - `import` and `__import__`;
     - `lambda`, walrus, starred arguments, keyword arguments, f-strings, and `await`/`yield`;
     - `getattr`, `setattr`, `open`, `type` and `vars`.
   - **Output.** Unchanged from I1: `""` for `None`, JSON for dict or list, otherwise `str(r)` (so booleans print `True`/`False`).
   - **Static rule:** every literal expression argument of `lc_json` in the whole lifecycle corpus (I1 and I3) validates under the grammar.
   - **Regression (mandatory).** Every I1 call site on `main` returns byte-identical output. I1 V1 static (71), V2 shim (≥ 84), I2 (26 + 38) and CDD-096 (43) stay green with no test edited.
4. **Other interpreters.**
   - `jq` (no process execution) is permitted.
   - `awk` is permitted only without `system(`, `| getline` or `print |`.
   - `sed` is permitted only without the `e` and `w` commands.
   - `perl`, `ruby`, `node`, `bash`/`sh` as interpreters, `find -exec`, `xargs`, `env <cmd>`, `nohup`, `timeout <cmd>` and `watch` are prohibited.
5. **Command position.** The command word of every simple command is a literal identifier: no quotes, escapes, `$'…'` or expansions. The only exceptions are the two sanctioned dispatch sites of E97-1 C-5.

### 3.2 Adversarial verification (permanent mutants; each must be rejected)

1. A heredoc that imports `subprocess`.
2. `__import__('os').system`.
3. `eval`/`exec`/`compile` in inline Python.
4. An unquoted heredoc to `python3`.
5. A script written to a file and then executed with `bash`.
6. A string literal containing `az containerapp delete`.
7. An `lc_json` expression using `__import__`.
8. An `lc_json` expression using a dunder attribute.
9. `lc_json` restored to plain `eval`.
10. `awk 'BEGIN{system("az …")}'`.
11. `sed -e 's/x/y/e'`.
12. `perl -e`.
13. `find … -exec`.
14. `"a"z containerapp delete` (a quoted command word).
15. `$'\x61z' containerapp delete`.
16. `timeout 60 az containerapp delete`.

Plus, mandatory and permanent:
- **all 22 E97-1 mutants** (E97-1 C-9), unchanged;
- a **runtime refusal test**: the evaluator, invoked as the real helper, refuses `__import__`, dunder attributes, `().__class__`, lambdas, calls to non-table builtins and non-listed methods, each with a non-zero exit and no output;
- a **runtime equivalence test**: every I1 expression yields the pre-change output.

**Guarantee.** A permitted data-processing heredoc or expression cannot start a process, import an execution module or execute generated code. It therefore cannot become an alternative Azure or GitHub mutation path, and the E97-1 structural and AST guarantees are not weakened. No I1 safety check is removed or relaxed.

## 4. E97-2(c) — persistent-inventory evidence contract (expanded Option A; approved)

**Owner decision** (Final Permission Authorization §1):
- Expanded Option A is approved, with **P-1…P-7 all mandatory** (P-7 included).
- Option B stays rejected.
- This is **governance authorization only.** It grants no live Azure permission and authorizes no deployment.

### 4.1 Required coverage (frozen sources)

| Source | Statement |
|---|---|
| CDD-097 §8 E-10 | "sorted PERMANENT IDs + `provisioningState`"; recomputed at V5 and at Resume |
| CDD-095 §9 | PERMANENT class: RG; PostgreSQL server + `ctec` DB + configs; VNet + subnets; private DNS zone + link; Key Vault + secrets; ACR + manifests; identities (`id-frontend`, `id-backend`, `id-migration`, `id-cicd`, `db-bootstrap-identity`, `id-dbverify-<env>`); role assignments; workload Log Analytics workspace; action group; metric alerts; alert-processing rule; budget; `NetworkWatcherRG`; `rg-noetva-identity-<env>` (CIAM); `rg-noetva-lifecycle` and contents |
| CDD-095 V5 | "permanent inventory hash equal" |
| `infra/azure/modules/postgresql.bicep` (`main`) | The governed configurations: `require_secure_transport = 'on'` and `azure.extensions = 'pgcrypto'` |

**Integrity classes.** These are kept strictly separate. A class is claimed only for the rows and fields marked, and only from the evidence named.
- **E (existence):** the resource exists under its canonical ID, and its ARM `provisioningState` is as captured.
- **C (configuration):** named configuration fields equal the captured value or the frozen declared value.
- **D (data):** the contents equal a trusted reference.
- **A (access):** principal, role and scope bindings, identity attachments, and policy enforcement are as captured or declared.

**The E-10 inventory hash establishes E only.** Rows marked C or A carry extra fields that the hash covers, so the hash also establishes C or A **for those fields**. D is never established by the hash.

### 4.2 Authorized read permissions (P-1…P-7) — final matrix

Common terms for every row:
- **Identity:** `id-lifecycle-<env>` only.
- **Actions:** read only. No `dataActions`, no `notActions` reliance, no wildcard, no write, no delete.
- **Excluded:** every `*/action` other than those already frozen.

Operation names are reconciled with the Azure RBAC permission reference. Description strings are quoted from it.

| ID | Exact operation | Documented semantics (DOC) | Exact scope | Covers | API used (read) | Role vehicle |
|---|---|---|---|---|---|---|
| P-1 | `Microsoft.Resources/subscriptions/resourceGroups/resources/read` | "Gets the resources for the resource group." Backs `GET {rg}/resources` (Resources – List By Resource Group), paged by `nextLink`, with `$expand=provisioningState` | `rg-noetva-<env>` | top-level **E** only | `az resource list --resource-group` (follows `nextLink`) | `lifecycleOperatorRole` (already assigned at `rg-noetva-<env>`) |
| P-2 | `Microsoft.Network/virtualNetworks/subnets/read` | "Gets a virtual network subnet definition" | the **`snet-postgres` subnet** resource | R7 | `az network vnet subnet show` | new single-action role, assigned at the subnet |
| P-3 | `Microsoft.Network/privateDnsZones/virtualNetworkLinks/read` | "Get the Private DNS zone link to virtual network properties, in JSON format." | the **`…-pg-dns-link`** link resource. **Fallback, at most:** the containing private DNS zone (§4.2.1) | R9 | `az network private-dns link vnet show` | new single-action role, assigned at the link |
| P-4 | `Microsoft.KeyVault/vaults/secrets/read` | "View the properties of a secret, but not its value." | the environment Key Vault `…-kv` | R12 | ARM control plane `GET {vault}/secrets?api-version=2023-07-01` via `az rest --method get` (follows `nextLink`) | new single-action role, assigned at the vault |
| P-5 | `Microsoft.Consumption/budgets/read` | "List the budgets by a subscription or a management group." Budgets – List takes `{scope}` = "the fully qualified Azure Resource manager identifier"; the documented budget IDs and notification rules include resource-group scope | `rg-noetva-<env>` | R23 | `az rest --method get` on `{rg}/providers/Microsoft.Consumption/budgets` (follows `nextLink`) | `lifecycleOperatorRole` |
| P-6 | `Microsoft.Authorization/policyAssignments/read` | "Get information about a policy assignment." | `rg-noetva-<env>`. A role assignment cannot target the extension resource itself. | R18 | `az policy assignment show --name azco-db-verify-<env> --resource-group` | `lifecycleOperatorRole` |
| P-7 | `Microsoft.DBforPostgreSQL/flexibleServers/configurations/read` | read of server parameters (one ARM proxy resource per parameter) | the environment PostgreSQL flexible server `…-pg` | R4 (C) | `az postgres flexible-server parameter show --name <param>` | new single-action role, assigned at the server |

**Role-assignment scope support (DOC).** Azure RBAC documents four scope levels (management group, subscription, resource group, resource). The resource scope format explicitly includes `{resourceType}/{resourceSubType…}`, with a child resource (a blob container) as the example. Subnet and link scopes are therefore **documented as valid in form**. Acceptance of the link scope is **runtime-UNPROVEN**.

#### 4.2.1 P-3 fallback (pre-authorized, bounded)

- **Trigger:** if, and only if, ARM rejects the link-scope assignment during the separately authorized I3-RT deployment. Evidence is the error code from the deployment or what-if.
- **Permitted change:** the single P-3 assignment's `scope` changes from the link to its containing private DNS zone. Role, action, principal and every other assignment stay unchanged.
- **Process:** a one-line governed source change, with the evidence recorded in the I3-RT report.
- **Limit:** no scope above the zone is ever authorized.

### 4.3 Key Vault metadata-only analysis (P-4)

| Property | Analysis |
|---|---|
| Value retrieval impossible by RBAC | A secret value needs the **data action** `Microsoft.KeyVault/vaults/secrets/getSecret/action` ("Gets the value of a secret."). P-4 is a control-plane `action`. No AZCO role may contain any `Microsoft.KeyVault/*` data action (static rule S-KV-1). |
| Value retrieval impossible by API | Only the ARM control-plane secrets API is used. Its `SecretProperties.value` is documented: "'value' will never be returned from the service, as APIs using this model are intended for internal use in ARM deployments." |
| Defence in depth (fail closed) | The capture parses each item through a **field allowlist** (`id`, `properties.attributes.enabled`, `properties.attributes.updated`). If any item contains a `properties.value` key, the capture **refuses**, stores nothing and prints only the refusal code `E10-KV-VALUE-PRESENT`. No secret name, value, URI or attribute is printed. |
| Data plane forbidden | The I3 corpus may not invoke `az keyvault secret …` (any verb), `az keyvault key|certificate …`, `az rest` against `*.vault.azure.net`, or `secrets/readMetadata/action` (static rule S-KV-2). |
| No mutation / policy expansion | No create, set, delete, recover, purge, backup or restore. No `vaults/write` or `accessPolicies/*`. The vault stays RBAC-authorized (`enableRbacAuthorization: true`). |
| Metadata minimization | `contentType`, `tags`, `secretUri`, `secretUriWithVersion`, `attributes.created`, `exp` and `nbf` are **not captured**. Rows enter only the normalized E-10 document, which is never printed. The manifest and state row store only SHA-256 digests (whole document, per login, per row). Secret *names* already appear in the CDD-097 E-4 manifest references, so nothing new is disclosed. |
| What `updated` proves | A new secret version or an attribute change alters `updated`, so the hash detects it (C-metadata). It does **not** prove value integrity (no D). |
| STOP rule | If at runtime the selected API returns a value, or the permission proves broader than metadata read, I3-RT **STOPs**. No broader permission may be substituted. |

### 4.4 PostgreSQL configuration verification contract (P-7, mandatory)

| Item | Specification |
|---|---|
| Authoritative contract | The two values declared in `postgresql.bicep` on `main`: `require_secure_transport = 'on'` and `azure.extensions = 'pgcrypto'`. The implementation holds them as constants. A static check (S-PG-1) asserts that the constants equal the Bicep declarations. **No new value, no captured baseline, no trust semantics.** |
| When | At `RESUME_VERIFYING`: after PostgreSQL start reports `Ready` (R-ISO-1/2; applications are already stopped), **before** `verify_job_start`, and therefore before any application start (R-ISO-3). Never while PostgreSQL is stopped. Never at Hibernate capture. |
| Read | `az postgres flexible-server parameter show` for each of the two names (P-7), LIFECYCLE login |
| Comparison | `require_secure_transport`: case-insensitive equal to `on`. `azure.extensions`: the comma-separated, trimmed, lower-cased set equals `{pgcrypto}`. |
| Failure (fail closed) | Missing, unreadable, throttled or mismatched → record `configVerification=FAILED` with the reason code (no values printed) → `FAILED_RESUME` → containment (applications stay stopped; PostgreSQL is stopped). The db-verify job is not started. |
| Record | `i3_record … pgConfigVerified` (operation-scoped, fenced), required before the `verify_job_start` unit's guard accepts the intent |
| Unchanged | The trusted fingerprint (F9/E-11), operation-specific db-verify, the exclusive verify-executor database-verification authority and the single integrity-failure writer |

### 4.5 Permanent-resource evidence matrix (24 rows; updated for P-1…P-7)

Canonical ID = full ARM ID `/subscriptions/{s}/resourceGroups/rg-noetva-<env>/providers/<type>/<name>` (names per the frozen Bicep modules), compared per §4.6.

Logins: **L** = LIFECYCLE, **H** = HIBERNATION, **V** = VERIFY_EXEC (db-verify).

Status keys:
- **DOC/V5:** documented, runtime-unproven until V5.
- **SRC:** enforced in merged source; runtime-unproven.

| # | Resource | Classes (fields) | Login | Read | Evidence-field allowlist | Permission | Auto / Op | Failure | Status |
|---|---|---|---|---|---|---|---|---|---|
| R1 | `rg-noetva-<env>` | E | L | `az group show` | `id`, `provisioningState` | EX `resourceGroups/read` | Auto | refuse | DOC/V5 |
| R2 | PostgreSQL server | E. `state` is excluded (start/stop is permitted). | L | P-1 list + `flexible-server show` | `id`, `type`, `provisioningState` | P-1 + EX | Auto | refuse | DOC/V5 |
| R3 | `ctec` database | **D** (implies E) | V | F9 fingerprint (E-11 at Hibernate entry; `RESUME_VERIFYING` at Resume) | fingerprint, `dataVerifiedOperationId` | EX | Auto | integrity failure → no deletion / FAILED_RESUME | SRC (I1 F9) |
| R4 | PostgreSQL configs `require_secure_transport`, `azure.extensions` | E (inherent to R2); **C** per §4.4 at Resume only | L | `parameter show` | `name`, `value` (compared, not stored) | **P-7** | Auto | §4.4 | DOC/V5 |
| R5 | VNet `…-vnet` | E | L | P-1 list | `id`, `type`, `provisioningState` | P-1 | Auto | refuse | DOC/V5 |
| R6 | `snet-container-apps` | E + C (`delegations[].serviceName`, `addressPrefix`) | H | `vnet subnet show` | `id`, `provisioningState`, those fields | EX (H, CDD-097 §14) | Auto | refuse | DOC/V5 |
| R7 | `snet-postgres` | E + C (as R6) | L | `vnet subnet show` | as R6 | **P-2** | Auto | refuse | DOC/V5 |
| R8 | private DNS zone `…postgres.database.azure.com` | E | L | P-1 list | `id`, `type`, `provisioningState` | P-1 | Auto | refuse | DOC/V5 |
| R9 | DNS link `…-pg-dns-link` | E + C (`virtualNetwork.id` = R5, `registrationEnabled`) | L | `private-dns link vnet show` | `id`, `provisioningState`, those fields | **P-3** | Auto | refuse | DOC/V5 (scope: §4.2.1) |
| R10 | NAT gateway, NAT public IP | E | L | P-1 list | `id`, `type`, `provisioningState` | P-1 | Auto | refuse | DOC/V5 |
| R11 | Key Vault `…-kv` | E | L | P-1 list | `id`, `type`, `provisioningState` | P-1 | Auto | refuse | DOC/V5 |
| R12 | Key Vault secret objects | E + C-metadata (`enabled`, `updated`). **D not established.** | L | ARM secrets list (§4.3) | `id`, `attributes.enabled`, `attributes.updated` | **P-4** | Auto | refuse; `E10-KV-VALUE-PRESENT` | DOC/V5 |
| R13 | ACR | E | L | P-1 list | `id`, `type`, `provisioningState` | P-1 | Auto | refuse | DOC/V5 |
| R14 | referenced ACR manifests | E + C (`deleteEnabled=false`, `writeEnabled=false`) | H | E-7 read-back | digest, lock attributes | EX | Auto | refuse | data actions UNPROVEN (V5) |
| R15 | diagnostic settings on the vault and ACR | E + C (`workspaceId` = R19) | H | `diagnosticSettings` GET | `id`, `workspaceId` | EX (H, RG-inherited) | Auto | refuse | DOC/V5 |
| R16 | identities ×6 | E + A (`principalId`, which detects re-creation) | L | P-1 list + identity show | `id`, `provisioningState`, `principalId` (hashed, never printed) | P-1 + EX | Auto | refuse | DOC/V5 |
| R17 | role assignments at and below `rg-noetva-<env>`, minus the CDD-097 §10.2 re-applied set | **A** (`principalId`, `roleDefinitionId`, `scope`) | L | `role assignment list --scope {rg}` (incl. resource scopes) | those three fields | EX (CDD-097 §14) | Auto | refuse | DOC/V5 |
| R18 | H-12 policy assignment `azco-db-verify-<env>` | E + **A** (`policyDefinitionId`, `enforcementMode`) | L | `policy assignment show` | `id`, those fields | **P-6** | Auto | refuse | DOC/V5 |
| R19 | workload Log Analytics workspace | E | L | P-1 list | `id`, `type`, `provisioningState` | P-1 | Auto | refuse | DOC/V5 |
| R20 | action group | E | L | P-1 list | `id`, `type`, `provisioningState` | P-1 | Auto | refuse | DOC/V5 |
| R21 | metric alerts: migration, PostgreSQL storage, PostgreSQL connections | E. The migration alert's `enabled` is excluded (permitted toggle; restore evidenced by the §8 step 1 record). | L | P-1 list | `id`, `type`, `provisioningState` | P-1 | Auto | refuse | DOC/V5 |
| R22 | alert-processing rule | E | L | P-1 list | `id`, `type`, `provisioningState` | P-1 | Auto | refuse | DOC/V5 |
| R23 | budget (RG scope; operator-deployed, may be absent) | E (presence or absence as captured) | L | budgets list (§4.2) | `id` only. Amounts, notifications and contact e-mails are **never** captured or printed. | **P-5** | Auto | refuse | DOC/V5 |
| R24 | `NetworkWatcherRG`; `rg-noetva-identity-<env>`; `rg-noetva-lifecycle` and contents; the subscription-scope H-12 policy definition; role assignments outside `rg-noetva-<env>` | E + A | Operator | §4.7 | §4.7 | none (outside scope) | **Operator** | §4.7 | per checkpoint |

**Excluded by class:**
- EPHEMERAL (`hibernation_targets.py` allowlist);
- CONDITIONAL `…-db-bootstrap`;
- PLATFORM-MANAGED `ME_…`;
- EXTERNAL (CDD-095 §9).

**Excluded fields** (legitimately changing; consistent with frozen E-10, which hashes IDs and `provisioningState` only):
- PostgreSQL `state`;
- migration-alert `enabled`;
- `changedTime`, `createdTime`;
- tags;
- `etag`.

### 4.6 Contract rules (mandatory)

| Rule | Specification |
|---|---|
| Expected set | Declared per environment from the frozen templates (type + name) for R1–R23. R12 and R23 membership is as captured at Hibernate. |
| Classification | Every P-1 list item must be classified PERMANENT (expected), EPHEMERAL, CONDITIONAL or PLATFORM. **An unclassified item → refuse.** |
| Canonical identifier | Full ARM ID. Provider and type segments compared case-insensitively; names case-sensitively. |
| Field allowlist | Exactly the §4.5 per-row fields. Any other field is dropped before normalization, except that `properties.value` on R12 → refuse. |
| Normalization and ordering | Rows sorted by lower-cased ID. JSON with sorted keys, no whitespace, UTF-8. SHA-256 for the whole document, for each login's partial document and for each row. |
| Pagination | Every list (P-1, P-4, P-5, R17) follows `nextLink` to exhaustion. A non-exhausted or failed page → refuse. |
| Missing / unreadable / incomplete / throttled / partial response / non-zero exit / unparsable output | **Refuse.** At Hibernate: FAILED_HIBERNATE before any deletion; capture-once not consumed. At Resume entry: STOP before any deployment. |
| Recompute | At Resume entry (before deployment) and at V5. Any digest difference → refuse/STOP. The differing row IDs are recorded only as row digests, never as names. |
| Output | No resource name, ID, principal ID, secret name or budget detail is printed to GitHub logs. Only counts, digests and reason codes are printed. |
| Database | The F9 trusted fingerprint and operation-specific db-verify remain mandatory and separate (R3). |

### 4.7 Operator verification boundary (R24 only)

| Field | Specification |
|---|---|
| Resources | Exactly R24 |
| Reason | Outside `rg-noetva-<env>`. No AZCO identity holds a role there, by design. `id-hibernation` cannot mutate them. |
| Responsible operator | The environment Owner performing the CDD-097 §10.2 access-restoration actions |
| Evidence | One normalized JSON document (§4.6 rules) built from `az group show`, `az resource list`, `az role assignment list` (restricted to those RGs) and `az policy definition show` (H-12), plus its **SHA-256**. IDs are never pasted into GitHub. |
| Operation correlation | The document carries `environment`, `operationId`, `generation` and `correlationId` |
| Freshness | Captured inside the same Resume operation (same `operationId`, inside the 24 h deadline) and compared with the V5 baseline document |
| Checkpoints | (1) **V5** (baseline, recorded as V5 evidence); (2) every Resume **access-restoration checkpoint**, before any assignment is applied |
| Failure and containment | Difference or missing evidence → no access restoration → the continuation cannot pass §10.2 → deadline → `DEADLINE_EXCEEDED` → `FAILED_RESUME` with containment |
| Disclosure | **This boundary is procedural.** It is **not** equivalent to automated independent verification: the automation cannot verify operator evidence. No R1–R23 check is ever transferred to the operator. |

### 4.8 Runtime verification requirements (positive and negative; non-destructive)

At the separately authorized I3-RT and V5 gates, and never in source phases.

- **Positive.** Each read of P-1…P-7 succeeds under the LIFECYCLE login. Each R1–R23 row is captured, with the counts matching the expected set.
- **Negative, by safe permission inspection only.** At each P-scope, `GET {scope}/providers/Microsoft.Authorization/permissions` (effective-permissions read for the caller) and an effective-RBAC diff of `id-lifecycle-<env>` must show:
  - no `dataActions` at the vault (in particular no `getSecret/action` or `readMetadata/action`);
  - no write, delete or `*/action` beyond the frozen I1 operator actions;
  - no scope beyond §4.2.
- **Never.** No destructive operation and no data-plane secret call is used to demonstrate denial.
- **Not proof.** Documentation, Bicep compilation, static checks, unit tests and shim runs are **not** evidence of live Azure authorization compatibility.

### 4.9 Exact implementation-file authorization for P-1…P-7

This **adds** to CDD-097 §15.1 and E97-1. Each row permits only the change stated.

| File | Class | Exactly permitted change | Forbidden |
|---|---|---|---|
| `infra/azure/modules/lifecycle-identity.bicep` | MODIFY | (1) `lifecycleOperatorRole.actions`: append exactly P-1, P-5 and P-6. (2) Four new `Microsoft.Authorization/roleDefinitions` resources, each with exactly one action: P-2, P-3, P-4, P-7. Each has `notActions: []`, `dataActions: []`, `notDataActions: []` and `assignableScopes: [subscription().id]` (existing pattern), and is declared **outside** the `tableReaderRole`…`evidenceReaderRole` span (CDD-096 slice check). (3) Four outputs with their role IDs. | Any other action or data action; any change to other roles, credentials or assignments |
| `infra/azure/modules/lifecycle-inventory-access.bicep` | **CREATE** | Deployed at `rg-noetva-<env>`. `existing` references to the `snet-postgres` subnet, the `…-pg-dns-link` link (§4.2.1 zone fallback only), the `…-kv` vault and the `…-pg` server. Exactly **four** `roleAssignments`, one per reference, with `scope:` that resource, principal `id-lifecycle-<env>`, `principalType: 'ServicePrincipal'`, and name `guid(scope id, principalId, roleId)`. It carries the H-17 dev/demo `fail()` guard. | Any other resource, scope or principal; any write to the referenced resources |
| `infra/azure/lifecycle-main.bicep` | MODIFY (widened) | One module call per environment to `lifecycle-inventory-access.bicep` at `resourceGroup('rg-noetva-${env}')`, passing the lifecycle principal ID and the four role IDs | Anything else beyond CDD-097 §15.1 |
| `infra/azure/lifecycle/az_lifecycle_ops.sh` | MODIFY (existing) | READ-only functions `i3_inventory_capture` and `i3_pg_config_check` using only the §4.2 read commands (`az rest` **only** `--method get` to `management.azure.com` ARM paths for P-4/P-5). They are not wait functions and not added to `allowed_ops`. | Any WRITE (C-1); any `az keyvault secret …`; any `*.vault.azure.net` URL |
| `infra/azure/lifecycle/manifest.py`, `hibernation_targets.py`, `lifecycle_cli.py` | existing authorizations | Expected-set declaration, classification, field allowlists, normalization and digests, the `E10-*` refusal codes, the §4.4 contract constants and comparison, and the `pgConfigVerified` record rule | New trust semantics; printing any identifier |
| `azure-lifecycle-hibernate.yml`, `azure-lifecycle-resume.yml` | existing CREATE | Hibernate: E-10 capture before `AWAITING_DNS_DETACH`. Resume: recompute at entry before deployment; §4.4 check at `RESUME_VERIFYING` after PostgreSQL is `Ready` and before `verify_job_start`. | Any other login change |
| `infra/azure/validation/lifecycle_static_checks.py` | I3 section (E97-1) | New checks:<br>• S-INV-1: role actions exactly per §4.2 and assignments exactly per §4.9;<br>• S-KV-1/S-KV-2;<br>• S-PG-1;<br>• S-INV-2: the field allowlists and no identifier printing;<br>• S-INV-3: the §4.4 ordering.<br>No existing check is modified. | Editing L-17, H-17, `AZCO_BICEP` or any existing check |
| `infra/azure/validation/cicd_authorization_checks.py` | append-only | One P1 rule: `id-lifecycle` holds no Key Vault data action and no new write | Editing the existing 43 rules |
| `infra/azure/lifecycle/tests/*`, the I3 shim | existing CREATE/MODIFY | V0 and shim cases for every §4.6 refusal, §4.3 value-present refusal, §4.4 pass/fail/order and §4.2.1 non-use | — |
| `infra/azure/README.md`, guide | existing MODIFY | Permission matrix, V5/I3-RT positive and negative verification procedure, §4.7 operator procedure | — |

The existing checks were verified against this design, and all of them still pass:
- **L-17:** no delete; `Microsoft.Authorization` actions other than role/policy reads are forbidden, and P-6 is a policy read.
- **No subscription-scope role assignment.**
- **CDD-096 table-reader slice.**
- **The P1 login matrix.**
- **The C-1 classifier:** every new command is a READ.

No existing check needs amendment.

## 5. E97-2(d) — supersession records (approved; no new authority)

CDD-097 §14 changed two frozen CDD-096 tables but §17 did not record them. This erratum adds the records only; the authority already exists in CDD-097 §14.

| CDD-096 § | Superseded statement | Replacement |
|---|---|---|
| §7.3 credential matrix | `id-lifecycle-<env>`: 9 workflows; `id-verify-exec-<env>`: 3 | `id-lifecycle-<env>`: +`azure-lifecycle-{hibernate,resume,dns-gate}.yml` (12, CDD-097 §14). `id-verify-exec-<env>`: +`azure-lifecycle-resume.yml` (4, E97-2(a)). New row `id-hibernation-<env>`: `azure-lifecycle-{hibernate,resume}.yml` (2, CDD-097 §14). |
| §9.1 table writers/readers | ownership writers: lifecycle, verify-exec, cicd; state readers: verify-exec, cicd | ownership writers **plus** `id-hibernation-<env>`; state readers **plus** `id-hibernation-<env>` (CDD-097 AM-4). The state table still has **one** writer (`id-lifecycle`). |

## 6. Authorization closure review

### 6.1 Execution-path trace (normal, retry, timeout, failure, recovery, access)

| Path | Steps → identity → permission source → guard | Authorization status |
|---|---|---|
| Hibernate begin | LIFECYCLE: acquire, fence, E-1/E-11/H-13/bootstrap probe, transitions, capture reads (apps, jobs, environment, identities, assignments, PostgreSQL); HIBERNATION: alert read, manifest build, `manifests-<env>` upload; LIFECYCLE: record + read-back; `actions/attest`; attestation verify; lock units (LIFECYCLE intent → HIBERNATION `acr_digest_lock_wait` → LIFECYCLE clear); seal: TTL observation, `AWAITING_DNS_DETACH` | ✓ CDD-097 §8/§12/§15.1, E97-1 §4/§5; E-10 capture per §4.5/§4.6 (P-1…P-7, approved) |
| DNS gate detach / attach | LIFECYCLE: continue + fence, `dig` (no Azure), dns-check, record, transitions; attach reads the recreated FQDNs | ✓ CDD-095 §15, CDD-097 §10.3 (attestation re-verification at a Resume continuation: implementation obligation O-2) |
| Hibernate delete | LIFECYCLE: drain + confirm → `DELETING_APPLICATION_TIER`; units: alert disable, apps, jobs, certificates (HIBERNATION, target guard), then `DELETING_ENVIRONMENT`, environment; finish: absence check, `HIBERNATED`, release | ✓ E97-1 §4 rows 1, 4, 7 |
| Resume begin | LIFECYCLE: acquire, `RESUME_REQUESTED`, manifest read-back, attestation; deploy unit (HIBERNATION: what-if read, AM-R1 pre-check, `app_tier_deploy_wait`); recreated: reconcile + verification-ID check, `AWAITING_ACCESS_RESTORATION` | ✓ E97-1 §4 row 2, CDD-097 §6 |
| Access continuation | LIFECYCLE: exact-scope assignment listing, contract check, probe-run identity and verdict; **VERIFY_EXEC: db-verify read**; LIFECYCLE: record, `AWAITING_DNS_ATTACH` | **needs E97-2(a)** |
| Resume bind | units: hostname adds, certificate create (and delete on retry), deploy `SniEnabled` (HIBERNATION); app stops, PostgreSQL start (LIFECYCLE, R-ISO-1/2); **verify (VERIFY_EXEC)**; app starts (R-ISO-3); alert restore; finish: DNS-3, `AWAITING_AUTH_ATTESTATION` | **needs E97-2(a)**; otherwise ✓ |
| Attest | LIFECYCLE continue + fence → READY | ✓ (attest.yml MODIFY) |
| Retry | Same generation; units omit earlier states; capture-once reused; deterministic suffix | ✓ |
| Timeout / no workflow running | Continuation refused after the deadline; the monitor posts `DEADLINE_EXCEEDED` and contains (CONTAINMENT + fence) | ✓ (monitor and heartbeat MODIFY) |
| Failure | on-failure job: continue → `FAILED_*` → release → (Resume) CONTAINMENT stops apps and PostgreSQL | ✓ |
| Recovery | reconcile-mutation in the Hibernate/Resume workflows (HIBERNATION observe → LIFECYCLE commit); `reconcile.yml` routes I3 intents there | ✓ (reconcile MODIFY) |
| Abort / abandon | FAILED_HIBERNATE / FAILED_RESUME (+ containment); abandon only with live presence proof | ✓ |

### 6.2 Authorization closure matrix

**Legend:**
- ✓ authorized, no change needed;
- **(a)** needs E97-2(a);
- **(c)** E97-2(c), approved (P-1…P-7, §4.2, §4.9);
- **(d)** record approved;
- **O-n** implementation obligation within existing authority (§7).

| # | File / resource / operation | Required change | Governing source | Authorization | Dependency | Status | Verification obligation |
|---|---|---|---|---|---|---|---|
| 1 | `azure-lifecycle-attest.yml` (M) | Resume READY branch + fence | CDD-097 §5, §10.1 | §15.1 MODIFY | lifecycle credential (exists) | ✓ | shim attest scenario; C-4 |
| 2 | `azure-lifecycle-reconcile.yml` (M) | route I3 intents | CDD-097 §7.3 | §15.1 | — | ✓ | static + shim routing |
| 3 | `azure-lifecycle-restart-monitor.yml` (M) | `DEADLINE_EXCEEDED`; fence on I3 containment | CDD-097 §10.1 | §15.1 | heartbeat alert (#14) | ✓ | F5 static (unchanged) + I3 shim |
| 4 | `azure-lifecycle-start.yml` (M) | correlation input + run-name (+ pre-login validation) | CDD-097 §11.2 | §15.1 "correlation only" | — | ✓ | static: no other diff |
| 5 | `azure-lifecycle-status.yml` (M) | `AZCO-STATUS-V1` + correlation | §11.3 | §15.1 | `status_schema_v1.json` (#25) | ✓ | schema + V0 |
| 6 | `azure-lifecycle-stop.yml` (M) | correlation input + run-name | §11.2 | §15.1 | — | ✓ | static |
| 7 | `app-tier-resume.bicep` (M) | `revisionSuffix` only | §6 | §15.1 (AM-R1) | I2 base | ✓ | I2 26 + 38 unchanged; LOCAL suffix tests |
| 8 | `lifecycle-main.bicep` (M) | wire hibernation identity and manifest storage | §14 | §15.1 | #23, #24 | ✓ | build; L-17; dev-only default |
| 9 | `az_lifecycle_ops.sh` (M) | guard, 7 wait functions, probes, units, reconcile, DNS | §7, E97-1 | §15.1 | — | ✓ + **O-1** (`lc_json` evaluator, §3.1.3) | C-1…C-10, V2 ≥ 84, I3 shim |
| 10 | `lifecycle_cli.py` (M) | I3 commands, transition guards, widened writer | §5–§12 | §15.1 | — | ✓ | V0; F9 audit (unchanged) |
| 11 | `lifecycle_controller.py` (M) | states, binding, E-11, DNS | §5, §8 | §15.1 | — | ✓ | V0 (incl. E-11 ±) |
| 12 | `ownership.py` (M) | HIBERNATE/RESUME, takeover, I3 observers | §7.4 | §15.1 | — | ✓ | V0 |
| 13 | `container-app.bicep` (M) | `revisionSuffix` only | §6 | §15.1 | `main.bicep` never passes it | ✓ | static |
| 14 | `lifecycle-heartbeat.bicep` (M) | `DEADLINE_EXCEEDED` alert | §10.1 | §15.1 | #3 | ✓ | build; F-06 (unchanged) |
| 15 | `lifecycle-identity.bicep` (M) | 3 reads; 3 I3 credentials | §14 | §15.1 | CDD-096 §7.3 record | ✓ **(d)**; **(c)** §4.9: P-1/P-5/P-6 appended to `lifecycleOperatorRole`; four single-action roles (P-2/P-3/P-4/P-7) and outputs | P1 login matrix; L-17 (unchanged, passes); S-INV-1; S-KV-1 |
| 16 | `lifecycle_static_checks.py` (M) | 2 amendments + I3 section | E97-1 §3 | E97-1 | — | ✓ | names unchanged; 71/26 |
| 17 | `azure-lifecycle-dns-gate.yml` (N) | detach/attach gates | §10.3 | §15.1 CREATE | — | ✓ + **O-2** | C-4/C-5 static |
| 18 | `azure-lifecycle-hibernate.yml` (N) | Hibernate flow | §8 | §15.1 | — | ✓ + **O-3** (H-13 window), **O-5** | C-3/C-4 |
| 19 | `azure-lifecycle-resume.yml` (N) | Resume flow | §6, §10 | §15.1 | **VERIFY_EXEC login** | **(a)** + **O-2** | C-3/C-4; P1 matrix |
| 20 | `hibernation_targets.py` (N) | allowlist, guards | CDD-095 §10.5 | §15.1 | **O-4** (`SUBSCRIPTION_ID_SHA256`) | ✓ | V0 + C-6 |
| 21 | `manifest.py` (N) | capture, validation, AM-R1, attestation, access | §6, §8, §10, §12 | §15.1 | E-10 contract (§4.5/§4.6), §4.4 constants | ✓ **(c)** | V0: expected-set, missing, unreadable, paged-incomplete, unclassified-extra, excluded-field and recompute-mismatch cases |
| 22 | `manifest_schema.json` (N) | schema | CDD-095 §14.1 | §15.1 | — | ✓ | supported-keyword test |
| 23 | `hibernation-identity.bicep` (N) | identity, roles, grants, table roles | §14, AM-3/4 | §15.1 | CDD-096 §9.1 record | ✓ **(d)** | build; append-only P1 rules |
| 24 | `manifest-storage.bicep` (N) | immutable `manifests-<env>` | CDD-095 §10.1 | §15.1 | — | ✓ | build; H-16 unlocked |
| 25 | `status_schema_v1.json` (to create) | status schema | §11.3 | §15.1 CREATE | — | ✓ | V0 rejection matrix |
| 26–28 | `test_manifest.py`, `test_hibernation_targets.py`, `test_hibernation_protocol.py` (to create) | V0 tests | §13 | §15.1 CREATE | — | ✓ | ≥ all AM-R/E-11 cases |
| 29–30 | `test_lifecycle_controller.py`, `test_ownership.py` (M) | added cases | §13 | §15.1 | — | ✓ | existing tests unchanged |
| 31 | `cicd_authorization_checks.py` (append) | HIBERNATION rules | E97-1/§15.1 | §15.1 append-only | — | ✓ | existing 43 byte-unchanged |
| 32 | `verify-exec-identity.bicep` | +`azure-lifecycle-resume.yml` | CDD-097 §10.2(e), CDD-095 §15.1 step 9 | **(a)** | — | **(a)** | P1 matrix passes |
| 33 | `DR-BOOTSTRAP-001.md` | §5 and §12 alignment only | CDD-097 §9.2/§9.3 | §15.1 | I2 checks (headings, names-only) | ✓ | I2 docs checks unchanged |
| 34–35 | `infra/azure/README.md`, guide | runbook, checkpoints, **CLI interface contract** | §11, §15.1 | §15.1 | I2 Part 27.1 check | ✓ | guide checks |
| 36 | `azure-lifecycle-nightly-sweep.yml` | none needed (`FAILED_*` → alert; HIBERNATED → no action) | §15.1 | §15.1 | — | ✓ | — |
| 37 | GitHub secret `NOETVA_HIBERNATION_CLIENT_ID` | runtime (I3-RT GH) | CDD-097 §16 | runtime class | — | ✓ (deferred) | — |
| 38 | Workflow permission `attestations: read` (Resume, DNS gate) | needed by `gh attestation verify` | §12 | workflow files (#17, #19) | — | **O-2** | static |
| 39 | Azure commands (lifecycle reads, the 7 writes, HIBERNATION reads) | per §6.1 | CDD-095 §10.3 / CDD-097 §14 / E97-1 §4 | frozen roles + §4.2 | — | ✓ **(c)** | **V5 / I3-RT (UNPROVEN)**: §4.8 positive and negative verification |
| 40 | States and transitions | CDD-095 §11.2 + AM-2 | CDD-097 §5 | §15.1 | — | ✓ | V0 exhaustive |
| 41 | Integrity writers | single writer widened | E97-1 §9.2 | §15.1 | F9 audit | ✓ | F9 (unchanged) |
| 42 | I3 shim scenarios | new fake `az` (append-only) | E97-1 C-10 | §15.1 | — | ✓ | ≥ 1 per C-10 item + paths in §6.1 |
| 43 | 22 E97-1 mutants + 16 E97-2(b) mutants | permanent | E97-1 C-9, §3.2 | §15.1 | — | ✓ | all rejected |
| 44 | Docker / runtime verification | V3 36 fresh; stable-origin frontend build; backend 2425 | CDD-097 §13 | I3 prompt | — | ✓ | fresh runs |
| 45 | CR-001, five-hat, CI 6/6, stacked draft PR | — | AGENTS.md / I3 prompt | ✓ | I2 head | ✓ | — |
| 46 | `lifecycle-inventory-access.bicep` (**CREATE**) | exactly four resource-scope assignments (P-2/P-3/P-4/P-7) | §4.2, §4.9 | **(c)** | role IDs from #15 | ✓ **(c)** | S-INV-1; build; H-17 guard; §4.2.1 fallback only on ARM rejection |
| 47 | `lifecycle-main.bicep` (M, widened) | one inventory-access module call per environment | §4.9 | **(c)** | #46 | ✓ **(c)** | static: no other diff beyond §15.1 |
| 48 | Key Vault metadata read (P-4) | ARM control plane only, field allowlist, value-present refusal | §4.3 | **(c)** | — | ✓ **(c)** | S-KV-1/S-KV-2; V0 value-present case; §4.8 negative inspection |
| 49 | PostgreSQL configuration check (P-7) | at `RESUME_VERIFYING`, before `verify_job_start` and any application start | §4.4 | **(c)** | `pgConfigVerified` record | ✓ **(c)** | S-PG-1; S-INV-3; V0 pass, fail and order |

## 7. Gaps and obligations discovered

| ID | Finding | Class | Disposition |
|---|---|---|---|
| G-1 | E-10 required coverage was not readable with the frozen grants | MATERIAL → **resolved at design level** | §4: P-1…P-7 approved; §4.9 file authorization; runtime proof pending (§4.8) |
| G-2 | CDD-096 §7.3 and §9.1 not recorded in CDD-097 §17 | Record-only → **resolved** | E97-2(d), approved |
| G-3 | `lc_json` `eval()` is an arbitrary-code bypass channel (I1 helper; I3 WIP used `__import__`) | Security → **resolved at design level** | §3.1.3 frozen grammar; implementation O-1 |
| O-1 | Implement the G-3 restricted evaluator (§3.1.3 frozen grammar) in ops | Implementation (authorized ops MODIFY) | Byte-identical I1 outputs; V2 ≥ 84; runtime refusal and equivalence tests |
| O-2 | `attestations: read` on Resume and the DNS gate; the DNS gate re-verifies the attestation at a Resume continuation (CDD-097 §10.1) | Implementation | static |
| O-3 | H-13: an operator action to set and clear `fundraisingWindowUntil` (frozen field, CDD-095 §11.3; precondition CDD-097 §8 E-1); none exists in I1 | Implementation within the authorized Hibernate workflow / CLI / controller | V0 + static |
| O-4 | `SUBSCRIPTION_ID_SHA256` is `None` (fail-closed) until a governed one-line source change before I3-RT (the operator supplies the hash; the ID is never committed) | Runtime prerequisite | I3-RT authorization |
| O-5 | Probe-run environment binding uses the job log (`ENV_NAME:`); strengthen to the GitHub deployments API (deployment environment == `<env>` for that run) | Implementation | UNPROVEN until RT |

No other closed allowlist, login matrix, credential declaration, Bicep dependency, cross-workflow restriction, transition, integrity writer, test-file or documentation authorization was found to conflict. The review covered every frozen I1, CDD-096, I2 and E97-1 check.

## 8. I3 worktree preservation evidence

- **Inventory:** 24 paths. `inventory.txt`, `tracked.diff`, `sha256.txt` and `worktree-changes.tgz` are in `~/Developer/azco-checkpoints/i3-20261204T060812Z/`.
- **Local checkpoint:** commit `198dddb` (tree `84b3a0c`), built through a temporary index. The real index and worktree are untouched. Ref `refs/azco-checkpoints/i3-wip`; not on the remote.
- **Restore proof:** both the checkpoint archive and the tarball reproduce 24/24 SHA-256 values.

## 9. Registry

The CDD-097 row of `architecture/INDEX.md` gains "· [Erratum E97-2](…)". No release-manifest regeneration (precedent: E97-1).

## 10. Status

**v1.0, approved for submission.** This governance-only PR contains exactly this file and the registry annotation. Merge requires explicit owner approval.

- **After merge, I3 implementation may resume** in `../CTEC-azco-i3` from checkpoint `198dddb`, under CDD-097 §15.1 + E97-1 + this erratum.
- **Design closure is not runtime proof.** Every DOC/UNPROVEN item of §2.3, §4.2, §4.3 and §4.8 stays unproven until the named gate passes. These include V5, I3-RT and RT-P1-4.
