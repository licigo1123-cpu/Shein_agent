"""Graphic-mark capabilities: hollow circle, triangle-with-dot, pair order, colour dot, star count, clause conflict."""
from .. import text as T
from .common import applicability, ev, ev_view

VERSION = "marks-1.0"


def _views(ctx):
    fr = [v for v in ctx.packages() if v.face_id == "front" or v.is_standard_front_view or (v.face_id is None and (v.header_face or "").startswith("正"))]
    return fr or ctx.packages()


def _inside(inner, outer):
    cx, cy = (inner[0] + inner[2]) / 2, (inner[1] + inner[3]) / 2
    return outer[0] <= cx <= outer[2] and outer[1] <= cy <= outer[3]


def _occluded_area(v):
    return [o for o in v.occluders]


def _mev(v, m, fact):
    return ev(v.material_id, v.page_index, fact, m["bbox"])


def hollow_circle(ctx, d, p):
    if p.get("applicability") and not applicability(ctx, d, p["applicability"]):
        return
    for v in _views(ctx):
        circles = [m for m in v.marks if m["shape"] in ("circle", "dot")]
        hollow = [m for m in circles if not m["filled"] and m["closed"]]
        for m in hollow:
            texts = [t for t in v.content_texts if _inside(t["bbox"], m["bbox"])]
            if texts:
                d.reject("text_inside_circle", "圆标内有文字", [_mev(v, m, "空心圆内出现文字：" + T.nfkc(texts[0]["text"]))])
            else:
                d.ok("hollow_circle", "包装展示闭合空心圆且圆内无文字", [_mev(v, m, "闭合空心圆")])
            return
        filled = [m for m in circles if m["filled"] and (m["bbox"][2] - m["bbox"][0]) > 0.02]
        arcs = [m for m in v.marks if m["shape"] == "arc"]
        if filled:
            d.reject("solid_circle", "圆标为实心圆", [_mev(v, filled[0], "实心圆")])
            return
        if arcs:
            if any(_touch(a["bbox"], o["bbox"]) for a in arcs for o in v.occluders):
                d.unknown("circle_occluded", "圆标被遮挡，无法确认是否闭合", [_mev(v, arcs[0], "圆弧被遮挡")])
            else:
                d.reject("open_arc", "圆标为明显未闭合圆弧", [_mev(v, arcs[0], "未闭合圆弧")])
            return
        if v.occluders and not ctx.scope_clear([v]):
            d.unknown("circle_occluded", "标志区域被遮挡，无法确认", [ev_view(v, "标志区域被遮挡", v.occluders[0]["bbox"])])
            return
    d.reject("circle_missing", "未见空心圆标", [ev_view(v, "未见圆标") for v in _views(ctx)[:1]])


def _touch(a, b, pad=0.01):
    return a[0] - pad < b[2] and a[2] + pad > b[0] and a[1] - pad < b[3] and a[3] + pad > b[1]


def triangle_dot(ctx, d, p):
    if p.get("applicability") and not applicability(ctx, d, p["applicability"]):
        return
    for v in _views(ctx):
        tris = [m for m in v.marks if m["shape"] == "triangle"]
        if not tris:
            continue
        t = max(tris, key=lambda m: (m["bbox"][2] - m["bbox"][0]))
        if not t["closed"]:
            d.reject("triangle_open", "三角形边框未闭合", [_mev(v, t, "三角形边框未闭合")])
            return
        dots = [m for m in v.marks if m["filled"] and m["shape"] in ("dot", "circle", "blob") and m is not t and (m["bbox"][2] - m["bbox"][0]) < 0.06]
        inside = [m for m in dots if _in_triangle(m, t)]
        outside = [m for m in dots if not _in_triangle(m, t) and _near(m, t)]
        evs = [_mev(v, t, "闭合三角形边框")] + [_mev(v, m, "框内实心点") for m in inside] + [_mev(v, m, "框外实心点") for m in outside]
        if any(_touch(o["bbox"], t["bbox"]) for o in v.occluders):
            d.unknown("mark_occluded", "三角点标被遮挡", evs)
        elif len(inside) == 1 and not outside:
            d.ok("triangle_dot_ok", "闭合三角形内恰有一个实心点", evs)
        elif not inside and outside:
            d.reject("dot_outside", "实心点位于三角形框外", evs)
        elif not inside:
            d.reject("dot_missing", "三角形内缺少实心点", evs)
        else:
            d.reject("dot_count", f"三角形内有{len(inside)}个点" if len(inside) != 1 else "框外另有点", evs)
        return
    d.reject("triangle_missing", "未见三角形边框", [ev_view(v, "未见三角点标") for v in _views(ctx)[:1]])


def _in_triangle(m, t):
    # approximate: dot centre inside the triangle's bbox and below the apex lines
    cx, cy = (m["bbox"][0] + m["bbox"][2]) / 2, (m["bbox"][1] + m["bbox"][3]) / 2
    x1, y1, x2, y2 = t["bbox"]
    if not (x1 < cx < x2 and y1 < cy < y2):
        return False
    apex_x = (x1 + x2) / 2
    half = (x2 - x1) / 2 * (cy - y1) / max(1e-6, (y2 - y1))
    return apex_x - half <= cx <= apex_x + half


def _near(m, t):
    x1, y1, x2, y2 = t["bbox"]
    w = x2 - x1
    return x1 - w <= m["bbox"][0] <= x2 + w and y1 - w <= m["bbox"][1] <= y2 + w


def pair_order(ctx, d, p):
    for v in _views(ctx):
        circ = [m for m in v.marks if m["shape"] in ("circle", "dot") and (m["bbox"][2] - m["bbox"][0]) > 0.02]
        sq = [m for m in v.marks if m["shape"] == "square"]
        if not circ or not sq:
            if v.occluders and not ctx.scope_clear([v]):
                d.unknown("mark_occluded", "标志区域被遮挡", [ev_view(v, "遮挡区域", v.occluders[0]["bbox"])])
            else:
                d.reject("pair_missing", "正视图未同时出现圆标和方标", [ev_view(v, "缺少圆标或方标")])
            return
        c, s = circ[0], sq[0]
        ccx = (c["bbox"][0] + c["bbox"][2]) / 2
        scx = (s["bbox"][0] + s["bbox"][2]) / 2
        evs = [_mev(v, c, "圆标"), _mev(v, s, "方标")]
        if ccx < scx - 2.0 / v.scene["w"]:
            d.ok("circle_left", "圆标中心位于方标中心左侧", evs)
        elif abs(ccx - scx) <= 2.0 / v.scene["w"]:
            d.reject("same_x", "圆标与方标横坐标相同（上下排列）", evs)
        else:
            d.reject("circle_right", "圆标中心位于方标右侧", evs)
        return
    d.reject("front_missing", "未提交正视图")


COLOR_WORDS = {"蓝": "blue", "黄": "yellow", "红": "red", "绿": "green"}


def color_dot(ctx, d, p):
    declared = ctx.m(p["declared"]) or ctx.m("declared_color_name")
    if declared is None:
        d.applicability_unknown([p["declared"]], "未声明颜色版本")
        return
    want = None
    for k, c in COLOR_WORDS.items():
        if k in str(declared):
            want = c
    if want not in p["colors"]:
        d.not_applicable(f"声明颜色“{declared}”不是本条约束的颜色版本。")
        return
    if (ctx.m("image_color_mode") or "").lower() in ("grayscale", "gray", "黑白"):
        d.unknown("grayscale_photo", "黑白照片无法判断颜色")
        return
    views = _views(ctx)
    for v in views:
        dots = [m for m in v.marks if m["shape"] in ("dot", "circle") and m["filled"]]
        col = [m for m in dots if m.get("color") == want]
        if col:
            d.ok("color_dot_ok", f"标识区含{'蓝' if want == 'blue' else '黄'}色圆点", [_mev(v, col[0], f"{want}色圆点")])
            return
    other = [(v, m) for v in views for m in v.marks if m["shape"] in ("dot", "circle") and m.get("color")]
    if other:
        v, m = other[0]
        d.reject("color_mismatch", f"圆点颜色为{m['color']}，与声明不符", [_mev(v, m, f"{m['color']}色圆点")])
    elif all(_is_gray(v) for v in views):
        d.unknown("grayscale_photo", "图片无彩色信息，无法判断颜色")
    else:
        d.reject("color_dot_missing", "标识区未见声明颜色的圆点", [ev_view(v, "未见彩色圆点") for v in views[:1]])


def _is_gray(v):
    return not any(m.get("color") for m in v.marks) and v.scene.get("is_gray", False)


def star_count(ctx, d, p):
    fronts = _views(ctx)
    if not fronts:
        d.unknown("front_missing", "未提交正面")
        return
    v = fronts[0]
    stars = [m for m in v.marks if m["shape"] == "star" and m["filled"]]
    voided = [m for m in stars if any(_inside(t["bbox"], [m["bbox"][0] - 0.03, m["bbox"][1] - 0.03, m["bbox"][2] + 0.03, m["bbox"][3] + 0.03]) and "作废" in t["text"] for t in v.content_texts)]
    valid = [m for m in stars if m not in voided]
    evs = [_mev(v, m, "实心星形标志") for m in valid]
    n, want = len(valid), int(p["count"])
    incomplete = bool(v.occluders) or any(s != "border" for s in _frame_sides_safe(v))
    if n > want:
        d.reject("too_many_stars", f"正面出现{n}枚有效实心星形标志", evs)
    elif incomplete:
        d.unknown("front_incomplete", "主面未完整展示，不能认定数量满足", evs)
    elif n == want:
        d.ok("star_count_ok", f"正面恰好{want}枚有效实心星形标志", evs)
    else:
        d.reject("too_few_stars", f"正面仅{n}枚有效实心星形标志", evs or [ev_view(v, "星形标志数量不足")])


def _frame_sides_safe(v):
    from .layout import _frame_sides
    try:
        return list(_frame_sides(v).values())
    except Exception:
        return []


def clause_conflict(ctx, d, p):
    """Two same-level clauses with no priority: when both apply the unit is ambiguous (clarification),
    otherwise the non-conflicting clause is still executed."""
    if not applicability(ctx, d, p["applicability"]):
        return
    color = ctx.m(p["color_field"]) or ctx.m("scenario.declared_color_version")
    d.clarify({"type": "same_level_conflict", "detail": p["conflict_text"]})
    if color is None:
        d.unknown("color_unknown", "未申报颜色，无法确定是否触发同级冲突条款")
        return
    is_conf = any(k in str(color) for k in p["conflict_values"])
    if is_conf:
        d.conflict("same_level_clause_conflict", "申报蓝色练习盒：“须展示空心圆”与“不得出现空心圆”两项同级要求冲突且未指定优先级，需澄清")
        return
    hollow_circle(ctx, d, {})
