"""Operator console: rule import, real build/infer jobs, evidence viewer, version compare,
activation/rollback, plugin configuration.  Standard library only (http.server + sqlite3).

All state lives in $AUDIT_HOME (default ./var): console.db (rules, imports, jobs, runs, plugin
settings), job directories, registry.json.  IDs are generated once and survive restarts.
"""
import csv
import hashlib
import hmac
import ipaddress
import secrets
import io
import json
import mimetypes
import re
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .. import registry
from ..catalog import CATALOG
from ..io import read_json, read_jsonl_lenient, write_json

ROOT = Path(__file__).resolve().parents[3]
STATIC = Path(__file__).resolve().parent / "static"
LOCK = threading.Lock()
MAX_BODY = 32 * 1024 * 1024
VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,31}$")


def home():
    return registry.home()


def db():
    con = sqlite3.connect(home() / "console.db", timeout=30)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS rules(rule_id TEXT, version TEXT, title TEXT, family TEXT, rule_text TEXT, content_sha TEXT,
            record TEXT, imported_at TEXT, import_id TEXT, PRIMARY KEY(rule_id, version));
        CREATE TABLE IF NOT EXISTS imports(import_id TEXT PRIMARY KEY, source TEXT, at TEXT, valid INTEGER, inserted INTEGER,
            unchanged INTEGER, errors TEXT);
        CREATE TABLE IF NOT EXISTS jobs(job_id TEXT PRIMARY KEY, kind TEXT, status TEXT, created_at TEXT, finished_at TEXT,
            params TEXT, pid INTEGER, cmd TEXT, out TEXT, log TEXT, parent TEXT, result TEXT, input_sha TEXT);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
        """)
    # plugins config copy (editable)
    pc = home() / "plugins.json"
    if not pc.exists():
        shutil.copy(ROOT / "config" / "plugins.json", pc)
    os.environ["AUDIT_PLUGINS_CONFIG"] = str(pc)
    # jobs that were running when the console stopped are interrupted, never silently "done"
    with db() as c:
        for r in c.execute("SELECT job_id, pid FROM jobs WHERE status IN ('running','queued')").fetchall():
            if not _alive(r["pid"]):
                c.execute("UPDATE jobs SET status='interrupted', finished_at=? WHERE job_id=?", (_now(), r["job_id"]))


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _alive(pid):
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        return bool(out) and not out.startswith("Z")
    except Exception:
        return True


# ------------------------------------------------------------------ rules

def import_rules(source_name, text):
    tmp = home() / "tmp_import.jsonl"
    tmp.write_text(text, encoding="utf-8")
    rows, errors = read_jsonl_lenient(tmp)
    raw_lines = text.splitlines()
    for e in errors:  # attribute unparseable lines to a rule id when the raw text still shows one
        ln = e.get("line")
        if ln and ln <= len(raw_lines) and not e.get("rule_id"):
            m = re.search(r'"rule_id"\s*:\s*"([A-Za-z0-9_]+)"', raw_lines[ln - 1])
            if m:
                e["rule_id"] = m.group(1)
    import_id = "imp-" + uuid.uuid4().hex[:10]
    inserted = unchanged = 0
    seen = {}
    with LOCK, db() as c:
        for line, r in rows:
            if not isinstance(r, dict):
                errors.append({"line": line, "error_code": "record_not_object"})
                continue
            rid, ver, txt = r.get("rule_id"), r.get("version"), r.get("rule_text")
            code = None
            if not isinstance(rid, str) or not rid.strip():
                code = "missing_rule_id"
            elif not isinstance(ver, str) or not ver.strip():
                code = "missing_version"
            elif not isinstance(txt, str) or not txt.strip():
                code = "missing_rule_text"
            elif rid not in CATALOG:
                code = "unknown_rule_id"
            elif not VERSION_RE.match(ver):
                code = "invalid_version"
            if code:
                errors.append({"line": line, "rule_id": rid if isinstance(rid, str) else None, "error_code": code})
                continue
            sha = hashlib.sha256(json.dumps(r, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            key = (rid, ver)
            if key in seen and seen[key] != sha:
                errors.append({"line": line, "rule_id": rid, "error_code": "conflicting_duplicate"})
                continue
            seen[key] = sha
            old = c.execute("SELECT content_sha FROM rules WHERE rule_id=? AND version=?", key).fetchone()
            if old and old["content_sha"] == sha:
                unchanged += 1
                continue
            c.execute("INSERT OR REPLACE INTO rules VALUES(?,?,?,?,?,?,?,?,?)",
                      (rid, ver, r.get("title", ""), r.get("rule_family_id", "BASE" if rid == "B001" else ""), txt, sha,
                       json.dumps(r, ensure_ascii=False), _now(), import_id))
            inserted += 1
        errors.sort(key=lambda e: e.get("line", 0))
        c.execute("INSERT INTO imports VALUES(?,?,?,?,?,?,?)", (import_id, source_name, _now(), len(seen), inserted, unchanged,
                                                                json.dumps(errors, ensure_ascii=False)))
    return {"import_id": import_id, "valid": len(seen), "inserted": inserted, "unchanged": unchanged, "errors": errors,
            "total_rules": count_rules()}


def count_rules():
    with db() as c:
        return c.execute("SELECT COUNT(*) n FROM rules").fetchone()["n"]


def export_rules_jsonl(path, only=None):
    with db() as c:
        rows = c.execute("SELECT record, rule_id, version FROM rules ORDER BY rule_id, version").fetchall()
    lines = [r["record"] for r in rows if not only or r["rule_id"] in only or f"{r['rule_id']}@{r['version']}" in only]
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


# ------------------------------------------------------------------ jobs

def _spawn(job_id, kind, cmd, out, params, parent=None, input_sha=None):
    jdir = home() / "jobs" / job_id
    jdir.mkdir(parents=True, exist_ok=True)
    log = jdir / "log.txt"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    lf = open(log, "ab")
    p = subprocess.Popen(cmd, stdout=lf, stderr=subprocess.STDOUT, cwd=str(ROOT), env=env, start_new_session=True)
    with LOCK, db() as c:
        c.execute("INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (job_id, kind, "running", _now(), None, json.dumps(params, ensure_ascii=False), p.pid, json.dumps(cmd),
                   str(out), str(log), parent, None, input_sha))
    threading.Thread(target=_watch, args=(job_id, p, lf), daemon=True).start()
    return job_id


def _watch(job_id, p, lf):
    rc = p.wait()
    lf.close()
    with LOCK, db() as c:
        row = c.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        if row["status"] == "cancelled":
            return
        status = "succeeded" if rc == 0 else ("interrupted" if rc < 0 else "failed")
        result = _job_result(row, rc)
        c.execute("UPDATE jobs SET status=?, finished_at=?, result=? WHERE job_id=?", (status, _now(), json.dumps(result, ensure_ascii=False), job_id))


def _job_result(row, rc):
    out = Path(row["out"])
    res = {"returncode": rc}
    try:
        if row["kind"] == "build":
            res["meta"] = read_json(out / "build_meta.json")["counts"]
            from artifact_hash import path_digest
            res["artifact_sha256"] = path_digest(out)
            # deterministic key: per-rule artifact hashes (timings/logs are declared nondeterministic)
            res["manifest_sha256"] = hashlib.sha256((out / "artifact_manifest.json").read_bytes()).hexdigest()
        elif row["kind"] == "infer":
            res["run"] = read_json(Path(str(out) + ".run.json"))["stats"]
    except Exception as e:
        res["note"] = f"{type(e).__name__}: {e}"
    return res


def start_build(scope="all", rule=None, parent=None):
    job_id = "build-" + uuid.uuid4().hex[:10]
    jdir = home() / "jobs" / job_id
    jdir.mkdir(parents=True, exist_ok=True)
    only = [rule] if scope == "rule" and rule else None
    sha = export_rules_jsonl(jdir / "rules.jsonl", only)
    with db() as c:
        running = c.execute("SELECT job_id FROM jobs WHERE kind='build' AND status='running' AND input_sha=?", (sha + (rule or ""),)).fetchone()
    if running:
        shutil.rmtree(jdir)
        return {"job_id": running["job_id"], "deduplicated": True}
    out = jdir / "build"
    cmd = [sys.executable, "-B", "-m", "auditor.cli", "build", "--rules", str(jdir / "rules.jsonl"),
           "--config", os.environ.get("AUDIT_BUILD_CONFIG") or str(ROOT / "config" / "build_config.json"), "--out", str(out)]
    if only:
        cmd += ["--only", rule]
    _spawn(job_id, "build", cmd, out, {"scope": scope, "rule": rule}, parent, sha + (rule or ""))
    return {"job_id": job_id, "deduplicated": False}


# ---------------------------------------------------------------- AI switch (vision second reading)
ASSIST_MODES = ("off", "shadow", "gated")
ASSIST_TRIGGERS = ("low_confidence", "glyph", "missing_key")
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,99}$")


def assist_env():
    """Whether the endpoint/key are configured in the server environment.  Never returns the key."""
    base = os.environ.get("OPENAI_BASE_URL", "")
    host = urlparse(base).hostname if base else None
    return {"base_url_set": bool(base), "base_url_host": host, "api_key_set": bool(os.environ.get("OPENAI_API_KEY"))}


def assist_settings():
    f = home() / "assist_settings.json"
    st = {"mode": "off", "model": "", "gated_triggers": list(ASSIST_TRIGGERS)}
    if f.exists():
        try:
            st.update(read_json(f))
        except Exception:
            pass
    return st


def save_assist_settings(b):
    mode = b.get("mode", "off")
    if mode not in ASSIST_MODES:
        raise Forbidden("invalid_assist_mode", 400)
    model = (b.get("model") or "").strip()
    if model and not MODEL_RE.match(model):
        raise Forbidden("invalid_model_name", 400)
    trig = b.get("gated_triggers", list(ASSIST_TRIGGERS))
    if not isinstance(trig, list) or any(t not in ASSIST_TRIGGERS for t in trig):
        raise Forbidden("invalid_gated_triggers", 400)
    if mode != "off" and not model:
        raise Forbidden("开启 AI 视觉复核需要填写模型名", 400)
    if mode != "off" and not assist_env()["base_url_set"]:
        raise Forbidden("服务端未设置 OPENAI_BASE_URL：请在启动控制台的终端里设置端点和密钥后重启控制台", 400)
    st = {"mode": mode, "model": model, "gated_triggers": [t for t in ASSIST_TRIGGERS if t in trig]}
    write_json(home() / "assist_settings.json", st)
    return {"settings": st, "env": assist_env()}


def start_infer(build_dir, input_path, refs=None, parent=None, resume_of=None, no_cache=False, version=None, assist=None):
    job_id = resume_of or ("infer-" + uuid.uuid4().hex[:10])
    jdir = home() / "jobs" / job_id
    out = jdir / "predictions.jsonl"
    cmd = [sys.executable, "-B", "-m", "auditor.cli", "infer", "--input", input_path, "--artifacts", build_dir, "--out", str(out)]
    if no_cache:
        cmd.append("--no-cache")
    if assist is None:  # new run: take the console switch; retries/resumes keep the run's own setting
        st = assist_settings()
        assist = {"mode": st["mode"], "model": st["model"] if st["mode"] != "off" else None,
                  "gated_triggers": st["gated_triggers"]}
    if assist["mode"] != "off" and not assist_env()["base_url_set"]:
        raise Forbidden("AI 视觉复核已开启，但服务端未设置 OPENAI_BASE_URL", 400)
    cmd += ["--assist-mode", assist["mode"]]
    if assist["mode"] != "off":
        cmd += ["--assist-model", assist["model"], "--assist-triggers", ",".join(assist["gated_triggers"])]
    params = {"build_dir": build_dir, "input": input_path, "references": refs, "no_cache": bool(no_cache), "version": version,
              "assist": assist}
    if resume_of:
        with LOCK, db() as c:
            c.execute("DELETE FROM jobs WHERE job_id=?", (job_id,))
        params["resumed"] = True
    _spawn(job_id, "infer", cmd, out, params, parent)
    return {"job_id": job_id}


def job(job_id):
    with db() as c:
        r = c.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    for k in ("params", "result", "cmd"):
        d[k] = json.loads(d[k]) if d[k] else None
    if d["status"] == "running" and not _alive(d["pid"]):
        d["status_hint"] = "process not alive"
    return d


def build_detail(job_id):
    j = job(job_id)
    out = Path(j["out"])
    st = read_json(out / "build_state.json") if (out / "build_state.json").exists() else {"rules": {}}
    errs = read_json(out / "build_errors.json") if (out / "build_errors.json").exists() else {"errors": []}
    man = read_json(out / "artifact_manifest.json") if (out / "artifact_manifest.json").exists() else {"entries": []}
    adv = {k: v for k, v in st["rules"].items() if k.startswith("R")}
    counts = {}
    for v in adv.values():
        counts[v["status"]] = counts.get(v["status"], 0) + 1
    counts["not_built"] = 60 - len(adv) if j["params"]["scope"] == "all" else None
    missing = []
    if j["params"]["scope"] == "all":
        with db() as c:
            imp = c.execute("SELECT import_id, errors FROM imports WHERE at <= ? ORDER BY at DESC LIMIT 1", (j["created_at"],)).fetchone()
        ierr = json.loads(imp["errors"]) if imp else []
        built_ids = {k.split("@")[0] for k in adv}
        for rid in (f"R{i:03d}" for i in range(1, 61)):
            if rid not in built_ids:
                hit = [e for e in ierr if e.get("rule_id") == rid]
                missing.append({"rule_id": rid, "error_code": hit[0]["error_code"] if hit else "not_imported",
                                "line": hit[0]["line"] if hit else None, "import_id": imp["import_id"] if imp else None})
        unattributed = [e for e in ierr if not e.get("rule_id") or e.get("rule_id") not in {m["rule_id"] for m in missing}]
    if j["params"]["scope"] == "all":
        errs = {"errors": errs["errors"] + [{"line": e.get("line"), "rule_id": e.get("rule_id"), "error_code": e["error_code"], "stage": "import"}
                                            for e in unattributed]}
    return {"job": j, "rules": st["rules"], "advanced_counts": counts, "input_errors": errs["errors"], "missing": missing, "manifest": man["entries"],
            "log_tail": Path(j["log"]).read_text(encoding="utf-8", errors="replace")[-3000:] if Path(j["log"]).exists() else ""}


def run_results(job_id):
    j = job(job_id)
    out = Path(j["out"])
    preds = []
    if out.exists():
        preds = [json.loads(l) for l in out.read_text(encoding="utf-8").splitlines() if l.strip()]
    else:
        jr = Path(str(out) + ".journal.jsonl")
        if jr.exists():
            preds = [json.loads(l)["record"] for l in jr.read_text(encoding="utf-8").splitlines() if l.strip()]
    assist = {}  # trace_id -> AI reference summary (only when vision assist ran)
    tp = Path(str(out) + ".trace.jsonl")
    if tp.exists():
        for l in tp.read_text(encoding="utf-8").splitlines():
            try:
                t = json.loads(l)
            except ValueError:
                continue
            a = t.get("assist")
            if a and t.get("trace_id"):
                assist[t["trace_id"]] = {"mode": a.get("mode"), "differs": bool(a.get("differs")),
                                         "review_needed": bool(a.get("review_needed")),
                                         "local": (a.get("local_decision") or {}).get("label"),
                                         "assisted": (a.get("assisted_decision") or {}).get("label"),
                                         "errors": sum(c.get("status") == "error" for c in a.get("calls", []))}
    metrics = None
    refs = j["params"].get("references")
    if refs and out.exists():
        try:
            from quality import metric
            from contracts import read_rows
            m = metric(read_rows(refs), preds, read_rows(j["params"]["input"]))
            metrics = {k: m[k] for k in ("all", "correct", "accuracy", "quality", "invalid", "missing", "error", "machine_review_rate")}
            metrics["correct_ids"] = m["correct_ids"]
        except Exception as e:
            metrics = {"error": str(e)}
    for p in preds:  # attached after scoring so the metric sees the protocol record only
        if p.get("trace_id") in assist:
            p["_assist"] = assist[p["trace_id"]]
    return {"job": j, "predictions": preds, "metrics": metrics}


def unit_detail(job_id, uid):
    j = job(job_id)
    inp = j["params"]["input"]
    task = next((json.loads(l) for l in Path(inp).read_text(encoding="utf-8").splitlines() if l.strip() and json.loads(l)["audit_unit_id"] == uid), None)
    res = run_results(job_id)
    pred = next((p for p in res["predictions"] if p["audit_unit_id"] == uid), None)
    if pred:
        pred = {k: v for k, v in pred.items() if not k.startswith("_")}
    trace = None
    tp = Path(str(j["out"]) + ".trace.jsonl")
    if tp.exists() and pred:
        for l in tp.read_text(encoding="utf-8").splitlines():
            t = json.loads(l)
            if t.get("trace_id") == pred["trace_id"]:
                trace = t
    spec = rule_text = sop = None
    bdir = Path(j["params"]["build_dir"])
    if task and (bdir / "rules" / task["rule_id"] / task["rule_version"]).exists():
        rd = bdir / "rules" / task["rule_id"] / task["rule_version"]
        spec = read_json(rd / "spec.json")
        rule_text = (rd / "rule_text.txt").read_text(encoding="utf-8")
        sop = read_json(rd / "sop.json")
        man = {(e["rule_id"], e["rule_version"]): e for e in read_json(bdir / "artifact_manifest.json")["entries"]}
        spec["_manifest_entry"] = man.get((task["rule_id"], task["rule_version"]))
    return {"task": task, "prediction": pred, "trace": trace, "spec": spec, "rule_text": rule_text,
            "source_quotes": sop["source_quotes"] if sop else []}


def export_run(job_id, fmt):
    res = run_results(job_id)
    rows = []
    corr = set((res["metrics"] or {}).get("correct_ids", []) or [])
    for p in res["predictions"]:
        rows.append({"audit_unit_id": p["audit_unit_id"], "rule_id": p["rule_id"], "rule_version": p["rule_version"],
                     "artifact_version": p["artifact_version"], "execution_status": p["execution_status"], "label": p["label"],
                     "applicability": p["applicability"], "reason_code": p["reason_code"], "evidence_count": len(p["evidence"]),
                     "correct": (p["audit_unit_id"] in corr) if res["metrics"] else ""})
    if fmt == "jsonl":
        return "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", "application/x-ndjson"
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()) if rows else ["audit_unit_id"])
    w.writeheader()
    for r in rows:
        w.writerow(r)
    if res["metrics"]:
        buf.write(f"# metrics,{json.dumps({k: v for k, v in res['metrics'].items() if k != 'correct_ids'}, ensure_ascii=False)}\n")
    return buf.getvalue(), "text/csv; charset=utf-8"


def compare_runs(a, b):
    ja, jb = job(a), job(b)
    refs = ja["params"].get("references") or jb["params"].get("references")
    out = home() / "jobs" / f"compare-{a}-{b}.json"
    from ..evaluate import run_evaluate
    rep = run_evaluate("compare", ja["params"]["input"], jb["out"], refs or "", str(out), baseline_outputs=ja["out"])
    return rep


def evaluate_run(job_id):
    j = job(job_id)
    from ..evaluate import load_plugins, run_evaluate
    plugins, _ = load_plugins()
    reports = {}
    for pid, meta in plugins.items():
        if pid == "compare":
            continue
        out = home() / "jobs" / job_id / f"eval_{pid}.json"
        reports[pid] = run_evaluate(pid, j["params"]["input"], j["out"], j["params"].get("references") or "", str(out))
    calls = read_json(home() / "plugin_calls.json") if (home() / "plugin_calls.json").exists() else {}
    return {"reports": {k: {"metrics": {kk: vv for kk, vv in v.get("metrics", {}).items() if kk != "per_rule"},
                            "errors": v.get("errors", []), "plugin_version": v.get("plugin_version")} for k, v in reports.items()},
            "calls": calls}


def set_plugin(pid, enabled):
    pc = home() / "plugins.json"
    cfg = read_json(pc)
    for p in cfg["plugins"]:
        if p["plugin_id"] == pid:
            p["enabled"] = bool(enabled)
    write_json(pc, cfg)
    return cfg


# ------------------------------------------------------------------ security
#
# The console drives real subprocesses and reads local files, so every /api request must prove it
# comes from the console page itself and not from another site open in the same browser:
#   * Host must be one this server answers to (blocks DNS rebinding);
#   * a cross-site Origin / Sec-Fetch-Site is refused (blocks CSRF);
#   * a per-install secret must be presented, as a SameSite=Strict HttpOnly cookie (set when the page
#     is served) or the X-Audit-Token header (scripts; the secret is in $AUDIT_HOME/console_token, 0600);
#   * POST bodies must be application/json (no "simple" cross-site form posts) and bounded in size;
#   * file paths given to the API must lie under an allowed root.
# On a non-loopback bind the page itself is only served with ?token=<secret> (printed at startup).

class Forbidden(Exception):
    def __init__(self, code, status=403):
        super().__init__(code)
        self.code, self.status = code, status


SEC = {"host": "127.0.0.1", "port": 8765, "token": None, "loopback": True}


def console_token():
    env = os.environ.get("AUDIT_CONSOLE_TOKEN")
    if env:
        return env
    f = home() / "console_token"
    if not f.exists():
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as w:
            w.write(secrets.token_urlsafe(32))
    return f.read_text().strip()


def _is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def allowed_hosts():
    port = SEC["port"]
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
    if not SEC["loopback"]:
        hosts.add(f"{SEC['host']}:{port}")
    for h in filter(None, (x.strip() for x in os.environ.get("AUDIT_ALLOWED_HOSTS", "").split(","))):
        hosts.add(h if re.search(r":\d+$", h) and not h.count(":") > 1 or h.startswith("[") and "]:" in h else f"{h}:{port}")
    return hosts


def allowed_roots():
    roots = [ROOT, home()]
    for v in [os.environ.get("AUDIT_PACKAGE_DIR")] + os.environ.get("AUDIT_ALLOWED_DIRS", "").split(os.pathsep):
        if v:
            roots.append(Path(v).expanduser())
    return [r.resolve() for r in roots]


def safe_path(p, what="path"):
    """Resolve a client-supplied path and require it to lie under an allowed root."""
    if not isinstance(p, str) or not p.strip() or "\0" in p:
        raise Forbidden(f"bad_{what}", 400)
    rp = Path(p).expanduser().resolve()
    if not any(rp == r or rp.is_relative_to(r) for r in allowed_roots()):
        raise Forbidden(f"{what}_outside_allowed_dirs")
    return rp


def _cookie_token(header):
    for part in (header or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == "audit_token":
            return v
    return None


# ------------------------------------------------------------------ http

class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", headers=None):
        data = body if isinstance(body, bytes) else (json.dumps(body, ensure_ascii=False, default=str).encode() if not isinstance(body, str) else body.encode())
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise Forbidden("content_type_must_be_json", 415)
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise Forbidden("body_too_large", 413)
        raw = self.rfile.read(n).decode("utf-8") if n else "{}"
        b = json.loads(raw or "{}")
        if not isinstance(b, dict):
            raise Forbidden("body_must_be_object", 400)
        return b

    def _guard(self, api=True):
        """Host / Origin / token checks; raises Forbidden."""
        if (self.headers.get("Host") or "") not in allowed_hosts():
            raise Forbidden("bad_host")
        origin = self.headers.get("Origin")
        if origin and origin not in {f"http://{h}" for h in allowed_hosts()}:
            raise Forbidden("cross_origin_request")
        if (self.headers.get("Sec-Fetch-Site") or "").lower() == "cross-site":
            raise Forbidden("cross_site_request")
        if api:
            got = self.headers.get("X-Audit-Token") or _cookie_token(self.headers.get("Cookie"))
            if not got or not hmac.compare_digest(got.encode(), SEC["token"].encode()):
                raise Forbidden("missing_or_bad_token", 401)

    def _index(self, q):
        if not SEC["loopback"] and not hmac.compare_digest((q.get("token") or "").encode(), SEC["token"].encode()) \
                and not hmac.compare_digest((_cookie_token(self.headers.get("Cookie")) or "").encode(), SEC["token"].encode()):
            return self._send(401, "需要访问令牌：使用启动时打印的带 ?token= 的地址打开", "text/plain; charset=utf-8")
        cookie = f"audit_token={SEC['token']}; Path=/; HttpOnly; SameSite=Strict"
        return self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8",
                          {"Set-Cookie": cookie, "Content-Security-Policy": "frame-ancestors 'none'"})

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        parts = [p for p in u.path.split("/") if p]
        try:
            self._guard(api=parts[:1] == ["api"])
            if u.path in ("/", "/index.html"):
                return self._index(q)
            if parts[:1] == ["static"]:
                f = (STATIC / "/".join(parts[1:])).resolve()
                if not f.is_relative_to(STATIC.resolve()) or not f.is_file():
                    return self._send(404, {"error": "not_found"})
                return self._send(200, f.read_bytes(), mimetypes.guess_type(str(f))[0] or "application/octet-stream")
            if u.path == "/api/state":
                return self._send(200, state())
            if u.path == "/api/assist":
                return self._send(200, {"settings": assist_settings(), "env": assist_env(), "modes": ASSIST_MODES,
                                        "triggers": ASSIST_TRIGGERS})
            if u.path == "/api/rules":
                with db() as c:
                    rows = [dict(r) for r in c.execute("SELECT rule_id, version, title, family, content_sha, imported_at, import_id FROM rules ORDER BY rule_id, version")]
                return self._send(200, {"rules": rows, "count": len(rows)})
            if parts[:2] == ["api", "rule"] and len(parts) == 4:
                with db() as c:
                    r = c.execute("SELECT * FROM rules WHERE rule_id=? AND version=?", (parts[2], parts[3])).fetchone()
                return self._send(200 if r else 404, dict(r) if r else {"error": "not_found"})
            if u.path == "/api/imports":
                with db() as c:
                    rows = [dict(r) | {"errors": json.loads(r["errors"])} for r in c.execute("SELECT * FROM imports ORDER BY at DESC")]
                return self._send(200, {"imports": rows})
            if u.path == "/api/jobs":
                with db() as c:
                    rows = [dict(r) for r in c.execute("SELECT job_id, kind, status, created_at, finished_at, params, pid, parent, result FROM jobs ORDER BY created_at DESC")]
                for r in rows:
                    r["params"] = json.loads(r["params"]) if r["params"] else None
                    r["result"] = json.loads(r["result"]) if r["result"] else None
                return self._send(200, {"jobs": rows})
            if parts[:2] == ["api", "builds"] and len(parts) == 3:
                return self._send(200, build_detail(parts[2]))
            if parts[:2] == ["api", "runs"] and len(parts) == 3:
                return self._send(200, run_results(parts[2]))
            if parts[:2] == ["api", "runs"] and len(parts) == 5 and parts[3] == "unit":
                return self._send(200, unit_detail(parts[2], parts[4]))
            if parts[:2] == ["api", "runs"] and len(parts) == 4 and parts[3] == "export":
                fmt = q.get("fmt", "csv")
                if fmt not in ("csv", "jsonl") or not re.fullmatch(r"[0-9A-Za-z_-]{1,64}", parts[2]):
                    return self._send(400, {"error": "bad_export_request"})
                body, ctype = export_run(parts[2], fmt)
                return self._send(200, body, ctype, {"Content-Disposition": f"attachment; filename={parts[2]}.{fmt}"})
            if u.path == "/api/image":
                j = job(q["run"])
                inp = Path(j["params"]["input"])
                task = next(json.loads(l) for l in inp.read_text(encoding="utf-8").splitlines() if l.strip() and json.loads(l)["audit_unit_id"] == q["uid"])
                m = next(m for m in task["materials"] if m["material_id"] == q["mid"])
                from engine.runner import material_path
                p = material_path(safe_path(str(inp), "input").parent, m["relative_path"])
                mt = m.get("media_type") or ""
                if not (mt.startswith("image/") and mt != "image/svg+xml" or mt == "application/pdf"):
                    mt = "application/octet-stream"
                return self._send(200, p.read_bytes(), mt)
            if u.path == "/api/compare":
                return self._send(200, compare_runs(q["a"], q["b"]))
            if u.path == "/api/versions":
                return self._send(200, registry.load())
            if u.path == "/api/plugins":
                cfg = read_json(home() / "plugins.json")
                calls = read_json(home() / "plugin_calls.json") if (home() / "plugin_calls.json").exists() else {}
                return self._send(200, {"plugins": cfg["plugins"], "calls": calls})
            if u.path == "/api/version-diff":
                from ..build import version_diff
                d = job(q["job"])["out"] if q.get("job") else str(safe_path(q["dir"], "dir"))
                return self._send(200, version_diff(d, q.get("rule", "B001"), q.get("from", "3.0"), q.get("to", "3.1")))
            return self._send(404, {"error": "not_found"})
        except Forbidden as e:
            return self._send(e.status, {"error": e.code})
        except Exception as e:
            return self._send(500, {"error": f"{type(e).__name__}: {e}"})

    def do_POST(self):
        u = urlparse(self.path)
        parts = [p for p in u.path.split("/") if p]
        try:
            self._guard()
            b = self._body()
            if u.path == "/api/rules/import":
                if b.get("path"):
                    p = safe_path(b["path"])
                    if p.stat().st_size > MAX_BODY:
                        raise Forbidden("file_too_large", 413)
                    return self._send(200, import_rules(p.name, p.read_text(encoding="utf-8")))
                return self._send(200, import_rules(b.get("name", "pasted.jsonl"), b.get("content", "")))
            if u.path == "/api/builds":
                return self._send(200, start_build(b.get("scope", "all"), b.get("rule")))
            if u.path == "/api/assist":
                return self._send(200, save_assist_settings(b))
            if parts[:2] == ["api", "jobs"] and len(parts) == 4 and parts[3] == "retry":
                j = job(parts[2])
                with db() as c:
                    live = c.execute("SELECT job_id FROM jobs WHERE parent=? AND status='running'", (parts[2],)).fetchone()
                if live:  # retry is idempotent while the previous retry is still running
                    return self._send(200, {"job_id": live["job_id"], "deduplicated": True})
                if j["kind"] == "build":
                    return self._send(200, start_build(j["params"]["scope"], j["params"].get("rule"), parent=parts[2]))
                return self._send(200, start_infer(j["params"]["build_dir"], j["params"]["input"], j["params"].get("references"), parent=parts[2], version=j["params"].get("version"), assist=j["params"].get("assist")))
            if parts[:2] == ["api", "jobs"] and len(parts) == 4 and parts[3] == "stop":
                j = job(parts[2])
                if j and _alive(j["pid"]):
                    os.killpg(os.getpgid(j["pid"]), signal.SIGTERM)
                return self._send(200, {"stopped": parts[2]})
            if parts[:2] == ["api", "jobs"] and len(parts) == 4 and parts[3] == "resume":
                j = job(parts[2])
                if j["status"] not in ("interrupted", "failed"):
                    return self._send(409, {"error": "only interrupted/failed runs can resume", "status": j["status"]})
                return self._send(200, start_infer(j["params"]["build_dir"], j["params"]["input"], j["params"].get("references"), resume_of=parts[2], no_cache=j["params"].get("no_cache", False), version=j["params"].get("version"), assist=j["params"].get("assist")))
            if u.path == "/api/runs":
                bdir = b.get("build_dir")
                if not bdir and b.get("build_job"):
                    bdir = job(b["build_job"])["out"]
                version = None
                if not bdir:
                    reg = registry.load()
                    if not reg["active"]:
                        return self._send(400, {"error": "未选择构建产物，且没有已激活版本：请先在「版本对比与发布」登记并激活一个版本"})
                    version = reg["active"]
                    bdir = reg["versions"][version]["dir"]
                    from artifact_hash import path_digest
                    if path_digest(bdir) != reg["versions"][version]["sha256"]:
                        return self._send(409, {"error": f"激活版本 {version} 的产物 hash 与登记时不一致，拒绝运行"})
                refs = b.get("references") or None
                return self._send(200, start_infer(str(safe_path(str(bdir), "build_dir")), str(safe_path(b.get("input"), "input")),
                                                   str(safe_path(refs, "references")) if refs else None,
                                                   no_cache=bool(b.get("no_cache", False)), version=version))
            if parts[:2] == ["api", "runs"] and len(parts) == 4 and parts[3] == "evaluate":
                return self._send(200, evaluate_run(parts[2]))
            if u.path == "/api/versions/register":
                d = str(safe_path(b["dir"], "dir")) if b.get("dir") else job(b["build_job"])["out"]
                for k in ("name", "parent"):
                    if b.get(k) and not (isinstance(b[k], str) and VERSION_RE.match(b[k])):
                        raise Forbidden(f"invalid_version_{k}", 400)
                if b.get("kind", "baseline") not in ("baseline", "candidate"):
                    raise Forbidden("invalid_version_kind", 400)
                name, reg = registry.register(d, b.get("name"), b.get("parent"), b.get("kind", "baseline"))
                return self._send(200, {"name": name, "registry": reg})
            if u.path == "/api/versions/activate":
                return self._send(200, registry.activate(b["name"]))
            if u.path == "/api/versions/rollback":
                return self._send(200, registry.rollback(b.get("name")))
            if parts[:2] == ["api", "plugins"] and len(parts) == 3:
                return self._send(200, set_plugin(parts[2], b.get("enabled", True)))
            return self._send(404, {"error": "not_found"})
        except Forbidden as e:
            return self._send(e.status, {"error": e.code})
        except Exception as e:
            return self._send(500, {"error": f"{type(e).__name__}: {e}"})


def state():
    with db() as c:
        jobs = {r["status"]: r["n"] for r in c.execute("SELECT status, COUNT(*) n FROM jobs GROUP BY status")}
    reg = registry.load()
    return {"rules": count_rules(), "jobs": jobs, "active": reg["active"],
            "active_dir": reg["versions"].get(reg["active"], {}).get("dir") if reg["active"] else None,
            "versions": len(reg["versions"]), "package_dir": os.environ.get("AUDIT_PACKAGE_DIR", ""), "root": str(ROOT)}


def serve(host="127.0.0.1", port=8765):
    sys.path.insert(0, str(ROOT / "src"))
    init_db()
    SEC.update(host=host, port=port, token=console_token(), loopback=_is_loopback(host))
    srv = ThreadingHTTPServer((host, port), H)
    if SEC["loopback"]:
        print(f"console: http://{host}:{port}/  (state dir {home()})", flush=True)
    else:
        print(f"console (non-loopback bind, token required): http://{host}:{port}/?token={SEC['token']}  (state dir {home()})", flush=True)
    srv.serve_forever()
