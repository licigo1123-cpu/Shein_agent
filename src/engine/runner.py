"""Execute one audit unit against a built rule spec.  Pure function of (task, spec, materials)."""
import hashlib
import json
import time
from pathlib import Path

from . import ENGINE_VERSION
from .capabilities import REGISTRY
from .capabilities.common import Ctx
from .decision import Decision
from .perception import MaterialReadError, perceive_cached
from .views import MaterialView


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


def load_views(task, input_dir, use_cache=True):
    ctx_meta = (task.get("metadata") or {}).get("material_context") or {}
    views, perception = [], []
    for m in task["materials"]:
        p = material_path(input_dir, m["relative_path"])
        if m["media_type"] == "application/pdf":
            raise MaterialReadError("pdf_not_supported")
        scene, key, hit = perceive_cached(p, use_cache=use_cache)
        perception.append({"material_id": m["material_id"], "cache_key": key, "cache_hit": hit})
        views.append(MaterialView(m, scene, ctx_meta.get(m["material_id"]) if isinstance(ctx_meta, dict) else None))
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


def run(task, spec, input_dir, use_cache=True):
    """Return (decision_dict, trace)."""
    t0 = time.monotonic()
    trace = {"engine_version": ENGINE_VERSION, "rule_id": spec["rule_id"], "rule_version": spec["rule_version"],
             "capability": spec["capability"], "params_sha256": hashlib.sha256(json.dumps(spec["params"], sort_keys=True, ensure_ascii=False).encode()).hexdigest()}
    views, perception = load_views(task, input_dir, use_cache)
    trace["perception"] = perception
    trace["views"] = [v.describe() for v in views]
    d = Decision(quote=spec.get("rule_text_excerpt"))
    fn = REGISTRY[spec["capability"]]
    ctx = Ctx(task, views, spec["params"], spec.get("rule_text_excerpt"))
    fn(ctx, d, spec["params"])
    out = d.resolve()
    trace["steps"] = d.steps
    trace["clarifications"] = d.clarifications
    trace["decision"] = {k: out[k] for k in ("label", "applicability", "reason_code")}
    trace["elapsed_ms"] = (time.monotonic() - t0) * 1000
    return out, trace
