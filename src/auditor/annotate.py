"""annotate: extract the requested text line / matrix cell with status, unit label and bbox.

value  : NFKC'd visible line (with field name when the target asks for it) or the cell state text
status : value | unreadable (value=null) | invalid_value (readable but violates an explicit format)
label  : the audit conclusion of the whole unit under its specified rule (same engine as infer)
"""
import re
from pathlib import Path

from contracts import annotation_errors

from .infer import Artifacts, infer_one
from .io import read_rows, write_json, write_jsonl

FORMAT_CHECKS = {
    "材料编号": lambda v: re.fullmatch(r"QLAB-[0-9]{6}", v) is not None,
    "批次号": lambda v: _date_serial(v),
    "有效起始日": lambda v: _date(v), "有效截止日": lambda v: _date(v), "签发日": lambda v: _date(v),
    "启用日": lambda v: _date(v), "截止日": lambda v: _date(v), "生产日期": lambda v: _date(v),
    "件数": lambda v: re.fullmatch(r"[1-9][0-9]*件", v) is not None,
    "支持地址": lambda v: re.fullmatch(r"https://[^/\s?#:]+\S*", v) is not None,
}


def _date(v):
    import datetime
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", v)
    if not m:
        return False
    try:
        datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        return True
    except ValueError:
        return False


def _date_serial(v):
    import datetime
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})-\d{3}", v)
    if not m:
        return False
    try:
        datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        return True
    except ValueError:
        return False


def _target_key(target, known):
    hits = [k for k in known if k in target]
    if not hits:
        return None
    # prefer the key right after "中的"/"的"
    m = re.search(r"(?:中的|的)([^，。,\s]{1,12}?)(?:完整文本行|文本行|字段|值|行)", target)
    if m and m.group(1) in known:
        return m.group(1)
    return max(hits, key=len)


def _cell_target(target):
    m = re.search(r"(?:组件|行)\s*([A-Za-z0-9_]+).{0,8}?(?:型号|列)\s*([A-Za-z0-9\-]+)", target)
    if m and ("交叉" in target or "单元" in target or "格" in target):
        return m.group(1), m.group(2)
    return None


def annotate_one(target, task, arts, input_dir, label):
    runner, views_mod = arts.runner, arts.views
    vs, _ = runner.load_views(task, input_dir)
    view = next((v for v in vs if v.material_id == target["material_id"] and v.page_index == target["page_index"]), None)
    base = {k: target[k] for k in ("annotation_id", "audit_unit_id", "material_id", "page_index")}
    if view is None:
        raise ValueError("target_material_not_in_unit")
    cell = _cell_target(target["target"])
    if cell is not None:
        from importlib import import_module
        fc = import_module("engine.capabilities.fieldcheck")
        mat = fc._read_matrix(view)
        if mat is None:
            raise ValueError("matrix_not_found")
        T = import_module("engine.text")
        state = mat["cells"].get((cell[0], T.model_key(cell[1])))
        ev = next((e for e in mat["evidence"] if f"{cell[0]}×" in e["fact"] and T.model_key(e["fact"].split("×")[1].split("：")[0]) == T.model_key(cell[1])), None)
        bbox = ev["bbox"] if ev else _cell_bbox(view, mat, cell)
        if state == "unknown":
            return base | {"value": None, "status": "unreadable", "label": label, "bbox": bbox}
        return base | {"value": "有记录" if state == "record" else "无记录", "status": "value", "label": label, "bbox": bbox}
    key = _target_key(target["target"], views_mod.KNOWN_KEYS)
    with_name = not re.search(r"不含字段名|不包含字段名|仅(提取)?值", target["target"])
    fields = [f for f in view.fields if f.key == key] if key else []
    if key is None:
        # fixed phrase target: 提取“xxx”文本行
        m = re.search(r"[“\"「]([^”\"」]+)[”\"」]", target["target"])
        if m:
            from importlib import import_module
            T = import_module("engine.text")
            for t in view.content_texts:
                if T.squash(m.group(1)) in T.squash(t["text"]):
                    return base | {"value": T.nfkc(t["text"]), "status": "value", "label": label, "bbox": _clip(t["bbox"])}
        raise ValueError("target_not_understood")
    if not fields:
        raise ValueError(f"field_not_found:{key}")
    prefer_void = "作废" in target["target"]
    fields.sort(key=lambda f: (f.void != prefer_void, f.bbox[1]))
    f = fields[0]
    if f.status == "unreadable":
        return base | {"value": None, "status": "unreadable", "label": label, "bbox": _clip(f.bbox)}
    value = f.raw if with_name else (f.value or "")
    status = "value"
    chk = FORMAT_CHECKS.get(key)
    if chk is not None and f.value is not None and not chk(f.value):
        status = "invalid_value"
    return base | {"value": value, "status": status, "label": label, "bbox": _clip(f.text_bbox)}


def _cell_bbox(view, mat, cell):
    return [0.0, 0.0, 1.0, 1.0]


def _clip(b):
    b = [round(max(0.0, min(1.0, float(x))), 6) for x in b]
    if not (b[0] < b[2] and b[1] < b[3]):
        return [0.0, 0.0, 1.0, 1.0]
    return b


def run_annotate(input_path, targets_path, build_dir, out_path):
    arts = Artifacts(build_dir)
    input_dir = Path(input_path).resolve().parent
    tasks = {t["audit_unit_id"]: t for t in read_rows(input_path)}
    targets = read_rows(targets_path)
    outs, failures, labels = [], [], {}
    for tg in targets:
        task = tasks.get(tg.get("audit_unit_id"))
        try:
            if task is None:
                raise ValueError("unit_not_in_input")
            if task["audit_unit_id"] not in labels:
                rec, _ = infer_one(task, arts, input_dir)
                if rec["execution_status"] != "completed":
                    raise RuntimeError("audit_failed:" + rec.get("error_code", ""))
                labels[task["audit_unit_id"]] = rec["label"]
            row = annotate_one(tg, task, arts, input_dir, labels[task["audit_unit_id"]])
            errs = annotation_errors(row, tg, task)
            if errs:
                raise ValueError("contract:" + ",".join(errs))
            outs.append(row)
        except Exception as e:  # keep the failure visible; never fabricate unreadable/answers
            failures.append({"annotation_id": tg.get("annotation_id"), "error": f"{type(e).__name__}: {e}"[:300]})
    write_jsonl(out_path, outs)
    write_json(str(out_path) + ".errors.json", failures)
    return outs
