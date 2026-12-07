"""Plugin framework: manifest registration, isolated worker process, timeout, read-only inputs.

evaluate --plugin PLUGIN_ID|module:function --inputs --outputs --references --out
* plugins are resolved through config/plugins.json (id -> entrypoint, version, enabled, timeout)
* each call runs in a fresh subprocess; inputs are serialized copies; mutation is detected and reported
* input files are hashed before/after; a crash/timeout/invalid report is recorded as an evaluation
  error and never alters audit outputs or fabricates metrics
* disabled plugins are not invoked (call counter stays 0)
"""
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from .io import read_json, write_json

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = ROOT / "config" / "plugins.json"


def _home():
    from .registry import home
    return home()


def load_plugins(path=None):
    p = Path(path or os.environ.get("AUDIT_PLUGINS_CONFIG") or DEFAULT_CONFIG)
    cfg = read_json(p)
    return {x["plugin_id"]: x for x in cfg["plugins"]}, p


def _bump_calls(pid):
    f = _home() / "plugin_calls.json"
    calls = read_json(f) if f.exists() else {}
    calls[pid] = calls.get(pid, 0) + 1
    write_json(f, calls)


def _file_sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest() if path and Path(path).exists() else None


def _read_rows_safe(path):
    from contracts import read_rows
    return read_rows(path)


def run_plugin_process(entry, inputs, outputs, references, context, timeout=None):
    payload = {"entry": entry, "inputs": inputs, "outputs": outputs, "references": references, "context": context}
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + str(ROOT / "src" / "auditor" / "vendor") + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    t0 = time.monotonic()
    try:
        r = subprocess.run([sys.executable, "-B", "-m", "auditor.plugin_worker"], input=json.dumps(payload, ensure_ascii=False),
                           text=True, encoding="utf-8", capture_output=True, timeout=timeout, env=env, cwd=str(ROOT))
    except subprocess.TimeoutExpired:
        return None, {"code": "plugin_timeout", "detail": f"exceeded {timeout}s"}, (time.monotonic() - t0) * 1000
    ms = (time.monotonic() - t0) * 1000
    if r.returncode == 3:
        return None, {"code": "plugin_mutated_input", "detail": r.stderr[-500:]}, ms
    if r.returncode == 4:
        return None, {"code": "plugin_invalid_output", "detail": r.stderr[-500:]}, ms
    if r.returncode:
        return None, {"code": "plugin_failed", "detail": r.stderr[-1000:]}, ms
    try:
        obj = json.loads(r.stdout)
        if not isinstance(obj, dict) or not isinstance(obj.get("metrics"), dict):
            raise ValueError("report must contain metrics object")
        for k in ("diagnostics", "errors"):
            if not isinstance(obj.get(k, []), list):
                raise ValueError(f"{k} must be a list")
        json.dumps(obj, allow_nan=False)
        return obj, None, ms
    except (ValueError, TypeError) as e:
        return None, {"code": "plugin_invalid_output", "detail": str(e)[:300]}, ms


def run_evaluate(plugin, inputs_path, outputs_path, refs_path, out_path, baseline_outputs=None, plugins_config=None):
    plugins, cfg_path = load_plugins(plugins_config)
    if plugin in plugins:
        meta = plugins[plugin]
    elif ":" in plugin:
        meta = {"plugin_id": plugin, "plugin_version": "adhoc", "entrypoint": plugin, "enabled": True, "input_schema_version": "1.3.1"}
    else:
        report = {"plugin_id": plugin, "plugin_version": None, "input_schema_version": "1.3.1", "metrics": {},
                  "diagnostics": [], "errors": [{"code": "plugin_not_registered"}]}
        write_json(out_path, report)
        return report
    base = {"plugin_id": meta["plugin_id"], "plugin_version": meta["plugin_version"], "input_schema_version": meta.get("input_schema_version", "1.3.1")}
    if not meta.get("enabled", True):
        report = base | {"metrics": {}, "diagnostics": [], "errors": [{"code": "plugin_disabled", "detail": "未调用（调用次数0）"}],
                         "framework": {"invoked": False}}
        write_json(out_path, report)
        return report
    hashes_before = {k: _file_sha(p) for k, p in (("inputs", inputs_path), ("outputs", outputs_path), ("references", refs_path), ("baseline", baseline_outputs))}
    errors = []
    try:
        inputs = _read_rows_safe(inputs_path)
        outputs = _read_rows_safe(outputs_path)
        refs = _read_rows_safe(refs_path) if refs_path else []
        base_out = _read_rows_safe(baseline_outputs) if baseline_outputs else None
    except Exception as e:
        report = base | {"metrics": {}, "diagnostics": [], "errors": [{"code": "input_unreadable", "detail": str(e)[:300]}]}
        write_json(out_path, report)
        return report
    context = {"schema_version": "1.3.1", "purpose": "public_development", "input_dir": str(Path(inputs_path).resolve().parent),
               "plugin_id": meta["plugin_id"]}
    if base_out is not None:
        context["baseline_outputs"] = base_out
    timeout = meta.get("timeout_seconds")
    if os.environ.get("PLUGIN_TIMEOUT_SECONDS"):
        timeout = float(os.environ["PLUGIN_TIMEOUT_SECONDS"])
    _bump_calls(meta["plugin_id"])
    obj, err, ms = run_plugin_process(meta["entrypoint"], inputs, outputs, refs, context, timeout)
    hashes_after = {k: _file_sha(p) for k, p in (("inputs", inputs_path), ("outputs", outputs_path), ("references", refs_path), ("baseline", baseline_outputs))}
    if hashes_before != hashes_after:
        errors.append({"code": "input_file_modified", "detail": [k for k in hashes_before if hashes_before[k] != hashes_after[k]]})
    if err:
        report = base | {"metrics": {}, "diagnostics": [], "errors": [err] + errors}
    else:
        report = dict(obj)
        report.update(base)  # registered identity is authoritative
        report["errors"] = list(obj.get("errors", [])) + errors
        report.setdefault("diagnostics", [])
    report["framework"] = {"invoked": True, "elapsed_ms": ms, "timeout_seconds": timeout, "isolation": "subprocess+serialized copies",
                           "input_sha256": hashes_before, "config": str(cfg_path.name)}
    write_json(out_path, report)
    return report


def run_all(inputs_path, outputs_path, refs_path, out_dir, baseline_outputs=None, plugins_config=None):
    plugins, _ = load_plugins(plugins_config)
    res = {}
    for pid in plugins:
        res[pid] = run_evaluate(pid, inputs_path, outputs_path, refs_path, Path(out_dir) / f"{pid}.json", baseline_outputs, plugins_config)
    return res
