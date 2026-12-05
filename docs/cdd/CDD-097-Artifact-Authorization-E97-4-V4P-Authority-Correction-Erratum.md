# CDD-097 — Artifact Authorization Erratum E97-4: V4P Authority Correction and Executable Authorization Closure

**Version:** 1.0

**Status:** **SUBMITTED FOR REVIEW** (governance-only PR; **not merged**).
- **Design-level approval:** "NOETVA — AZCO E97-4 V4P Authority Correction and Executable Authorization Closure", 2026-12-05.
- It has no authority until it is merged.

**Precedent:** a companion erratum, never an in-place rewrite (E97-1, E97-2, E97-3).

**Amends** (by the §10 records; frozen texts are not edited):
- E97-3 §5 (V4P location and credential name), §9 (paths 7–9 and the item-11 append-only rule) and §11;
- CDD-096's existing `_login_matrix` exemption (one line).

**Classification:** governance plus **source authorization only**. No runtime action, no new Azure permission, no new credential.

**Evidence labels:**
- **SOURCE:** `origin/main` `7e90dd6`;
- **EXEC:** executable closure in disposable local trees, §7;
- **UNPROVEN:** a named runtime gate.

---

## 1. Revalidated baseline

| Item | Value |
|---|---|
| `origin/main` | `7e90dd6d060352a176c34eff99629c2320d1af30` (E97-3 merge `400c5fa`; G4P merged) |
| E97-3 source (preserved, unchanged, never pushed) | branch `infra/azco-e97-3-pre-v4-vehicles` @ `352cec8838c5d560527defeee6c8d645a194cf31`; checkpoint `refs/azco-checkpoints/e973-src-352cec8`; 13 path blob hashes recorded |
| PR #260 (I2) / PR #265 (I3) | `c6ceaeb` OPEN / `10c50d2` DRAFT; I3 checkpoint `198dddb` |

## 2. Conflicts resolved

**K-1.** The existing CDD-096 rules `P1-lifecycle-credentials-match-login-matrix` and `P1-verify-exec-credentials-match-login-matrix` require every workflow that logs in as those identities to appear in the Bicep credential lists.
- `_login_matrix` exempts only `azure-cicd-permission-probe.yml`.
- E97-3 §5 forbids V4P credentials in Bicep, and §9 made the check files append-only.
- Result: CDD-096 suite 46/48 on the E97-3 source.

**K-2.** E97-3 §9 placed V4P (`azure-lifecycle-v4-probe.yml`, `infra/azure/lifecycle/v4_probe.py`) inside the frozen **I3 corpus**, which E97-1 defines as every `azure-lifecycle-*.yml` plus the production Python modules in `infra/azure/lifecycle/`.
- Integrated with I3, rule **C-5** fails on the V4P module invocation.
- By its text, C-1's default-deny write classifier would also apply to V4P's deliberate write probes.

## 3. E97-4(a) — V4P relocation

| E97-3 path (superseded) | E97-4 path |
|---|---|
| `.github/workflows/azure-lifecycle-v4-probe.yml` | `.github/workflows/azure-v4-probe.yml` |
| `infra/azure/lifecycle/v4_probe.py` | `infra/azure/cicd/v4_probe.py` |
| `infra/azure/lifecycle/test_v4_probe.py` | `infra/azure/cicd/test_v4_probe.py` |

**Temporary credential (supersedes the E97-3 §5 name and subject):**
- name `gh-dev-azure-v4-probe` on `id-lifecycle-dev` and `id-verify-exec-dev`;
- subject `repo:manoj96-alt@65677204/CTEC@1325924161:environment:dev:job_workflow_ref:manoj96-alt/CTEC/.github/workflows/azure-v4-probe.yml@refs/heads/main`;
- every other E97-3 §5 property is unchanged: operator-created, never in Bicep, deleted within 72 h, removal verified by listing.

**Rationale:**
- V4P is a governed **security-verification vehicle**, the sibling of the CDD-096 CI/CD probe in `infra/azure/cicd/`.
- It is **not** a lifecycle controller. It never sources `az_lifecycle_ops.sh`, never calls lifecycle code, and holds no ownership.
- It must not inherit lifecycle mutation authority, and it does not: its only permissions are the logins themselves. Every write it issues is a negative probe that is expected to be refused.
- It stays under its own default-deny probe contract (§5).

**The I3 corpus and C-1…C-10 are unchanged.** No production lifecycle functionality moves out of the corpus; the boundary rules in §5.2 enforce that.

**V4P's own logic is unchanged.** The module changes only its sibling import (`evaluate_permissions.py` beside it) and its docstring. The workflow changes only its name, header and module path.

## 4. E97-4(b) — Login-matrix correction

**The single authorized modification of an existing check** (`infra/azure/validation/cicd_authorization_checks.py`, `_login_matrix`):

```diff
-                    if m and wf.name != "azure-cicd-permission-probe.yml":
+                    if m and wf.name not in ("azure-cicd-permission-probe.yml", "azure-v4-probe.yml"):  # E97-4(b): temporary-credential probes
```

- No wildcard, prefix, regex or secret-name change.
- The CI/CD probe exemption is preserved.
- Every other workflow keeps the full guarantee.

**Is the one-line exemption sufficient? Yes, with these mandatory compensating checks** (appended to the same file's E97-3 section):

| Required invariant | Compensating check |
|---|---|
| Exact workflow identity | `E97-4-login-matrix-exemption-exact`: the only `wf.name` tests in `_login_matrix` are exactly the line above; no pattern matching. A real run of `_login_matrix` over a copy containing `azure-v4-probe-copy.yml` and `azure-lifecycle-status-extra.yml` shows that both are **not** exempt. |
| Exact login sites and identities | `E97-4-V4P-login-sites-identities-and-contract`: exactly two `azure/login` steps, `lifecycle-identity` → `NOETVA_LIFECYCLE_CLIENT_ID` and `verify-exec-identity` → `NOETVA_VERIFY_EXEC_CLIENT_ID`; tenant and subscription from secrets; no `continue-on-error`; permissions exactly `id-token: write`, `contents: read` |
| No permanent Bicep credential | `E97-4-V4P-credential-never-in-bicep` (and E97-3's never-declared rule extended to the new names) |
| Temporary credential subject and lifetime | Workflow header and guide Part 45d carry the name, the exact subject, "within 72 h" and "verify by listing" (static) |
| No additional Azure permissions | No `az role`, `roleAssignments` or permission step in V4P. The V4P module's closed-token rule forbids `"role"`, `"create"`, `"delete"`, `"patch"` (E97-3-V4P-contract). |
| No unrelated authentication path | No `az login`, `client-secret`, `AZURE_CREDENTIALS`, `creds:`, `gh auth`, raw OIDC token use or `curl` in V4P |
| Explicit operational authorization | `confirm=V4-PROBE-dev` gate in both jobs, `environment: dev` reviewer gate, dispatch only, `main` only (E97-3-V4P-contract) |
| Verified credential removal | Runbook contract (Part 45d) plus the operator listing as V4 evidence (runtime) |

## 5. Dedicated V4P security boundary (frozen)

### 5.1 E97-3 §5 restrictions, unchanged and re-verified

- dispatch only, `main` only, `dev` only;
- exact scenario allowlist S1a, S1b, S2, S3, S4 (+ S1c/S2c listings);
- exact identities;
- reserved `cdd096` targets as constants;
- **closed CLI option set** (no dynamic target);
- well-formed bodies;
- mandatory absence GET before every ARM write;
- §5.2 structured classification;
- no delete, patch, create, role or secret-returning call;
- immediate STOP on unexpected success, with exact-name cleanup;
- verdict lines only (no IDs, URLs, ETags or stderr).
- **S1a's** possible empty Demo identity and its cleanup stay inside V4P's own operational authorization.
- **S1b** stays supplementary, solely on the CDD-095 §21 V4-DEMO basis.
- No mandatory runtime proof is weakened.

### 5.2 Relocation boundary (new; `E97-4-V4P-relocation-boundary`)

- V4P exists only at the E97-4 paths. Any `azure-lifecycle-*probe*.yml` or `lifecycle/v4_probe.py` means it was **restored to the corpus without authority**, which is refused.
- `infra/azure/cicd/` is a **closed file set**: `cicd_permission_matrix.json`, `evaluate_permissions.py`, `test_evaluate_permissions.py`, `v4_probe.py`, `test_v4_probe.py`.
- No `cicd` module references lifecycle production code (`az_lifecycle_ops`, `lifecycle_cli`, `lifecycle_controller`, `import ownership`, `mutate_with_ownership`, `lifecycle_transition`, `ownership_acquire`, `lifecycle_row_write`).
- Only `azure-lifecycle-*` workflows plus `azure-deploy.yml` and `azure-golden-demo-restore.yml` may source `az_lifecycle_ops.sh`. A lifecycle workflow cannot escape the corpus by renaming.
- **I1 lifecycle-workflow protections lost by leaving the `azure-lifecycle-*` glob are carried as compensating rules:**
  - dev-only choice list;
  - masked IDs (no `vars.AZURE_*` or `vars.NOETVA_*CLIENT_ID`);
  - no `job start`;
  - no masked step output;
  - concurrency group `lifecycle-<env>`.
- `azure-*` glob rules (no push/PR triggers, no tracing, no artifact upload, no dispatch) still apply.

## 6. Final implementation authorization matrix (supersedes E97-3 §9 rows 7–9; still exactly 13 paths)

| # | Path | Action |
|---|---|---|
| 1 | `infra/azure/db-verify-role/Dockerfile` | CREATE |
| 2 | `infra/azure/db-verify-role/run_verify_role.sh` | CREATE |
| 3 | `infra/azure/db-verify-role/docker_verify_role_proof.sh` | CREATE |
| 4 | `infra/azure/modules/container-apps-job-verify-role.bicep` | CREATE |
| 5 | `infra/azure/verify-role-deploy.bicep` | CREATE |
| 6 | `.github/workflows/azure-attestation-capability-probe.yml` | CREATE |
| 7 | `.github/workflows/azure-v4-probe.yml` | CREATE (E97-4) |
| 8 | `infra/azure/cicd/v4_probe.py` | CREATE (E97-4) |
| 9 | `infra/azure/cicd/test_v4_probe.py` | CREATE (E97-4) |
| 10 | `infra/azure/validation/lifecycle_static_checks.py` | MODIFY, append-only (E97-3 section plus the §5.2 boundary rule) |
| 11 | `infra/azure/validation/cicd_authorization_checks.py` | MODIFY: append-only section **plus exactly the §4 line** |
| 12 | `infra/azure/README.md` | MODIFY |
| 13 | `docs/deployment/azure/NOETVA-AZURE-ZERO-TO-DEPLOYMENT-GUIDE.md` | MODIFY |

**Unchanged in content from `352cec8`:** VRX (1–5), ACP (6) and all V4P logic. The diff `352cec8` → corrected source is confined to:
- the three relocations;
- the §4 line;
- path constants;
- the compensating and boundary rules and their mutants;
- README and guide path text.

**Prohibited:** everything in E97-3 §10, plus any further change to existing checks, any change to C-1…C-10, any Bicep credential, and any file in `infra/azure/cicd/` beyond the closed set.

## 7. Executable authorization closure (new mandatory governance requirement)

Before this erratum was frozen, the proposed correction was applied to the preserved E97-3 source in **disposable, never-pushed** worktrees and verified with the **real** suites. Only mechanical conflicts were resolved: union resolution of the parallel appended sections.

| Tree | Composition | Lifecycle static (I1, V2, I2, I3 C-1…C-10, E97-2 controls, E97-3, E97-4) | CDD-096 (incl. E97-4) | Unit tests | Architecture |
|---|---|---|---|---|---|
| T1 (`2ee49a5`, disposable) | `main` + corrected E97-3 source | **180/180** | **53/53** | 317 | 205 |
| T2 (`c549a01`) | T1 + I2 (`c6ceaeb`) | **244/244** | **53/53** | 317 | 205 |
| T3 (`84b226d`) | T2 + I3 (`10c50d2`) | **346/346** (I3 C-1…C-8 hold; C-1 passes on the unmodified I1 corpus) | **59/59** | 593 | 205 |

**Adversarial results (EXEC):**

| Mutant set | Result |
|---|---|
| E97-4 exemption compensating controls (broader prefix, regex, extra V4P login, client-secret path, permission step, extra workflow permission, vars identity, Bicep credential, real `_login_matrix` with two unrelated workflows) | 10/10 detected |
| E97-4 relocation boundary (lifecycle module moved into `cicd`, `cicd` calling lifecycle ops, V4P restored to the corpus, lifecycle workflow escaping the corpus, V4P sourcing ops, unmasked ID, Demo choice, V4P moved away) | 8/8 detected |
| E97-3 V4P static (delete, CI/CD login, malformed body, prints stderr, Demo choice, unauthorized target, dynamic target option, permission grant, arbitrary ARM method) | 9/9 |
| E97-3 V4P classifier (V0 mutation run) | 12/12 |
| E97-3 VRX | 16/16 |
| E97-3 ACP | 8/8 |
| I3 adversarial mutants and guard-mutation run (T3) | all pass: 73 mutant/guard PASS lines (E97-1 C-9, E97-2, the 10 I3 guard mutants detected by V0), 0 FAIL |

**Requirement for every future AZCO source merge:** exact-head local execution of these suites, because CI does not run them (§9).

## 8. Affected requirements

| Check or artifact | Frozen requirement | Existing implementation | Change | Authority | Invariant | Compensating control | EXEC result | Runtime uncertainty |
|---|---|---|---|---|---|---|---|---|
| CDD-096 `_login_matrix` | Bicep credential lists equal workflow logins (CDD-096 §7.3) | exempts the CI/CD probe | + `azure-v4-probe.yml` (exact) | E97-4(b) | No workflow can log in without a declared or explicitly temporary credential | §4 table | 53/53 in T1–T3 | Temporary-credential removal is operator-verified |
| E97-1 C-1 | Default-deny write classifier over the I3 corpus | I3 static | none | — | Lifecycle writes only through the 7 I3 functions | V4P outside the corpus; own contract | holds (T3) | — |
| E97-1 C-5 | No indirection in the I3 corpus | I3 static | none | — | No hidden execution in lifecycle code | relocation boundary | holds (T3) | — |
| E97-2 controls (inline Python, evaluator, credential boundary) | I3 corpus | I3 static | none | — | unchanged | — | holds (T3) | — |
| E97-3 §5 V4P | location, credential name | `352cec8` | §3 relocation | E97-4(a) | Default-deny probe | §5 | all V4P rules pass | All S-scenario responses UNPROVEN |
| E97-3 §9 items 7–9, 11 | paths; append-only | — | §6 | E97-4 | 13 paths | — | 13-path diff | — |
| E97-3 VRX, ACP | unchanged | `352cec8` | none | — | — | — | VRX 16/16; ACP shim 7/7, 8/8 | VRX in Azure, ACP live |

**Other E97-3 functionality is unchanged. No further cross-phase conflict was found** (T2 and T3 integrate mechanically).

## 9. CI coverage weakness — engineering obligation EO-CI-1 (not implemented here)

- **Observed:** `ci.yml` runs backend `pytest`, the frontend checks and the container build (the "6/6" checks). It does **not** run:
  - `lifecycle_static_checks.py`;
  - `cicd_authorization_checks.py`;
  - the AZCO unit tests (`infra/azure/lifecycle`, `infra/azure/cicd`, `infra/azure/db-verify`);
  - `make verify-architecture`;
  - Bicep builds;
  - the Docker proofs (V3, G4P, VRX).
- **Consequence:** a PR can be CI-green while a mandatory AZCO gate fails. The E97-3 source was such a case (46/48 locally).
- **Merge control until resolved:** exact-head **local** execution of the full AZCO suite set is mandatory before any AZCO source merge, and is recorded in the merge report.
- **Recommended future scope:**
  - one CI job (no secrets, no OIDC, no environment) running both static suites, the AZCO unit tests and `verify-architecture`, with the Bicep CLI pinned;
  - the Docker proofs stay local or move to a separate optional job;
  - make it a required status check.
- **Required authorization:** a separate governed change to `.github/workflows/ci.yml` and GitHub settings (required checks). Not authorized by E97-4.

## 10. Supersession records

| Document § | Superseded | Replacement |
|---|---|---|
| E97-3 §5 | workflow `azure-lifecycle-v4-probe.yml`; credential `gh-dev-azure-lifecycle-v4-probe` and its subject | `azure-v4-probe.yml`; `gh-dev-azure-v4-probe`; the §3 subject |
| E97-3 §9 rows 7–9 | `azure-lifecycle-v4-probe.yml`, `lifecycle/v4_probe.py`, `lifecycle/test_v4_probe.py` | §6 rows 7–9 |
| E97-3 §9 row 11 | `cicd_authorization_checks.py` append-only | append-only plus exactly the §4 line |
| E97-3 §11 | V4P static and V0 rules at the old paths | same rules at the new paths, plus §4/§5.2 checks and mutants |
| CDD-096 implementation (`_login_matrix`) | single exemption | two exact exemptions (§4) |

**Nothing else is superseded.** C-1…C-10, E97-2 and the I3 corpus definition are unchanged.

## 11. CR-001, five-hat review and architecture drift

- **Gate A — PASS.** Governance only. Explicit supersession. The I3 corpus is intact. No business artifact.
- **Gate B — PASS.** The minimal change is verified by real execution on three integration trees, with adversarial coverage for every new allowance.
- **Gate C — not applicable.**

| Hat | Review |
|---|---|
| Architect | A verification vehicle sits with verification code; lifecycle code stays in the protected corpus; the boundary is enforced, not asserted |
| Security | The exemption is exact and compensated; real-code mutants prove unrelated workflows gain nothing; no permission or credential is added |
| Operations | Credential name and subject updated in the runbook; Phase A+B unaffected |
| Product | No change |
| Quality | Executable closure replaces textual closure; the CI gap is recorded with an interim merge control |

**Drift:** none to the business architecture. The release manifest is not regenerated.

## 12. Status

**v1.0, governance-only PR, not merged.**
- **After merge:** apply the §6 correction to the preserved E97-3 branch; re-run the full verification at the exact head (§7, plus Docker proofs, backend and frontend); submit the source PR. Merge only on explicit approval.
- **Phase A+B authority is unaffected.**
- **R-97-8** is still pending.
