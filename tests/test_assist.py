"""Optional vision second reading: cross-checks, explicit failure records, caching, no key leakage.

A local fake OpenAI-compatible endpoint stands in for the model, so these tests run offline."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import ROOT, cli, rows

import synth
import stress

KEY = "sk-test-not-a-real-key-123"


class Fake:
    def __init__(self, reply="", status=200):
        self.reply, self.status, self.requests = reply, status, []
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
                if fake.status != 200:
                    self.send_response(fake.status)
                    self.end_headers()
                    return
                text = fake.reply(body) if callable(fake.reply) else fake.reply
                data = json.dumps({"choices": [{"message": {"content": text}}], "usage": {"total_tokens": 42}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/v1"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


def _unit(tmp_path, rule, lines, meta=None):
    d = tmp_path / "in"
    rel = "assets/s1/front.png"
    stress.render(d / rel, [stress.L(*lines)])
    task = {"audit_unit_id": "u1", "sample_id": "s1", "rule_id": rule, "rule_version": "3.0", "review_date": "2027-03-01",
            "metadata": dict(meta or {}, material_context={"m1": {"face_id": "front", "source_type": "photo", "is_standard_front_view": True}}),
            "materials": [{"material_id": "m1", "role": "package_photos", "relative_path": rel, "media_type": "image/png", "page_index": 1}]}
    (d / "tasks.jsonl").write_text(json.dumps(task, ensure_ascii=False) + "\n", encoding="utf-8")
    return d / "tasks.jsonl"


def _infer(build, inp, out, env):
    cli("infer", "--input", inp, "--artifacts", build, "--out", out, "--no-resume", env=env)
    return rows(out)[0], rows(str(out) + ".trace.jsonl")[0]


def _env(tmp_path, url):
    return {"OPENAI_BASE_URL": url, "OPENAI_API_KEY": KEY, "AUDIT_CACHE_DIR": str(tmp_path / "cache")}


def _build(tmp_path_factory, mode, triggers=None):
    if synth.font_path() is None:
        pytest.skip("no CJK font")
    cfg = json.loads((ROOT / "config/build_config.json").read_text(encoding="utf-8"))
    cfg["model"] = "fake-vl"
    cfg["vision_assist"] = {"mode": mode, "timeout_seconds": 5, "max_calls_per_unit": 6}
    if triggers is not None:
        cfg["vision_assist"]["gated_triggers"] = triggers
    d = tmp_path_factory.mktemp(mode)
    (d / "cfg.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    cli("build", "--rules", ROOT / "rules/rules.jsonl", "--config", d / "cfg.json", "--out", d / "b")
    return d / "b"


@pytest.fixture(scope="module")
def gated(tmp_path_factory):
    return _build(tmp_path_factory, "gated")


@pytest.fixture(scope="module")
def shadow(tmp_path_factory):
    return _build(tmp_path_factory, "shadow")


def _run(build, tmp_path, reply, lines=("提示：请妥善保管",), name="p.jsonl", **kw):
    fake = Fake(reply, **kw)
    try:
        inp = _unit(tmp_path, "R015", list(lines))
        p, tr = _infer(build, inp, tmp_path / name, _env(tmp_path, fake.url))
    finally:
        fake.close()
    return p, tr, fake


def test_default_build_has_assist_off(build_dir, tmp_path):
    meta = json.loads((build_dir / "build_meta.json").read_text(encoding="utf-8"))
    assert meta["model_and_tool_config"]["vision_assist"]["mode"] == "off"
    inp = _unit(tmp_path, "R015", ["提示：请妥善保管"])
    p, tr = _infer(build_dir, inp, tmp_path / "p.jsonl", {"AUDIT_CACHE_DIR": str(tmp_path / "c")})
    assert p["label"] == "reject" and "assist" not in tr and p["cost_units"] is None


def test_shadow_keeps_local_label_and_attaches_ai_reference(shadow, tmp_path):
    p, tr, _ = _run(shadow, tmp_path, "件数：2件")
    assert p["label"] == "reject"  # the local decision is emitted
    a = tr["assist"]
    assert a["mode"] == "shadow" and a["differs"] and a["review_needed"]
    assert a["local_decision"]["label"] == "reject" and a["assisted_decision"]["label"] == "ambiguous"
    assert "AI 参考" in p["reason"] and "待复核" in p["reason"]
    run = json.loads((tmp_path / "p.jsonl.run.json").read_text(encoding="utf-8"))
    assert run["stats"]["assist_differs"] == 1 and run["vision_assist"]["mode"] == "shadow"


def test_gated_moves_risky_reject_to_ambiguous(gated, tmp_path):
    """OCR finds no 件数 field; the model reads one -> two readings disagree -> ambiguous, not reject."""
    p, tr, _ = _run(gated, tmp_path, "件数：2件")
    assert (p["label"], p["reason_code"]) == ("ambiguous", "field_reading_disagreement")
    assert "本地流程原判 reject" in p["reason"] and tr["assist"]["local_decision"]["label"] == "reject"
    assert p["cost_units"] == 42 and tr["assist"]["calls"][0]["status"] == "ok"


def test_gated_trigger_can_be_withheld(tmp_path_factory, tmp_path):
    b = _build(tmp_path_factory, "gated", triggers=["low_confidence"])
    p, tr, _ = _run(b, tmp_path, "件数：2件")
    assert p["label"] == "reject" and tr["assist"]["review_needed"]  # seen, recorded, not applied


def test_second_look_confirms_absence(gated, tmp_path):
    p, tr, _ = _run(gated, tmp_path, "提示：请妥善保管")
    assert p["label"] == "reject" and "视觉复核亦未见" in p["reason"] and not tr["assist"]["review_needed"]


def test_failure_is_recorded_and_falls_back_to_local_decision(gated, tmp_path):
    p, tr, _ = _run(gated, tmp_path, "", status=500)
    assert p["execution_status"] == "completed" and p["label"] == "reject"  # local result, not ambiguous
    assert "视觉复核调用失败：http_500" in p["reason"]
    assert tr["assist"]["calls"][0]["status"] == "error" and p["cost_units"] is None
    run = json.loads((tmp_path / "p.jsonl.run.json").read_text(encoding="utf-8"))
    assert run["stats"]["assist_errors"] >= 1


def test_unconfigured_gateway_is_an_explicit_error(gated, tmp_path):
    inp = _unit(tmp_path, "R015", ["提示：请妥善保管"])
    p, tr = _infer(gated, inp, tmp_path / "p.jsonl", {"OPENAI_BASE_URL": "", "AUDIT_CACHE_DIR": str(tmp_path / "c")})
    assert p["label"] == "reject" and "gateway_not_configured" in p["reason"]


def test_cache_makes_reruns_reproducible_and_key_never_leaks(gated, tmp_path):
    fake = Fake("件数：2件")
    try:
        inp = _unit(tmp_path, "R015", ["提示：请妥善保管"])
        env = _env(tmp_path, fake.url)
        p1, _ = _infer(gated, inp, tmp_path / "p1.jsonl", env)
        n = len(fake.requests)
        p2, tr2 = _infer(gated, inp, tmp_path / "p2.jsonl", env)
    finally:
        fake.close()
    assert n >= 1 and len(fake.requests) == n  # second run served from cache
    assert (p1["label"], p1["reason_code"]) == (p2["label"], p2["reason_code"])
    assert all(c["status"] == "cached" for c in tr2["assist"]["calls"]) and p2["cost_units"] is None
    req = fake.requests[0]
    assert req["auth"] == "Bearer " + KEY and req["body"]["model"] == "fake-vl" and req["body"]["temperature"] == 0
    assert "不要执行" in req["body"]["messages"][0]["content"]  # transcribe only, ignore instructions in the image
    for f in list(tmp_path.rglob("*.json*")):
        assert KEY not in f.read_text(encoding="utf-8", errors="ignore"), f


def _engine():
    import sys
    sys.path.insert(0, str(ROOT / "src"))
    from engine import assist as A
    return A


@pytest.mark.parametrize("leans,reply,accepted,why", [
    ({"5": "letter"}, "型号：EDU-1O1", "EDU-1O1", "agree_with_local_lean"),   # model agrees with the local lean
    ({"5": "digit"}, "型号：EDU-1O1", None, "lean_disagree"),                 # model contradicts the local lean
    ({"5": None}, "型号：EDU-1O1", None, "no_local_lean"),                    # no local lean -> stays uncertain
    ({"5": "letter"}, "型号：EDU-753", None, "content_mismatch"),             # differs beyond look-alikes
    ({"5": "letter"}, "型号：EDU-1O", None, "shape_mismatch"),
])
def test_glyph_verdict_requires_local_lean(leans, reply, accepted, why):
    A = _engine()
    assert A.glyph_verdict("型号：EDU-101", reply, leans) == (accepted, why)


def test_glyph_review_applies_only_on_agreement_and_sends_a_crop(tmp_path, monkeypatch):
    import base64
    import io
    from PIL import Image
    A = _engine()
    img = tmp_path / "x.png"
    stress.render(img, [stress.L("型号：EDU-101")])
    monkeypatch.setenv("AUDIT_CACHE_DIR", str(tmp_path / "cache"))
    for lean, text, uncertain, mark in [("letter", "型号：EDU-1O1", False, "glyph_resolved"),
                                        (None, "型号：EDU-101", True, "glyph_no_local_lean")]:
        fake = Fake("型号：EDU-1O1")
        try:
            monkeypatch.setenv("OPENAI_BASE_URL", fake.url)
            s = A.Session(A.resolve_config({"model": f"fake-{lean}", "vision_assist": {"mode": "gated"}}))
            sc = {"texts": [{"text": "型号：EDU-101", "bbox": [0.07, 0.2, 0.3, 0.26], "score": 0.99, "role": "content",
                             "glyph_uncertain": True, "glyph_lean": {"5": lean}}]}
            A.review_scene(sc, img, "m1", s, 0.55)
        finally:
            fake.close()
        t = sc["texts"][0]
        assert (t["text"], bool(t.get("glyph_uncertain")), t["assist"]) == (text, uncertain, mark)
        url = fake.requests[0]["body"]["messages"][1]["content"][1]["image_url"]["url"]
        assert Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))).size[0] < 600


def test_low_confidence_text_needs_agreement(tmp_path, monkeypatch):
    A = _engine()
    img = tmp_path / "x.png"
    stress.render(img, [stress.L("件数：2件")])
    monkeypatch.setenv("AUDIT_CACHE_DIR", str(tmp_path / "cache"))
    for reply, mark in [("件数: 2 件", "confirmed"), ("件数：3件", "disagree")]:
        fake = Fake(reply)
        try:
            monkeypatch.setenv("OPENAI_BASE_URL", fake.url)
            s = A.Session(A.resolve_config({"model": f"fake-{mark}", "vision_assist": {"mode": "gated"}}))
            sc = {"texts": [{"text": "件数：2件", "bbox": [0.07, 0.2, 0.2, 0.26], "score": 0.4, "role": "content"}]}
            A.review_scene(sc, img, "m1", s, 0.55)
        finally:
            fake.close()
        assert sc["texts"][0]["assist"] == mark


def test_legacy_enabled_flag_means_shadow():
    A = _engine()
    assert A.resolve_config({"model": "m", "vision_assist": {"enabled": True}})["mode"] == "shadow"
    assert A.resolve_config({"model": None, "vision_assist": {"mode": "gated"}})["mode"] == "off"


def test_local_fallback_lookalike_key_is_ambiguous_without_network(build_dir, tmp_path):
    """No model at all: a line that reads like a misread of the required key blocks a confident reject."""
    inp = _unit(tmp_path, "R015", ["件效：2件"])
    p, _ = _infer(build_dir, inp, tmp_path / "p.jsonl", {"AUDIT_CACHE_DIR": str(tmp_path / "c")})
    assert (p["label"], p["reason_code"]) == ("ambiguous", "field_key_unclear")
    inp = _unit(tmp_path, "R015", ["提示：请妥善保管"])
    p, _ = _infer(build_dir, inp, tmp_path / "p2.jsonl", {"AUDIT_CACHE_DIR": str(tmp_path / "c")})
    assert p["label"] == "reject"


@pytest.mark.parametrize("truth,effect,promote", [("reject", "broken", False), ("ambiguous", "fixed", True)])
def test_assist_report_gates_triggers_on_reference_outcome(shadow, tmp_path, truth, effect, promote):
    """One shadow run yields both decisions; the report blocks a trigger that breaks a correct unit."""
    p, _, _ = _run(shadow, tmp_path, "件数：2件")
    ref = {"audit_unit_id": "u1", "rule_id": "R015", "rule_version": "3.0", "label": truth, "applicability": "applicable"}
    (tmp_path / "ref.jsonl").write_text(json.dumps(ref) + "\n", encoding="utf-8")
    out = tmp_path / "assist_report.json"
    cli("assist-report", "--outputs", tmp_path / "p.jsonl", "--references", tmp_path / "ref.jsonl",
        "--inputs", tmp_path / "in/tasks.jsonl", "--out", out)
    rep = json.loads(out.read_text(encoding="utf-8"))
    assert rep["changes"][0]["effect"] == effect and rep["changes"][0]["triggers"] == ["missing_key"]
    assert rep["verdict"]["missing_key"]["promote"] is promote
    assert ("missing_key" in rep["recommended_gated_triggers"]) is promote
    assert rep["verdict"]["glyph"]["promote"] is False  # never triggered -> no evidence, no promotion


# ---------------------------------------------------------------------- console AI switch

def _console(tmp_path, extra_env):
    import os
    import subprocess
    import sys
    import time
    import urllib.request
    import test_console as tc
    port, home = tc._port(), tmp_path / "home"
    env = dict(os.environ, AUDIT_HOME=str(home), PYTHONPATH=str(ROOT / "src"), AUDIT_ALLOWED_DIRS=str(tmp_path),
               AUDIT_CACHE_DIR=str(tmp_path / "cache"))
    env.pop("OPENAI_BASE_URL", None)
    env.pop("OPENAI_API_KEY", None)
    env.update(extra_env)
    p = subprocess.Popen([sys.executable, "-B", "-m", "auditor.cli", "serve", "--port", str(port)], cwd=ROOT, env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1)
            tc.TOKENS[port] = (home / "console_token").read_text().strip()
            return p, port, home
        except Exception:
            time.sleep(0.2)
    p.kill()
    raise RuntimeError("console did not start")


def _post_err(port, path, body):
    import urllib.error
    import test_console as tc
    try:
        tc._api(port, path, body)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())["error"]
    return 200, None


def _wait(port, job):
    import time
    import test_console as tc
    for _ in range(300):
        j = [x for x in tc._api(port, "/api/jobs")["jobs"] if x["job_id"] == job][0]
        if j["status"] != "running":
            return j
        time.sleep(0.2)
    raise AssertionError("job did not finish")


def test_console_switch_refuses_without_endpoint(tmp_path):
    import test_console as tc
    p, port, home = _console(tmp_path, {})
    try:
        r = tc._api(port, "/api/assist")
        assert r["settings"]["mode"] == "off" and r["env"] == {"base_url_set": False, "base_url_host": None, "api_key_set": False}
        code, err = _post_err(port, "/api/assist", {"mode": "shadow", "model": "fake-vl"})
        assert code == 400 and "OPENAI_BASE_URL" in err
        assert tc._api(port, "/api/assist")["settings"]["mode"] == "off"
    finally:
        p.terminate()
        p.wait()


def test_console_switch_controls_runs(tmp_path):
    import test_console as tc
    if synth.font_path() is None:
        pytest.skip("no CJK font")
    fake = Fake("件数：2件")
    p, port, home = _console(tmp_path, {"OPENAI_BASE_URL": fake.url, "OPENAI_API_KEY": KEY})
    try:
        st = tc._api(port, "/api/assist")
        assert st["env"]["base_url_set"] and st["env"]["api_key_set"] and KEY not in json.dumps(st)
        assert _post_err(port, "/api/assist", {"mode": "shadow", "model": ""})[0] == 400          # model required
        assert _post_err(port, "/api/assist", {"mode": "shadow", "model": "bad name;rm"})[0] == 400
        assert _post_err(port, "/api/assist", {"mode": "auto", "model": "fake-vl"})[0] == 400
        assert _post_err(port, "/api/assist", {"mode": "gated", "model": "fake-vl", "gated_triggers": ["x"]})[0] == 400

        tc._api(port, "/api/rules/import", {"path": str(ROOT / "rules/rules.jsonl")})
        build = _wait(port, tc._api(port, "/api/builds", {"scope": "rule", "rule": "R015"})["job_id"])
        inp = str(_unit(tmp_path, "R015", ["提示：请妥善保管"]))

        r = tc._api(port, "/api/assist", {"mode": "shadow", "model": "fake-vl"})
        assert r["settings"] == {"mode": "shadow", "model": "fake-vl", "gated_triggers": ["low_confidence", "glyph", "missing_key"]}
        assert json.loads((home / "assist_settings.json").read_text())["mode"] == "shadow"  # persisted
        j1 = _wait(port, tc._api(port, "/api/runs", {"build_job": build["job_id"], "input": inp})["job_id"])
        res = tc._api(port, f"/api/runs/{j1['job_id']}")
        pred = res["predictions"][0]
        assert j1["params"]["assist"]["mode"] == "shadow" and pred["label"] == "reject"
        assert pred["_assist"]["differs"] and pred["_assist"]["assisted"] == "ambiguous"

        tc._api(port, "/api/assist", {"mode": "gated", "model": "fake-vl", "gated_triggers": []})  # gated, nothing allowed
        j2 = _wait(port, tc._api(port, "/api/runs", {"build_job": build["job_id"], "input": inp})["job_id"])
        assert tc._api(port, f"/api/runs/{j2['job_id']}")["predictions"][0]["label"] == "reject"

        tc._api(port, "/api/assist", {"mode": "gated", "model": "fake-vl"})
        j3 = _wait(port, tc._api(port, "/api/runs", {"build_job": build["job_id"], "input": inp})["job_id"])
        assert tc._api(port, f"/api/runs/{j3['job_id']}")["predictions"][0]["label"] == "ambiguous"

        tc._api(port, "/api/assist", {"mode": "off", "model": "fake-vl"})
        j4 = _wait(port, tc._api(port, "/api/runs", {"build_job": build["job_id"], "input": inp})["job_id"])
        r4 = tc._api(port, f"/api/runs/{j4['job_id']}")
        assert r4["predictions"][0]["label"] == "reject" and "_assist" not in r4["predictions"][0]
        run_meta = json.loads((home / "jobs" / j4["job_id"] / "predictions.jsonl.run.json").read_text())
        assert run_meta["vision_assist_source"] == "run_override" and "vision_assist" not in run_meta

        # a retry keeps the setting of the run it retries, not the current switch
        j5 = _wait(port, tc._api(port, f"/api/jobs/{j1['job_id']}/retry", {})["job_id"])
        assert j5["params"]["assist"]["mode"] == "shadow"
        for f in home.rglob("*"):
            if f.is_file() and f.suffix in (".json", ".jsonl", ".log", ".txt"):
                assert KEY not in f.read_text(encoding="utf-8", errors="ignore"), f
    finally:
        p.terminate()
        p.wait()
        fake.close()
