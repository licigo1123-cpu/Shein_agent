"""assist-report: calibrate the optional vision second reading from one shadow (or gated) run.

Every unit of a shadow run carries both decisions in its trace -- the purely local one and the
model-assisted one -- so a single run answers "what would gated mode change?" without a second
inference.  Against references this reports, overall and per trigger:

  fixed   local wrong, assisted right          broken  local right, assisted wrong
  agreement of the two readings, call failures, token cost

and a promotion verdict that mirrors the iterate gate: a trigger may be added to
``vision_assist.gated_triggers`` only if it broke nothing, fixed something, and quality does not drop.
"""
import copy
from collections import Counter, defaultdict
from pathlib import Path

from contracts import read_rows
from quality import metric

from .io import read_jsonl_lenient, write_json

TRIGGERS = ("low_confidence", "glyph", "missing_key")


def _swap(pred, decision):
    p = copy.deepcopy(pred)
    p.update({k: decision[k] for k in ("label", "applicability", "reason_code")})
    return p


def assist_report(predictions, references, inputs, out=None):
    preds = read_rows(predictions)
    traces = {t.get("trace_id"): t for _, t in read_jsonl_lenient(str(predictions) + ".trace.jsonl")[0] if isinstance(t, dict)}
    refs = {r["audit_unit_id"]: r for r in read_rows(references)}
    tasks = read_rows(inputs)
    local_preds, assisted_preds, units = [], [], []
    for p in preds:
        a = (traces.get(p.get("trace_id")) or {}).get("assist")
        if not a or p.get("execution_status") != "completed":
            local_preds.append(p)
            assisted_preds.append(p)
            continue
        local_preds.append(_swap(p, a["local_decision"]))
        assisted_preds.append(_swap(p, a["assisted_decision"]))
        units.append((p, a))
    if not traces or not any(t.get("assist") for t in traces.values()):
        raise SystemExit("no vision-assist traces: run infer with vision_assist.mode = shadow or gated first")
    m_local = metric(read_rows(references), local_preds, tasks)
    m_assisted = metric(read_rows(references), assisted_preds, tasks)
    ok_local, ok_assisted = set(m_local["correct_ids"]), set(m_assisted["correct_ids"])

    per = defaultdict(Counter)
    changes, calls = [], Counter()
    for p, a in units:
        uid = p["audit_unit_id"]
        trig = sorted({n["trigger"] for n in a.get("notes", [])}) or ["none"]
        for c in a.get("calls", []):
            calls[c["status"]] += 1
        for t in trig:
            per[t]["units"] += 1
            per[t]["review_needed"] += bool(a.get("review_needed"))
            per[t]["differs"] += bool(a.get("differs"))
        for n in a.get("notes", []):
            per[n["trigger"]]["verdict:" + n["verdict"]] += 1
        if uid not in refs or not a.get("differs"):
            continue
        fixed, broken = uid not in ok_local and uid in ok_assisted, uid in ok_local and uid not in ok_assisted
        for t in trig:
            per[t]["fixed"] += fixed
            per[t]["broken"] += broken
        changes.append({"audit_unit_id": uid, "rule": f"{p['rule_id']}@{p['rule_version']}", "triggers": trig,
                        "local": a["local_decision"]["label"], "assisted": a["assisted_decision"]["label"],
                        "reference": refs[uid]["label"], "effect": "fixed" if fixed else "broken" if broken else "neutral"})
    q_drop = m_assisted["quality"] < m_local["quality"]
    verdict = {}
    for t in TRIGGERS:
        c = per.get(t, Counter())
        if not c["units"]:
            verdict[t] = {"promote": False, "why": "no_evidence: 本数据集未触发，无法证明收益"}
        elif c["broken"]:
            verdict[t] = {"promote": False, "why": f"broke {c['broken']} correct unit(s)"}
        elif not c["fixed"]:
            verdict[t] = {"promote": False, "why": "no fixed unit: 未带来任何判对改善"}
        elif q_drop:
            verdict[t] = {"promote": False, "why": "overall quality drops"}
        else:
            verdict[t] = {"promote": True, "why": f"fixed {c['fixed']}, broke 0"}
    rep = {
        "units": len(preds), "units_with_assist": len(units),
        "local": {k: m_local[k] for k in ("correct", "accuracy", "quality")},
        "assisted": {k: m_assisted[k] for k in ("correct", "accuracy", "quality")},
        "fixed": sum(c["effect"] == "fixed" for c in changes), "broken": sum(c["effect"] == "broken" for c in changes),
        "per_trigger": {t: dict(c) for t, c in per.items()},
        "calls": dict(calls),
        "recommended_gated_triggers": [t for t in TRIGGERS if verdict[t]["promote"]],
        "verdict": verdict, "changes": changes,
        "note": "推荐的触发条件写入 vision_assist.gated_triggers 后重新构建候选产物，仍须通过 compare / iterate 门禁再激活",
    }
    if out:
        write_json(Path(out), rep)
    return rep
