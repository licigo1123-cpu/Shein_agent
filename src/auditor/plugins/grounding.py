"""Evidence plugin: reference validity and content support are reported separately.

1. reference check (per evidence item): material belongs to the unit, source page matches,
   bbox ordered/normalised, no duplicates, visual minimum satisfied.  Each problem has its own code
   (material_not_in_unit, page_mismatch, invalid_bbox, ...) and nothing is silently corrected.
2. content check: the bbox crop of the cited image is re-read with OCR; a textual fact is
   ``supported`` only if the crop's text matches it.  Facts that are not text are reported as
   ``not_text_checkable`` (region-has-content check only).  A valid reference alone never yields
   grounded=true.
"""
import difflib
import json
import re
import unicodedata
from pathlib import Path

from contracts import bbox_ok, visual_evidence_required

PLUGIN_ID, PLUGIN_VERSION = "grounding", "1.0.0"


def _sq(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s or ""))


def reference_issues(pred, task):
    issues = []
    pages = {(m["material_id"], m["page_index"]) for m in task["materials"]}
    mids = {m["material_id"] for m in task["materials"]}
    seen = set()
    for i, e in enumerate(pred.get("evidence") or []):
        if not isinstance(e, dict):
            issues.append({"index": i, "code": "evidence_not_object"})
            continue
        mid, pg = e.get("material_id"), e.get("page_index")
        if mid not in mids:
            issues.append({"index": i, "code": "material_not_in_unit", "material_id": mid})
        elif type(pg) is not int or (mid, pg) not in pages:
            issues.append({"index": i, "code": "page_mismatch", "material_id": mid, "page_index": pg})
        if "bbox" in e and not bbox_ok(e["bbox"]):
            issues.append({"index": i, "code": "invalid_bbox", "bbox": e["bbox"]})
        if not isinstance(e.get("fact"), str) or not e["fact"].strip():
            issues.append({"index": i, "code": "blank_fact"})
        k = json.dumps(e, sort_keys=True, ensure_ascii=False)
        if k in seen:
            issues.append({"index": i, "code": "duplicate_evidence"})
        seen.add(k)
    if pred.get("execution_status") == "completed" and visual_evidence_required(task, pred.get("applicability")) and not pred.get("evidence"):
        issues.append({"code": "required_visual_evidence_missing"})
    return issues


_OCR = None


def _ocr():
    global _OCR
    if _OCR is None:
        import logging
        from rapidocr import RapidOCR
        logging.getLogger("RapidOCR").setLevel(logging.ERROR)
        _OCR = RapidOCR(params={"Global.log_level": "error"})  # model-load INFO lines would pollute output
    return _OCR


def content_check(e, task, input_dir):
    """Return status: supported | unsupported | not_text_checkable | no_bbox | image_unavailable."""
    if "bbox" not in e:
        return "no_bbox", None
    m = next((m for m in task["materials"] if m["material_id"] == e["material_id"]), None)
    if m is None:
        return "image_unavailable", None
    p = Path(input_dir) / m["relative_path"]
    try:
        import cv2
        import numpy as np
        img = cv2.imdecode(np.frombuffer(p.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    except Exception:
        return "image_unavailable", None
    if img is None:
        return "image_unavailable", None
    h, w = img.shape[:2]
    x1, y1, x2, y2 = e["bbox"]
    pad = 0.006
    crop = img[max(0, int((y1 - pad) * h)):min(h, int((y2 + pad) * h)), max(0, int((x1 - pad) * w)):min(w, int((x2 + pad) * w))]
    if crop.size == 0:
        return "unsupported", ""
    fact = e["fact"]
    textual = bool(re.search(r"[:：]", fact)) or bool(re.fullmatch(r"[\w\-\s\.%/:：→]+", _sq(fact))) and len(_sq(fact)) >= 3
    descriptive = bool(re.search(r"遮挡|不可读|未见|缺少|边界|连接|附签|标签|三角|圆|点|标志|整页|矩阵|单元|作废|实拍|区域", fact))
    graphic = fact.startswith("矩阵单元")  # the cell content is a dot / hatching, not text
    if graphic or (descriptive and not re.search(r"[:：]\S", fact)):
        ink = float((crop.min(axis=2) < 200).mean())
        return ("not_text_checkable", f"ink={ink:.3f}")
    if not textual:
        return "not_text_checkable", None
    res = _ocr()(crop)
    got = "".join(res.txts) if res is not None and res.txts else ""
    a, b = _sq(fact), _sq(got)
    if not b:
        return "unsupported", got
    if a in b or b in a:
        return "supported", got
    ratio = difflib.SequenceMatcher(None, a, b).ratio()
    if ratio < 0.8:
        # reading-order independent fallback (arrows / symbols may be re-ordered by OCR)
        ka = sorted(ch for ch in a if ch.isalnum())
        kb = sorted(ch for ch in b if ch.isalnum())
        ratio = max(ratio, difflib.SequenceMatcher(None, ka, kb).ratio())
    return ("supported" if ratio >= 0.8 else "unsupported"), got


def evaluate(inputs, outputs, references, context):
    tasks = {t["audit_unit_id"]: t for t in inputs}
    input_dir = context.get("input_dir")
    content = bool(input_dir) and context.get("content_check", True)
    diags, ref_ok, units, grounded_units = [], 0, 0, 0
    counts = {"evidence": 0, "reference_valid": 0, "supported": 0, "unsupported": 0, "not_text_checkable": 0, "no_bbox": 0, "image_unavailable": 0}
    for p in outputs:
        if not isinstance(p, dict):
            continue
        t = tasks.get(p.get("audit_unit_id"))
        if t is None:
            diags.append({"audit_unit_id": p.get("audit_unit_id"), "issues": [{"code": "unit_not_in_inputs"}]})
            continue
        units += 1
        iss = reference_issues(p, t)
        bad_idx = {x.get("index") for x in iss}
        ev_status = []
        for i, e in enumerate(p.get("evidence") or []):
            counts["evidence"] += 1
            if i in bad_idx:
                ev_status.append({"index": i, "reference": "invalid"})
                continue
            counts["reference_valid"] += 1
            st, seen = content_check(e, t, input_dir) if content else ("not_checked", None)
            counts[st] = counts.get(st, 0) + 1
            ev_status.append({"index": i, "reference": "valid", "content": st, "ocr": seen})
        refs_valid = not iss
        ref_ok += refs_valid
        textual = [x for x in ev_status if x.get("content") in ("supported", "unsupported")]
        grounded = refs_valid and bool(textual) and all(x["content"] == "supported" for x in textual)
        grounded_units += grounded
        diags.append({"audit_unit_id": p["audit_unit_id"], "reference_issues": iss, "evidence": ev_status,
                      "references_valid": refs_valid, "grounded": grounded})
    checked = counts["supported"] + counts["unsupported"]
    metrics = {"units": units, "reference_valid_unit_rate": ref_ok / units if units else None,
               "evidence_items": counts["evidence"], "reference_valid_items": counts["reference_valid"],
               "text_supported_rate": counts["supported"] / checked if checked else None,
               "grounded_unit_rate": grounded_units / units if units else None, "content_counts": counts}
    return {"plugin_id": PLUGIN_ID, "plugin_version": PLUGIN_VERSION, "input_schema_version": "1.3.1",
            "metrics": metrics, "diagnostics": diags, "errors": [],
            "limitation": "OCR re-read verifies textual facts only; non-text facts are reported as not_text_checkable, not as grounded."}
