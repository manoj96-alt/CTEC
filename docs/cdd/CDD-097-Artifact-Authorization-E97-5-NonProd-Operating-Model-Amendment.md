# CDD-097 — Amendment E97-5: NonProd Operating Model (Option A)

**Version:** 1.0

**Status:** **SUBMITTED FOR REVIEW** (governance-only PR; **not merged**).
- **Business decision:** "NOETVA — Minimum Viable Azure Cost Optimization: Option A + A+", 2026-12-05. It accepts the AZCO business reassessment of the same date.
- It has no authority until it is merged.

**Precedent:** a companion amendment, never an in-place rewrite (E97-1 … E97-4).

**Amends** (by the §15 records; frozen texts are not edited):
- CDD-097 §11.1, narrowly, for unadopted environments only;
- CDD-095 H-2 (adds an owner-operated mechanism; the manual procedure stays);
- CDD-095 H-14 (the timing of the $65 notification threshold).

**Classification:** governance plus **source authorization only**.
- No runtime action is authorized.
- No Azure, GitHub, DNS or credential change is authorized.
- No new identity, workflow, monitoring or verification platform is introduced.

**Evidence labels:**
- **SOURCE:** `origin/main` `3aef77f`;
- **COST-ACTUAL:** Azure Cost Management billed amounts;
- **RUNTIME-RO:** read-only inspection on 2026-12-05;
- **DOC:** Microsoft documentation;
- **UNPROVEN:** a named open item.

---

## 1. Baseline and business objective

| Item | Value |
|---|---|
| `origin/main` | `3aef77fc628db08795e87d56aab281b1877e021f` (E97-4 merged) |
| November 2026 bill | **$86.04** (COST-ACTUAL) |
| Run rate since PostgreSQL stopped on 2026-12-02 | ≈ $2.04/day, ≈ $61.6/month (COST-ACTUAL daily, extrapolated) |
| Avoidable now | PostgreSQL B1MS compute, 2 × $12.24/month, only while every server is re-stopped within 7 days |
| Not avoidable under this amendment | Container Apps managed networking: 2 × ($18.00 load balancer + $3.60 public IP) = $43.20/month |
| Lifecycle adoption (RUNTIME-RO) | Dev and Demo are **unadopted**; `rg-noetva-lifecycle` does not exist |

**Objective:** keep PostgreSQL and the applications stopped whenever they are not needed, through three simple owner-run scripts:
- `./start-dev.sh`
- `./start-demo.sh`
- `./stop-all.sh`

**Scope:** Option A only.
- Option A+ (consumption-only environments) is **not** authorized here; see §13.
- Options B and C are deferred.
- No frozen requirement is waived for adopted environments.

## 2. Definitions

| Term | Meaning |
|---|---|
| **NonProd Operating Model (NPOM)** | The operating mode defined here, for an environment `<env>` ∈ {`dev`, `demo`} that is **unadopted** (§10) |
| **Owner** | The human operator, using their own interactive Azure CLI sign-in on their Mac |
| **NPOM scripts** | The artifacts of §12 |
| **Component** | One of `noetva-<env>-eus2-pg`, `noetva-<env>-eus2-backend`, `noetva-<env>-eus2-frontend` in `rg-noetva-<env>` |
| **Intent record** | The owner-local durable record of §7 |

## 3. Narrow supersession of CDD-097 §11.1

CDD-097 §11.1 ("only `gh`; never `az`") **continues to govern** `infra/azure/cli/*` and every adopted environment.

For the NPOM scripts **only**, and **only** while the target environment is unadopted:
- they may call `az`, restricted to the closed command set in §4;
- they never call `gh`, Cloudflare, or any HTTP endpoint other than the three health endpoints in §5.

**Basis:** they automate the existing operator procedures. Guide **Part 45a** (manual Start/Stop for unadopted environments) and **Part 45** (the H-2 PostgreSQL check and re-stop) are reused command for command. No new Azure capability is introduced.

## 4. Closed `az` command set (normative)

| Class | Exact commands | Used by |
|---|---|---|
| Identity (read) | `az account show` | all |
| Adoption (read) | `az group exists -n rg-noetva-lifecycle`; `az resource list -g rg-noetva-lifecycle --name noetvalifecycle<env>` | all |
| State (read) | `az postgres flexible-server show`; `az containerapp show` (`--query` restricted to state, running status and ingress FQDN) | all |
| Restart evidence (read) | `az monitor activity-log list` on the PostgreSQL server, start/stop operations only | `--guard` |
| PostgreSQL start/stop | `az postgres flexible-server start` and `stop`, on `noetva-<env>-eus2-pg` | start, stop, guard (stop only) |
| Application start/stop | `az containerapp start` and `stop`, on `noetva-<env>-eus2-{backend,frontend}` | start, stop |

**Forbidden.** Anything not listed above. Specifically:
- any `create`, `delete`, `update`, `deployment`, `role`, `identity`, `keyvault`, `acr`, `network` or `dns` command;
- `containerapp job`, `exec`, `revision` and `up`;
- `postgres … execute`, `restart`, `parameter` and `firewall`;
- `consumption`;
- `rest`;
- `login`, or any service-principal sign-in.

Resource names are derived only from `<env>`. No script accepts a resource name, resource group, subscription or URL as an argument.

## 5. Script behaviour (normative)

### 5.1 Preconditions (every invocation)

Refuse with exit 1, before any mutation, if any of the following holds:
1. **Environment.** `<env>` is not exactly `dev` or `demo`. Production, staging and every other value are refused.
2. **Authentication.** `az account show` fails. Print "run `az login`", and make no further call.
3. **Account type.** The signed-in account is not a user account (`user.type` ≠ `user`).
4. **Subscription and tenant.** The subscription name is not exactly `Noetva NonProd`, or the SHA-256 of the subscription ID or the tenant ID differs from the owner-held local identity file (§7.3). A missing identity file also refuses.
5. **Adoption.** The environment is adopted or possibly adopted (§10).
6. **Concurrency.** Another NPOM invocation holds the lock (§7.2).

**Output.** It never prints subscription, tenant, principal, client or resource IDs, secrets or tokens. It never echoes raw `az` JSON, and never enables `set -x`.

### 5.2 `start-dev.sh` / `start-demo.sh`

1. Read and record the initial state of all three components (**S0**). Write intent `TRANSITION` (§7).
2. **PostgreSQL.** If it is not `Ready`, start it and wait for `Ready` (≤ 20 min).
3. **Backend.** If it is not `Running`, start it and wait for `Running` (≤ 10 min). Then verify `GET https://<backend ingress FQDN>/health` returns **200** (retries ≤ 5 min).
4. **Frontend.** If it is not `Running`, start it and wait for `Running` (≤ 10 min). Then verify `GET https://app.noetva.ai` (Dev) or `https://demo.noetva.ai` (Demo) returns **200**, with normal TLS verification.
5. **Authentication check.** Verify unauthenticated `GET https://<backend ingress FQDN>/api/v1/oqi/command-center` returns **401**.
6. **Success.** Write intent `RUNNING`, with an optional `--hours N` note. Print the application URL. Exit 0.

**Never:**
- migrations, seeders, bootstrap, golden restore or deployments;
- live SQL;
- revision restarts;
- configuration changes.

**Failure, timeout or interrupt** (containment):
- Stop, in reverse order (frontend, backend, PostgreSQL), **only the components this invocation started**, i.e. not running in S0.
- A component that was running in S0 is **never** stopped.
- If every component is back to its S0 state, restore the previous intent. Otherwise write `UNKNOWN`.
- Exit codes: 1 for failure, 4 for timeout, 130 for interrupt.

**Idempotency.** Re-running on a fully running, healthy environment performs only the checks and exits 0.

### 5.3 `stop-all.sh`

1. Process `dev`, then `demo`, independently.
2. For each environment:
   - apply §5.1 per environment (a refusal for one environment does not prevent the other);
   - write intent `TRANSITION`;
   - stop the frontend, then the backend, then PostgreSQL, skipping any already `Stopped`;
   - wait for `Stopped` on each (PostgreSQL ≤ 20 min);
   - re-read and verify the final states;
   - write `STOPPED` on success, `UNKNOWN` on failure.
3. Print a concise per-environment summary: component states and result.

**Exit codes:**

| Code | Meaning |
|---|---|
| 0 | Both environments verified `Stopped` |
| 2 | One environment failed or was refused |
| 1 | Both failed, or a global precondition failed |
| 130 | Interrupt |

**Never deletes** infrastructure, databases, images, backups, secrets or DNS.

### 5.4 `stop-all.sh --check` (read-only)

- Runs the identity and adoption checks.
- Shows each environment's component states, intent record and last guard result.
- **No mutation**, no lock and no intent write.
- Exit 0 if consistent; exit 3 if any state needs owner attention.

### 5.5 `stop-all.sh --guard` (restart containment)

Behaves as in §8. It is intended to run from a per-user `launchd` agent while the Mac is awake and signed in to Azure.

## 6. Safety invariants

| ID | Invariant |
|---|---|
| S-1 | No NPOM script deletes, creates or reconfigures any Azure resource |
| S-2 | The PostgreSQL server, its storage and its 7-day point-in-time backups are never touched beyond start/stop |
| S-3 | Start order is PostgreSQL → backend → frontend; stop order is frontend → backend → PostgreSQL (Part 45a) |
| S-4 | A component running before a start invocation is never stopped by that invocation's containment |
| S-5 | The guard never stops an environment whose intent is not `STOPPED`, and never stops applications |
| S-6 | No credential, secret or ID is embedded, stored, printed or logged. The identity file holds SHA-256 digests only, created by the owner |
| S-7 | No service principal and no additional identity; the owner's own CLI sign-in only |
| S-8 | Adopted environments are refused (§10). Frozen lifecycle controls for adopted environments are unchanged |
| S-9 | Private networking, Key Vault references, managed identities, images and DNS are untouched |

## 7. Durable shutdown intent and concurrency

### 7.1 Intent record

**Location.** One file per environment under the owner-local state directory `~/Library/Application Support/Noetva/azure-nonprod/` (`<env>.intent`). It is written atomically (temporary file, then rename).

**Fields:** `STATE`, `SINCE` (UTC ISO-8601), `BY` (script name), `RUN` (random invocation id) and an optional `UNTIL`.

| STATE | Written when |
|---|---|
| `STOPPED` | `stop-all.sh` verified all three components `Stopped` |
| `RUNNING` | A start script completed every check |
| `TRANSITION` | A start or stop is in progress |
| `UNKNOWN` | Containment or a stop did not reach a verified state |

A missing or unparseable record is treated as `UNKNOWN`.

### 7.2 Lock

- **Mechanism:** a single owner-local lock directory created with atomic `mkdir`. It records the holder's PID and start time.
- **When held:** another invocation exits 1; `--guard` exits 3 (`BUSY`) without action.
- **Stale lock:** a lock whose PID no longer exists is reported and removed.
- **Scope (disclosed):** the lock protects only invocations on this Mac. Portal, other-device or other-operator actions are not serialized. Every mutation is therefore preceded by a fresh state read, and the guard rules in §8 are conservative.

### 7.3 Identity file

- **Contents:** `identity.sha256`, holding the SHA-256 of the expected subscription ID and of the expected tenant ID.
- **Creation:** the owner creates it once with `stop-all.sh --init-identity --confirm "Noetva NonProd"`. That command shows only the subscription name and asks for confirmation; it writes digests, never the values.

## 8. Guard decision table (normative)

`--guard` takes action only in the row marked **STOP**. Every other outcome is report-only.

| Intent | PostgreSQL | Apps | Activity-log start events on the server since `SINCE` | Intent age | Outcome |
|---|---|---|---|---|---|
| missing, `UNKNOWN` or `TRANSITION` | any | any | — | — | `AMBIGUOUS`: report, no action |
| `RUNNING` | any | any | — | — | `INTENTIONAL`: never act; report if past `UNTIL` |
| `STOPPED` | `Stopped` | both `Stopped` | — | — | `OK` |
| `STOPPED` | transitional (`Starting`, `Stopping`, `Updating`, …) | any | — | — | `AMBIGUOUS`: report and retry on the next run |
| `STOPPED` | `Ready` | both `Stopped` | **none**, and the log was read successfully | ≥ 6 days | **STOP** PostgreSQL only; verify `Stopped`; log `AUTO_RESTART_CONTAINED`; intent stays `STOPPED` |
| `STOPPED` | `Ready` | any app not `Stopped` | — | — | `AMBIGUOUS` (looks intentional): report, no action |
| `STOPPED` | `Ready` | both `Stopped` | ≥ 1 start event, or the log could not be read | — | `AMBIGUOUS`: report, no action |
| `STOPPED` | `Ready` | both `Stopped` | none | < 6 days | `AMBIGUOUS` (unexpected timing): report, no action |

**Rationale.**
- An intentional start (portal, CLI or script) produces a user-attributed start operation and normally starts the apps.
- Azure's automatic restart occurs about 7 days after a stop.
- When the guard cannot establish that the environment is meant to stay stopped, it reports and does not act.

**Owner attention.** Ambiguity and contained restarts are written to the owner-local log, raised as a macOS notification, and signalled by exit code 3.

**UNPROVEN-1.** Whether Azure's automatic 7-day restart writes an activity-log start event, and with which caller, is not documented here.
- **If it does,** the guard reports `AMBIGUOUS` and does not stop the server. This is the fail-safe direction, and the owner then runs `stop-all.sh`.
- **Resolving it:** a read-only observation after the expected restart (around 2026-12-09 07:05 UTC) resolves it.
- **Changing the rule:** any refinement of the rule needs owner approval.

## 9. H-2 relationship and manual fallback

The guard is a **convenience, not a monitor**. A Mac that is offline, asleep or signed out of Azure runs nothing, and nothing is guaranteed.

- **H-2 remains in force.** The manual Part 45 daily read-only check and the manual re-stop remain the owner's obligation for every unadopted environment.
- **Satisfying H-2 by script:** a successful `--check` or `--guard` run within the previous 24 hours satisfies the daily check. Otherwise the owner performs Part 45 by hand.
- **Fallback when the Mac cannot run:** the owner runs the Part 45 commands from any signed-in Azure CLI or Cloud Shell, or uses the Azure portal Stop action on the PostgreSQL server.
- **Backstop:** the budget notification (§11). It is a notification, never a cap.
- **Disclosed exposure:** ≈ $0.017/h per unattended restarted server (CDD-095 §16).

## 10. Transition boundary (adoption)

**An environment is NPOM-eligible only while it is unadopted.** The scripts refuse an environment if:
- `rg-noetva-lifecycle` exists **and** contains `noetvalifecycle<env>` (lifecycle plane deployed for that environment: treated as possibly adopted, fail-closed); or
- the existence check cannot be completed.

**From that moment, for that environment:**
- the NPOM scripts and guard are **retired**;
- Part 45a Step 0 and the governed lifecycle workflows (CDD-095/096/097, including the CDD-097 §11 CLI) govern exclusively;
- the owner runs `stop-all.sh` (or Part 45a Stop) **before** adoption, which already requires a manually Stopped environment (Part 45a, Retirement).

The other environment may remain under NPOM until it is itself adopted. NPOM and the lifecycle system never operate the same environment.

**Nothing in this amendment changes** V4, V4-I2, V5–V8, CP-LOCK, OPS-ACTIVATE, P-1, the I2/I3 merge gates or R-97-8, which remains unaccepted and deferred.

## 11. Budget notification threshold

- **Authorized now, at governance level:** the existing subscription budget `Noetva-NonProd-Monthly-Budget` may change **amount-only, $50 → $65**.
- **Unchanged:** its notifications (actual > 50 %, actual > 80 %, forecast > 100 %), recipients, time grain and scope.
- **Timing:** this supersedes the dependency of the H-14 "$65" step on RT-2 (it is no longer tied to the CDD-095 A4 row). The later "$25 after I3 operational activation" step is unchanged.
- **Execution:** the live change is a separately authorized owner action with read-back. A budget is a notification threshold, **not a spending cap**.

## 12. Exact artifact authorization (NPOM-SRC)

Source may be implemented **only after this amendment is merged**, under a separate implementation authorization. The worktree is created off `origin/main`.

**CREATE (exactly 6):**
1. `infra/azure/nonprod/start-dev.sh` — `<env>=dev` entry point (thin)
2. `infra/azure/nonprod/start-demo.sh` — `<env>=demo` entry point (thin)
3. `infra/azure/nonprod/stop-all.sh` — stop, `--check`, `--guard`, `--init-identity`
4. `infra/azure/nonprod/nonprod_lib.sh` — the shared helper: preconditions, state reads, waits, intent, lock and logging; no other logic
5. `infra/azure/nonprod/test_nonprod_scripts.py` — the verification in §14 (collected by the existing `pytest infra/azure` run)
6. `infra/azure/nonprod/ai.noetva.nonprod-guard.plist.example` — a per-user `launchd` template; the owner installs it manually

**MODIFY (exactly 1, append-only):**
7. `docs/deployment/azure/NOETVA-AZURE-ZERO-TO-DEPLOYMENT-GUIDE.md` — a new **Part 45b** (NPOM usage, guard installation, H-2 fallback, retirement at adoption), inserted after Part 45a. Existing text is unchanged.

**Language and runtime:**
- Bash compatible with macOS `/bin/bash` 3.2 and with bash 5.
- `set -euo pipefail`; `set +x`; `umask 077` for state files.

**Not authorized:**
- any other path;
- static-check, CI, workflow, Bicep or `infra/azure/cli/*` changes;
- new Azure, GitHub or monitoring resources;
- any live execution.

## 13. Option A+ (not authorized here)

- **No migration authorization.** Nothing here authorizes a consumption-only environment, an environment-type change or any migration.
- **Documentation finding (DOC, Microsoft Learn "Configure virtual networks in Azure Container Apps environments", Managed resources):** a consumption-only environment deployed into the customer's virtual network is billed for one standard static public IP for egress, plus one standard load balancer (external) or two (internal). That is the same class of charge as today's workload-profiles environment.
- **Consequence:** A+ is not expected to remove the $43.20/month.
- **Disposable test:** any empirical test needs its own owner authorization.

## 14. Verification (proportional; at NPOM-SRC)

**Static:**
- `bash -n` on each script, under `/bin/bash` 3.2 and bash 5;
- ShellCheck (a pinned container image or a local install) with no findings at severity warning or above.

**Mocked tests** (`test_nonprod_scripts.py`, with fake `az` and `curl` on `PATH` and a temporary state directory):

*Start:*
- positive start and stop for each environment;
- repeated execution (idempotency);
- partial start failure at each step, including backend health, frontend 200 and the 401 check;
- containment stops only the components this run started;
- components that were already running are preserved;
- timeouts (PostgreSQL and apps), propagated with exit 4;
- interrupt, with exit 130.

*Refusals:*
- wrong subscription name or digest;
- missing identity file;
- a service-principal sign-in;
- authentication failure;
- production, unknown and empty environment names;
- an adopted or possibly adopted environment, including a failed adoption check;
- lock held, and stale lock.

*Stop:*
- Dev fails and Demo is still stopped, with exit 2;
- final-state verification.

*Guard:*
- every row of §8, including that an intentional start is never stopped and that an automatic restart is contained.

*Hygiene:*
- the fake `az` records every call, and every call is in the §4 set;
- no secret, ID or token appears in stdout, stderr, log or state files;
- no `set -x`.

**Regression:**
- existing suites unchanged and passing (`pytest infra/azure`, lifecycle and CDD-096 static checks);
- `make verify-architecture`;
- CI 6/6.

**Live acceptance (separately authorized, owner-run):**
- `--init-identity`, then `--check`;
- `start-dev.sh`: URL, health, 401 and browser sign-in;
- `stop-all.sh`, with Demo idle;
- the same for Demo;
- `--guard` dry observation;
- read-only cost confirmation after 48–72 h.

## 15. Supersession records

| Superseded or affected text | Disposition |
|---|---|
| CDD-097 §11.1 "only `gh`; never `az`" | Unchanged for `infra/azure/cli/*` and adopted environments. Superseded **only** for the §12 NPOM artifacts on unadopted environments (§3, §4) |
| CDD-095 H-2 | Unchanged obligation. §8 and §9 add an optional owner-operated mechanism that may satisfy the daily check |
| CDD-095 H-14 | The $65 amount is authorized now, amount-only, independent of RT-2 (§11). The $25 step is unchanged |
| Guide Parts 45 and 45a | Unchanged. Part 45b (§12, item 7) is appended |
| CDD-095/096/097 gates, frozen controls, R-97-8 | Unchanged (§10) |

## 16. CR-001, five-hat review and architecture drift

- **Gate A — PASS.** Governance only. Narrow, explicit supersession. No business entity, service or value object. No change to adopted-environment controls.
- **Gate B — PASS (design).** Closed command set, fail-closed preconditions, containment limited to self-initiated changes, conservative guard, and verification proportional to a NonProd objective.
- **Gate C — not applicable.** No business workflow changes.

| Hat | Review |
|---|---|
| Architect | Reuses Parts 45 and 45a; no parallel framework; a clear retirement boundary at adoption |
| Security | Owner sign-in only; subscription/tenant digest check; no IDs or secrets; no create/delete; private networking untouched |
| Operations | Three commands; `--check`; a best-effort guard with the H-2 fallback; budget backstop |
| Product | No change |
| Quality | Mocked positive and negative tests, including restart-versus-intent; ShellCheck; bash 3.2 compatibility |

**Drift:** none to the business architecture. The release manifest is not regenerated.

## 17. Status

**SUBMITTED FOR REVIEW.** On merge, E97-5 authorizes NPOM-SRC implementation (§12) under a separate prompt. Live acceptance, the budget change and any A+ test each need their own authorization.
