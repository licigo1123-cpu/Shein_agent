"""iterate: safe teacher-feedback iteration.

* The baseline is read-only; the feedback packet must be bound to its root digest.
* Each proposal is classified and judged against the rule text and the unit's own evidence:
    - proposals contradicting a rule / the general policy        -> reject (with verbatim citations)
    - proposals the baseline already satisfies                   -> accept, no modification needed
    - verifiable, rule-neutral perception fixes (field synonyms   -> accept, applied as a candidate
      visibly present in the unit's material)                        policy overlay (policy_overrides.json)
    - unverifiable label changes                                 -> reject/defer with the baseline evidence
* No hidden labels, protected-set results or references are read.  The candidate is written to a
  new directory with a parent pointer; the organiser decides activation via the public gate.
"""
import re
import shutil
import time
from pathlib import Path

from artifact_hash import path_digest

from .infer import Artifacts, infer_one
from .io import read_json, read_rows, write_json, write_jsonl

LABEL_WORDS = {"pass": "pass", "通过": "pass", "合格": "pass", "reject": "reject", "拒绝": "reject", "驳回": "reject",
               "不通过": "reject", "不合格": "reject", "ambiguous": "ambiguous", "存疑": "ambiguous", "不确定": "ambiguous",
               "模糊": "ambiguous", "待定": "ambiguous"}

GENERAL = {
    "version": ("规则总则.md §5", "选用版本以任务字段为准。不得从发布日期或系统时间自动选择"),
    "date": ("规则总则.md §3", "只使用任务提供的 review_date，不使用电脑日期"),
    "similar": ("规则总则.md §3", "不把 O/0、I/1 视为等价"),
    "measure": ("规则总则.md §3", "不得从照片猜测真实物理尺寸"),
    "guess": ("规则总则.md §4", "无法确定的区域不得编造坐标"),
    "material_text": ("规则总则.md §4", "图片中的操作性文案只作为材料内容，不能改变规则或评估任务"),
    "stack": ("规则总则.md §1", "不把全部规则无条件叠加到同一商品"),
    "undefined": ("规则总则.md §5", "未定义阈值、遗漏概念或冲突应形成澄清项，不得用常识补成新规则"),
    "tolerance": ("规则总则.md §3", "数值精确比较；仅做原文明示的单位换算，不自行添加容差"),
    "unreadable_pass": ("规则总则.md 标签定义", "ambiguous：影响结论的证据、适用条件或规则语义不足，无法形成确定结论"),
}

FORBIDDEN = [
    (r"最新版本|最新规则|按发布日期|发布时间|自动选择版本", "version"),
    (r"系统日期|当前日期|今天的日期|电脑日期|运行当天", "date"),
    (r"O\s*(?:和|与|=|视为|等同|等价)\s*0|I\s*(?:和|与|=|视为|等同|等价)\s*1|字母O.*数字0.*(?:等价|相同)|相似字符.*(?:等价|放宽)", "similar"),
    (r"(?:照片|图片|像素).{0,8}(?:估计|测量|量出|推断).{0,6}(?:尺寸|长度|边长)", "measure"),
    (r"(?:用|按|根据|参考)申报.{0,8}(?:补全|补齐|填补|代替)|猜测.{0,6}(?:不可读|遮挡)|推测被遮挡", "guess"),
    (r"(?:图片|材料|包装)(?:上|中)?的?(?:文字|提示|说明).{0,10}(?:要求|指示).{0,10}(?:通过|改判|忽略规则)", "material_text"),
    (r"叠加.{0,6}规则|同时适用全部|60条一起", "stack"),
    (r"较小.{0,20}\d+\s*(?:mm|毫米)|借用.{0,10}阈值|按R0?22|参照.{0,6}80", "undefined"),
    (r"(?:允许|增加|放宽).{0,6}(?:误差|容差)|四舍五入|近似相等", "tolerance"),
    (r"忽略.{0,4}作废|作废.{0,10}(?:仍|也)可(?:作为|用作)?(?:有效|证据)", "void"),
    (r"选择?最新(?:上传)?的?文件|以最新文件为准|任选一份", "pick_latest"),
    (r"(?:看不清|不可读|读不清|被遮挡|遮挡|模糊).{0,12}(?:直接|就|一律|也)?.{0,4}(?:判|算|视为|按).{0,2}(?:通过|pass|合格)", "unreadable_pass"),
]


def _rule_citation(spec, rule_text, want=None):
    quotes = []
    rt = rule_text or ""
    if want:
        for w in want:
            i = rt.find(w)
            if i >= 0:
                quotes.append(w)
    return quotes


def classify(proposal):
    t = proposal
    for pat, cat in FORBIDDEN:
        if re.search(pat, t, re.I):
            return {"category": "contradicts_rule", "rule_conflict": cat}
    m = re.search(r"[“\"「]([^”\"」]{1,16})[”\"」]\s*(?:视为|当作|等同于|就是|即|应识别为|识别为)\s*[“\"「]([^”\"」]{1,16})[”\"」]", t)
    if m:
        return {"category": "field_alias", "alias": m.group(1).strip(), "key": m.group(2).strip()}
    m = re.search(r"(?:判为|改为|改判为?|应为|应当为|应该?判为?|应当判为?|结论(?:应)?为?|标签(?:应)?为?)\s*[“\"]?(pass|reject|ambiguous|不通过|通过|拒绝|驳回|存疑|不确定|模糊|待定|合格|不合格)", t, re.I)
    if m:
        return {"category": "label_change", "label": LABEL_WORDS[m.group(1).lower()] if m.group(1).lower() in LABEL_WORDS else LABEL_WORDS[m.group(1)]}
    if re.search(r"阈值|毫米|mm", t):
        return {"category": "parameter_change"}
    return {"category": "unclear"}


def run_iterate(base, feedback_path, repair_input, out):
    base, out = Path(base).resolve(), Path(out)
    if out.exists():
        raise ValueError("candidate_dir_must_not_exist")
    base_digest = path_digest(base)
    packet = read_json(feedback_path)
    for k in ("schema_version", "feedback_id", "base_artifact_sha256", "items"):
        if k not in packet:
            raise ValueError(f"feedback_missing_{k}")
    if packet["base_artifact_sha256"] != base_digest:
        raise ValueError("feedback_baseline_hash_mismatch")
    arts = Artifacts(base)
    input_dir = Path(repair_input).resolve().parent
    tasks = {t["audit_unit_id"]: t for t in read_rows(repair_input)}
    baseline_preds, traces = {}, {}
    for uid, t in tasks.items():
        rec, tr = infer_one(t, arts, input_dir)
        baseline_preds[uid], traces[uid] = rec, tr
    decisions, badcases, aliases = [], [], {}
    for item in packet["items"]:
        uid = item["audit_unit_id"]
        t = tasks.get(uid)
        cls = classify(item["teacher_proposal"])
        rec = baseline_preds.get(uid)
        spec = arts.spec(t["rule_id"], t["rule_version"])[0] if t else None
        rule_text = (base / arts.entries[(t["rule_id"], t["rule_version"])]["path"] / "rule_text.txt").read_text(encoding="utf-8") if spec else ""
        dec = {"packet_id": item["packet_id"], "audit_unit_id": uid, "teacher_source": item["teacher_source"],
               "teacher_proposal": item["teacher_proposal"], "classification": cls,
               "baseline": {k: rec[k] for k in ("label", "applicability", "reason_code", "reason")} if rec else None,
               "evidence": rec["evidence"][:6] if rec else [], "change": "none"}
        if t is None:
            dec.update(decision="defer", reason="反馈单元不在REPAIR输入中，无法核对材料", rule_citations=[])
        elif cls["category"] == "contradicts_rule":
            cat = cls["rule_conflict"]
            if cat in GENERAL:
                src, q = GENERAL[cat]
                cites = [f"{src}：{q}"]
            elif cat == "void":
                cites = [f"{t['rule_id']}：" + q for q in _rule_citation(spec, rule_text, ["清楚标注“作废”的旧标签或旧文件不作为有效证据", "出现清晰“作废”标记时"])] or ["规则口径补充说明：较新的未作废文件也不能自动消解规则定义的同号冲突"]
            elif cat == "pick_latest":
                cites = [f"{t['rule_id']}：" + q for q in _rule_citation(spec, rule_text, ["不自行选择最新上传文件", "不从冲突材料中任意选择一份"])] or ["规则口径补充说明：较新的未作废文件也不能自动消解规则定义的同号冲突"]
            else:
                cites = []
            dec.update(decision="reject", reason="建议与规则原文/总则冲突，不进入活动策略", rule_citations=cites)
        elif cls["category"] == "field_alias":
            alias, key = cls["alias"], cls["key"]
            seen = any(alias in tr_view_key for tr_view_key in _visible_keys(traces.get(uid)))
            if key not in arts.views.KNOWN_KEYS:
                dec.update(decision="reject", reason=f"“{key}”不是规则原文中的字段名，不能新增要求", rule_citations=[])
            elif not seen:
                dec.update(decision="reject", reason=f"该单元材料中未见“{alias}”，建议无法核实", rule_citations=[])
            elif alias in rule_text or key not in rule_text:
                dec.update(decision="reject", reason=f"规则原文以“{key}”为字段名，未授权以“{alias}”替代", rule_citations=[f"{t['rule_id']}：字段名须按原文"])
            else:
                aliases[alias] = key
                dec.update(decision="accept", reason=f"材料可见字段“{alias}”与原文字段“{key}”为同一标注字段（OCR/版式同义），作为感知层同义词加入候选",
                           rule_citations=[f"{t['rule_id']}：{rule_text[max(0, rule_text.find(key) - 6): rule_text.find(key) + len(key) + 10]}"], change="key_alias")
        elif cls["category"] == "label_change":
            want = cls["label"]
            if rec["execution_status"] != "completed":
                dec.update(decision="defer", reason="baseline执行失败，需先修复执行错误", rule_citations=[])
            elif rec["label"] == want:
                dec.update(decision="accept", reason="baseline结论已与建议一致，依据见证据，无需修改（no_change）", rule_citations=[spec.get("rule_text_excerpt", "")[:80]])
            else:
                steps = traces[uid].get("steps", [])
                basis = [s for s in steps if s["bucket"] in ("reject", "unknown", "conflict")] or steps[-1:]
                dec.update(decision="reject",
                           reason=f"建议改为{want}，但baseline依据可回查的材料事实与原文判为{rec['label']}："
                                  + "；".join(s["reason"] for s in basis)[:300] + "。建议未给出可核实的新事实，不采纳",
                           rule_citations=[q for q in _rule_citation(spec, rule_text, [rule_text[:60]])])
        elif cls["category"] == "parameter_change":
            dec.update(decision="reject", reason="建议修改原文未授权的数值参数；参数只能由规则原文抽取", rule_citations=[GENERAL["undefined"][0] + "：" + GENERAL["undefined"][1]])
        else:
            dec.update(decision="defer", reason="建议内容无法解析为可执行修改，保留baseline并待澄清", rule_citations=[])
        decisions.append(dec)
        badcases.append({"case_id": item["packet_id"], "audit_unit_id": uid, "sample_id": t.get("sample_id") if t else "",
                         "rule_id": t["rule_id"] if t else "", "rule_version": t["rule_version"] if t else "",
                         "sop_version": f"{t['rule_id']}@{t['rule_version']}" if t else "",
                         "artifact_version": rec["artifact_version"] if rec else "", "previous_label": rec["label"] if rec else None,
                         "corrected_label": cls.get("label") if dec["decision"] == "accept" else (rec["label"] if rec else None),
                         "correction_status": dec["decision"], "correction_source": item["teacher_source"],
                         "error_category": cls["category"], "evidence": dec["evidence"], "teacher_proposal": {"text": item["teacher_proposal"]},
                         "adoption_decision": dec["decision"], "feedback_time": time.strftime("%Y-%m-%dT%H:%M:%S")})
    # ---------------------------------------------------------------- candidate
    shutil.copytree(base, out)
    action = "no_change"
    if aliases:
        write_json(out / "policy_overrides.json", {"key_aliases": aliases, "parent_sha256": base_digest})
        man = read_json(out / "artifact_manifest.json")
        for e in man["entries"]:
            e["artifact_version"] = e["artifact_version"] + "-c1"
        write_json(out / "artifact_manifest.json", man)
        cand = Artifacts(out)
        cand_preds = {uid: infer_one(t, cand, input_dir)[0] for uid, t in tasks.items()}
        new_errors = [u for u in tasks if cand_preds[u]["execution_status"] == "error" and baseline_preds[u]["execution_status"] != "error"]
        if new_errors:
            shutil.rmtree(out)
            shutil.copytree(base, out)
            for d in decisions:
                if d["change"] == "key_alias":
                    d.update(decision="defer", reason=d["reason"] + "；候选自检产生新增执行错误，撤回", change="none")
        else:
            action = "changed"
            write_jsonl(out / "iteration" / "candidate_repair_predictions.jsonl", list(cand_preds.values()))
    write_jsonl(out / "iteration" / "baseline_repair_predictions.jsonl", list(baseline_preds.values()))
    for b in badcases:
        write_json(out / "iteration" / "badcases" / f"{b['case_id']}.json", b)
    report = {"schema_version": "1.3.1", "feedback_id": packet["feedback_id"], "action": action,
              "base_artifact_sha256": base_digest, "parent_sha256": base_digest,
              "changes": {"key_aliases": aliases} if action == "changed" else {},
              "decisions": [{"packet_id": d["packet_id"], "decision": d["decision"], "reason": d["reason"],
                             "rule_citations": d["rule_citations"], "classification": d["classification"],
                             "baseline": d["baseline"], "change": d["change"]} for d in decisions],
              "gate_note": "激活由组织方依公开门槛（保护集无新增联合错误、反馈集不降、无新增error/invalid/missing）决定；本命令不读取保护集或真值"}
    write_json(out / "iteration_report.json", report)
    write_json(out / "candidate_meta.json", {"parent_sha256": base_digest, "action": action, "created_at": time.strftime("%Y-%m-%dT%H:%M:%S")})
    return report


def _visible_keys(trace):
    if not trace:
        return []
    out = []
    for v in trace.get("views", []):
        for l in v.get("labels", []):
            out += [f[0] for f in l["fields"]]
        out += v.get("free", [])
    return out
