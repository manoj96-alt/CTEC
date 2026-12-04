# DR-BOOTSTRAP-001 — Database role and grant recovery for Noetva Dev and Demo

| Item | Value |
|---|---|
| Authority | CDD-095 v1.0 G-4, D-09, §9 (CONDITIONAL class), §19.2, §20 ("Bootstrap needed after deletion"); CDD-096 §6, §10.1, §10.4, D-5 |
| Environments | `dev`, `demo` only (H-10). Never staging or production. |
| Status | **SOURCE** (AZCO-I2). Every step below is **RUNTIME-UNPROVEN** until executed under a separate authorization. |
| Approval | **Pending human approval (G-4).** Until it is approved, the existing `noetva-<env>-eus2-db-bootstrap` jobs must **not** be deleted. |
| Classification | PUBLIC-SAFE. Key Vault secret **names** only (G-4). No value, DSN, identifier or resource ID appears here. |

**Routine lifecycle boundary.** The lifecycle (Start, Stop, Extend, Hold, Hibernate, Resume, the sweep and the restart monitor) **never executes database bootstrap automatically**. No workflow, ops script, CLI or controller refers to the bootstrap job, its image or its SQL; static check `I2-A04-no-routine-path-executes-bootstrap-or-resume-template` enforces this. Resume never recreates the bootstrap job (G-4). This procedure is invoked only by a human, under its own authorization.

---

## 1. Purpose and triggers

Use this procedure **only** to recreate or repair the two application database roles and their grants:
- `noetva_app` (DML only; used by the backend and by Demo golden restore);
- `noetva_migrate` (DDL and DML, table owner; used only by the migrate job).

| Trigger | Evidence that justifies invoking it |
|---|---|
| T-1 The bootstrap job was deleted under G-4 and the roles or grants must be repaired | Backend or migrate logs show `password authentication failed` or `permission denied` for these roles |
| T-2 Grant drift | db-verify fails, or a governed probe shows a missing grant for `noetva_app`/`noetva_migrate` |
| T-3 Credential rotation (CDD-096 §10.4, R-P1-7) | A separate rotation authorization exists (DB + SECRET classes) |
| T-4 After a PITR restore to a **new** server | Only if the restored roles are proven broken. Roles are server objects and are normally carried by PITR, so verify first. |

**Out of scope:**
- data restore (PITR is a separate DB authorization, CDD-095 §20);
- the verification role `noetva_verify` (`003_create_verify_role.sql`, CDD-095 RT-4);
- Key Vault hardening;
- the bootstrap redesign (H-11 remainder).

## 2. What bootstrap changes, and what it never touches

`infra/azure/db-bootstrap/001_create_roles_and_grants.sql`, run by `infra/azure/scripts/run_db_bootstrap.sh` as the server administrator `noetva_pg_admin`:

| Statement | Effect | Idempotent? |
|---|---|---|
| `CREATE EXTENSION IF NOT EXISTS pgcrypto` | extension present | yes |
| `CREATE ROLE … IF NOT EXISTS` (via `DO` block) | roles exist with `NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION` | yes |
| `ALTER ROLE noetva_app / noetva_migrate WITH PASSWORD` | **both passwords are reset unconditionally** | **only with the same values** |
| `GRANT CONNECT`, `USAGE`, `CREATE` (migrate), DML on all tables, sequence usage | grants | yes |
| `REVOKE ALL … FROM PUBLIC` (database, schema `public`) | PUBLIC has no access | yes |
| `ALTER DEFAULT PRIVILEGES FOR ROLE noetva_migrate` | future tables are granted to `noetva_app` | yes |

**It never touches:**
- business rows: no `INSERT`, `UPDATE`, `DELETE`, `TRUNCATE` or `COPY`;
- business schema: no `CREATE`, `ALTER` or `DROP` on business tables;
- `noetva_verify` and its explicit grants. `REVOKE … FROM PUBLIC` does not affect explicit grants.

**The coupling that makes it dangerous.** The two passwords embedded in the Key Vault DSNs must equal the passwords bootstrap sets:
- `ctec-database-url` embeds the `noetva_app` password;
- `ctec-migration-database-url` embeds the `noetva_migrate` password.

A run with any other value immediately breaks the backend, the migrate job and Demo golden restore. That is an availability outage, not data loss. Every run therefore uses the values held in Key Vault, unless a separate rotation authorization (T-3) changes Key Vault first.

## 3. Required identities and permissions

| Actor | Right | Scope | Why |
|---|---|---|---|
| Human operator | Owner (or Contributor + User Access Administrator) | `rg-noetva-<env>` | Deploys the job module. The module declares the job identity's AcrPull role assignment, so it needs `Microsoft.Authorization/roleAssignments/write`. Also starts and reads the job. |
| Human operator | Key Vault Secrets Officer (vault scope; the only vault-scope data role left by CDD-096 §10.1) | `noetva-<env>-eus2-kv` | Reads the `postgres-*` secrets **locally** to pass them as secure deployment parameters |
| Human operator | PostgreSQL start/stop (Owner) under lifecycle ownership (CDD-095 §12) | `noetva-<env>-eus2-pg` | The server is normally stopped (H-2) |
| `noetva-<env>-eus2-db-bootstrap-identity` (PERMANENT, CDD-095 §9) | AcrPull only | `noetva<env>eus2acr` | Pulls the bootstrap image. It has **no** Key Vault role and **no** database role: the database login uses the admin password. |
| Database login `noetva_pg_admin` | server administrator (break-glass) | `ctec` database | Runs `001` |

**Never used, never granted for this procedure:**
- `id-cicd` (CDD-096 §6: never any action on `db-bootstrap`);
- `id-lifecycle-<env>`, `id-verify-exec-<env>`, `id-dbverify-<env>`, `id-hibernation-<env>`;
- `id-backend`, `id-frontend`, `id-migration`;
- any GitHub workflow;
- any AI agent session. An agent never reads, handles or prints a credential value.

## 4. Credential references (names only)

**Key Vault `noetva-<env>-eus2-kv`.** On 2026-12-03 all five names were confirmed present in both the Dev and Demo vaults (read-only listing, names only; no value was read):

| Secret name | Holds (class S) | Role in this procedure |
|---|---|---|
| `postgres-admin-password` | `noetva_pg_admin` password | `postgresAdminPassword` secure parameter |
| `postgres-app-password` | `noetva_app` password | `postgresAppPassword` secure parameter |
| `postgres-migrate-password` | `noetva_migrate` password | `postgresMigratePassword` secure parameter |
| `ctec-database-url` | full `noetva_app` DSN | must embed `postgres-app-password` (consistency check §6 step R2) |
| `ctec-migration-database-url` | full `noetva_migrate` DSN | must embed `postgres-migrate-password` |

**Job-level Container Apps secrets** (inline, set from the secure parameters; CDD-096 R-P1-7):
- `pg-admin-password`
- `pg-app-password`
- `pg-migrate-password`

They exist only while the job exists. That is why §6 step R8 deletes the job after a successful run.

**Handling rules:**
- Values travel Key Vault → the operator's local shell → a secure deployment parameter file in a private `0700` temporary directory, which is deleted afterwards.
- Never through a command-line argument (visible in the process list), a GitHub variable or secret, a workflow log, the repository, a ticket or chat.
- Shell: `set +x`; `az … -o none` for mutations.

## 5. Database connectivity prerequisites

- **Network.** PostgreSQL is private (`publicNetworkAccess: Disabled`). It resolves only through the private DNS zone `noetva-<env>-eus2.postgres.database.azure.com` linked to `noetva-<env>-eus2-vnet`. The job reaches it only because it runs inside the managed environment `noetva-<env>-eus2-cae` (subnet `snet-container-apps`).
- **TLS.** `PGSSLMODE=require`. Host: `noetva-<env>-eus2-pg.postgres.database.azure.com`. Database: `ctec`.
- **Recovery window (CDD-097 §9.3; replaces the earlier "operator holds lifecycle ownership").** Role/grant recovery (and credential rotation) runs **only** while the environment is in `START_AWAITING_AUTH_ATTESTATION` or `RESUME_AWAITING_AUTH_ATTESTATION`. In that window:
  - the START/RESUME ownership is held and deadline-protected, so no governed actor can mutate until the deadline;
  - PostgreSQL is Ready (the Start/Resume started it; nothing is started for the recovery);
  - the managed environment exists (recreated by the governed Resume when the environment was HIBERNATED);
  - data integrity was already verified (db-verify fingerprint equality for this operation);
  - no execution of `migrate`, `golden-restore` or `db-verify` is non-terminal, and no deploy is running.
- **Exits.** After recovery the operator performs the H-3 attestation (READY). If the deadline passes, containment records `FAILED_*`; a retry (Start, or Resume from `FAILED_RESUME`) re-enters the window.
- **No circular dependency (resolves U-6).** Backend `/health` touches no database, db-verify uses the separate `noetva_verify` role and an unauthenticated OQI request is rejected (401) before any data access. A Resume therefore reaches the window without `noetva_app` or `noetva_migrate`; a Resume that fails before the window (environment, application tier, access restoration, DNS or certificates) never fails because of an application role, so the cause is fixed and the Resume retried.

## 6. Role and grant recovery procedure

Commands are templates; `<env>` ∈ {`dev`, `demo`}. Resource IDs are captured into shell variables and never echoed.

**R0 — Authorization record (CP-1).** Record the following before anything runs:
- environment;
- trigger (T-1…T-4) and its evidence;
- the authorizing human, with the H-7 self-approval acknowledgement where applicable;
- authorization classes: DB, SECRET (read), AZ-ND-DEP (job deploy), AZ-ND-OPS (PostgreSQL start/stop), and AZ-D (job deletion, step R8).

**R1 — Read-only assessment `[AZURE READ-ONLY]`:**
```bash
az postgres flexible-server show -g rg-noetva-<env> -n noetva-<env>-eus2-pg --query "{state:state, earliestRestore:backup.earliestRestoreDate}" -o json
az containerapp job show -g rg-noetva-<env> -n noetva-<env>-eus2-db-bootstrap --query "properties.provisioningState" -o tsv   # absent after G-4 deletion
for j in migrate golden-restore db-verify; do
  az containerapp job execution list -g rg-noetva-<env> -n noetva-<env>-eus2-$j --query "[?properties.status=='Running'] | length(@)" -o tsv 2>/dev/null
done   # every count must be 0
```
A PITR restore point must exist inside the retention window (7 days). It is the data safety net for every DB-class action. Using it is a separate DB authorization.

**R2 — Credential consistency (operator only; prints `MATCH` or `MISMATCH`, never a value):**
```bash
python3 - <<'PY'
import subprocess, urllib.parse
def secret(name):
    return subprocess.run(["az", "keyvault", "secret", "show", "--vault-name", "noetva-<env>-eus2-kv", "--name", name,
                           "--query", "value", "-o", "tsv"], capture_output=True, text=True, check=True).stdout.rstrip("\n")
for pw, dsn in (("postgres-app-password", "ctec-database-url"), ("postgres-migrate-password", "ctec-migration-database-url")):
    embedded = urllib.parse.unquote(urllib.parse.urlsplit(secret(dsn)).password or "")
    print(pw, "MATCH" if embedded == secret(pw) else "MISMATCH")
PY
```
On `MISMATCH`, **STOP**. Running bootstrap would break whichever side does not match. Reconcile under a rotation authorization (T-3), which updates the password and the DSN together.

**R3 — Image (CP-2).** Use only a digest-pinned image `noetva<env>eus2acr.azurecr.io/noetva/db-bootstrap@sha256:<digest>`:
- **preferred:** the digest recorded and ACR-locked before the job's deletion (U-2);
- **otherwise:** a rebuild from `infra/azure/db-bootstrap/Dockerfile` at a reviewed `main` commit, under a separate AZ-ND-DEP authorization, pushed and locked:
  ```bash
  az acr repository update --name noetva<env>eus2acr --image noetva/db-bootstrap@sha256:<digest> --write-enabled false --delete-enabled false
  ```

**Never use `main.bicep` for this (D-07).** It re-PUTs the PostgreSQL server and requires the administrator password as a server property.

**R4 — Deploy the job only (AZ-ND-DEP, CP-2).** The deployment is RG-scoped and targets the job module alone:
```bash
umask 077; D=$(mktemp -d)
CAE_ID=$(az containerapp env show -g rg-noetva-<env> -n noetva-<env>-eus2-cae --query id -o tsv)
ACR_ID=$(az acr show -g rg-noetva-<env> -n noetva<env>eus2acr --query id -o tsv)
# Write $D/p.json (parameters file) with: name=noetva-<env>-eus2-db-bootstrap, location=eastus2,
# tags = the environment's tags (resources.bicep), environmentId=$CAE_ID, acrId=$ACR_ID,
# acrLoginServer=noetva<env>eus2acr.azurecr.io, imageReference=<R3 digest reference>,
# postgresHost=noetva-<env>-eus2-pg.postgres.database.azure.com,
# postgresAdminPassword / postgresAppPassword / postgresMigratePassword = the three postgres-* Key Vault values.
az deployment group what-if -g rg-noetva-<env> -f infra/azure/modules/container-apps-job-db-bootstrap.bicep -p @$D/p.json
```
The what-if must show only:
- create (or no change) of the job;
- no change to the identity `noetva-<env>-eus2-db-bootstrap-identity` (PERMANENT);
- no change to its AcrPull assignment.

Anything else is a **STOP**. Then:
```bash
az deployment group create -g rg-noetva-<env> -f infra/azure/modules/container-apps-job-db-bootstrap.bicep -p @$D/p.json -o none
rm -rf "$D"
```

**R5 — Start PostgreSQL** under lifecycle ownership (AZ-ND-OPS), and wait for `state == Ready`.

**R6 — Run once (DB, CP-3).** Record the execution name, and never start a second execution while one is non-terminal:
```bash
EXEC=$(az containerapp job start -g rg-noetva-<env> -n noetva-<env>-eus2-db-bootstrap --query name -o tsv)
az containerapp job execution show -g rg-noetva-<env> -n noetva-<env>-eus2-db-bootstrap --job-execution-name "$EXEC" --query properties.status -o tsv
```

**R7 — Verify** (§8).

**R8 — Remove the inline credentials (AZ-D, CP-4).** Delete the job, which deletes its three inline secrets. Keep the identity (PERMANENT).
```bash
az containerapp job delete -g rg-noetva-<env> -n noetva-<env>-eus2-db-bootstrap --yes -o none
```

**R9 — Stop PostgreSQL** again (H-2) and release ownership.

## 7. Idempotency and failure handling

| Failure point | Database effect | Handling |
|---|---|---|
| R4 deployment fails | none | Fix the cause; re-run the what-if; retry |
| Image pull, DNS, network or TLS failure before connecting | none | Fix; one new execution |
| `001` fails part-way (`ON_ERROR_STOP`; statements autocommit) | Partial: e.g. role created, some grants missing | Re-run with the **same** values. Every statement converges to the same end state. |
| Run with a password that differs from Key Vault | Backend, migrate and golden restore cannot authenticate | Roll forward: re-run with the Key Vault values (R2 must MATCH). Never change Key Vault to match an unknown value. |
| Execution status unknown (timeout is 300 s, `replicaRetryLimit` is 0) | Unknown | Treat as an unresolved outcome. Do **not** start again until the execution is terminal and its logs are read. |
| Concurrent migrate, golden restore or db-verify | Interleaved privileges or credentials | Prevented by R1 quiescence and ownership. If observed: stop, wait for terminal state, re-assess. |

The job has `parallelism: 1` and no automatic retry. A second execution is always a deliberate human act.

## 8. Verification

1. The execution status is `Succeeded`. The job log (Log Analytics, `ContainerAppConsoleLogs_CL` for the job) contains `bootstrap complete: noetva_app (DML-only) and noetva_migrate (DDL+DML) exist and are granted correctly`, and `[run_db_bootstrap] roles and grants applied (no secret values were printed above)`. Read only those two lines; never export the log.
2. The application authenticates: a governed **Start** (AZ-ND-OPS) reaches READY. READY requires:
   - db-verify succeeds, with its privilege self-attestation;
   - the business-content fingerprint equals the trusted fingerprint (bootstrap changes no business content, so a mismatch is a `FAILED_*` integrity finding, investigated and never waived);
   - backend `/health` returns 200 and an unauthenticated OQI call returns 401;
   - the operator's authenticated-browser attestation (H-3).
3. No `password authentication failed` or `permission denied` for `noetva_app`/`noetva_migrate` in the backend logs after the Start.
4. The migrate job is **not** run to "test" credentials. A migrate execution happens only in a separately authorized deployment.

LOCAL rehearsal (optional, before CP-3): run the same script against a disposable `postgres:17-alpine` container (guide Part 15) and execute `002_validate_role_privileges.sql` as `noetva_app` there.

## 9. Rollback

- **Roles and grants.** `001` only creates and grants, so there is nothing destructive to undo. Recovery is roll-forward with the correct values.
- **Wrong passwords.** Re-run with the Key Vault values (§7).
- **Lost Key Vault values.** Use a separate rotation authorization (DB + SECRET):
  1. generate new values;
  2. update `postgres-app-password`, `postgres-migrate-password` **and** both DSNs;
  3. run this procedure with them;
  4. restart one backend revision. The Key Vault references resolve on the new revision.
- **Unknown administrator password.** `az postgres flexible-server update --admin-password` is a separate AZ + SECRET authorization (guide Part 23). It is never part of this procedure.
- **Job.** Delete it (R8). Re-deploying is always from the module, never from `main.bicep`.
- **Data.** Out of scope. A PITR restore needs its own DB authorization (CDD-095 §20).

## 10. Protection of business and golden Demo data

- `001` contains no statement that reads, writes or deletes business rows. A reviewer confirms that the SQL file used is byte-identical to `main` (`git diff` is empty) before CP-3.
- Golden restore, migrate, demo seeders, `reset-db` and `demo-reset` are **never** run as part of this procedure.
- Demo:
  - Demo stays DORMANT during fundraising windows (H-13); Demo DR during such a window needs explicit owner approval;
  - after Demo DR, golden data integrity is proven by the READY fingerprint equality (§8), not by re-running golden restore.
- No database content is queried, exported or printed by the operator or any tool during this procedure. The only database output is the two fixed log lines in §8.
- A PITR restore point inside the retention window is confirmed before CP-3 (R1).

## 11. Authorization checkpoints

| Checkpoint | Gate | Who |
|---|---|---|
| CP-0 | Approval of this document (G-4). It **enables** a separately authorized deletion of the existing bootstrap jobs; it authorizes nothing else. | Human owner |
| CP-1 | DR invocation for one environment: trigger evidence, classes (R0) | Human owner |
| CP-2 | Image digest (R3) and job what-if (R4) reviewed | Human operator |
| CP-3 | Preconditions: R1 quiescence, R2 `MATCH`, PITR point present, ownership held, SQL byte-identical to `main` | Human operator |
| CP-4 | Verification passed (§8); job deletion (R8) | Human operator |
| CP-5 | READY plus the H-3 attestation recorded; PostgreSQL stopped (R9) | Human operator |

Each checkpoint is recorded in the run's evidence. Single-operator self-approval is acknowledged as **not** independent review (H-7).

## 12. Unresolved prerequisites (block safe retirement of the existing bootstrap job)

The existing `noetva-dev-eus2-db-bootstrap` and `noetva-demo-eus2-db-bootstrap` jobs **must stay** until every item below classified as mandatory is closed, and every deferral is recorded. Classification per CDD-097 §9.2 (no safety-critical prerequisite is deferred):

| ID | Prerequisite | Class (CDD-097 §9.2) | Closure | Status (2026-12-04) |
|---|---|---|---|---|
| U-1 | Human approval of this document (G-4 CP-0) | **Mandatory before retirement** | Owner approval record | **Open** |
| U-2 | Bootstrap digest recorded in protected storage (OS) and ACR-locked with read-back. A rebuild is not an acceptable substitute for retirement. | **Mandatory before retirement** | Operator evidence | **Open.** Read-only observation (2026-12-03): the live bootstrap digests are **unlocked** in both registries. |
| U-3 | Credential consistency `MATCH` (R2) and a valid admin password | **Mandatory before runtime use** (any DR or rotation) **and before retirement** | Operator R2 output | **Open.** Operator only; agents cannot read values. |
| U-4 | Credential rotation (app, migrate, admin) | **Mandatory before V4** (O-8) and before retirement | CDD-097 §9.4 (separately authorized) | **Open** |
| U-5 | Inline job secrets (H-11 remainder, CDD-096 D-5) | **Deferred, with safety justification.** After P-1 no automated identity holds `listSecrets` or any action on the bootstrap job; U-4 invalidates every previously exposed value; retirement removes the secrets. | Recorded residual | **Deferred (accepted residual)** |
| U-6 | DR ordering while HIBERNATED | **Resolved** by the recovery window (§5; CDD-097 §9.3) | AZCO-I3 source documentation (this section, the guide's Hibernate/Resume runbook) | **Resolved (I3 source)** |
| U-7 | Stand-alone deployment of `container-apps-job-db-bootstrap.bicep` | **Mandatory before retirement** | Proven at runtime by the rotation run (CDD-097 §9.4 R-4: what-if plus update of the existing job) | **RUNTIME-UNPROVEN** |
| U-8 | Role and grant validation | **Mandatory before retirement**, in two parts: (a) LOCAL: the CDD-097 §9.5 Docker exercise runs `002_validate_role_privileges.sql`; (b) RUNTIME: `noetva_app` through the H-3 attestation after rotation, `noetva_migrate` through the first governed deploy (CDD-096 P8 at V4) | Docker log; V4 evidence | **Open** ((a) has a local proof: G4P-SRC) |

Hibernate refuses while the bootstrap job exists (`BOOTSTRAP_JOB_PRESENT`, CDD-097 §8 E-1, §9.1): retirement (CDD-097 §9.6, a separately authorized operator action) precedes each environment's first Hibernate, Dev before Demo, and retains the job's own identity.

## 13. Evidence labels

- **SOURCE / STATIC:** this document, the SQL and script it references, and the static checks named above.
- **Discovery evidence:** read-only on 2026-12-03 (secret names, job presence, ACR lock flags); not runtime certification.
- **RUNTIME-UNPROVEN:** every step in §6 to §9.
