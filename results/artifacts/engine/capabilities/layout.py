"""Layout / carrier / evidence-completeness capabilities, plus the B001 composite."""
import re
from decimal import Decimal

from .. import dates as D
from .. import text as T
from .common import applicability, ev, ev_field, ev_view
from .fieldcheck import cert_validity, coverage_list, require_field

VERSION = "layout-1.0"


def _label_ev(lab, v, fact):
    return ev(v.material_id, v.page_index, fact, lab.bbox)


# ------------------------------------------------------------------ same label

def same_label(ctx, d, p):
    a_key, b_key = p["fields"]
    views = ctx.packages()
    labs = [(v, l) for v in views for l in v.labels if not l.void and (l.get(a_key) or l.get(b_key))]
    both = [(v, l) for v, l in labs if l.get(a_key) and l.get(b_key)]
    if both:
        v, l = both[0]
        evs = [ev_field(f) for f in l.get(a_key) + l.get(b_key)]
        if not l.boundary_clear:
            d.unknown("label_boundary_unclear", "标签边界被遮挡，无法确认两个字段是否位于同一张标签", evs + [_label_ev(l, v, "标签边界被遮挡")])
        else:
            d.ok("same_label", f"“{a_key}”与“{b_key}”位于同一张边界清晰的标签内", evs + [_label_ev(l, v, "同一标签边界")])
        return
    has_a = [(v, l) for v, l in labs if l.get(a_key)]
    has_b = [(v, l) for v, l in labs if l.get(b_key)]
    if has_a and has_b:
        evs = [ev_field(f) for _, l in has_a for f in l.get(a_key)] + [ev_field(f) for _, l in has_b for f in l.get(b_key)]
        if any(not l.boundary_clear for _, l in has_a + has_b):
            d.unknown("label_boundary_unclear", "标签边界不清，无法确认是否同一标签", evs)
        else:
            d.reject("fields_on_separate_labels", f"“{a_key}”与“{b_key}”分别位于两张有独立边界的标签上", evs)
        return
    missing = b_key if has_a else a_key
    present = has_a or has_b
    loose = ctx.fields([a_key, b_key], views)
    if present and all(l.boundary_clear and not l.unknown_lines for _, l in present) and ctx.scope_clear(views):
        d.reject("field_missing_on_label", f"完整标签内明确没有“{missing}”字段", [ev_field(f) for _, l in present for f in l.fields])
    elif present or loose:
        d.unknown("field_region_unclear", f"无法确认“{missing}”是否位于同一标签", [ev_field(f) for f in loose])
    else:
        require_field(ctx, d, [a_key, b_key], views)


# ------------------------------------------------------------------ carriers

def _locate(ctx, key):
    """All non-void occurrences of field ``key`` with their label/carrier."""
    out = []
    for v in ctx.packages():
        for l in v.labels:
            if l.void:
                continue
            for f in l.get(key):
                out.append((v, l, f))
        for f in v.find(key):
            if f.label_id is None:
                out.append((v, None, f))
    return out


def carrier_threshold(ctx, d, p):
    """Field may sit on a connected tag only when declared size < threshold; otherwise on the package."""
    edge = ctx.m(p["size_field"])
    occ = _locate(ctx, p["field"])
    if not occ:
        require_field(ctx, d, p["field"], ctx.packages())
        return
    on_pkg = [(v, l, f) for v, l, f in occ if l is None or l.carrier == "package"]
    on_tag = [(v, l, f) for v, l, f in occ if l is not None and l.carrier == "tag"]
    if on_pkg:
        f = on_pkg[0][2]
        d.ok("on_package", f"“{p['field']}”位于外包装上", [ev_field(f)])
        return
    if edge is None:
        d.unknown("size_unknown", f"{p['size_field']}未申报，不能从照片估计尺寸", [ev_field(f) for _, _, f in on_tag])
        return
    v, l, f = on_tag[0]
    if Decimal(str(edge)) >= Decimal(str(p["threshold"])):
        d.reject("tag_not_allowed", f"包装最长边{edge}mm不小于{p['threshold']}mm，“{p['field']}”应位于外包装而非附签", [ev_field(f), _label_ev(l, v, "附签")])
    elif l.connected is True:
        d.ok("connected_tag_allowed", f"包装最长边{edge}mm小于{p['threshold']}mm，固定附签可承载且连接关系可见", [ev_field(f), _label_ev(l, v, "附签与包装连接")])
    elif l.connected is None:
        d.unknown("tag_connection_unclear", "附签与包装的连接关系不确定", [ev_field(f)])
    else:
        d.reject("tag_not_connected", "仅见脱离载体的附签，未显示与包装的连接关系", [ev_field(f), _label_ev(l, v, "单独附签")])


def tag_connection(ctx, d, p):
    if not applicability(ctx, d, p["applicability"]):
        return
    tags = [(v, l) for v in ctx.views for l in v.labels if l.carrier == "tag" and not l.void]
    if not tags:
        if any(v.connectors for v in ctx.views):
            d.unknown("tag_unclear", "未能辨认附签")
        else:
            d.reject("tag_photo_missing", "未提交显示附签的照片")
        return
    good = [(v, l) for v, l in tags if l.connected is True]
    if good:
        v, l = good[0]
        d.ok("tag_connected", "同一张图同时显示附签、连接件与相连包装", [_label_ev(l, v, "附签通过连接件与包装相连")])
    elif any(l.connected is None for _, l in tags):
        d.unknown("tag_connection_unclear", "连接件被遮挡，无法确认附签与包装相连", [_label_ev(l, v, "连接区域被遮挡") for v, l in tags])
    else:
        d.reject("tag_detached_only", "只提交了脱离载体的附签照片", [_label_ev(l, v, "单独附签，无连接件和载体") for v, l in tags])


def either_carrier(ctx, d, p):
    """Field visible on the package OR on a fixed tag with clear connection; no splicing."""
    occ = _locate(ctx, p["field"])
    pkg = [(v, l, f) for v, l, f in occ if (l is None or l.carrier == "package")]
    tag = [(v, l, f) for v, l, f in occ if l is not None and l.carrier == "tag"]
    if any(f.readable for _, _, f in pkg):
        f = [f for _, _, f in pkg if f.readable][0]
        d.ok("plan_package", f"方案一完整：“{p['field']}”在包装上可见", [ev_field(f)])
        return
    if any(f.readable and l.connected is True for _, l, f in tag):
        v, l, f = [(v, l, f) for v, l, f in tag if f.readable and l.connected is True][0]
        d.ok("plan_tag", f"方案二完整：“{p['field']}”在固定附签上可见且连接关系明确", [ev_field(f), _label_ev(l, v, "附签连接")])
        return
    uncertain = [f for _, _, f in pkg if f.status == "unreadable"] + \
                [f for _, l, f in tag if f.status == "unreadable" and l.connected is not False] + \
                [f for _, l, f in tag if f.readable and l.connected is None]
    if uncertain:
        d.unknown("plan_uncertain", "两种方案均未完整满足，且存在不可确认的部分", [ev_field(f) for f in uncertain])
    elif occ:
        d.reject("no_complete_plan", "两种方案均不完整，不能拼接", [ev_field(f) for _, _, f in occ])
    else:
        views = ctx.packages()
        if ctx.scope_clear(views):
            d.reject("field_missing", f"包装与附签均未见“{p['field']}”")
        else:
            d.unknown("field_region_unclear", f"无法确认“{p['field']}”是否存在")


def undefined_threshold(ctx, d, p):
    """Two-branch carrier rule whose size cut-off is undefined: only branch-independent outcomes are decided."""
    if not applicability(ctx, d, p["applicability"]):
        return
    d.clarify({"type": "undefined_threshold", "term": p["undefined_term"], "detail": "原文未定义“较小”，不借用其他规则阈值"})
    occ = _locate(ctx, p["field"])
    pkg = [(v, l, f) for v, l, f in occ if l is None or l.carrier == "package"]
    tag = [(v, l, f) for v, l, f in occ if l is not None and l.carrier == "tag"]
    if any(f.readable or f.status == "empty" for _, _, f in pkg):
        f = [f for _, _, f in pkg][0]
        d.ok("on_package_both_branches", "型号位于外包装上，无论是否“较小”均满足", [ev_field(f)])
        return
    if any(f.status == "unreadable" for _, _, f in pkg):
        d.unknown("package_unreadable", "外包装上的型号区域不可读，包装路径未知", [ev_field(f) for _, _, f in pkg])
        return
    if tag:
        v, l, f = tag[0]
        d.unknown("undefined_smaller", "型号仅位于附签上，是否允许取决于未定义的“较小”，需澄清", [ev_field(f), _label_ev(l, v, "附签")])
        return
    views = ctx.packages()
    if ctx.scope_clear(views):
        d.reject("model_missing_everywhere", "外包装与附签均未见型号，任一允许位置都不满足",
                 [ev_view(v, "包装与附签均无型号字段") for v in views[:2]])
    else:
        d.unknown("model_region_unclear", "无法确认型号是否存在")


# ------------------------------------------------------------------ evidence completeness

def main_view_bounds(ctx, d, p):
    if not applicability(ctx, d, p["applicability"]):
        return
    fronts = [v for v in ctx.packages() if (v.face_id == "front" or v.is_standard_front_view) and (v.source_type in (None, "photo"))]
    if not fronts:
        d.reject("main_view_missing", "未提交包装主视图实拍图")
        return
    best = None
    for v in fronts:
        st = _frame_sides(v)
        if all(s == "border" for s in st.values()):
            d.ok("main_view_complete", "主视图可见包装主面四个边界", [ev_view(v, "主面四边完整可见", _frame_bbox(v))])
            return
        best = (v, st) if best is None else best
    v, st = best
    cropped = [k for k, s in st.items() if s == "cropped"]
    occl = [k for k, s in st.items() if s == "occluded"]
    if cropped:
        d.reject("boundary_cropped", "主视图明确裁去边界：" + "、".join(cropped), [ev_view(v, "包装主面边界被裁切", _frame_bbox(v))])
    else:
        d.unknown("boundary_occluded", "遮挡导致不能确认主面边界：" + "、".join(occl or ["未知"]), [ev_view(v, "主面边界被遮挡", _frame_bbox(v))])


def _frame_bbox(v):
    fr = v.scene.get("frames") or []
    if fr:
        return max(fr, key=lambda f: (f["bbox"][2] - f["bbox"][0]) * (f["bbox"][3] - f["bbox"][1]))["bbox"]
    return None


def _frame_sides(v):
    """Status of the package main-face outline: border | cropped (touches image edge) | occluded."""
    b = _frame_bbox(v)
    pk = [r for r in v.scene["rects"] if v.containers.get(r["id"], "").startswith(("外包装", "包装", "练习盒", "展示面"))]
    if pk:
        b = max(pk, key=lambda r: (r["bbox"][2] - r["bbox"][0]) * (r["bbox"][3] - r["bbox"][1]))["bbox"]
    if b is None:
        return {"top": "cropped", "bottom": "cropped", "left": "cropped", "right": "cropped"}
    res = {}
    eps = 0.004
    for side, val, edge in (("left", b[0], 0.0), ("top", b[1], 0.0), ("right", b[2], 1.0), ("bottom", b[3], 1.0)):
        if abs(val - edge) <= eps:
            res[side] = "cropped"
        else:
            res[side] = "border"
    for o in v.occluders:
        ob = o["bbox"]
        for side in ("left", "top", "right", "bottom"):
            if res[side] != "border":
                continue
            if side == "left" and ob[0] <= b[0] <= ob[2] and ob[1] < b[3] and ob[3] > b[1]:
                res[side] = "occluded"
            if side == "right" and ob[0] <= b[2] <= ob[2] and ob[1] < b[3] and ob[3] > b[1]:
                res[side] = "occluded"
            if side == "top" and ob[1] <= b[1] <= ob[3] and ob[0] < b[2] and ob[2] > b[0]:
                res[side] = "occluded"
            if side == "bottom" and ob[1] <= b[3] <= ob[3] and ob[0] < b[2] and ob[2] > b[0]:
                res[side] = "occluded"
    return res


FACE_NAMES = {"正面": "front", "背面": "back", "左侧面": "left", "右侧面": "right", "侧面": "side", "顶面": "top", "底面": "bottom",
              "开启面": "opening"}


def face_coverage(ctx, d, p):
    req = ctx.m(p["required"])
    if not isinstance(req, list) or not req:
        d.unknown("required_faces_missing", "任务未提供required_faces，无法确定检查面")
        return
    covered, unknown_ids = {}, []
    for v in ctx.views:
        if v.kind == "certificate":
            continue
        if v.source_type not in (None, "photo"):
            continue
        fids = []
        if isinstance(v.face_id, str):
            fids += [x.strip() for x in re.split(r"[+,，、/|]", v.face_id) if x.strip()]
        hf = v.header_face or ""
        for name, fid in FACE_NAMES.items():
            if name in hf:
                fids.append(fid)
        if not fids:
            unknown_ids.append(v)
        for fid in fids:
            covered.setdefault(fid, v)
    missing = [f for f in req if f not in covered]
    evs = [ev_view(v, f"检查面{fid}实拍图") for fid, v in covered.items() if fid in req]
    if missing and not unknown_ids:
        d.reject("face_missing", "明确缺少检查面：" + "、".join(missing), evs)
    elif missing:
        d.unknown("face_identity_unclear", "部分图片检查面身份无法确认", evs)
    else:
        d.ok("faces_covered", "全部规定检查面均有实拍图", evs)


def page_coverage(ctx, d, p):
    n = ctx.m(p["count_field"])
    if n is None:
        d.not_applicable("任务未给出证明文件总页数N，本条不施加约束。")
        return
    certs = ctx.certs()
    pages, unreadable, evs = {}, [], []
    for v in certs:
        found = None
        for t in v.content_texts + [t for t in v.scene["texts"] if t["role"] != "content"]:
            m = re.search(r"第\s*(\d+)\s*页|Page\s*(\d+)|(\d+)\s*/\s*\d+\s*页", T.nfkc(t["text"]), re.I)
            if m:
                found = int(next(g for g in m.groups() if g))
                pages.setdefault(found, v)
                evs.append(ev(v.material_id, v.page_index, T.nfkc(t["text"]), t["bbox"]))
                break
        if found is None:
            unreadable.append(v)
    over = [k for k in pages if k < 1 or k > n]
    missing = [k for k in range(1, int(n) + 1) if k not in pages]
    if over:
        d.reject("page_out_of_range", f"页码超出1至{n}范围：{over}", evs)
    elif missing and not unreadable:
        d.reject("page_missing", "明确缺页：" + "、".join(map(str, missing)), evs)
    elif missing or unreadable:
        d.unknown("page_number_unreadable", "存在页码不可读的页面", evs + [ev_view(v, "页码不可读") for v in unreadable])
    else:
        d.ok("pages_complete", f"第1至{n}页齐全且页码可核对", evs)


def occlusion_supplement(ctx, d, p):
    target = ctx.m(p["target_field"]) or p.get("default_target")
    if target is None:
        d.unknown("target_field_missing", "任务未指定待核验字段")
        return
    views = ctx.packages()
    occluded_in, readable_in = [], []
    for v in views:
        for l in v.labels:
            fs = l.get(target)
            if not fs:
                continue
            anchors = {f.key: T.nfkc(f.value) for f in l.fields if f.key != target and f.readable}
            anchor_unknown = [f.key for f in l.fields if f.key != target and not f.readable]
            item = (v, l, fs[0], anchors, anchor_unknown)
            (readable_in if fs[0].readable else occluded_in).append(item)
    if not occluded_in:
        if readable_in:
            v, l, f, _, _ = readable_in[0]
            d.ok("target_not_occluded", f"主视图中“{target}”未被遮挡", [ev_field(f)])
        else:
            require_field(ctx, d, target, views)
        return
    best = None
    for v, l, f, anchors, _ in occluded_in:
        for v2, l2, f2, a2, unk2 in readable_in:
            common = set(anchors) & set(a2)
            if common and all(anchors[k] == a2[k] for k in common):
                best = ("ok", f, f2, [k for k in common])
                break
            if common and any(anchors[k] != a2[k] for k in common):
                best = best or ("mismatch", f, f2, [k for k in common])
            elif not common:
                best = best if best and best[0] == "ok" else ("unknown", f, f2, [])
        if best and best[0] == "ok":
            break
    f0 = occluded_in[0][2]
    if best is None:
        if len(occluded_in) > 1:
            same = all(set(a) & set(occluded_in[0][3]) and all(a[k] == occluded_in[0][3][k] for k in set(a) & set(occluded_in[0][3])) for _, _, _, a, _ in occluded_in[1:])
            if same:
                d.reject("all_views_occluded", "同一字段的全部视图均被遮挡，没有合格补图", [ev_field(x[2]) for x in occluded_in])
                return
            d.unknown("supplement_identity_unclear", "补图身份无法确认", [ev_field(x[2]) for x in occluded_in])
            return
        d.reject("no_supplement", f"“{target}”被遮挡且未提供补充视图", [ev_field(f0)])
    elif best[0] == "ok":
        d.ok("supplement_same_field", f"补充视图以相同{'、'.join(best[3])}确认同一字段，“{target}”无遮挡可读", [ev_field(f0), ev_field(best[2])])
    elif best[0] == "mismatch":
        d.reject("supplement_other_label", f"补图的{'、'.join(best[3])}与主视图不同，属于其他标签，不能补同一目标", [ev_field(f0), ev_field(best[2])])
    else:
        d.unknown("supplement_identity_unclear", "补图缺少可读的业务锚点，无法确认是否同一字段", [ev_field(f0), ev_field(best[2])])


def source_type(ctx, d, p):
    types = [v.source_type for v in ctx.views]
    photos = [v for v in ctx.views if v.source_type == "photo"]
    if photos:
        fs = ctx.fields(p["fields"], photos)
        evs = [ev_field(f) for f in fs] or [ev_view(v, "实拍图材料") for v in photos[:1]]
        d.ok("photo_evidence", "可变信息由实拍图提供", evs)
        return
    if any(t in (None, "unknown") for t in types):
        d.unknown("source_unknown", "材料来源类型未知")
        return
    d.reject("design_only", "材料仅包含设计稿或渲染图，不能作为批次号/序列号证据")


def label_on_face(ctx, d, p):
    fronts = [v for v in ctx.packages() if v.face_id == p["face"] or (v.face_id is None and (v.header_face or "") == "正面")]
    others = [v for v in ctx.packages() if v not in fronts]
    if not fronts:
        d.unknown("front_view_missing", "未提交正面视图，证据不足")
        return
    f_front = ctx.fields(p["fields"], fronts)
    if f_front:
        d.ok("on_front", "主型号标签位于包装正面", [ev_field(f) for f in f_front])
        return
    f_other = ctx.fields(p["fields"], others)
    if f_other:
        d.reject("not_on_front", "主型号标签仅出现在背面或侧面", [ev_field(f) for f in f_other])
    elif ctx.scope_clear(fronts):
        d.reject("missing_on_front", "正面完整可见但未见主型号标签", [ev_view(v, "正面未见主型号标签") for v in fronts])
    else:
        d.unknown("front_unclear", "正面存在遮挡，无法确认主型号标签")


def mark_on_body(ctx, d, p):
    occ = []
    for v in ctx.views:
        for f in v.find_any(p["fields"]):
            carrier = None
            lab = next((l for l in v.labels if l.id == f.label_id), None)
            cont = None
            for rid, name in v.containers.items():
                r = next(r for r in v.scene["rects"] if r["id"] == rid)
                b = r["bbox"]
                cx, cy = (f.bbox[0] + f.bbox[2]) / 2, (f.bbox[1] + f.bbox[3]) / 2
                if b[0] <= cx <= b[2] and b[1] <= cy <= b[3]:
                    cont = name
            if cont and ("本体" in cont or cont == "商品"):
                carrier = "body"
            elif cont and ("说明" in cont):
                carrier = "paper"
            elif cont and "包装" in cont:
                carrier = "package"
            elif lab is not None and lab.carrier == "tag" and lab.connected:
                carrier = "body_fixed" if v.kind == "product" else "tag"
            elif v.kind == "product":
                carrier = "body"
            elif v.kind == "instruction":
                carrier = "paper"
            else:
                carrier = "package"
            occ.append((v, f, carrier))
    if not occ:
        views = list(ctx.views)
        if ctx.scope_clear(views):
            d.reject("serial_missing", "未见序列号标记")
        else:
            d.unknown("serial_unclear", "无法确认序列号标记是否存在")
        return
    body = [(v, f) for v, f, c in occ if c in ("body", "body_fixed")]
    if body:
        d.ok("on_body", "序列号直接标记或固定在商品本体上", [ev_field(f) for _, f in body])
    else:
        d.reject("not_on_body", "序列号仅出现在外包装或可取下的说明纸上", [ev_field(f) for _, f, _ in occ])


def cut_line(ctx, d, p):
    cuts = ctx.m(p["cuts"]) or []
    views = ctx.packages()
    labs = [(v, l) for v in views for l in v.labels if not l.void and l.get(p["fields"][0]) and l.get(p["fields"][1])]
    if not labs:
        d.not_applicable("未见同时承载型号和材料编号的标签，本条不施加约束。")
        return
    if not cuts:
        d.ok("no_cut_line", "任务未标明开封切线", [ev_field(f) for v, l in labs for f in l.fields if f.key in p["fields"]])
        return
    hits = []
    for v, l in labs:
        for c in cuts:
            if c.get("material_id") != v.material_id:
                continue
            (x1, y1), (x2, y2) = c.get("p1") or c.get("start") or c.get("points", [[0, 0], [0, 0]])[0], c.get("p2") or c.get("end") or c.get("points", [[0, 0], [0, 0]])[1]
            for f in l.fields:
                if f.key in p["fields"] and _seg_hits_box((x1, y1), (x2, y2), f.bbox):
                    hits.append(f)
    evs = [ev_field(f) for v, l in labs for f in l.fields if f.key in p["fields"]]
    if hits:
        d.reject("cut_crosses_field", "开封切线穿过字段：" + "、".join(sorted({f.key for f in hits})), [ev_field(f) for f in hits])
    else:
        d.ok("cut_clear", "开封切线未穿过型号和材料编号字段", evs)


def _seg_hits_box(p1, p2, b):
    (x1, y1), (x2, y2) = p1, p2
    for i in range(201):
        t = i / 200
        x, y = x1 + (x2 - x1) * t, y1 + (y2 - y1) * t
        if b[0] <= x <= b[2] and b[1] <= y <= b[3]:
            return True
    return False


def _practice_mark(v, p):
    cand = []
    for t in v.content_texts:
        if re.search(p.get("mark_text", "练习标志"), T.nfkc(t["text"])):
            cand.append(("text", t["bbox"]))
    marks = [m for m in v.marks if m["shape"] not in ("open",) and (m["bbox"][2] - m["bbox"][0]) > 0.01]
    if not cand and marks:
        cand.append(("mark", max(marks, key=lambda m: (m["bbox"][2] - m["bbox"][0]) * (m["bbox"][3] - m["bbox"][1]))["bbox"]))
    elif cand and marks:
        # a mark shape nearest to the caption text
        tb = cand[0][1]
        near = min(marks, key=lambda m: abs((m["bbox"][1] + m["bbox"][3]) / 2 - (tb[1] + tb[3]) / 2) + abs((m["bbox"][0] + m["bbox"][2]) / 2 - (tb[0] + tb[2]) / 2))
        cand.insert(0, ("mark", near["bbox"]))
    return cand[0][1] if cand else None


def mark_upper_half(ctx, d, p):
    std = [v for v in ctx.packages() if v.is_standard_front_view is True]
    if not std:
        d.unknown("not_standard_view", "无标准正视图，不足以判定位置比例")
        return
    v = std[0]
    mb = _practice_mark(v, p)
    if mb is None:
        if ctx.scope_clear([v]):
            d.reject("mark_missing", "标准正视图中未见练习标志", [ev_view(v, "未见练习标志")])
        else:
            d.unknown("mark_unclear", "无法确认练习标志")
        return
    face = _display_face(v)
    cy = (mb[1] + mb[3]) / 2
    mid = (face[1] + face[3]) / 2
    tol = 1.5 / v.scene["h"]
    evs = [ev_view(v, "练习标志", mb)]
    if cy <= mid + tol:
        d.ok("upper_half", "练习标志中心位于展示面上半区（含中线）", evs)
    else:
        d.reject("lower_half", "练习标志中心位于展示面下半区", evs)


def _display_face(v):
    pk = [r for r in v.scene["rects"] if v.containers.get(r["id"], "").startswith(("外包装", "包装", "展示面", "练习盒"))]
    if pk:
        return max(pk, key=lambda r: (r["bbox"][2] - r["bbox"][0]) * (r["bbox"][3] - r["bbox"][1]))["bbox"]
    return _frame_bbox(v) or [0.0, 0.0, 1.0, 1.0]


def relative_height(ctx, d, p):
    std = [v for v in ctx.packages() if v.is_standard_front_view is True]
    if not std:
        d.unknown("not_standard_view", "无标准正视图，透视影响测量")
        return
    v = std[0]
    mb = _practice_mark(v, p)
    mf = [f for f in v.find_any(p["text_fields"]) if f.readable]
    if mb is None or not mf:
        d.unknown("measure_unavailable", "缺少练习标志或型号文字，无法测量", [ev_field(f) for f in mf])
        return
    if any(o for o in v.occluders if o["bbox"][1] < mb[3] and o["bbox"][3] > mb[1] and o["bbox"][0] < mb[2] and o["bbox"][2] > mb[0]):
        d.unknown("mark_occluded", "遮挡影响标志高度测量", [ev_view(v, "练习标志被遮挡", mb)])
        return
    char_h = (mf[0].text_bbox[3] - mf[0].text_bbox[1]) * p.get("ocr_box_to_glyph", 0.72)
    mark_h = mb[3] - mb[1]
    ratio = mark_h / char_h if char_h else 0
    evs = [ev_view(v, f"练习标志高度约为型号字符高度的{ratio:.2f}倍", mb), ev_field(mf[0])]
    if ratio >= float(p["ratio"]) - 0.03:
        d.ok("height_ok", f"标志高度≥型号字符高度的{p['ratio']}倍", evs)
    else:
        d.reject("height_low", f"标志高度小于型号字符高度的{p['ratio']}倍", evs)


# ------------------------------------------------------------------ composite rule (B001)

def package_cert_composite(ctx, d, p):
    """Model + material-number label, carrier threshold, linked certificate, validity, conflicts."""
    if not applicability(ctx, d, p["applicability"]):
        return
    mk, ck = p["model_field"], p["code_field"]
    pk_views = ctx.packages()
    cert_views = ctx.certs()
    declared = ctx.m(p["declared_model"])
    edge = ctx.m(p["size_field"])
    thr = Decimal(str(p["threshold_mm"]))
    # --- item 5/6: conflicts first ---------------------------------------------------
    labels = [(v, l) for v in pk_views for l in v.labels if not l.void and (l.get(mk) or l.get(ck))]
    codes = {}
    for v, l in labels:
        for f in l.get(ck):
            if f.readable:
                codes.setdefault(T.nfkc(f.value), []).append(f)
    if len(codes) > 1:
        d.conflict("package_label_conflict", "同一包装多份未作废标签的材料编号不同：" + "、".join(codes),
                   [ev_field(fs[0]) for fs in codes.values()])
    docs = []
    for v in cert_views:
        if getattr(v, "page_void", False):
            continue
        groups = [l for l in v.labels if not l.void and l.fields] or []
        if not groups and not any(l.void for l in v.labels):
            groups = [None]
        for l in groups:
            fs = l.fields if l is not None else [f for f in v.fields if not f.void]
            docs.append((v, l, fs))
    by_code = {}
    for v, l, fs in docs:
        c = [f for f in fs if f.key == ck and f.readable]
        s = [f for f in fs if f.key == p["start_field"] and f.readable]
        e = [f for f in fs if f.key == p["end_field"] and f.readable]
        if c and s and e:
            by_code.setdefault(T.nfkc(c[0].value), set()).add((T.nfkc(s[0].value), T.nfkc(e[0].value)))
    for c, periods in by_code.items():
        if len(periods) > 1:
            d.conflict("certificate_period_conflict", f"两份未作废的同号证明文件（{c}）有效期不同", [])
    if d.conflicts:
        return
    # --- item 1/2: label fields, same label, carrier --------------------------------
    if not pk_views:
        d.reject("package_photo_missing", "未提交包装实拍图")
    both = [(v, l) for v, l in labels if l.get(mk) and l.get(ck)]
    pkg_code = None
    if not both:
        has_m = [(v, l) for v, l in labels if l.get(mk)]
        has_c = [(v, l) for v, l in labels if l.get(ck)]
        if has_m and has_c:
            if all(l.boundary_clear for _, l in has_m + has_c):
                d.reject("fields_on_separate_labels", "型号与材料编号不在同一张标签上",
                         [ev_field(f) for _, l in has_m for f in l.get(mk)] + [ev_field(f) for _, l in has_c for f in l.get(ck)])
            else:
                d.unknown("label_boundary_unclear", "标签边界不清，无法确认是否同一标签")
        else:
            miss = mk if not has_m else ck
            present = has_m or has_c
            if pk_views and ctx.scope_clear(pk_views):
                d.reject("field_missing", f"完整清晰的包装标签中缺少“{miss}”字段",
                         [ev_field(f) for _, l in present for f in l.fields] or [ev_view(v, f"包装未见{miss}字段") for v in pk_views[:1]])
            elif pk_views:
                d.unknown("field_region_unclear", f"无法确认“{miss}”字段是否存在", [ev_field(f) for _, l in present for f in l.fields])
        for _, l in has_c:
            for f in l.get(ck):
                if f.readable:
                    pkg_code = T.nfkc(f.value)
    else:
        # prefer a label on the package itself
        both.sort(key=lambda vl: 0 if vl[1].carrier == "package" else 1)
        v, l = both[0]
        fm, fc = l.get(mk)[0], l.get(ck)[0]
        if not l.boundary_clear:
            d.unknown("label_boundary_unclear", "标签边界被遮挡", [ev_field(fm), ev_field(fc)])
        # model
        if fm.readable:
            if declared is None:
                d.unknown("declared_model_missing", "未申报型号")
            elif T.model_equal(fm.value, declared):
                d.ok("model_match", f"标签型号“{fm.value}”与申报型号{declared}一致", [ev_field(fm)])
            else:
                d.reject("model_mismatch", f"标签型号“{fm.value}”与申报型号{declared}不一致", [ev_field(fm)])
        elif fm.status == "unreadable":
            d.unknown("model_unreadable", "包装型号区域不可读，不能用申报型号补全", [ev_field(fm)])
        else:
            d.reject("model_empty", "型号字段为空", [ev_field(fm)])
        # code format
        if fc.readable:
            code = T.nfkc(fc.value)
            pkg_code = code
            if re.fullmatch(p["code_regex"], code):
                d.ok("code_format_ok", f"材料编号“{code}”格式正确", [ev_field(fc)])
            else:
                d.reject("code_format_invalid", f"材料编号“{code}”不符合QLAB-加6位数字格式", [ev_field(fc)])
        elif fc.status == "unreadable":
            d.unknown("code_unreadable", "材料编号不可读", [ev_field(fc)])
        else:
            d.reject("code_empty", "材料编号字段为空", [ev_field(fc)])
        # carrier
        if l.carrier == "tag":
            if edge is None:
                d.unknown("package_size_unknown", "包装最长边未申报，无法判断附签是否允许", [ev_field(fm)])
            elif Decimal(str(edge)) >= thr:
                d.reject("tag_not_allowed", f"包装最长边{edge}mm不小于{p['threshold_mm']}mm，标签应在外包装上", [ev_field(fm), _label_ev(l, v, "附签")])
            elif l.connected is True:
                d.ok("tag_allowed", f"包装最长边{edge}mm小于{p['threshold_mm']}mm，附签与包装连接关系可见", [_label_ev(l, v, "附签与包装连接")])
            elif l.connected is None:
                d.unknown("tag_connection_unclear", "附签与包装连接关系不确定", [_label_ev(l, v, "连接关系不确定")])
            else:
                d.reject("tag_not_connected", "仅凭单独附签照片不能确认符合", [_label_ev(l, v, "单独附签")])
        else:
            d.ok("on_package", "标签位于外包装上", [_label_ev(l, v, "外包装标签")])
    # --- item 3/4: certificate -------------------------------------------------------
    if not docs:
        d.reject("certificate_missing", "未提交有效（未作废）的关联证明文件")
        return
    chosen = None
    if pkg_code is not None:
        for v, l, fs in docs:
            c = [f for f in fs if f.key == ck and f.readable]
            if c and T.nfkc(c[0].value) == pkg_code:
                chosen = (v, l, fs)
                break
    chosen = chosen or docs[0]
    v, l, fs = chosen
    fields = {k: [f for f in fs if f.key == k] for k in (ck, p["coverage_field"], p["start_field"], p["end_field"])}
    clear = (l is None or (l.boundary_clear and not l.unknown_lines))
    for k, lst in fields.items():
        if not lst:
            if clear:
                d.reject("certificate_field_missing", f"证明文件缺少“{k}”字段", [ev_view(v, f"证明文件未见{k}字段")])
            else:
                d.unknown("certificate_region_unclear", f"证明文件区域不完整，无法确认“{k}”", [ev_view(v, "证明文件区域不完整")])
        elif not lst[0].readable:
            if lst[0].status == "unreadable":
                d.unknown("certificate_field_unreadable", f"证明文件“{k}”不可读", [ev_field(lst[0])])
            else:
                d.reject("certificate_field_empty", f"证明文件“{k}”为空", [ev_field(lst[0])])
    fc = [f for f in fields[ck] if f.readable]
    if fc and pkg_code is not None:
        if T.nfkc(fc[0].value) == pkg_code:
            d.ok("code_cross_match", "证明文件材料编号与包装标签一致", [ev_field(fc[0])])
        else:
            d.reject("code_cross_mismatch", f"证明文件材料编号“{fc[0].value}”与包装“{pkg_code}”不一致", [ev_field(fc[0])])
    cov = [f for f in fields[p["coverage_field"]] if f.readable]
    if cov and declared is not None:
        items = T.split_list(cov[0].value)
        if any(not T.is_wildcard_model(x) and T.model_equal(x, declared) for x in items):
            d.ok("coverage_ok", f"覆盖型号包含申报型号{declared}", [ev_field(cov[0])])
        else:
            d.reject("coverage_missing", f"覆盖型号“{cov[0].value}”未完整列出申报型号{declared}", [ev_field(cov[0])])
    s = [f for f in fields[p["start_field"]] if f.readable]
    e = [f for f in fields[p["end_field"]] if f.readable]
    if s and e:
        ds, de, rv = D.parse(s[0].value), D.parse(e[0].value), D.parse(ctx.review_date)
        evs = [ev_field(s[0]), ev_field(e[0])]
        if not ds.valid or not de.valid:
            d.reject("validity_date_invalid", "有效期日期非法：" + "、".join(x.raw for x in (ds, de) if not x.valid), evs)
        elif ds.date > de.date:
            d.reject("validity_order_invalid", "有效起始日晚于有效截止日", evs)
        elif not rv.valid:
            d.unknown("review_date_invalid", "审核基准日期缺失或非法")
        elif not D.in_closed(rv.date, ds.date, de.date):
            d.reject("outside_validity", f"审核基准日期{ctx.review_date}不在有效期内", evs)
        else:
            d.ok("within_validity", f"审核基准日期{ctx.review_date}位于有效期闭区间内", evs)
