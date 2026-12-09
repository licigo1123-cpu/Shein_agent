"""infer: run every audit unit against the frozen build.  Never reads references.

* Engine code is imported from BUILD_DIR/engine (the sealed artifact), not from the source tree.
* Specs are read from BUILD_DIR/rules/<RID>/<VER>/spec.json; artifact_version comes from the manifest.
* Every unit yields exactly one record; failures are execution_status=error, label=null.
* A journal (<out>.journal.jsonl) makes interrupted runs resumable without recomputing finished units.
"""
import hashlib
import importlib
import json
import sys
import time
import uuid
from pathlib import Path

from artifact_hash import path_digest
from contracts import input_errors, prediction_errors, visual_evidence_required

from .io import append_jsonl, read_json, read_jsonl_lenient, write_json, write_jsonl


class Artifacts:
    def __init__(self, build_dir, assist_override=None):
        self.dir = Path(build_dir).resolve()
        man = read_json(self.dir / "artifact_manifest.json")
        self.entries = {(e["rule_id"], e["rule_version"]): e for e in man["entries"]}
        meta = read_json(self.dir / "build_meta.json")
        self.engine_sha = path_digest(self.dir / "engine")
        if meta.get("engine_sha256") and meta["engine_sha256"] != self.engine_sha:
            raise RuntimeError("engine_tampered: engine digest differs from build record")
        self.overrides = read_json(self.dir / "policy_overrides.json") if (self.dir / "policy_overrides.json").exists() else {}
        sys.dont_write_bytecode = True
        for m in [m for m in list(sys.modules) if m == "engine" or m.startswith("engine.")]:
            del sys.modules[m]
        sys.path.insert(0, str(self.dir))
        self.runner = importlib.import_module("engine.runner")
        self.views = importlib.import_module("engine.views")
        loaded = Path(self.runner.__file__).resolve()
        if not str(loaded).startswith(str(self.dir)):
            raise RuntimeError("engine_not_loaded_from_artifacts")
        self.assist_cfg = (meta.get("model_and_tool_config") or {}).get("vision_assist")
        self.assist_source = "artifact"
        if assist_override:  # run-level switch (console / CLI); recorded in run.json, artifacts stay untouched
            try:
                resolve_config = importlib.import_module("engine.assist").resolve_config  # the sealed engine's copy
            except ModuleNotFoundError:
                raise RuntimeError("assist_not_in_artifact: 该构建产物的引擎不含视觉复核模块，请重新构建后再开启") from None
            base = dict(self.assist_cfg or {})
            base.update({k: v for k, v in assist_override.items() if v is not None and k != "model"})
            model = assist_override.get("model") or base.get("model")
            base.pop("enabled", None)
            if base.get("mode") == "off":
                model = None
            self.assist_cfg = resolve_config({"model": model, "vision_assist": base})
            if assist_override.get("mode") in ("shadow", "gated") and not model:
                raise RuntimeError("assist_model_missing: 开启视觉复核需要提供模型名")
            self.assist_source = "run_override"
        if not (self.assist_cfg or {}).get("enabled"):
            self.assist_cfg = None
        for alias, key in (self.overrides.get("key_aliases") or {}).items():
            if alias not in self.views.KNOWN_KEYS:
                self.views.KNOWN_KEYS.append(alias)
        self.views.KEY_ALIASES = dict(self.overrides.get("key_aliases") or {})
        self._specs = {}

    def spec(self, rid, ver):
        k = (rid, ver)
        if k not in self.entries:
            return None, None
        if k not in self._specs:
            e = self.entries[k]
            p = self.dir / e["path"]
            if path_digest(p) != e["sha256"]:
                raise RuntimeError(f"artifact_hash_mismatch:{rid}@{ver}")
            self._specs[k] = read_json(p / "spec.json")
        return self._specs[k], self.entries[k]["artifact_version"]


def _err(task, code, reason, artifact_version, t0, trace_id):
    return {"audit_unit_id": task.get("audit_unit_id", "unknown"), "rule_id": task.get("rule_id", "unknown"),
            "rule_version": task.get("rule_version", "unknown"), "execution_status": "error", "label": None,
            "applicability": None, "reason_code": "execution_error", "reason": reason[:500] or code,
            "evidence": [], "artifact_version": artifact_version or "unbuilt", "trace_id": trace_id,
            "latency_ms": (time.monotonic() - t0) * 1000, "cost_units": None, "error_code": code[:200]}


def task_key(task, art_version, input_dir, runner):
    h = hashlib.sha256(json.dumps(task, sort_keys=True, ensure_ascii=False).encode())
    h.update(art_version.encode())
    h.update(runner.materials_digest(task, input_dir).encode())
    return h.hexdigest()


def infer_one(task, arts, input_dir, use_cache=True):
    t0 = time.monotonic()
    trace_id = uuid.uuid4().hex
    errs = input_errors(task)
    if errs:
        return _err(task, "invalid_input", "输入不符合协议：" + ",".join(errs), None, t0, trace_id), {"trace_id": trace_id, "input_errors": errs}
    spec, av = arts.spec(task["rule_id"], task["rule_version"])
    if spec is None:
        return _err(task, "rule_artifact_missing", f"产物中没有{task['rule_id']}@{task['rule_version']}", None, t0, trace_id), {"trace_id": trace_id}
    try:
        out, trace = arts.runner.run(task, spec, input_dir, use_cache=use_cache, assist_cfg=arts.assist_cfg)
    except Exception as e:  # tool failure/timeout/unreadable file -> error, never ambiguous
        code = type(e).__name__ if not str(e) else str(e).split(":")[0]
        return _err(task, code, f"执行失败：{type(e).__name__}: {e}", av, t0, trace_id), {"trace_id": trace_id, "exception": repr(e)}
    rec = {"audit_unit_id": task["audit_unit_id"], "rule_id": task["rule_id"], "rule_version": task["rule_version"],
           "execution_status": "completed", "label": out["label"], "applicability": out["applicability"],
           "reason_code": out["reason_code"], "reason": out["reason"], "evidence": out["evidence"],
           "artifact_version": av, "trace_id": trace_id, "latency_ms": 0.0, "cost_units": out.get("cost_units")}
    # public minimum: visual judgement needs at least one image reference
    if visual_evidence_required(task, rec["applicability"]) and not rec["evidence"] and task["materials"]:
        m = task["materials"][0]
        rec["evidence"] = [{"material_id": m["material_id"], "page_index": m["page_index"],
                            "fact": "整页核验：" + out["reason"][:200]}]
    problems = prediction_errors(rec, task)
    if problems:
        # drop offending evidence items rather than emitting an invalid record
        rec["evidence"] = [e for e in rec["evidence"] if not prediction_errors(dict(rec, evidence=[e]), task)
                           or prediction_errors(dict(rec, evidence=[e]), task) == ["required_visual_evidence_missing"]]
        problems = prediction_errors(rec, task)
        if problems:
            return _err(task, "output_contract_violation", ",".join(problems), av, t0, trace_id), {"trace_id": trace_id, "problems": problems}
    rec["latency_ms"] = (time.monotonic() - t0) * 1000
    trace["trace_id"] = trace_id
    trace["audit_unit_id"] = task["audit_unit_id"]
    trace["artifact_version"] = av
    trace["artifact_dir_entry"] = arts.entries[(task["rule_id"], task["rule_version"])]["path"]
    return rec, trace


def run_infer(input_path, build_dir, out_path, resume=True, use_cache=True, progress=None, assist_override=None):
    arts = Artifacts(build_dir, assist_override)
    input_dir = Path(input_path).resolve().parent
    rows, parse_errors = read_jsonl_lenient(input_path)
    out_path = Path(out_path)
    journal = out_path.with_name(out_path.name + ".journal.jsonl")
    done = {}
    if resume and journal.exists():
        for line in journal.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                done[r["key"]] = r
    traces_path = out_path.with_name(out_path.name + ".trace.jsonl")
    results, seen_ids = [], set()
    stats = {"units": 0, "resumed": 0, "computed": 0, "errors": 0}
    if arts.assist_cfg:
        stats.update(assist_calls=0, assist_cached=0, assist_errors=0, assist_units=0,
                     assist_differs=0, assist_review_needed=0)
    t_all = time.monotonic()
    for idx, (line, task) in enumerate(rows):
        uid = task.get("audit_unit_id") if isinstance(task, dict) else None
        key = f"{line}:{uid}"
        stats["units"] += 1
        if key in done:
            results.append(done[key]["record"])
            stats["resumed"] += 1
            continue
        if not isinstance(task, dict):
            continue
        rec, trace = infer_one(task, arts, input_dir, use_cache=use_cache)
        stats["computed"] += 1
        stats["errors"] += rec["execution_status"] == "error"
        if arts.assist_cfg and trace.get("assist"):
            calls = trace["assist"]["calls"]
            stats["assist_units"] += bool(calls)
            stats["assist_calls"] += sum(c["status"] == "ok" for c in calls)
            stats["assist_cached"] += sum(c["status"] == "cached" for c in calls)
            stats["assist_errors"] += sum(c["status"] == "error" for c in calls)
            stats["assist_differs"] += bool(trace["assist"].get("differs"))
            stats["assist_review_needed"] += bool(trace["assist"].get("review_needed"))
        append_jsonl(journal, {"key": key, "record": rec})
        append_jsonl(traces_path, trace)
        results.append(rec)
        if progress:
            progress(idx + 1, len(rows), rec)
    write_jsonl(out_path, results)
    run_meta = {"input": str(Path(input_path).name), "build_dir": str(build_dir), "engine_sha256": arts.engine_sha,
                "records": len(results), "input_parse_errors": parse_errors, "stats": stats,
                "wall_ms_monotonic": (time.monotonic() - t_all) * 1000, "cost_units": None,
                "cost_note": "本地OCR/CV推理，无外部计费调用；费用未知记为null而非0"}
    run_meta["vision_assist_source"] = arts.assist_source
    if arts.assist_cfg:
        costs = [r.get("cost_units") for r in results if r.get("cost_units") is not None]
        run_meta["vision_assist"] = {k: arts.assist_cfg.get(k) for k in ("mode", "gated_triggers", "model", "prompt_version", "max_calls_per_unit", "timeout_seconds")}
        run_meta["cost_units"] = sum(costs) if costs else None
        run_meta["cost_note"] = "cost_units=视觉复核实时调用的 token 合计（缓存命中不计）；无调用或供应商未返回用量时为 null"
    write_json(out_path.with_name(out_path.name + ".run.json"), run_meta)
    return results, run_meta
