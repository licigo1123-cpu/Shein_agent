"""Console hardening: token, Host (DNS rebinding), cross-site Origin (CSRF), JSON-only POST,
path allow-list, static traversal, version-name validation, export parameter validation."""
import json
import os
import stat
import urllib.error
import urllib.request

import pytest
from conftest import ROOT
from test_console import TOKENS, _api, _port, _start


@pytest.fixture
def srv(tmp_path):
    port = _port()
    p = _start(tmp_path / "home", port)
    yield port, tmp_path / "home"
    p.terminate()
    p.wait()


def _raw(port, path, body=None, headers=None, method=None):
    h = {"Content-Type": "application/json", "X-Audit-Token": TOKENS[port]}
    h.update(headers or {})
    h = {k: v for k, v in h.items() if v is not None}
    data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


def _err(resp):
    return json.loads(resp[1])["error"]


def test_token_file_is_private_and_required(srv):
    port, home = srv
    assert stat.S_IMODE(os.stat(home / "console_token").st_mode) == 0o600
    r = _raw(port, "/api/state", headers={"X-Audit-Token": None})
    assert r[0] == 401 and _err(r) == "missing_or_bad_token"
    r = _raw(port, "/api/state", headers={"X-Audit-Token": "wrong"})
    assert r[0] == 401


def test_page_sets_strict_httponly_cookie_and_cookie_authenticates(srv):
    port, _ = srv
    code, _, hdr = _raw(port, "/", headers={"X-Audit-Token": None})
    cookie = hdr["Set-Cookie"]
    assert code == 200 and "HttpOnly" in cookie and "SameSite=Strict" in cookie
    assert hdr["X-Frame-Options"] == "DENY" and hdr["X-Content-Type-Options"] == "nosniff"
    r = _raw(port, "/api/state", headers={"X-Audit-Token": None, "Cookie": cookie.split(";")[0]})
    assert r[0] == 200


def test_dns_rebinding_host_is_refused(srv):
    port, _ = srv
    r = _raw(port, "/api/state", headers={"Host": f"evil.example:{port}"})
    assert r[0] == 403 and _err(r) == "bad_host"
    assert _raw(port, "/", headers={"Host": f"evil.example:{port}"})[0] == 403


def test_cross_site_requests_are_refused(srv):
    port, _ = srv
    body = {"path": str(ROOT / "rules/rules.jsonl")}
    r = _raw(port, "/api/rules/import", body, headers={"Origin": "https://evil.example"})
    assert r[0] == 403 and _err(r) == "cross_origin_request"
    r = _raw(port, "/api/rules/import", body, headers={"Sec-Fetch-Site": "cross-site"})
    assert r[0] == 403 and _err(r) == "cross_site_request"
    # same-origin request from the console page is fine
    r = _raw(port, "/api/rules/import", body, headers={"Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "same-origin"})
    assert r[0] == 200
    # nothing was imported by the refused calls: only the allowed one
    assert len(_api(port, "/api/imports")["imports"]) == 1


def test_post_must_be_json(srv):
    port, _ = srv
    r = _raw(port, "/api/builds", b'{"scope":"all"}', headers={"Content-Type": "text/plain"})
    assert r[0] == 415 and _err(r) == "content_type_must_be_json"
    r = _raw(port, "/api/builds", b'[1]')
    assert r[0] == 400 and _err(r) == "body_must_be_object"
    assert _api(port, "/api/jobs")["jobs"] == []


def test_paths_outside_allowed_roots_are_refused(srv, tmp_path):
    port, _ = srv
    outside = tmp_path / "outside.jsonl"
    outside.write_text("{}\n", encoding="utf-8")
    for body, path in [({"path": str(outside)}, "/api/rules/import"),
                       ({"path": "/etc/passwd"}, "/api/rules/import"),
                       ({"path": str(ROOT / "rules/../../../etc/passwd")}, "/api/rules/import"),
                       ({"build_dir": str(ROOT / "results/artifacts"), "input": str(outside)}, "/api/runs"),
                       ({"dir": str(tmp_path)}, "/api/versions/register")]:
        r = _raw(port, path, body)
        assert r[0] == 403 and _err(r).endswith("outside_allowed_dirs"), (path, body, r)
    assert _api(port, "/api/jobs")["jobs"] == []


def test_symlink_escape_is_refused(srv, tmp_path):
    port, home = srv
    secret = tmp_path / "secret.jsonl"
    secret.write_text("{}\n", encoding="utf-8")
    link = home / "link.jsonl"
    link.symlink_to(secret)
    r = _raw(port, "/api/rules/import", {"path": str(link)})
    assert r[0] == 403


def test_static_traversal_and_bad_export(srv):
    port, _ = srv
    for p in ("/static/../server.py", "/static/%2e%2e/server.py", "/static/..%2f..%2fserver.py"):
        assert _raw(port, p)[0] == 404
    r = _raw(port, "/api/runs/x/export?fmt=sh")
    assert r[0] == 400


def test_malicious_rule_and_version_names_rejected(srv):
    port, _ = srv
    rule = {"rule_id": "R001", "version": "<img src=x onerror=alert(1)>", "rule_text": "x"}
    r = _api(port, "/api/rules/import", {"name": "x.jsonl", "content": json.dumps(rule) + "\n"})
    assert r["errors"][0]["error_code"] == "invalid_version" and r["inserted"] == 0
    r = _raw(port, "/api/versions/register", {"dir": str(ROOT / "results/artifacts"), "name": "v1'><script>"})
    assert r[0] == 400 and _err(r) == "invalid_version_name"


def test_non_loopback_bind_requires_token_for_page(tmp_path):
    import subprocess
    import sys
    import time
    port, home = _port(), tmp_path / "home"
    env = dict(os.environ, AUDIT_HOME=str(home), PYTHONPATH=str(ROOT / "src"))
    p = subprocess.Popen([sys.executable, "-B", "-m", "auditor.cli", "serve", "--host", "0.0.0.0", "--port", str(port)],
                         cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            if (home / "console_token").exists():
                try:
                    TOKENS[port] = (home / "console_token").read_text().strip()
                    code = _raw(port, "/", headers={"X-Audit-Token": None})[0]
                    break
                except Exception:
                    pass
            time.sleep(0.2)
        assert code == 401
        assert _raw(port, f"/?token={TOKENS[port]}", headers={"X-Audit-Token": None})[0] == 200
    finally:
        p.terminate()
        p.wait()
