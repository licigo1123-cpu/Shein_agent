"""Shared context object and applicability expression evaluator."""
import re

from .. import text as T
from ..decision import ev, ev_field, ev_view

VERSION = "common-1.0"


class Ctx:
    def __init__(self, task, views, params, quote=None):
        self.task = task
        self.meta = task.get("metadata") or {}
        self.views = views
        self.params = params or {}
        self.quote = quote
        self.review_date = task.get("review_date")
        self.assist = None  # optional engine.assist.Session (vision second reading)

    # metadata -----------------------------------------------------------
    def m(self, path, default=None):
        cur = self.meta
        for part in path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    # views --------------------------------------------------------------
    def of_kind(self, *kinds):
        return [v for v in self.views if v.kind in kinds]

    def packages(self):
        return [v for v in self.views if v.kind in ("package", "tag", "product")] or \
               [v for v in self.views if v.kind != "certificate"]

    def certs(self):
        return [v for v in self.views if v.kind == "certificate"]

    def front_views(self):
        return [v for v in self.views if (v.face_id or "") == "front" or (v.face_id is None and (v.header_face or "") == "正面")]

    def fields(self, keys, views=None, include_void=False):
        keys = [keys] if isinstance(keys, str) else list(keys)
        out = []
        for v in (views if views is not None else self.views):
            out += v.find_any(keys, include_void=include_void)
        return out

    def scope_clear(self, views):
        """Complete & clear inspection range: every label fully bounded, no stray occluded lines."""
        for v in views:
            for lab in v.labels:
                if not lab.boundary_clear or lab.unknown_lines:
                    return False
            for o in v.occluders:
                if not any(o["bbox"][0] >= l.bbox[0] - 0.01 and o["bbox"][2] <= l.bbox[2] + 0.01 and
                           o["bbox"][1] >= l.bbox[1] - 0.01 and o["bbox"][3] <= l.bbox[3] + 0.01 for l in v.labels):
                    # occluder outside any label: we cannot be sure nothing is hidden there
                    if o.get("kind") != "hatched":
                        return False
        return True

    def occluded_fields(self, views=None):
        return [f for f in self.fields([f.key for v in (views or self.views) for f in v.fields], views) if f.status == "unreadable"]


def _num(x):
    return type(x) in (int, float) and not isinstance(x, bool)


def eval_condition(ctx, c):
    """Return True / False / None(unknown) for one structured condition."""
    val = ctx.m(c["path"])
    op = c["op"]
    if op == "exists_flag":  # only presence of the field in metadata matters (e.g. expected_page_count)
        return val is not None
    if val is None:
        return None
    if op == "eq":
        return T.nfkc(str(val)) == T.nfkc(str(c["value"]))
    if op == "in":
        return T.nfkc(str(val)) in [T.nfkc(str(x)) for x in c["value"]]
    if op == "is_true":
        if isinstance(val, bool):
            return val
        return None
    if op == "int_gt":
        if type(val) is int and val >= 1:
            return val > c["value"]
        return None  # illegal quantity -> condition unknown
    if op == "nonempty_list":
        return isinstance(val, list) and len(val) > 0
    if op == "matches":
        return bool(re.search(c["value"], T.nfkc(str(val))))
    raise ValueError("unknown condition op " + op)


def applicability(ctx, d, spec):
    """Conjunction with short-circuit: a known-false condition gives not_applicable even if others are unknown."""
    conds = spec.get("all", [])
    results = [(c, eval_condition(ctx, c)) for c in conds]
    if any(r is False for _, r in results):
        bad = [c for c, r in results if r is False]
        d.not_applicable("规则明确不适用：" + "；".join(c.get("desc", c["path"]) for c in bad) + "。")
        return False
    unknown = [c for c, r in results if r is None]
    if unknown:
        d.applicability_unknown([c["path"] for c in unknown], "适用条件未知，不依据图片猜测")
        return False
    return True


__all__ = ["Ctx", "applicability", "eval_condition", "ev", "ev_field", "ev_view", "T"]
