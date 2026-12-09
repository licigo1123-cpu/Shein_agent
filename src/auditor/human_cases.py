"""Human-made test cases: a folder people drop images into, plus one CSV row per case.

    ./run.sh cases [--dir human_cases] [--relock] [--artifacts results/artifacts]

Folder layout (see human_cases/README.md):
    images/        uploaded pictures (png/jpg; heic is converted with macOS `sips`)
    cases.csv      one row per case (created with headers on first run), Chinese headers, opens in WPS/Excel/Numbers
    locks.json     written by this tool: fingerprint of every case's expected answer
    out/           written by this tool: tasks.jsonl, pred.jsonl, report.md, report.csv

Blind-test discipline: the first time a case with a filled-in expectation is seen, its expectation,
images and parameters are fingerprinted *before* the engine runs.  If any of them change later the
report flags the case as "期望在看过结果后被修改" until the user explicitly re-locks with --relock.
"""
import csv
import io
import hashlib
import json
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from .io import read_json, write_json

ROOT = Path(__file__).resolve().parents[2]
HEADERS = ["用例编号", "规则", "规则版本", "审核日期", "包装图片", "证明图片", "申报参数", "期望结论", "期望适用性", "备注"]
LABELS = {"通过": "pass", "pass": "pass", "不通过": "reject", "reject": "reject", "存疑": "ambiguous", "ambiguous": "ambiguous"}
APPLIC = {"适用": "applicable", "applicable": "applicable", "不适用": "not_applicable", "not_applicable": "not_applicable",
          "未知": "unknown", "unknown": "unknown"}
ZH = {"pass": "通过", "reject": "不通过", "ambiguous": "存疑",
      "applicable": "适用", "not_applicable": "不适用", "unknown": "未知", None: "—"}
IMG_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
CONVERT_EXT = {".heic", ".heif", ".webp", ".tif", ".tiff", ".bmp", ".gif"}
FACES = {"front", "back", "left", "right", "top", "bottom", "inside", "detail"}
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class CaseError(Exception):
    pass


# --------------------------------------------------------------------------- catalogue
def catalogue(artifacts):
    """rule_id -> {versions:[...], title, meta_keys:[...]} from the built artifacts."""
    art = Path(artifacts)
    out = {}
    for e in read_json(art / "artifact_manifest.json")["entries"]:
        d = out.setdefault(e["rule_id"], {"versions": [], "title": "", "meta_keys": set()})
        d["versions"].append(e["rule_version"])
        spec = read_json(art / e["path"] / "spec.json")
        d["title"] = spec.get("title") or d["title"]
        d["meta_keys"] |= _meta_keys(spec.get("params") or {})
    for d in out.values():
        d["versions"].sort(key=lambda v: [int(x) if x.isdigit() else x for x in v.split(".")])
        d["meta_keys"] = sorted(d["meta_keys"])
    return out


_META_HOLDERS = {"path", "declared", "declared_model", "count_field", "color_field", "mode_field", "size_field",
                 "target_field", "withdrawal", "old", "new"}


def _meta_keys(params):
    keys = set()

    def walk(o, k=None):
        if isinstance(o, dict):
            for kk, v in o.items():
                walk(v, kk)
        elif isinstance(o, list):
            for v in o:
                walk(v, k)
        elif isinstance(o, str) and k in _META_HOLDERS and re.fullmatch(r"[a-z][a-z0-9_.]*", o):
            keys.add(o)
    walk(params)
    return keys


# --------------------------------------------------------------------------- parsing
def _value(s):
    s = s.strip()
    if s.lower() in ("true", "是"):
        return True
    if s.lower() in ("false", "否"):
        return False
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    if re.fullmatch(r"-?\d+\.\d+", s):
        return float(s)
    return s


def parse_params(text):
    """`declared_model=EDU-753; market=Q; scenario.is_practice_box=是` or a JSON object."""
    text = (text or "").strip()
    if not text:
        return {}
    if text.startswith("{"):
        try:
            v = json.loads(text)
        except json.JSONDecodeError as e:
            raise CaseError(f"申报参数不是合法 JSON：{e.msg}")
        if not isinstance(v, dict):
            raise CaseError("申报参数 JSON 必须是对象")
        return v
    out = {}
    for part in re.split(r"[;；\n]", text):
        if not part.strip():
            continue
        if "=" not in part and "＝" not in part:
            raise CaseError(f"申报参数「{part.strip()}」缺少 =，应写成 名称=值")
        k, v = re.split(r"[=＝]", part, maxsplit=1)
        k = k.strip()
        if not re.fullmatch(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*", k):
            raise CaseError(f"参数名「{k}」不合法（应为英文小写，如 declared_model）")
        cur = out
        *head, last = k.split(".")
        for h in head:
            cur = cur.setdefault(h, {})
            if not isinstance(cur, dict):
                raise CaseError(f"参数「{k}」与已有参数冲突")
        cur[last] = _value(v)
    return out


def parse_images(text):
    """`box.jpg; side.png@back` -> [(filename, face)]."""
    out = []
    for part in re.split(r"[;；,，\n]", text or ""):
        part = part.strip()
        if not part:
            continue
        name, face = (part.rsplit("@", 1) + ["front"])[:2] if "@" in part else (part, "front")
        face = face.strip() or "front"
        if face not in FACES:
            raise CaseError(f"图片「{part}」的面「{face}」不认识，可用：{'/'.join(sorted(FACES))}")
        name = name.strip()
        if "/" in name or "\\" in name or name.startswith("."):
            raise CaseError(f"图片名「{name}」只能写 images 文件夹里的文件名，不能带路径")
        out.append((name, face))
    return out


def read_cases(path):
    raw = Path(path).read_bytes()
    text = None
    for enc in ("utf-8-sig", "gb18030"):  # WPS/Excel on Chinese systems may save CSV as GBK
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise CaseError("cases.csv 编码无法识别，请另存为 UTF-8 CSV")
    rows = list(csv.DictReader(io.StringIO(text)))
    missing = [h for h in ("用例编号", "规则", "包装图片") if rows and h not in rows[0]]
    if missing:
        raise CaseError(f"cases.csv 缺少列：{'、'.join(missing)}（请保留模板的表头）")
    return [{k.strip(): (v or "").strip() for k, v in r.items() if k} for r in rows
            if any((v or "").strip() for v in r.values()) and not (r.get("用例编号") or "").startswith("#")]


# --------------------------------------------------------------------------- images
def _sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def resolve_image(images_dir, conv_dir, name):
    src = images_dir / name
    if not src.is_file():
        raise CaseError(f"images 里找不到图片「{name}」")
    ext = src.suffix.lower()
    if ext in IMG_EXT:
        return src, IMG_EXT[ext]
    if ext in CONVERT_EXT:
        dst = conv_dir / (src.stem + "_" + _sha(src)[:8] + ".png")
        if not dst.exists():
            conv_dir.mkdir(parents=True, exist_ok=True)
            if shutil.which("sips"):
                r = subprocess.run(["sips", "-s", "format", "png", str(src), "--out", str(dst)],
                                   capture_output=True, text=True)
                ok = r.returncode == 0 and dst.exists()
            else:
                ok = False
                try:
                    from PIL import Image
                    Image.open(src).convert("RGB").save(dst)
                    ok = True
                except Exception:
                    pass
            if not ok:
                raise CaseError(f"图片「{name}」无法转换为 PNG，请另存为 PNG/JPG")
        return dst, "image/png"
    if ext == ".pdf":
        raise CaseError(f"「{name}」是 PDF：请截图或导出为 PNG/JPG 后再放入 images")
    raise CaseError(f"「{name}」格式不支持（支持 png/jpg，heic/webp 会自动转换）")


# --------------------------------------------------------------------------- build tasks
def build_case(row, cat, images_dir, conv_dir, assets_dir):
    cid = row.get("用例编号", "")
    if not ID_RE.match(cid):
        raise CaseError("用例编号只能用字母、数字、- 和 _（不超过 40 个字符）")
    rid = row.get("规则", "").upper()
    if rid not in cat:
        raise CaseError(f"规则「{row.get('规则')}」不存在（可用规则见 规则参数对照.md）")
    ver = row.get("规则版本") or cat[rid]["versions"][-1]
    if ver not in cat[rid]["versions"]:
        raise CaseError(f"{rid} 没有版本 {ver}（可用：{'、'.join(cat[rid]['versions'])}）")
    date = row.get("审核日期") or datetime.now().strftime("%Y-%m-%d")
    if not DATE_RE.match(date):
        raise CaseError(f"审核日期「{date}」应写成 YYYY-MM-DD")
    meta = parse_params(row.get("申报参数"))
    exp_label = row.get("期望结论", "")
    exp_app = row.get("期望适用性", "")
    if exp_label and exp_label.lower() not in LABELS and exp_label not in LABELS:
        raise CaseError(f"期望结论「{exp_label}」应为 通过/不通过/存疑")
    if exp_app and exp_app.lower() not in APPLIC and exp_app not in APPLIC:
        raise CaseError(f"期望适用性「{exp_app}」应为 适用/不适用/未知")
    pkg = parse_images(row.get("包装图片"))
    cert = parse_images(row.get("证明图片"))
    if not pkg and not cert:
        raise CaseError("至少要填一张包装图片或证明图片")
    materials, ctx, img_hashes = [], {}, []
    for role, items in (("package_photos", pkg), ("certificate_pages", cert)):
        for i, (name, face) in enumerate(items, 1):
            src, media = resolve_image(images_dir, conv_dir, name)
            h = _sha(src)
            img_hashes.append(f"{name}:{h}")
            mid = "m" + hashlib.sha256(f"{cid}|{role}|{name}".encode()).hexdigest()[:16]
            rel = f"assets/{cid}/{mid}{src.suffix.lower()}"
            dst = assets_dir.parent / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            materials.append({"material_id": mid, "role": role, "relative_path": rel, "media_type": media,
                              "page_index": i if role == "certificate_pages" else 1})
            ctx[mid] = {"face_id": face, "source_type": "photo", "is_standard_front_view": face == "front"}
    task = {"audit_unit_id": f"h-{cid}", "sample_id": f"h-{cid}", "rule_id": rid, "rule_version": ver,
            "review_date": date, "metadata": dict(meta, material_context=ctx), "materials": materials}
    expected = None
    if exp_label:
        expected = {"label": LABELS.get(exp_label, LABELS.get(exp_label.lower())),
                    "applicability": APPLIC.get(exp_app, APPLIC.get(exp_app.lower())) if exp_app else None}
    missing_keys = [k for k in cat[rid]["meta_keys"] if _get(meta, k) is None]
    fp = hashlib.sha256(json.dumps({"rule": rid, "version": ver, "date": date, "meta": meta, "images": img_hashes,
                                    "expected": expected}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {"id": cid, "task": task, "expected": expected, "fingerprint": fp, "missing_keys": missing_keys,
            "note": row.get("备注", ""), "title": cat[rid]["title"]}


def _get(d, path):
    cur = d
    for p in path.split("."):
        if not isinstance(cur, dict) or p not in cur:
            return None
        cur = cur[p]
    return cur


# --------------------------------------------------------------------------- locks
def apply_locks(cases, lock_path, relock=False):
    locks = read_json(lock_path) if lock_path.exists() else {}
    now = datetime.now().isoformat(timespec="seconds")
    for c in cases:
        if c["expected"] is None:
            c["lock"] = "observe"
            continue
        prev = locks.get(c["id"])
        if prev is None or relock and prev["fingerprint"] != c["fingerprint"]:
            locks[c["id"]] = {"fingerprint": c["fingerprint"], "locked_at": now,
                              "relocked": prev is not None, "first_locked_at": (prev or {}).get("first_locked_at", now)}
            c["lock"] = "relocked" if prev else "new"
        elif prev["fingerprint"] == c["fingerprint"]:
            c["lock"] = "ok"
        else:
            c["lock"] = "changed"
        c["locked_at"] = locks[c["id"]]["locked_at"]
    write_json(lock_path, locks)
    return locks


# --------------------------------------------------------------------------- main
def run_cases(case_dir, artifacts=None, relock=False, use_cache=True, assist_override=None, progress=print):
    from .infer import run_infer
    d = Path(case_dir).expanduser().resolve()
    artifacts = Path(artifacts or ROOT / "results" / "artifacts").expanduser().resolve()
    csv_path, images_dir, out = d / "cases.csv", d / "images", d / "out"
    if not csv_path.exists():
        images_dir.mkdir(parents=True, exist_ok=True)
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerow(HEADERS)
        write_param_sheet(artifacts, d / "规则参数对照.md")
        raise CaseError(f"已新建 {csv_path} 和 images/：把图片放进 images，在 cases.csv 每个用例填一行后再运行")
    cat = catalogue(artifacts)
    if out.exists():
        shutil.rmtree(out / "assets", ignore_errors=True)
    out.mkdir(parents=True, exist_ok=True)
    cases, problems = [], []
    for n, row in enumerate(read_cases(csv_path), 2):
        try:
            cases.append(build_case(row, cat, images_dir, d / ".converted", out / "assets"))
        except CaseError as e:
            problems.append({"row": n, "id": row.get("用例编号", ""), "error": str(e)})
    ids = [c["id"] for c in cases]
    for dup in {i for i in ids if ids.count(i) > 1}:
        problems.append({"row": None, "id": dup, "error": "用例编号重复"})
        cases = [c for c in cases if c["id"] != dup]
    apply_locks(cases, d / "locks.json", relock=relock)
    tasks = out / "tasks.jsonl"
    tasks.write_text("".join(json.dumps(c["task"], ensure_ascii=False) + "\n" for c in cases), encoding="utf-8")
    pred_path = out / "pred.jsonl"
    preds = {}
    if cases:
        progress(f"运行 {len(cases)} 个用例 …")
        run_infer(tasks, artifacts, pred_path, resume=False, use_cache=use_cache, assist_override=assist_override)
        for line in pred_path.read_text(encoding="utf-8").splitlines():
            p = json.loads(line)
            preds[p["audit_unit_id"]] = p
    rows = []
    for c in cases:
        p = preds.get(c["task"]["audit_unit_id"], {})
        e = c["expected"]
        if e is None:
            verdict = "仅观察"
        elif p.get("execution_status") != "completed":
            verdict = "执行失败"
        else:
            ok = p.get("label") == e["label"] and (e["applicability"] is None or p.get("applicability") == e["applicability"])
            verdict = "一致" if ok else "不一致"
        rows.append({"id": c["id"], "rule": f"{c['task']['rule_id']}@{c['task']['rule_version']}", "title": c["title"],
                     "expected": "—" if e is None else ZH[e["label"]] + (f"/{ZH[e['applicability']]}" if e["applicability"] else ""),
                     "actual": f"{ZH.get(p.get('label'), p.get('label') or '—')}/{ZH.get(p.get('applicability'), '—')}",
                     "verdict": verdict, "reason": p.get("reason", ""), "code": p.get("reason_code", ""),
                     "lock": c["lock"], "missing_keys": c["missing_keys"], "note": c["note"]})
    summary = _summary(rows, problems)
    write_json(out / "report.json", {"generated_at": datetime.now().isoformat(timespec="seconds"),
                                    "artifacts": str(artifacts), "summary": summary, "cases": rows, "problems": problems})
    _write_csv(out / "report.csv", rows)
    (out / "report.md").write_text(_markdown(rows, problems, summary), encoding="utf-8")
    return summary, rows, problems


def _summary(rows, problems):
    scored = [r for r in rows if r["verdict"] in ("一致", "不一致", "执行失败")]
    return {"cases": len(rows), "scored": len(scored), "agree": sum(r["verdict"] == "一致" for r in rows),
            "disagree": sum(r["verdict"] == "不一致" for r in rows), "failed": sum(r["verdict"] == "执行失败" for r in rows),
            "observe_only": sum(r["verdict"] == "仅观察" for r in rows),
            "changed_after_lock": sum(r["lock"] == "changed" for r in rows), "row_errors": len(problems)}


LOCK_ZH = {"new": "本次锁定", "ok": "已锁定", "changed": "⚠ 锁定后被修改", "relocked": "已重新锁定", "observe": "未填期望"}


def _write_csv(path, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["用例编号", "规则", "期望", "系统结论", "对比", "原因", "原因代码", "期望锁定", "未填的申报参数", "备注"])
        for r in rows:
            w.writerow([r["id"], r["rule"], r["expected"], r["actual"], r["verdict"], r["reason"], r["code"],
                        LOCK_ZH[r["lock"]], "、".join(r["missing_keys"]), r["note"]])


def _md(s):
    return str(s).replace("|", "\\|").replace("\n", " ")


def _markdown(rows, problems, s):
    out = ["# 人工用例检测报告", "",
           f"共 {s['cases']} 个用例：一致 {s['agree']}，不一致 {s['disagree']}，执行失败 {s['failed']}，"
           f"仅观察（未填期望）{s['observe_only']}；表格行错误 {s['row_errors']}。", ""]
    if s["changed_after_lock"]:
        out += [f"> ⚠ 有 {s['changed_after_lock']} 个用例的期望、图片或参数在锁定后被修改过，盲测结论不可信；"
                "确认是有意修改后用 `--relock` 重新锁定。", ""]
    out += ["| 用例 | 规则 | 期望 | 系统结论 | 对比 | 原因 | 锁定 | 未填参数 |", "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        out.append("| " + " | ".join(_md(x) for x in (r["id"], r["rule"], r["expected"], r["actual"], r["verdict"],
                                                       r["reason"], LOCK_ZH[r["lock"]], "、".join(r["missing_keys"]) or "")) + " |")
    if problems:
        out += ["", "## 表格行错误（这些行没有运行）", ""]
        out += [f"- 第 {p['row']} 行 {p['id']}：{p['error']}" if p["row"] else f"- {p['id']}：{p['error']}" for p in problems]
    out += ["", "说明：「未填参数」列出该规则会用到、但这一行没有填的申报参数；缺参数时系统通常判存疑或适用性未知。"]
    return "\n".join(out) + "\n"


def write_param_sheet(artifacts, path):
    cat = catalogue(artifacts)
    lines = ["# 规则参数对照（自动生成）", "", "「申报参数」一栏要填的名称。没列出的规则只看图片，不需要参数。", "",
             "| 规则 | 版本 | 标题 | 申报参数 |", "|---|---|---|---|"]
    for rid in sorted(cat):
        c = cat[rid]
        lines.append(f"| {rid} | {'、'.join(c['versions'])} | {_md(c['title'])} | {'、'.join(c['meta_keys']) or '—'} |")
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
