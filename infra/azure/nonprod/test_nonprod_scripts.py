"""LOCAL / MOCKED tests for the NonProd Operating Model scripts (CDD-097
Amendment E97-5 s.14). A fake `az` and a fake `curl` on PATH model Dev and
Demo; nothing here touches Azure. Real Azure behaviour (platform state names,
timings, the activity-log shape of an automatic restart) is a live-acceptance
obligation, not proven here.

Set NPOM_TEST_BASH to choose the interpreter (default: /bin/bash, which is
bash 3.2 on macOS)."""

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
BASH = os.environ.get("NPOM_TEST_BASH") or ("/bin/bash" if Path("/bin/bash").exists() else shutil.which("bash"))
SCRIPTS = ("start-dev.sh", "start-demo.sh", "stop-all.sh", "nonprod_lib.sh")

# Fake identifiers. None of them may ever appear in output or local state.
SUB = "6f1c2a7e-0b9d-4c3e-9a51-7d2e8f4b1c90"
TENANT = "0a9b8c7d-6e5f-4a3b-9c2d-1e0f9a8b7c6d"
PG_ID = {e: f"/subscriptions/{SUB}/resourceGroups/rg-noetva-{e}/providers/Microsoft.DBforPostgreSQL/flexibleServers/noetva-{e}-eus2-pg" for e in ("dev", "demo")}
SECRETS = (SUB, TENANT, "Microsoft.DBforPostgreSQL/flexibleServers")

FAKE_AZ = r'''#!__PY__
import json, os, sys, time
ST = os.environ["FAKE_STATE"]
argv = sys.argv[1:]
with open(os.environ["FAKE_CALLS"], "a") as f:
    f.write(json.dumps(argv) + "\n")
s = json.load(open(ST))
def save():
    tmp = ST + ".tmp"
    json.dump(s, open(tmp, "w"))
    os.replace(tmp, ST)
def opt(name):
    return argv[argv.index(name) + 1] if name in argv else None
def out(v):
    save()
    print(v)
    sys.exit(0)
def fail():
    save()
    sys.stderr.write("ERROR: fake failure for /subscriptions/%s tenant %s\n" % (s["account"]["sub"], s["account"]["tenant"]))
    sys.exit(1)
def ident():
    env = opt("-g").split("-")[-1]
    kind = opt("-n").split("-")[-1]
    return env, kind
def tick(env, kind):
    key = env + "." + kind
    p = s["pending"].get(key)
    if p:
        p[1] -= 1
        if p[1] <= 0:
            s["res"][env][kind] = p[0]
            del s["pending"][key]
if argv[:2] == ["account", "show"]:
    a = s["account"]
    if not a["ok"]:
        fail()
    out("\n".join([a["name"], a["type"], a["sub"], a["tenant"]]))
if argv[:2] == ["group", "exists"]:
    if s["lifecycle_rg"] == "error":
        fail()
    out(s["lifecycle_rg"])
if argv[:2] == ["resource", "list"]:
    if s["lifecycle_storage"] == "error":
        fail()
    out(s["lifecycle_storage"].get(opt("--name").replace("noetvalifecycle", ""), 0))
if argv[:2] == ["monitor", "activity-log"]:
    env = [e for e in ("dev", "demo") if opt("--resource-id") == s["pg_id"][e]]
    v = s["activity"].get(env[0]) if env else "error"
    if v == "error" or not opt("--start-time"):
        fail()
    out(v)
if argv[0] in ("postgres", "containerapp") and "show" in argv[1:3]:
    env, kind = ident()
    key = env + "." + kind
    if s["show_fail"].get(key, 0) > 0:
        s["show_fail"][key] -= 1
        fail()
    q = opt("--query")
    if q == "id":
        out(s["pg_id"][env])
    if q == "properties.configuration.ingress.fqdn":
        out("backend-%s.fake.example" % env)
    tick(env, kind)
    out(s["res"][env][kind])
action = argv[2] if argv[:2] == ["postgres", "flexible-server"] else argv[1]
if action in ("start", "stop"):
    env, kind = ident()
    target = ("Ready" if kind == "pg" else "Running") if action == "start" else "Stopped"
    trans = "Starting" if action == "start" else "Stopping"
    s["pending"].pop(env + "." + kind, None)
    b = s["behavior"].get("%s.%s.%s" % (env, kind, action), "ok")
    if b == "ok":
        s["res"][env][kind] = target
        out("")
    if b.startswith("slow:"):
        s["res"][env][kind] = trans
        s["pending"][env + "." + kind] = [target, int(b.split(":")[1])]
        out("")
    if b == "never":
        out("")
    if b == "fail":
        fail()
    if b == "fail_applied":
        s["res"][env][kind] = target
        fail()
    if b == "hang":
        save()
        time.sleep(60)
    if b == "hang_applied":
        s["res"][env][kind] = target
        save()
        time.sleep(60)
sys.stderr.write("UNEXPECTED az call\n")
sys.exit(2)
'''

FAKE_CURL = r'''#!__PY__
import json, os, sys
ST = os.environ["FAKE_STATE"]
url = sys.argv[-1]
with open(os.environ["FAKE_CALLS"], "a") as f:
    f.write(json.dumps(["curl", url]) + "\n")
s = json.load(open(ST))
env = "dev" if ("app.noetva.ai" in url or "backend-dev." in url) else "demo"
if url.endswith("/health"):
    key, comp = "health", "backend"
elif "/api/v1/oqi/command-center" in url:
    key, comp = "oqi", "backend"
else:
    key, comp = "frontend", "frontend"
if s["res"][env][comp] != "Running":
    print("000", end="")
    sys.exit(7)
seq = s["http"][env][key]
code = seq.pop(0) if len(seq) > 1 else seq[0]
tmp = ST + ".tmp"
json.dump(s, open(tmp, "w"))
os.replace(tmp, ST)
print(code, end="")
'''

ALLOWED = [re.compile(p) for p in (
    r"^account show --query \[name, user\.type, id, tenantId\] -o tsv$",
    r"^group exists -n rg-noetva-lifecycle -o tsv$",
    r"^resource list -g rg-noetva-lifecycle --name noetvalifecycle(dev|demo) --query length\(@\) -o tsv$",
    r"^postgres flexible-server show -g rg-noetva-(dev|demo) -n noetva-\1-eus2-pg --query (state|id) -o tsv$",
    r"^containerapp show -g rg-noetva-(dev|demo) -n noetva-\1-eus2-(backend|frontend) --query properties\.runningStatus -o tsv$",
    r"^containerapp show -g rg-noetva-(dev|demo) -n noetva-\1-eus2-backend --query properties\.configuration\.ingress\.fqdn -o tsv$",
    r"^postgres flexible-server (start|stop) -g rg-noetva-(dev|demo) -n noetva-\2-eus2-pg$",
    r"^containerapp (start|stop) -g rg-noetva-(dev|demo) -n noetva-\2-eus2-(backend|frontend)$",
    r"^monitor activity-log list --resource-id \S+ --start-time \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ --max-events 5000 --query .+ -o tsv$",
)]


def digest(v):
    return hashlib.sha256(v.lower().encode()).hexdigest()


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


class Harness:
    def __init__(self, root):
        self.root = root
        self.bin = root / "bin"
        self.bin.mkdir()
        self.state_dir = root / "App Support" / "azure-nonprod"  # a space, like the real path
        self.home = root / "home"
        self.home.mkdir()
        self.calls_file = root / "calls.jsonl"
        self.calls_file.touch()
        self.state_file = root / "fake.json"
        for name, src in (("az", FAKE_AZ), ("curl", FAKE_CURL)):
            p = self.bin / name
            p.write_text(src.replace("__PY__", sys.executable))
            p.chmod(0o755)
        self.outputs = []
        self.write_state({
            "account": {"ok": True, "name": "Noetva NonProd", "type": "user", "sub": SUB, "tenant": TENANT},
            "lifecycle_rg": "false",
            "lifecycle_storage": {"dev": 0, "demo": 0},
            "res": {e: {"pg": "Stopped", "backend": "Stopped", "frontend": "Stopped"} for e in ("dev", "demo")},
            "behavior": {},
            "pending": {},
            "show_fail": {},
            "activity": {"dev": 0, "demo": 0},
            "pg_id": PG_ID,
            "http": {e: {"health": [200], "frontend": [200], "oqi": [401]} for e in ("dev", "demo")},
        })

    # -- fake Azure state
    def read_state(self):
        return json.loads(self.state_file.read_text())

    def write_state(self, s):
        self.state_file.write_text(json.dumps(s))

    def update(self, fn):
        s = self.read_state()
        fn(s)
        self.write_state(s)

    def set_res(self, env, **kv):
        self.update(lambda s: s["res"][env].update(kv))

    def behave(self, key, value):
        self.update(lambda s: s["behavior"].__setitem__(key, value))

    def res(self, env):
        return self.read_state()["res"][env]

    # -- local state
    def init_identity(self, sub=SUB, tenant=TENANT):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "identity.sha256").write_text(f"SUBSCRIPTION_SHA256={digest(sub)}\nTENANT_SHA256={digest(tenant)}\n")
        (self.state_dir / "identity.sha256").chmod(0o600)

    def write_intent(self, env, state, age=timedelta(0), until=None):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        since = datetime.now(timezone.utc) - age
        text = f"STATE={state}\nSINCE={iso(since)}\nSINCE_EPOCH={int(since.timestamp())}\nBY=test\nRUN=test\n"
        if until is not None:
            text += f"UNTIL_EPOCH={int(until.timestamp())}\n"
        (self.state_dir / f"{env}.intent").write_text(text)

    def intent(self, env):
        p = self.state_dir / f"{env}.intent"
        if not p.exists():
            return {}
        return dict(line.split("=", 1) for line in p.read_text().splitlines() if "=" in line)

    # -- runs
    def env(self, **extra):
        e = {
            "PATH": f"{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": str(self.home),
            "LANG": "C",
            "NOETVA_NONPROD_STATE_DIR": str(self.state_dir),
            "NOETVA_NONPROD_POLL_SECONDS": "1",
            "NOETVA_NONPROD_PG_TIMEOUT": "4",
            "NOETVA_NONPROD_APP_TIMEOUT": "4",
            "NOETVA_NONPROD_HTTP_TIMEOUT": "2",
            "NOETVA_NONPROD_CMD_TIMEOUT": "3",
            "NOETVA_NONPROD_NOTIFY": "0",
            "FAKE_STATE": str(self.state_file),
            "FAKE_CALLS": str(self.calls_file),
        }
        e.update(extra)
        return e

    def run(self, script, *args, stdin=subprocess.DEVNULL, **extra):
        p = subprocess.run([BASH, str(HERE / script), *args], env=self.env(**extra), stdin=stdin,
                           capture_output=True, text=True, timeout=120)
        self.outputs.append(p.stdout + p.stderr)
        return p

    def run_lib(self, snippet):
        code = f'NPOM_SCRIPT=test; . "{HERE / "nonprod_lib.sh"}"; {snippet}'
        p = subprocess.run([BASH, "-c", code], env=self.env(), capture_output=True, text=True, timeout=60)
        self.outputs.append(p.stdout + p.stderr)
        return p

    def calls(self):
        return [json.loads(l) for l in self.calls_file.read_text().splitlines() if l.strip()]

    def az_calls(self):
        return [c for c in self.calls() if c[0] != "curl"]

    def mutations(self):
        out = []
        for c in self.az_calls():
            if c[:2] == ["postgres", "flexible-server"] and c[2] in ("start", "stop"):
                out.append((c[2], c[c.index("-n") + 1]))
            elif c[0] == "containerapp" and c[1] in ("start", "stop"):
                out.append((c[1], c[c.index("-n") + 1]))
        return out

    def clear_calls(self):
        self.calls_file.write_text("")


@pytest.fixture
def h(tmp_path):
    harness = Harness(tmp_path)
    harness.init_identity()
    yield harness
    # Every az call in every test must be in the E97-5 s.4 closed set.
    for c in harness.az_calls():
        assert any(p.match(" ".join(c)) for p in ALLOWED), f"az call outside the closed set: {c}"
    # Nothing secret or identifying may leak into output or local state.
    texts = list(harness.outputs)
    if harness.state_dir.exists():
        texts += [p.read_text(errors="replace") for p in harness.state_dir.rglob("*") if p.is_file()]
    for t in texts:
        for secret in SECRETS:
            assert secret.lower() not in t.lower(), f"disclosure of {secret[:8]}..."
    assert not (harness.state_dir / "lock").exists(), "lock left behind"


def all_states(h, env):
    return h.res(env)


RUNNING = {"pg": "Ready", "backend": "Running", "frontend": "Running"}
STOPPED = {"pg": "Stopped", "backend": "Stopped", "frontend": "Stopped"}


# ------------------------------------------------------------------ static hygiene

def test_syntax_valid_under_selected_bash():
    for s in SCRIPTS:
        p = subprocess.run([BASH, "-n", str(HERE / s)], capture_output=True, text=True)
        assert p.returncode == 0, p.stderr


def test_scripts_are_strict_and_never_trace():
    for s in SCRIPTS:
        src = (HERE / s).read_text()
        assert "set -euo pipefail" in src and "set +x" in src
        assert not re.search(r"^\s*set\s+-[a-z]*x", src, re.M), f"{s} enables xtrace"
        assert "eval " not in src
    for s in SCRIPTS[:3]:
        assert os.access(HERE / s, os.X_OK), f"{s} is not executable"


def test_selected_bash_version_reported():
    out = subprocess.run([BASH, "-c", "echo $BASH_VERSION"], capture_output=True, text=True).stdout.strip()
    assert out and out[0] in "345", out


# ------------------------------------------------------------------ start

@pytest.mark.parametrize("env,script,url", [("dev", "start-dev.sh", "https://app.noetva.ai"),
                                           ("demo", "start-demo.sh", "https://demo.noetva.ai")])
def test_start_from_stopped(h, env, script, url):
    h.write_intent(env, "STOPPED")
    p = h.run(script)
    assert p.returncode == 0, p.stdout + p.stderr
    assert f"READY: {url}" in p.stdout
    assert h.res(env) == RUNNING
    other = "demo" if env == "dev" else "dev"
    assert h.res(other) == STOPPED
    assert h.mutations() == [("start", f"noetva-{env}-eus2-pg"), ("start", f"noetva-{env}-eus2-backend"),
                             ("start", f"noetva-{env}-eus2-frontend")]
    curls = [c[1] for c in h.calls() if c[0] == "curl"]
    assert curls == [f"https://backend-{env}.fake.example/health", url,
                     f"https://backend-{env}.fake.example/api/v1/oqi/command-center"]
    i = h.intent(env)
    assert i["STATE"] == "RUNNING" and int(i["UNTIL_EPOCH"]) > time.time() + 11 * 3600
    assert not (h.state_dir / f"{env}.intent.prev").exists()


def test_start_is_idempotent(h):
    assert h.run("start-dev.sh").returncode == 0
    h.clear_calls()
    p = h.run("start-dev.sh")
    assert p.returncode == 0
    assert h.mutations() == []
    assert "already Ready" in p.stdout and "READY: https://app.noetva.ai" in p.stdout


def test_start_hours_option(h):
    assert h.run("start-dev.sh", "--hours", "2").returncode == 0
    assert int(h.intent("dev")["UNTIL_EPOCH"]) < time.time() + 2 * 3600 + 60
    for bad in ("0", "x", ""):
        assert h.run("start-dev.sh", "--hours", bad).returncode == 1


def test_unknown_option_refused(h):
    assert h.run("start-dev.sh", "--force").returncode == 1
    assert h.run("stop-all.sh", "--delete").returncode == 1
    assert h.run("stop-all.sh", "--confirm", "x").returncode == 1
    assert h.mutations() == []


def test_start_fail_applied_counts_by_observed_state(h):
    h.behave("dev.pg.start", "fail_applied")
    p = h.run("start-dev.sh")
    assert p.returncode == 0, p.stdout + p.stderr
    assert h.res("dev") == RUNNING


def test_start_waits_for_slow_postgres(h):
    h.behave("dev.pg.start", "slow:2")
    p = h.run("start-dev.sh")
    assert p.returncode == 0, p.stdout + p.stderr


def test_client_timeout_but_accepted_is_established_by_state(h):
    h.behave("dev.pg.start", "hang_applied")
    p = h.run("start-dev.sh", NOETVA_NONPROD_CMD_TIMEOUT="1")
    assert p.returncode == 0, p.stdout + p.stderr
    assert h.res("dev") == RUNNING


# ------------------------------------------------------------------ start failures and containment

def test_frontend_failure_contains_everything_this_run_started(h):
    h.write_intent("dev", "STOPPED")
    before = (h.state_dir / "dev.intent").read_text()
    h.update(lambda s: s["http"]["dev"].__setitem__("frontend", [503]))
    p = h.run("start-dev.sh")
    assert p.returncode == 1
    assert "Containment complete" in p.stdout
    assert h.res("dev") == STOPPED
    assert h.mutations()[-3:] == [("stop", "noetva-dev-eus2-frontend"), ("stop", "noetva-dev-eus2-backend"),
                                  ("stop", "noetva-dev-eus2-pg")]
    assert (h.state_dir / "dev.intent").read_text() == before


def test_previously_running_resources_are_preserved(h):
    h.set_res("dev", pg="Ready", backend="Running")
    h.write_intent("dev", "RUNNING")
    h.behave("dev.frontend.start", "fail")
    p = h.run("start-dev.sh")
    assert p.returncode == 1
    assert h.res("dev") == {"pg": "Ready", "backend": "Running", "frontend": "Stopped"}
    stops = [m for m in h.mutations() if m[0] == "stop"]
    assert stops == [] or stops == [("stop", "noetva-dev-eus2-frontend")]
    assert ("stop", "noetva-dev-eus2-pg") not in h.mutations()
    assert ("stop", "noetva-dev-eus2-backend") not in h.mutations()
    assert h.intent("dev")["STATE"] == "RUNNING"


def test_health_failure_on_running_environment_stops_nothing(h):
    h.set_res("dev", **RUNNING)
    h.update(lambda s: s["http"]["dev"].__setitem__("health", [500]))
    p = h.run("start-dev.sh")
    assert p.returncode == 1
    assert h.mutations() == []
    assert h.res("dev") == RUNNING


def test_missing_401_is_a_failure(h):
    h.update(lambda s: s["http"]["dev"].__setitem__("oqi", [200]))
    p = h.run("start-dev.sh")
    assert p.returncode == 1
    assert "expected 401" in p.stderr
    assert h.res("dev") == STOPPED


def test_health_retries_until_healthy(h):
    h.update(lambda s: s["http"]["dev"].__setitem__("health", [503, 200]))
    assert h.run("start-dev.sh").returncode == 0


def test_postgres_timeout_exit_4_and_contained(h):
    h.behave("dev.pg.start", "never")
    p = h.run("start-dev.sh")
    assert p.returncode == 4, p.stdout + p.stderr
    assert h.res("dev") == STOPPED
    assert ("start", "noetva-dev-eus2-backend") not in h.mutations()


def test_hung_mutation_unknown_outcome_times_out(h):
    h.behave("dev.pg.start", "hang")
    p = h.run("start-dev.sh", NOETVA_NONPROD_CMD_TIMEOUT="1")
    assert p.returncode == 4
    assert h.res("dev") == STOPPED


def test_containment_failure_reports_unknown(h):
    h.update(lambda s: s["http"]["dev"].__setitem__("frontend", [503]))
    h.behave("dev.pg.stop", "fail")
    p = h.run("start-dev.sh")
    assert p.returncode == 1
    assert "UNKNOWN" in p.stderr and "Recovery" in p.stderr
    assert h.intent("dev")["STATE"] == "UNKNOWN"


def test_transitional_initial_state_refused(h):
    h.set_res("dev", pg="Starting")
    p = h.run("start-dev.sh")
    assert p.returncode == 1 and "in transition" in p.stderr
    assert h.mutations() == []


def test_interrupt_contains_and_exits_130(h):
    h.write_intent("dev", "STOPPED")
    h.behave("dev.backend.start", "slow:1000")
    proc = subprocess.Popen([BASH, str(HERE / "start-dev.sh")], env=h.env(NOETVA_NONPROD_APP_TIMEOUT="60"),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    deadline = time.time() + 30
    while time.time() < deadline and ("start", "noetva-dev-eus2-backend") not in h.mutations():
        time.sleep(0.2)
    time.sleep(1.5)
    os.killpg(proc.pid, signal.SIGINT)
    out, err = proc.communicate(timeout=60)
    h.outputs.append(out + err)
    assert proc.returncode == 130, out + err
    h.update(lambda s: s["pending"].clear())
    assert h.res("dev") == STOPPED
    assert h.intent("dev")["STATE"] == "STOPPED"
    assert "Containment complete" in out


# ------------------------------------------------------------------ refusals

def test_wrong_subscription_name_refused(h):
    h.update(lambda s: s["account"].__setitem__("name", "Noetva Prod"))
    for script in ("start-dev.sh", "stop-all.sh"):
        p = h.run(script)
        assert p.returncode == 1 and "Noetva NonProd" in p.stderr
    assert h.mutations() == []


def test_wrong_subscription_digest_refused(h):
    h.init_identity(sub="11111111-2222-3333-4444-555555555555")
    p = h.run("start-dev.sh")
    assert p.returncode == 1 and "does not match" in p.stderr
    assert h.mutations() == []


def test_wrong_tenant_digest_refused(h):
    h.init_identity(tenant="99999999-8888-7777-6666-555555555555")
    assert h.run("stop-all.sh").returncode == 1
    assert h.mutations() == []


def test_missing_or_corrupt_identity_file_refused(h):
    (h.state_dir / "identity.sha256").unlink()
    p = h.run("start-dev.sh")
    assert p.returncode == 1 and "--init-identity" in p.stderr
    (h.state_dir / "identity.sha256").write_text("SUBSCRIPTION_SHA256=nothex\n")
    assert h.run("start-dev.sh").returncode == 1
    assert h.mutations() == []


@pytest.mark.parametrize("kind", ["servicePrincipal", "managedIdentity"])
def test_non_user_identity_refused(h, kind):
    h.update(lambda s: s["account"].__setitem__("type", kind))
    p = h.run("start-dev.sh")
    assert p.returncode == 1 and "non-user" in p.stderr
    assert h.mutations() == []


def test_authentication_failure_refused(h):
    h.update(lambda s: s["account"].__setitem__("ok", False))
    for script in ("start-dev.sh", "stop-all.sh"):
        p = h.run(script)
        assert p.returncode == 1 and "az login" in p.stderr
    assert all(c[:2] == ["account", "show"] for c in h.az_calls())


@pytest.mark.parametrize("env", ["prod", "production", "staging", "", "dev;x", "DEV", "../dev"])
def test_production_and_unknown_environments_refused(h, env):
    p = h.run_lib(f'npom_start_main "{env}"')
    assert p.returncode == 1 and "not a NonProd environment" in p.stderr
    assert h.az_calls() == []


def test_adopted_environment_refused(h):
    h.update(lambda s: (s.__setitem__("lifecycle_rg", "true"), s.__setitem__("lifecycle_storage", {"dev": 1, "demo": 0})))
    p = h.run("start-dev.sh")
    assert p.returncode == 1 and "retired" in p.stderr
    assert h.mutations() == []
    assert h.run("start-demo.sh").returncode == 0  # the other environment stays under NPOM


@pytest.mark.parametrize("fault", [{"lifecycle_rg": "error"}, {"lifecycle_rg": "maybe"},
                                   {"lifecycle_rg": "true", "lifecycle_storage": "error"}])
def test_failed_adoption_check_refused(h, fault):
    h.update(lambda s: s.update(fault))
    p = h.run("start-dev.sh")
    assert p.returncode == 1 and "adoption check" in p.stderr
    assert h.mutations() == []


def test_unreadable_state_refused_before_mutation(h):
    h.update(lambda s: s["show_fail"].__setitem__("dev.backend", 1))
    assert h.run("start-dev.sh").returncode == 1
    assert h.mutations() == []


# ------------------------------------------------------------------ stop

def test_stop_all_order_and_intent(h):
    for e in ("dev", "demo"):
        h.set_res(e, **RUNNING)
    p = h.run("stop-all.sh")
    assert p.returncode == 0, p.stdout + p.stderr
    assert "Summary: dev=STOPPED demo=STOPPED" in p.stdout
    assert h.mutations() == [("stop", f"noetva-{e}-eus2-{k}") for e in ("dev", "demo") for k in ("frontend", "backend", "pg")]
    for e in ("dev", "demo"):
        assert h.res(e) == STOPPED and h.intent(e)["STATE"] == "STOPPED"


def test_stop_all_is_idempotent(h):
    assert h.run("stop-all.sh").returncode == 0
    h.clear_calls()
    p = h.run("stop-all.sh")
    assert p.returncode == 0 and h.mutations() == []


def test_dev_failure_still_stops_demo_exit_2(h):
    for e in ("dev", "demo"):
        h.set_res(e, **RUNNING)
    h.behave("dev.pg.stop", "fail")
    p = h.run("stop-all.sh")
    assert p.returncode == 2, p.stdout + p.stderr
    assert "Summary: dev=FAILED demo=STOPPED" in p.stdout
    assert h.res("demo") == STOPPED and h.intent("demo")["STATE"] == "STOPPED"
    assert h.intent("dev")["STATE"] == "UNKNOWN"
    assert h.res("dev")["backend"] == "Stopped" and h.res("dev")["frontend"] == "Stopped"


def test_dev_adopted_demo_still_stopped_exit_2(h):
    h.update(lambda s: (s.__setitem__("lifecycle_rg", "true"), s.__setitem__("lifecycle_storage", {"dev": 1, "demo": 0})))
    h.set_res("demo", **RUNNING)
    p = h.run("stop-all.sh")
    assert p.returncode == 2
    assert h.res("demo") == STOPPED
    assert not any("noetva-dev" in m[1] for m in h.mutations())


def test_both_fail_exit_1(h):
    for e in ("dev", "demo"):
        h.set_res(e, **RUNNING)
        h.behave(f"{e}.pg.stop", "fail")
    assert h.run("stop-all.sh").returncode == 1


def test_stop_timeout_is_a_failure(h):
    h.set_res("dev", **RUNNING)
    h.behave("dev.pg.stop", "never")
    p = h.run("stop-all.sh", NOETVA_NONPROD_PG_TIMEOUT="2")
    assert p.returncode == 2
    assert h.intent("dev")["STATE"] == "UNKNOWN"


def test_stop_never_calls_delete_or_create(h):
    for e in ("dev", "demo"):
        h.set_res(e, **RUNNING)
    h.run("stop-all.sh")
    flat = " ".join(" ".join(c) for c in h.az_calls())
    for word in ("delete", "create", "update", "deployment", "role", "keyvault", "execute"):
        assert f" {word} " not in f" {flat} "


# ------------------------------------------------------------------ lock

def test_concurrent_execution_refused(h):
    h.state_dir.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(["/bin/sh", "-c", "sleep 30; true", "stop-all.sh"])
    try:
        (h.state_dir / "lock").mkdir()
        (h.state_dir / "lock" / "owner").write_text(f"{holder.pid} 0 stop-all.sh\n")
        p = h.run("start-dev.sh")
        assert p.returncode == 1 and "Another Noetva NonProd script is running" in p.stderr
        g = h.run("stop-all.sh", "--guard")
        assert g.returncode == 3 and "BUSY" in g.stdout
        assert h.mutations() == []
    finally:
        holder.kill()
        holder.wait()
        shutil.rmtree(h.state_dir / "lock", ignore_errors=True)


def test_stale_lock_is_recovered(h):
    dead = subprocess.Popen(["/bin/sh", "-c", "exit 0"])
    dead.wait()
    (h.state_dir / "lock").mkdir(parents=True)
    (h.state_dir / "lock" / "owner").write_text(f"{dead.pid} 0 start-dev.sh\n")
    p = h.run("start-dev.sh")
    assert p.returncode == 0 and "stale lock" in p.stdout


@pytest.mark.skipif(shutil.which("ps") is None, reason="needs ps to tell a reused PID apart")
def test_lock_held_by_unrelated_process_is_stale(h):
    (h.state_dir / "lock").mkdir(parents=True)
    (h.state_dir / "lock" / "owner").write_text(f"{os.getpid()} 0 start-dev.sh\n")
    p = h.run("start-dev.sh")
    assert p.returncode == 0 and "stale lock" in p.stdout


def test_lock_without_owner_refused_with_instructions(h):
    (h.state_dir / "lock").mkdir(parents=True)
    p = h.run("start-dev.sh")
    assert p.returncode == 1 and "rm -rf" in p.stderr
    assert h.mutations() == []
    shutil.rmtree(h.state_dir / "lock")


# ------------------------------------------------------------------ check (read-only)

def test_check_is_read_only(h):
    for e in ("dev", "demo"):
        h.write_intent(e, "STOPPED")
    before = {p.name: p.read_bytes() for p in h.state_dir.iterdir() if p.is_file()}
    p = h.run("stop-all.sh", "--check")
    assert p.returncode == 0, p.stdout + p.stderr
    assert "All consistent." in p.stdout
    assert h.mutations() == []
    after = {p.name: p.read_bytes() for p in h.state_dir.iterdir() if p.is_file()}
    assert before == after


def test_check_reports_disagreement_exit_3(h):
    h.write_intent("dev", "STOPPED")
    h.write_intent("demo", "STOPPED")
    h.set_res("dev", pg="Ready")
    p = h.run("stop-all.sh", "--check")
    assert p.returncode == 3 and "ATTENTION" in p.stdout
    assert h.mutations() == []


# ------------------------------------------------------------------ guard (E97-5 s.8)

SEVEN_DAYS = timedelta(days=7)


def guard(h):
    p = h.run("stop-all.sh", "--guard")
    return p, {e: (h.state_dir / f"{e}.guard").read_text() for e in ("dev", "demo")}


def test_guard_ok_when_stopped(h):
    for e in ("dev", "demo"):
        h.write_intent(e, "STOPPED")
    p, g = guard(h)
    assert p.returncode == 0 and h.mutations() == []
    assert all(" OK" in v for v in g.values())


def test_guard_contains_automatic_restart(h):
    for e in ("dev", "demo"):
        h.write_intent(e, "STOPPED", age=SEVEN_DAYS)
    h.set_res("dev", pg="Ready")
    p, g = guard(h)
    assert p.returncode == 3
    assert "AUTO_RESTART_CONTAINED" in g["dev"] and " OK" in g["demo"]
    assert h.mutations() == [("stop", "noetva-dev-eus2-pg")]
    assert h.res("dev") == STOPPED
    assert h.intent("dev")["STATE"] == "STOPPED"


def test_guard_never_stops_intentional_start(h):
    h.write_intent("dev", "RUNNING", age=SEVEN_DAYS, until=datetime.now(timezone.utc) + timedelta(hours=5))
    h.write_intent("demo", "STOPPED")
    h.set_res("dev", **RUNNING)
    p, g = guard(h)
    assert p.returncode == 0 and h.mutations() == []
    assert "INTENTIONAL" in g["dev"]
    h.set_res("dev", backend="Stopped", frontend="Stopped")  # even with only PostgreSQL running
    p, g = guard(h)
    assert h.mutations() == [] and "INTENTIONAL" in g["dev"]


def test_guard_reports_running_past_plan(h):
    h.write_intent("dev", "RUNNING", until=datetime.now(timezone.utc) - timedelta(hours=1))
    h.write_intent("demo", "STOPPED")
    h.set_res("dev", **RUNNING)
    p, g = guard(h)
    assert p.returncode == 3 and "INTENTIONAL_PAST_PLAN" in g["dev"]
    assert h.mutations() == []


@pytest.mark.parametrize("intent", [None, "UNKNOWN", "TRANSITION", "CORRUPT"])
def test_guard_ambiguous_intent_reports_only(h, intent):
    if intent == "CORRUPT":
        h.state_dir.mkdir(parents=True, exist_ok=True)
        (h.state_dir / "dev.intent").write_text("STATE=STOPPED\nSINCE=yesterday\nSINCE_EPOCH=abc\n")
    elif intent:
        h.write_intent("dev", intent, age=SEVEN_DAYS)
    h.write_intent("demo", "STOPPED")
    h.set_res("dev", pg="Ready")
    p, g = guard(h)
    assert p.returncode == 3 and "AMBIGUOUS" in g["dev"]
    assert h.mutations() == []


@pytest.mark.parametrize("case", ["start-event", "activity-error", "too-recent", "app-running", "pg-transition",
                                  "id-unreadable"])
def test_guard_refuses_without_complete_evidence(h, case):
    h.write_intent("dev", "STOPPED", age=timedelta(days=1) if case == "too-recent" else SEVEN_DAYS)
    h.write_intent("demo", "STOPPED")
    h.set_res("dev", pg="Starting" if case == "pg-transition" else "Ready")
    if case == "start-event":
        h.update(lambda s: s["activity"].__setitem__("dev", 1))
    if case == "activity-error":
        h.update(lambda s: s["activity"].__setitem__("dev", "error"))
    if case == "app-running":
        h.set_res("dev", backend="Running")
    if case == "id-unreadable":
        h.update(lambda s: s["pg_id"].__setitem__("dev", ""))
    p, g = guard(h)
    assert p.returncode == 3 and "AMBIGUOUS" in g["dev"], g
    assert h.mutations() == []


def test_guard_adoption_and_identity_failures_report_only(h):
    for e in ("dev", "demo"):
        h.write_intent(e, "STOPPED", age=SEVEN_DAYS)
    h.set_res("dev", pg="Ready")
    h.update(lambda s: s.__setitem__("lifecycle_rg", "error"))
    p, g = guard(h)
    assert p.returncode == 3 and "adoption check failed" in g["dev"]
    h.update(lambda s: (s.__setitem__("lifecycle_rg", "true"), s.__setitem__("lifecycle_storage", {"dev": 1, "demo": 0})))
    p, g = guard(h)
    assert "RETIRED" in g["dev"]
    h.update(lambda s: s["account"].__setitem__("ok", False))
    assert h.run("stop-all.sh", "--guard").returncode == 1
    assert h.mutations() == []


def test_guard_contain_failure_exit_1(h):
    for e in ("dev", "demo"):
        h.write_intent(e, "STOPPED", age=SEVEN_DAYS)
    h.set_res("dev", pg="Ready")
    h.behave("dev.pg.stop", "fail")
    p, g = guard(h)
    assert p.returncode == 1 and "CONTAIN_FAILED" in g["dev"]


def test_check_shows_last_guard_result(h):
    for e in ("dev", "demo"):
        h.write_intent(e, "STOPPED")
    guard(h)
    p = h.run("stop-all.sh", "--check")
    assert "last guard: " in p.stdout and " OK" in p.stdout


# ------------------------------------------------------------------ identity initialization and local state

def test_init_identity_records_digests_only(h):
    (h.state_dir / "identity.sha256").unlink()
    p = h.run("stop-all.sh", "--init-identity", "--confirm", "Noetva NonProd")
    assert p.returncode == 0, p.stdout + p.stderr
    f = h.state_dir / "identity.sha256"
    assert f.read_text() == f"SUBSCRIPTION_SHA256={digest(SUB)}\nTENANT_SHA256={digest(TENANT)}\n"
    assert oct(f.stat().st_mode & 0o777) == "0o600"
    assert oct(h.state_dir.stat().st_mode & 0o777) == "0o700"
    assert "already recorded" in h.run("stop-all.sh", "--init-identity", "--confirm", "Noetva NonProd").stdout


def test_init_identity_refusals(h):
    (h.state_dir / "identity.sha256").unlink()
    assert h.run("stop-all.sh", "--init-identity", "--confirm", "Noetva Prod").returncode == 1
    assert h.run("stop-all.sh", "--init-identity").returncode == 1  # no TTY, no confirmation
    h.update(lambda s: s["account"].__setitem__("type", "servicePrincipal"))
    assert h.run("stop-all.sh", "--init-identity", "--confirm", "Noetva NonProd").returncode == 1
    h.update(lambda s: s["account"].__setitem__("type", "user"))
    h.init_identity(sub="11111111-2222-3333-4444-555555555555")
    p = h.run("stop-all.sh", "--init-identity", "--confirm", "Noetva NonProd")
    assert p.returncode == 1 and "different identity" in p.stderr
    assert not (h.state_dir / "identity.sha256.tmp").exists()


def test_local_state_files_are_private(h):
    assert h.run("start-dev.sh").returncode == 0
    assert h.run("stop-all.sh").returncode == 0
    for p in h.state_dir.iterdir():
        if p.is_file():
            assert p.stat().st_mode & 0o077 == 0, p.name
    log = (h.state_dir / "ops.log").read_text()
    assert "start-dev.sh dev start ok" in log and "stop-all.sh demo stop ok" in log


def test_interrupted_transition_is_recoverable_by_stop_all(h):
    h.write_intent("dev", "TRANSITION")
    h.set_res("dev", pg="Ready", backend="Stopped", frontend="Stopped")
    assert h.run("stop-all.sh", "--check").returncode == 3
    assert h.run("stop-all.sh").returncode == 0
    assert h.intent("dev")["STATE"] == "STOPPED"
    assert h.run("stop-all.sh", "--check").returncode == 0


def test_interrupted_stop_exits_130_and_rerun_finishes(h):
    for e in ("dev", "demo"):
        h.set_res(e, **RUNNING)
    h.behave("dev.backend.stop", "slow:1000")
    proc = subprocess.Popen([BASH, str(HERE / "stop-all.sh")], env=h.env(NOETVA_NONPROD_APP_TIMEOUT="60"),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    deadline = time.time() + 30
    while time.time() < deadline and ("stop", "noetva-dev-eus2-backend") not in h.mutations():
        time.sleep(0.2)
    time.sleep(1.5)
    os.killpg(proc.pid, signal.SIGINT)
    out, err = proc.communicate(timeout=60)
    h.outputs.append(out + err)
    assert proc.returncode == 130, out + err
    assert "Run ./stop-all.sh again" in err
    assert h.intent("dev")["STATE"] == "UNKNOWN"
    assert not any("noetva-demo" in m[1] for m in h.mutations())
    h.behave("dev.backend.stop", "ok")
    assert h.run("stop-all.sh").returncode == 0
    assert h.intent("dev")["STATE"] == "STOPPED" and h.intent("demo")["STATE"] == "STOPPED"
