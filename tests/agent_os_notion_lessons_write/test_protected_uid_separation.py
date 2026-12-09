"""Real-kernel multi-UID checks for the protected journal broker and publisher.

These run the actual broker module, a real Unix socket and distinct
unprivileged UIDs; no provider or credential is contacted. They need root,
`setpriv`, Linux ``SO_PEERCRED`` and a checkout readable by those UIDs, and
otherwise SKIP. A skipped run is not evidence: record where it did execute.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BROKER, PUBLISHER, WORKER, SOCKET_GROUP = 61101, 61102, 61103, 61150
SRC = ":".join(str(ROOT / p) for p in ("", "src", "08_Tooling/agent-os-execution-service/src",
                                       "08_Tooling/workflow-scheduler/src",
                                       "08_Tooling/agent-memory-context-manager/src"))
SECRET = "SENTINEL-WRITER-CREDENTIAL"


def _as(uid, gid, groups, argv, env, **kw):
    cmd = ["setpriv", f"--reuid={uid}", f"--regid={gid}",
           f"--groups={groups}" if groups else "--clear-groups"] + argv
    return subprocess.Popen(cmd, cwd=ROOT, env=env, **kw)


def _run(uid, gid, groups, code, env):
    proc = _as(uid, gid, groups, [sys.executable, "-c", code], env,
               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out, err = proc.communicate(timeout=120)
    return proc.returncode, out.strip(), err


@pytest.fixture
def host():
    if os.geteuid() != 0 or shutil.which("setpriv") is None or not hasattr(socket, "SO_PEERCRED"):
        pytest.skip("needs root, setpriv and Linux SO_PEERCRED (not evidence when skipped)")
    base = Path(tempfile.mkdtemp(prefix="agent-os-uid-", dir="/var/tmp"))
    os.chmod(base, 0o755)
    env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": SRC, "PYTHONDONTWRITEBYTECODE": "1", "HOME": "/nonexistent"}
    probe = subprocess.run(["setpriv", f"--reuid={WORKER}", f"--regid={WORKER}", "--clear-groups",
                            sys.executable, "-c", "import scripts.agent_os_notion_lessons_write"],
                           cwd=ROOT, env=env, capture_output=True)
    if probe.returncode != 0:
        shutil.rmtree(base, ignore_errors=True)
        pytest.skip("checkout or interpreter is not readable by unprivileged UIDs")
    dirs = {}
    for name, uid, gid, mode in (("journal", BROKER, BROKER, 0o700), ("sock", BROKER, SOCKET_GROUP, 0o750),
                                 ("receipts", PUBLISHER, PUBLISHER, 0o700), ("rogue", WORKER, WORKER, 0o755)):
        dirs[name] = base / name
        dirs[name].mkdir()
        os.chown(dirs[name], uid, gid)
        os.chmod(dirs[name], mode)
    benv = dict(env, AGENT_OS_LEARNING_JOURNAL_DIR=str(dirs["journal"]),
                AGENT_OS_LEARNING_JOURNAL_SOCKET=str(dirs["sock"] / "b.sock"),
                AGENT_OS_LEARNING_PUBLISHER_UID=str(PUBLISHER))
    rc, _, err = _run(BROKER, BROKER, None, """
from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal
from tests.agent_os_notion_lessons_write.test_learning_connection import stage
j = FileTaskRequestJournal(%r, task_id="learning-staging"); p = stage()
for i in range(1, 301):
    j.stage_learning_once("ckr6-learning-v1:" + format(i, "064x"), p)""" % str(dirs["journal"]), env)
    assert rc == 0, err
    procs = []

    def start_broker():
        proc = _as(BROKER, SOCKET_GROUP, None, [sys.executable, "-m",
                   "scripts.agent_os_notion_lessons_write.learning_journal_ipc"], benv,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(proc)
        for _ in range(100):
            if (dirs["sock"] / "b.sock").exists() or proc.poll() is not None:
                break
            time.sleep(0.05)
        return proc

    yield env, dirs, start_broker
    for proc in procs:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
    shutil.rmtree(base, ignore_errors=True)


READ = """
from scripts.agent_os_notion_lessons_write.learning_journal_ipc import JournalReader
try:
    print("OK", len(JournalReader(%r, journal_uid=%d).staged_learning_page()[0]))
except Exception as exc:
    print("REFUSED", type(exc).__name__)
"""

PUBLISH = """
import os, json, types
from scripts.agent_os_notion_lessons_write import protected_publisher as rt
log = os.path.join(os.environ["AGENT_OS_LEARNING_RECEIPTS_DIR"], "visited.log")
rt._git = lambda *a, **k: types.SimpleNamespace(returncode=0, stdout=b"" if a[0] == "status" else b"a" * 40 + b"\\n")
rt._main_sha = lambda: "a" * 40
rt._main_protected = lambda: True
rt.load_protected_publication_config = lambda env: types.SimpleNamespace(main_sha="a" * 40, policy_revision="r", source_id="s")
def consume(config, key, **ports):
    ports["read_staged"](key)
    open(log, "a").write(key + "\\n")
    return "learning-publication-verified"
rt.consume_protected_event = consume
import agent_os_notion_binding as nb
nb.read_adapter_factory_for_token = lambda token: (lambda: None)
out = []
for _ in range(10):
    out.append(rt.run_protected_publisher(policy_is_current=lambda *_: True, grant_is_current=lambda *_: True))
    if out[-1] == "learning-recovery-scan-complete":
        break
print(json.dumps(out))
"""


def test_kernel_peer_credentials_separate_broker_publisher_and_worker(host):
    env, dirs, start_broker = host
    sock = str(dirs["sock"] / "b.sock")
    broker = start_broker()
    assert broker.poll() is None
    assert _run(PUBLISHER, PUBLISHER, str(SOCKET_GROUP), READ % (sock, BROKER), env)[1] == "OK 128"
    # A worker that HAS filesystem access to the socket is still refused by the kernel UID check.
    assert _run(WORKER, WORKER, str(SOCKET_GROUP), READ % (sock, BROKER), env)[1].startswith("REFUSED")
    # Without socket access it cannot even connect, and cannot read journal, receipts or secrets.
    assert _run(WORKER, WORKER, None, READ % (sock, BROKER), env)[1] == "REFUSED PermissionError"
    denied = _run(WORKER, WORKER, None, f"""
import os
for path in ({str(dirs['journal'])!r}, {str(dirs['receipts'])!r}, '/proc/{broker.pid}/environ'):
    try:
        open(path, 'rb') if path.startswith('/proc') else os.listdir(path)
        print('LEAK', path)
    except PermissionError:
        pass
print('DENIED')""", env)
    assert denied[1] == "DENIED"
    # A rogue listener under the worker UID is refused by the publisher's expected-UID check.
    rogue = str(dirs["rogue"] / "r.sock")
    server = _as(WORKER, WORKER, None, [sys.executable, "-c", f"""
import socket, os
s = socket.socket(socket.AF_UNIX); s.bind({rogue!r}); os.chmod({rogue!r}, 0o666); s.listen(1)
c, _ = s.accept(); c.sendall(b'{{"keys":[],"has_more":false}}\\n')"""], env)
    for _ in range(100):
        if os.path.exists(rogue):
            break
        time.sleep(0.05)
    try:
        assert _run(PUBLISHER, PUBLISHER, str(SOCKET_GROUP), READ % (rogue, BROKER), env)[1] == "REFUSED PermissionError"
    finally:
        server.kill()
        server.wait()
    assert SECRET not in Path(f"/proc/{broker.pid}/environ").read_text(errors="ignore")


def test_publisher_sweeps_all_keys_across_real_uids_and_broker_sigkill_restart(host):
    env, dirs, start_broker = host
    sock = dirs["sock"] / "b.sock"
    first = start_broker()
    penv = dict(env, AGENT_OS_LEARNING_PUBLISH_ENABLED="true",
                AGENT_OS_LEARNING_RECEIPTS_DIR=str(dirs["receipts"]),
                AGENT_OS_LEARNING_JOURNAL_SOCKET=str(sock), AGENT_OS_LEARNING_JOURNAL_UID=str(BROKER),
                AGENT_OS_LEARNING_POLICY_REVISION="policy-r1", NOTION_TOKEN=SECRET,
                AGENT_OS_LEARNING_READBACK_TOKEN="independent", AGENT_OS_LEARNING_RESERVATION_TOKEN="reservation")
    rc, out, err = _run(PUBLISHER, PUBLISHER, str(SOCKET_GROUP), PUBLISH, penv)
    assert rc == 0, err
    assert json.loads(out) == ["learning-recovery-window-complete"] * 2 + ["learning-recovery-scan-complete"]
    visited = (dirs["receipts"] / "visited.log").read_text().split()
    assert len(visited) == len(set(visited)) == 300
    assert SECRET not in out + err

    # Hard-kill the broker: the publisher fails closed and the stale socket blocks a naive restart.
    first.kill()
    first.wait()
    assert sock.exists()
    assert json.loads(_run(PUBLISHER, PUBLISHER, str(SOCKET_GROUP), PUBLISH.replace("range(10)", "range(1)"),
                           penv)[1]) == ["learning-publication-unconfirmed"]
    restart = start_broker()
    assert restart.wait(5) == 1, "documented: the broker never unlinks an endpoint; the supervisor must"
    sock.unlink()  # supervisor RuntimeDirectory cleanup
    revived = start_broker()
    assert revived.poll() is None
    assert _run(PUBLISHER, PUBLISHER, str(SOCKET_GROUP), READ % (str(sock), BROKER), env)[1] == "OK 128"
