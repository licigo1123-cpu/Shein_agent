"""Operator console: import idempotency, error lines, real build job, restart persistence, plugin toggle."""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest
from conftest import ROOT


def _port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _start(home, port):
    env = dict(os.environ, AUDIT_HOME=str(home), PYTHONPATH=str(ROOT / "src"))
    p = subprocess.Popen([sys.executable, "-B", "-m", "auditor.cli", "serve", "--port", str(port)], cwd=ROOT, env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1)
            TOKENS[port] = (home / "console_token").read_text().strip()
            return p
        except Exception:
            time.sleep(0.2)
    p.kill()
    raise RuntimeError("console did not start")


TOKENS = {}


def _api(port, path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "X-Audit-Token": TOKENS[port]})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


@pytest.fixture
def console(tmp_path):
    port = _port()
    p = _start(tmp_path / "home", port)
    yield port, tmp_path / "home"
    p.terminate()
    p.wait()


def test_console_end_to_end(console, tmp_path):
    port, home = console
    r = _api(port, "/api/rules/import", {"path": str(ROOT / "rules/rules.jsonl")})
    assert (r["valid"], r["inserted"], r["errors"]) == (62, 62, [])
    r = _api(port, "/api/rules/import", {"path": str(ROOT / "rules/rules.jsonl")})
    assert (r["inserted"], r["unchanged"], r["total_rules"]) == (0, 62, 62)
    r = _api(port, "/api/rules/import", {"name": "bad.jsonl", "content": '{"rule_id": "R999", "version": "1", "rule_text": "x"}\n{bad\n'})
    assert [e["line"] for e in r["errors"]] == [1, 2] and r["total_rules"] == 62

    job = _api(port, "/api/builds", {"scope": "rule", "rule": "R015"})["job_id"]
    for _ in range(100):
        j = [x for x in _api(port, "/api/jobs")["jobs"] if x["job_id"] == job][0]
        if j["status"] != "running":
            break
        time.sleep(0.2)
    assert j["status"] == "succeeded" and j["result"]["meta"]["built"] == 1

    _api(port, "/api/plugins/grounding", {"enabled": False})
    assert [p for p in _api(port, "/api/plugins")["plugins"] if p["plugin_id"] == "grounding"][0]["enabled"] is False


def test_console_state_survives_restart(tmp_path):
    home, port = tmp_path / "home", _port()
    p = _start(home, port)
    _api(port, "/api/rules/import", {"path": str(ROOT / "rules/rules.jsonl")})
    imports = _api(port, "/api/imports")["imports"]
    p.terminate()
    p.wait()
    port2 = _port()
    p = _start(home, port2)
    try:
        assert _api(port2, "/api/state")["rules"] == 62
        assert _api(port2, "/api/imports")["imports"][0]["import_id"] == imports[0]["import_id"]
    finally:
        p.terminate()
        p.wait()
