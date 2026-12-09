"""Execute one audit unit against a built rule spec.  Pure function of (task, spec, materials)."""
import copy
import hashlib
import json
import time
from pathlib import Path

from . import ENGINE_VERSION
from . import assist as A
from .capabilities import REGISTRY
from .capabilities.common import Ctx
from .decision import Decision
from .perception import MaterialReadError, perceive_cached
from .views import LOW_SCORE, MaterialView


class UnsafePath(Exception):
    pass


def material_path(input_dir, rel):
    if rel.startswith("/") or "\\" in rel or ".." in rel.split("/") or ":" in rel:
        raise UnsafePath("unsafe_material_path")
    base = Path(input_dir).resolve()
    p = (base / rel)
    if p.is_symlink():
        raise UnsafePath("symlink_material")
    p = p.resolve()
    if not str(p).startswith(str(base)):
        raise UnsafePath("unsafe_material_path")
    return p


def load_views(task, input_dir, use_cache=True, session=None):
    ctx_meta = (task.get("metadata") or {}).get("material_context") or {}
    views, perception = [], []
    for m in task["materials"]:
        p = material_path(input_dir, m["relative_path"])
        if m["media_type"] == "application/pdf":
            raise MaterialReadError("pdf_not_supported")
        scene, key, hit = perceive_cached(p, use_cache=use_cache)
        perception.append({"material_id": m["material_id"], "cache_key": key, "cache_hit": hit})
        if session is not None and session.enabled:
            scene = copy.deepcopy(scene)  # never mutate the cached perception
            A.review_scene(scene, p, m["material_id"], session, LOW_SCORE)
        view = MaterialView(m, scene, ctx_meta.get(m["material_id"]) if isinstance(ctx_meta, dict) else None)
        view.image_path = p
        views.append(view)
    return views, perception


def materials_digest(task, input_dir):
    h = hashlib.sha256()
    for m in sorted(task["materials"], key=lambda m: m["material_id"]):
        h.update(m["material_id"].encode())
        try:
            h.update(material_path(input_dir, m["relative_path"]).read_bytes())
        except Exception:
            h.update(b"<unavailable>")
    return h.hexdigest()


def _decide(task, spec, views):
    d = Decision(quote=spec.get("rule_text_excerpt"))
    ctx = Ctx(task, views, spec["params"], spec.get("rule_text_excerpt"))
    return d, ctx


def run(task, spec, input_dir, use_cache=True, assist_cfg=None):
    """Return (decision_dict, trace).

    assist_cfg (optional vision second reading, off by default):
      shadow -> the emitted decision is the purely local one; the model-assisted decision is attached
                to the trace (and noted in the reason when it differs) as a reference for human review;
      gated  -> the model-assisted decision is emitted; the local one is kept in the trace."""
    t0 = time.monotonic()
    trace = {"engine_version": ENGINE_VERSION, "rule_id": spec["rule_id"], "rule_version": spec["rule_version"],
             "capability": spec["capability"], "params_sha256": hashlib.sha256(json.dumps(spec["params"], sort_keys=True, ensure_ascii=False).encode()).hexdigest()}
    fn = REGISTRY[spec["capability"]]
    # 1) purely local decision (always computed, never touches the network)
    views, perception = load_views(task, input_dir, use_cache)
    trace["perception"] = perception
    trace["views"] = [v.describe() for v in views]
    d, ctx = _decide(task, spec, views)
    fn(ctx, d, spec["params"])
    out = d.resolve()
    trace["steps"] = d.steps
    trace["clarifications"] = d.clarifications
    local = {k: out[k] for k in ("label", "applicability", "reason_code")}
    # 2) optional model-assisted decision
    if assist_cfg and assist_cfg.get("enabled"):
        session = A.Session(assist_cfg)
        aviews, _ = load_views(task, input_dir, use_cache, session)
        ad, actx = _decide(task, spec, aviews)
        actx.assist = session
        fn(actx, ad, spec["params"])
        aout = ad.resolve()
        assisted = {k: aout[k] for k in ("label", "applicability", "reason_code")}
        differs = (assisted["label"], assisted["applicability"]) != (local["label"], local["applicability"])
        summary = session.summary()
        summary.update(local_decision=local, assisted_decision=assisted, differs=differs,
                       review_needed=differs or any(n["verdict"] in ("disagree", "lean_disagree", "content_mismatch",
                                                                     "model_sees_key") for n in session.notes))
        if assist_cfg["mode"] == "gated":
            out = aout
            trace["steps"], trace["clarifications"] = ad.steps, ad.clarifications
            if differs:
                out["reason"] += f"（本地流程原判 {local['label']}，经两路识别核对后改判）"
        elif differs:
            out["reason"] += f"（AI 参考：视觉复核后应判 {assisted['label']}（{assisted['reason_code']}），未采用，已标记待复核）"
        elif summary["review_needed"]:
            out["reason"] += "（AI 参考：视觉复核读数与本地不一致，结论未变，已标记待复核）"
        if session.errors:  # explicit failure record; the affected readings fall back to the local ones
            codes = sorted({c["error_code"] for c in session.errors})
            out["reason"] += f"（视觉复核调用失败：{','.join(codes)}；已按本地证据判定）"
        out["cost_units"] = session.cost_units()
        trace["assist"] = summary
    trace["decision"] = {k: out[k] for k in ("label", "applicability", "reason_code")}
    trace["elapsed_ms"] = (time.monotonic() - t0) * 1000
    return out, trace
