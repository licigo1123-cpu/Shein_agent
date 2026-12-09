"""Field-level capabilities: presence, normalised comparison, formats, dates, documents, cross-source.

Every function signature is ``fn(ctx, d, p)``; ``p`` holds the rule-specific parameters from the
built spec (field keys, regex, phrase, thresholds...).  No rule IDs appear here.
"""
import re
from decimal import Decimal

from .. import dates as D
from .. import text as T
from .. import units as U
from .common import applicability, ev, ev_field, ev_view

VERSION = "fieldcheck-1.0"


# ------------------------------------------------------------------ helpers

def _views(ctx, scope):
    if scope == "package":
        return ctx.packages()
    if scope == "certificate":
        return ctx.certs()
    if scope == "front":
        return ctx.front_views() or ctx.packages()
    if scope == "product":
        return ctx.of_kind("product")
    return list(ctx.views)


def require_field(ctx, d, key, views, label=None, missing_code="field_missing"):
    """Return readable fields; record reject/unknown for absent or unreadable ones."""
    keys = key if isinstance(key, (list, tuple)) else [key]
    fs = ctx.fields(keys, views)
    name = "/".join(keys)
    if not fs:
        if not views:
            d.reject("material_missing", f"未提交可核验“{name}”的材料")
        elif ctx.scope_clear(views) and any(v.key_lookalikes(k) for v in views for k in keys):
            hits = [(v, t) for v in views for k in keys for t in v.key_lookalikes(k)]
            d.unknown("field_key_unclear", f"未读到“{name}”字段，但有一行文字疑似是它的误读（“{hits[0][1]['text'][:20]}”），无法确认是否存在",
                      [ev(v.material_id, v.page_index, f"疑似{name}字段的误读：{t['text'][:40]}", t["bbox"]) for v, t in hits[:2]])
        elif ctx.scope_clear(views):
            second = ("unavailable", None)
            if ctx.assist is not None and ctx.assist.enabled:
                from .. import assist as A
                for k in keys:
                    second = A.second_look_for_key(ctx.assist, views, k)
                    if second[0] == "present" and ctx.assist.may_change("missing_key"):
                        break
            if second[0] == "present" and ctx.assist.may_change("missing_key"):
                info = second[1]
                d.unknown("field_reading_disagreement", f"本地 OCR 未读到“{name}”，视觉复核读到“{info['line']}”，两路识别不一致，无法确认",
                          [ev(info["material_id"], next(v.page_index for v in views if v.material_id == info["material_id"]),
                              f"视觉复核读到：{info['line']}", info["bbox"])])
            else:
                note = "（视觉复核亦未见）" if second[0] == "absent" else ""
                d.reject(missing_code, f"完整清晰的检查范围内未见“{name}”字段{note}",
                         [ev_view(v, f"完整材料中未见{name}字段") for v in views[:2]])
        else:
            d.unknown("field_region_unclear", f"“{name}”所在区域不完整或被遮挡，无法确认是否存在",
                      [ev_view(v, f"检查区域存在遮挡，未能确认{name}字段") for v in views[:2]])
        return []
    readable = [f for f in fs if f.readable]
    if not readable:
        bad = [f for f in fs if f.status == "unreadable"]
        if bad:
            d.unknown("field_unreadable", f"“{name}”字段值不可读", [ev_field(f) for f in bad])
        else:
            d.reject("field_empty", f"“{name}”字段值为空", [ev_field(f) for f in fs])
    return readable


def _scenario_or_meta(ctx, path):
    v = ctx.m(path)
    if v is None and "." not in path:
        v = ctx.m("scenario." + path)
    return v

SIMILAR_CH = set("0Oo1Il")

# ------------------------------------------------------------------ generic capabilities

def field_match_declared(ctx, d, p):
    """A visible field must equal a declared metadata value under a comparison mode."""
    if p.get("applicability") and not applicability(ctx, d, p["applicability"]):
        return
    declared = ctx.m(p["declared"])
    views = _views(ctx, p.get("scope", "package"))
    fs = require_field(ctx, d, p["field"], views)
    if declared is None:
        d.unknown("declared_value_missing", f"任务未提供申报值 {p['declared']}")
        return
    mode = p.get("compare", "model")
    for f in fs:
        if mode == "model":
            if p.get("strict_similar") and f.glyph_uncertain and (SIMILAR_CH & set(str(declared))):
                d.unknown("similar_character_unreadable", f"{f.key}“{f.value}”中的 0/O、1/I 字形无法可靠区分", [ev_field(f)])
                continue
            same = T.model_equal(f.value, declared)
            if not same and p.get("strict_similar") and T.similar_char_variants(f.value, declared):
                d.reject("similar_character_substitution", f"包装型号“{f.value}”与申报“{declared}”仅以相似字符替代，不等价", [ev_field(f)])
                continue
        else:
            same = T.code_equal(f.value, declared)
        if same:
            d.ok("field_matches_declared", f"{f.key}“{f.value}”与申报值一致", [ev_field(f)])
        else:
            d.reject("field_mismatch_declared", f"{f.key}“{f.value}”与申报值“{declared}”不一致", [ev_field(f)])


def primary_vs_compatible(ctx, d, p):
    """declared model must match the primary-model field; listing only among compatible models fails."""
    views = _views(ctx, "package")
    declared = ctx.m(p["declared"])
    prim = ctx.fields(p["primary_field"], views)
    compat = ctx.fields(p["compatible_field"], views)
    if not prim and not compat:
        return field_match_declared(ctx, d, {"field": p.get("fallback_field", "型号"), "declared": p["declared"]})
    readable = [f for f in prim if f.readable]
    if prim and not readable:
        d.unknown("primary_unreadable", "主型号字段不可读，兼容型号不能补全主型号", [ev_field(f) for f in prim] + [ev_field(f) for f in compat])
        return
    if not prim:
        if ctx.scope_clear(views):
            d.reject("primary_missing", "包装未见主型号字段", [ev_field(f) for f in compat])
        else:
            d.unknown("primary_region_unclear", "主型号区域不完整", [ev_field(f) for f in compat])
        return
    for f in readable:
        if T.model_equal(f.value, declared):
            d.ok("primary_matches", f"主型号“{f.value}”与申报型号一致", [ev_field(f)])
        else:
            in_compat = any(c.readable and any(T.model_equal(x, declared) for x in T.split_list(c.value)) for c in compat)
            d.reject("declared_only_in_compatible" if in_compat else "primary_mismatch",
                     f"主型号“{f.value}”与申报型号“{declared}”不一致" + ("，申报值仅出现在兼容型号中" if in_compat else ""),
                     [ev_field(f)] + [ev_field(c) for c in compat])


def field_format(ctx, d, p):
    """Visible field value must match a format (regex / date structure / int / url)."""
    if p.get("applicability") and not applicability(ctx, d, p["applicability"]):
        return
    views = _views(ctx, p.get("scope", "package"))
    fs = require_field(ctx, d, p["field"], views)
    for f in fs:
        val = T.nfkc(f.value)
        okv, why = _check_format(val, p)
        if okv:
            d.ok("format_ok", f"{f.key}“{val}”格式符合要求", [ev_field(f)])
        else:
            d.reject("format_invalid", f"{f.key}“{val}”{why}", [ev_field(f)])


def _check_format(val, p):
    kind = p.get("format")
    if kind == "regex":
        return (re.fullmatch(p["regex"], val) is not None), p.get("why", "格式不符")
    if kind == "date_serial":
        m = re.fullmatch(r"(\d{8})-(\d{3})", val)
        if not m:
            return False, "结构应为YYYYMMDD-三位流水号"
        if not D.parse(m.group(1), compact=True).valid:
            return False, "日期部分不是合法公历日期"
        return True, ""
    if kind == "positive_int_unit":
        m = re.fullmatch(r"(\d+)\s*" + re.escape(p["unit"]), val)
        if not m or int(m.group(1)) <= 0:
            return False, f"不是不带小数点的正整数加“{p['unit']}”"
        return True, ""
    if kind == "https_url":
        m = re.fullmatch(r"https://([^/\s?#:]+)(:\d+)?([/?#]\S*)?", val)
        return bool(m and m.group(1).strip(".")), "不是以https://开头且主机名非空的地址"
    if kind == "nonempty":
        return bool(val), "字段为空"
    raise ValueError(kind)


def date_pair_order(ctx, d, p):
    """Both dates required when the pair is used; both valid and start <= end."""
    views = _views(ctx, p.get("scope", "package"))
    a = ctx.fields(p["start_field"], views)
    b = ctx.fields(p["end_field"], views)
    if not a and not b:
        d.not_applicable(f"标签未给出“{p['start_field']}”或“{p['end_field']}”，本条不施加约束。")
        return
    if not a or not b:
        have = a or b
        d.reject("date_pair_incomplete", f"只给出一端日期（缺“{p['start_field'] if not a else p['end_field']}”）", [ev_field(f) for f in have])
        return
    ra = [f for f in a if f.readable]
    rb = [f for f in b if f.readable]
    if not ra or not rb:
        d.unknown("date_unreadable", "日期字段不可读", [ev_field(f) for f in a + b if not f.readable])
        return
    da, db = D.parse(ra[0].value), D.parse(rb[0].value)
    if not da.valid or not db.valid:
        d.reject("date_invalid", "日期不是合法的YYYY-MM-DD公历日期", [ev_field(ra[0]), ev_field(rb[0])])
    elif da.date > db.date:
        d.reject("date_order_invalid", f"{p['start_field']}晚于{p['end_field']}", [ev_field(ra[0]), ev_field(rb[0])])
    else:
        d.ok("date_pair_ok", "两个日期合法且有序", [ev_field(ra[0]), ev_field(rb[0])])


def fields_nonempty(ctx, d, p):
    if p.get("applicability") and not applicability(ctx, d, p["applicability"]):
        return
    views = _views(ctx, p.get("scope", "package"))
    for key in p["fields"]:
        for f in require_field(ctx, d, key, views):
            d.ok("field_present", f"“{key}”非空", [ev_field(f)])


# ------------------------------------------------------------------ certificates

def _cert_fields(ctx, views, key):
    return ctx.fields(key, views)


def cert_validity(ctx, d, p, views=None):
    """Start/end fields legal, ordered, review_date inside closed interval."""
    views = views if views is not None else ctx.certs()
    if not views:
        d.reject("certificate_missing", "未提交证明文件")
        return
    rv = D.parse(ctx.review_date)
    s = require_field(ctx, d, p.get("start_field", "有效起始日"), views)
    e = require_field(ctx, d, p.get("end_field", "有效截止日"), views)
    if not s or not e:
        return
    ds, de = D.parse(s[0].value), D.parse(e[0].value)
    evs = [ev_field(s[0]), ev_field(e[0])]
    if not ds.valid or not de.valid:
        d.reject("validity_date_invalid", "有效期日期非法", evs)
    elif ds.date > de.date:
        d.reject("validity_order_invalid", "有效起始日晚于有效截止日", evs)
    elif not rv.valid:
        d.unknown("review_date_invalid", "审核基准日期缺失或非法", evs)
    elif not D.in_closed(rv.date, ds.date, de.date):
        d.reject("outside_validity", f"审核基准日期{ctx.review_date}不在有效期{ds.raw}至{de.raw}内", evs)
    else:
        d.ok("within_validity", f"审核基准日期{ctx.review_date}位于有效期闭区间内", evs)


def coverage_list(ctx, d, p, views=None):
    views = views if views is not None else ctx.certs()
    declared = ctx.m(p.get("declared", "declared_model"))
    fs = require_field(ctx, d, p.get("field", "覆盖型号"), views)
    if declared is None:
        d.unknown("declared_value_missing", "任务未提供申报型号")
        return
    for f in fs:
        items = T.split_list(f.value)
        exact = [x for x in items if not T.is_wildcard_model(x) and T.model_equal(x, declared)]
        if exact:
            d.ok("coverage_includes_declared", f"覆盖型号逐项列出申报型号{declared}", [ev_field(f)])
        else:
            d.reject("coverage_missing_declared", f"覆盖型号“{f.value}”未逐项完整列出申报型号{declared}", [ev_field(f)])


def cert_void(ctx, d, p):
    views = ctx.certs()
    if not views:
        d.reject("certificate_missing", "未提交证明文件")
        return
    any_void = False
    for v in views:
        if getattr(v, "page_void", False) or any(l.void for l in v.labels):
            any_void = True
            vt = [t for t in v.content_texts if "作废" in T.nfkc(t["text"])]
            d.reject("document_void", "证明文件有清晰“作废”标记", [ev_view(v, "证明文件标注“作废”", vt[0]["bbox"] if vt else None)])
    if any_void:
        return
    # unclear stamp: occluder / hatch covering the stamp area with no readable 作废
    stamp_unclear = [v for v in views for o in v.occluders if o.get("kind") in ("solid", "hatched") and not any(
        f.status == "unreadable" and f.bbox[0] <= o["bbox"][0] + 0.01 for f in v.fields)]
    if stamp_unclear:
        d.unknown("void_mark_unclear", "存在无法辨认的标记区域，不能确认是否为作废标记",
                  [ev_view(v, "标记区域模糊或被遮挡") for v in stamp_unclear[:1]])
        return
    d.ok("not_void", "证明文件未见作废标记", [ev_view(v, "证明文件未见作废标记") for v in views[:1]])


def doc_version(ctx, d, p):
    req = ctx.m(p["declared"])
    fs = require_field(ctx, d, p["field"], ctx.certs())
    if req is None:
        d.unknown("required_version_missing", "任务未指定文件版本")
        return
    for f in fs:
        if T.nfkc(f.value) == T.nfkc(req):
            d.ok("version_match", f"文件版本“{f.value}”与指定版本一致", [ev_field(f)])
        else:
            d.reject("version_mismatch", f"文件版本“{f.value}”与指定版本“{req}”不一致，不以新版本替代", [ev_field(f)])


def withdrawal_boundary(ctx, d, p):
    if not applicability(ctx, d, p["applicability"]):
        return
    w = D.parse(ctx.m(p["withdrawal"]))
    rv = D.parse(ctx.review_date)
    views = ctx.certs()
    issue = [f for f in ctx.fields(p.get("issue_field", "签发日"), views) if f.readable]
    if not w.valid:
        d.unknown("withdrawal_invalid", "撤回日期非法，无法比较")
        return
    if issue:
        di = D.parse(issue[0].value)
        if di.valid and w.date < di.date:
            d.conflict("withdrawal_before_issue", f"撤回日{w.raw}早于签发日{di.raw}，时间关系矛盾", [ev_field(issue[0])])
            return
    if rv.valid and rv.date >= w.date:
        d.reject("withdrawn", f"审核基准日期{ctx.review_date}在撤回日{w.raw}当天或之后", [ev_field(f) for f in issue] or [ev_view(v, "证明文件") for v in views[:1]])
        return
    cert_validity(ctx, d, p)


# ------------------------------------------------------------------ cross-source

def cross_code_three_way(ctx, d, p):
    key = p.get("field", "材料编号")
    pk = require_field(ctx, d, key, ctx.packages())
    first = _first_page_certs(ctx)
    cf = require_field(ctx, d, key, first)
    declared = ctx.m(p["declared"])
    if declared is None:
        d.unknown("declared_value_missing", "任务未提供申报材料编号")
    if not pk or not cf or declared is None:
        return
    vals = {"包装": T.nfkc(pk[0].value), "证明首页": T.nfkc(cf[0].value), "申报": T.nfkc(declared)}
    evs = [ev_field(pk[0]), ev_field(cf[0])]
    if len(set(vals.values())) == 1:
        d.ok("three_way_match", "包装、证明首页与申报的材料编号三方一致", evs)
    else:
        d.reject("three_way_mismatch", "材料编号不一致：" + "，".join(f"{k}={v}" for k, v in vals.items()), evs)


def _first_page_certs(ctx):
    certs = ctx.certs()
    if not certs:
        return []
    marked = []
    for v in certs:
        for t in v.content_texts:
            m = re.search(r"第\s*(\d+)\s*页", T.nfkc(t["text"]))
            if m and int(m.group(1)) == 1:
                marked.append(v)
    if marked:
        return marked
    return [min(certs, key=lambda v: v.page_index)] if len({v.material_id for v in certs}) == 1 else certs[:1]


def cert_first_page_field(ctx, d, p):
    views = _first_page_certs(ctx)
    if not views:
        d.reject("certificate_missing", "未提交证明文件首页")
        return
    for f in require_field(ctx, d, p["field"], views):
        d.ok("first_page_field_present", f"证明首页“{p['field']}”字段非空：{f.value}", [ev_field(f)])


def batch_in_range(ctx, d, p):
    pf = require_field(ctx, d, p["package_field"], ctx.packages())
    rf = require_field(ctx, d, p["range_field"], ctx.certs())
    if not pf or not rf:
        return
    b = T.nfkc(pf[0].value)
    if not re.fullmatch(r"\d+", b):
        d.reject("batch_not_integer", f"批次号“{b}”不是非负整数", [ev_field(pf[0])])
        return
    m = re.fullmatch(r"(\d+)\s*[-~～至—–]\s*(\d+)", T.nfkc(rf[0].value))
    if not m:
        d.unknown("range_unparseable", f"证明区间“{rf[0].value}”无法解析", [ev_field(rf[0])])
        return
    lo, hi, n = int(m.group(1)), int(m.group(2)), int(b)
    evs = [ev_field(pf[0]), ev_field(rf[0])]
    if lo <= n <= hi:
        d.ok("batch_in_range", f"批次号{n}位于闭区间[{lo},{hi}]", evs)
    else:
        d.reject("batch_out_of_range", f"批次号{n}不在闭区间[{lo},{hi}]内", evs)


def spec_by_model(ctx, d, p):
    declared = ctx.m("declared_model")
    pf = require_field(ctx, d, p["package_field"], ctx.packages())
    certs = ctx.certs()
    if not certs:
        d.reject("certificate_missing", "未提交证明文件")
        return
    table, unreadable = {}, []
    for v in certs:
        for t in v.content_texts:
            s = T.nfkc(t["text"])
            m = re.match(r"^(?:型号\s*:\s*)?([A-Za-z0-9][A-Za-z0-9\- ]*[A-Za-z0-9])\s*(?::|→|->|对应|规格\s*:)\s*(?:规格\s*:?\s*)?(.+)$", s)
            if m:
                table.setdefault(T.model_key(m.group(1)), []).append((m.group(2).strip(), v, t))
        unreadable += [f for f in v.fields if f.status == "unreadable"]
    if declared is None or not pf:
        if declared is None:
            d.unknown("declared_value_missing", "任务未提供申报型号")
        return
    rows = table.get(T.model_key(declared))
    if not rows:
        if unreadable:
            d.unknown("spec_row_unreadable", "证明文件中申报型号对应规格不可读", [ev_field(f) for f in unreadable])
        else:
            d.reject("spec_row_missing", f"证明文件未列出申报型号{declared}的规格", [ev_field(pf[0])])
        return
    spec, v, t = rows[0]
    evs = [ev_field(pf[0]), ev(v.material_id, v.page_index, t["text"], t["bbox"])]
    if T.nfkc(spec) == T.nfkc(pf[0].value):
        d.ok("spec_match", f"申报型号对应规格“{spec}”与包装规格一致", evs)
    else:
        d.reject("spec_mismatch", f"申报型号对应规格“{spec}”与包装规格“{pf[0].value}”不一致", evs)


def anchor_match(ctx, d, p):
    """Package photo anchors must equal the visible fields in the certificate's attached image."""
    pk = [v for v in ctx.packages()]
    certs = ctx.certs()
    if not certs:
        d.reject("certificate_missing", "未提交证明文件")
        return
    for key in p["anchors"]:
        keys = p["anchors"][key]
        a = require_field(ctx, d, keys, pk)
        b = require_field(ctx, d, keys, certs)
        if not a or not b:
            continue
        cmp = T.model_equal if key == "model" else T.code_equal
        if cmp(a[0].value, b[0].value):
            d.ok("anchor_match", f"{a[0].key}“{a[0].value}”与证明附图一致", [ev_field(a[0]), ev_field(b[0])])
        else:
            d.reject("anchor_mismatch", f"包装{a[0].key}“{a[0].value}”与证明附图“{b[0].value}”不一致", [ev_field(a[0]), ev_field(b[0])])


def same_code_party_conflict(ctx, d, p):
    docs = []
    for v in ctx.certs():
        if getattr(v, "page_void", False):
            continue
        groups = [l for l in v.labels if not l.void and (l.get(p["code_field"]) or l.get(p["party_field"]))] or [None]
        for l in groups:
            fields = l.fields if l is not None else [f for f in v.fields if not f.void]
            code = [f for f in fields if f.key == p["code_field"]]
            party = [f for f in fields if f.key == p["party_field"]]
            docs.append((v, code, party))
    if len(docs) < 2:
        if not docs:
            d.reject("certificate_missing", "未提交有效证明文件")
        else:
            d.ok("single_document", "仅一份未作废证明文件，无同号冲突", [ev_field(f) for f in docs[0][1][:1]])
        return
    seen = {}
    for v, code, party in docs:
        if not code or not code[0].readable:
            d.unknown("code_unreadable", "证明文件材料编号不可读", [ev_field(f) for f in code])
            continue
        seen.setdefault(T.nfkc(code[0].value), []).append((v, code[0], party))
    for c, items in seen.items():
        if len(items) < 2:
            continue
        parties = []
        for v, cf, pf in items:
            if not pf or not pf[0].readable:
                d.unknown("party_unreadable", "联系方名称不可读", [ev_field(cf)])
                parties.append(None)
            else:
                parties.append(T.nfkc(pf[0].value))
        known = {x for x in parties if x is not None}
        evs = [ev_field(cf) for _, cf, _ in items] + [ev_field(pf[0]) for _, _, pf in items if pf]
        if len(known) > 1:
            d.conflict("same_code_party_conflict", f"两份未作废证明文件材料编号同为{c}但联系方不同（{'、'.join(sorted(known))}），不自行选择", evs)
        elif None not in parties:
            d.ok("same_party", f"同号文件联系方一致", evs)
    if not d.conflicts and not d.unknowns:
        d.ok("no_conflict", "未发现同号不同主体冲突", [])


# ------------------------------------------------------------------ dates on goods

def _production_date(ctx, p, d):
    fs = ctx.fields(p.get("date_fields", ["生产日期", "生产日"]), ctx.packages())
    readable = [f for f in fs if f.readable]
    if readable:
        return D.parse(readable[0].value), [ev_field(readable[0])]
    if fs:
        d.unknown("production_date_unreadable", "包装生产日期不可读", [ev_field(f) for f in fs])
        return None, []
    meta = ctx.m("production_date")
    if meta is not None:
        return D.parse(meta), []
    d.unknown("production_date_missing", "未提供可核验的生产日期")
    return None, []


def production_window(ctx, d, p):
    pd, evs = _production_date(ctx, p, d)
    if pd is None:
        return
    rv = D.parse(ctx.review_date)
    if not pd.valid:
        d.reject("production_date_invalid", f"生产日期“{pd.raw}”非法", evs)
        return
    end = D.add_days(pd.date, int(p["days"]))
    if pd.date <= rv.date <= end:
        d.ok("within_window", f"审核日{rv.raw}位于生产日{pd.raw}至其后{p['days']}天内", evs)
    else:
        d.reject("outside_window", f"审核日{rv.raw}不在生产日{pd.raw}至{end.isoformat()}区间内", evs)


def prefix_by_date(ctx, d, p):
    pd, evs = _production_date(ctx, p, d)
    if pd is None:
        return
    if not pd.valid:
        d.unknown("production_date_invalid", f"生产日期“{pd.raw}”非法，无法选择版本", evs)
        return
    cut = D.parse(p["cutoff"]).date
    want = p["before_prefix"] if pd.date < cut else p["after_prefix"]
    fs = require_field(ctx, d, p["field"], ctx.packages())
    for f in fs:
        val = T.nfkc(f.value)
        if val.startswith(want):
            d.ok("prefix_ok", f"生产日{pd.raw}对应前缀{want}，型号“{val}”符合", [ev_field(f)] + evs)
        else:
            d.reject("prefix_wrong", f"生产日{pd.raw}要求型号前缀{want}，实际“{val}”", [ev_field(f)] + evs)


# ------------------------------------------------------------------ identity lists

def serial_unique(ctx, d, p):
    if not applicability(ctx, d, p["applicability"]):
        return
    fs = ctx.fields(p["field"], list(ctx.views))
    qty = ctx.m("declared_quantity")
    unreadable = [f for f in fs if not f.readable]
    vals = [f for f in fs if f.readable]
    norm = [T.nfkc(f.value) for f in vals]
    dup = {x for x in norm if norm.count(x) > 1}
    if dup:
        d.reject("serial_duplicate", f"序列号重复：{'、'.join(sorted(dup))}", [ev_field(f) for f in vals if T.nfkc(f.value) in dup])
        return
    if unreadable:
        d.unknown("serial_unreadable", "存在不可读序列号", [ev_field(f) for f in unreadable])
        return
    if type(qty) is int and qty > len(vals):
        if ctx.scope_clear(list(ctx.views)):
            d.reject("serial_missing", f"申报{qty}件但仅见{len(vals)}个序列号", [ev_field(f) for f in vals])
        else:
            d.unknown("serial_region_unclear", "部分商品序列号区域不完整", [ev_field(f) for f in vals])
        return
    if not vals:
        d.reject("serial_missing", "未见序列号")
        return
    d.ok("serial_unique", f"{len(vals)}个序列号可读且互不相同", [ev_field(f) for f in vals])


def component_set(ctx, d, p):
    """Visible component model set must equal the declared set (duplicates ignored)."""
    declared = ctx.m(p["declared"])
    if declared is None:
        d.applicability_unknown([p["declared"]], "未提供申报组件型号清单")
        return
    views = ctx.packages()
    fs = ctx.fields(p["fields"], views)
    seen, evs, partial = set(), [], False
    for f in fs:
        if not f.readable:
            partial = True
            evs.append(ev_field(f))
            continue
        for x in T.split_list(f.value):
            seen.add(T.model_key(x))
        evs.append(ev_field(f))
    if not fs:
        if ctx.scope_clear(views):
            d.reject("component_list_missing", "套装包装未列出组件型号")
        else:
            d.unknown("component_list_unclear", "组件型号列表不完整可见")
        return
    want = {T.model_key(x) for x in declared}
    missing, extra = want - seen, seen - want
    if extra:
        d.reject("component_extra", "包装列出申报清单外的型号", evs)
    elif missing and not partial:
        d.reject("component_missing", "包装缺少申报组件型号", evs)
    elif missing or partial or any(l.unknown_lines or not l.boundary_clear for v in views for l in v.labels):
        if missing:
            d.unknown("component_list_unclear", "组件型号列表不完整可见", evs)
        else:
            d.ok("component_set_equal", "组件型号集合与申报一致", evs)
    else:
        d.ok("component_set_equal", "组件型号集合与申报一致", evs)


def component_mapping(ctx, d, p):
    """component_id -> model pairs from an explicit list or a legend matrix must match the declaration."""
    declared = ctx.m(p["declared"])
    if not isinstance(declared, list) or not declared:
        d.applicability_unknown([p["declared"]], "未提供申报组件清单")
        return
    certs = ctx.certs() or list(ctx.views)
    records, unknown_ids, evs = {}, set(), []
    for v in certs:
        mat = _read_matrix(v)
        if mat is not None:
            for (cid, model), state in mat["cells"].items():
                if state == "record":
                    records.setdefault(cid, set()).add(model)
                elif state == "unknown":
                    unknown_ids.add((cid, model))
            evs += mat["evidence"]
            continue
        for t in v.content_texts:
            s = T.nfkc(t["text"])
            m = re.match(r"^([A-Za-z0-9_]+)\s*(?:→|->|=>|:|＝|=)\s*(.*)$", s)
            if m:
                cid, model = m.group(1), m.group(2).strip()
                if model:
                    records.setdefault(cid, set()).add(T.model_key(model))
                    evs.append(ev(v.material_id, v.page_index, s, t["bbox"]))
        for f in v.fields:
            pass
        # list rows whose value is occluded: "b →" followed by an occluder
        for t in v.content_texts:
            s = T.nfkc(t["text"])
            m = re.match(r"^([A-Za-z0-9_]+)\s*(?:→|->|=>|:)\s*$", s)
            if m:
                cid = m.group(1)
                tb = t["bbox"]
                if any(o["bbox"][0] <= tb[2] + 0.04 and o["bbox"][2] >= tb[2] and min(tb[3], o["bbox"][3]) - max(tb[1], o["bbox"][1]) > 0 for o in v.occluders):
                    unknown_ids.add((cid, None))
                    evs.append(ev(v.material_id, v.page_index, f"组件{cid}的型号被遮挡不可读", [tb[0], tb[1], min(1.0, tb[2] + 0.1), tb[3]]))
    wrong, unknown, okc = [], [], []
    for item in declared:
        cid, model = str(item.get("component_id")), item.get("model")
        mk = T.model_key(model)
        got = records.get(cid, set())
        unk = [(c, mm) for (c, mm) in unknown_ids if c == cid]
        if mk in got and len(got) == 1 and not unk:
            okc.append(cid)
        elif got and (mk not in got or len(got) > 1):
            wrong.append(cid)
        elif not got and unk:
            # declared cell itself unknown, or row value unreadable
            if any(mm is None or mm == mk for _, mm in unk):
                unknown.append(cid)
            else:
                wrong.append(cid)
        elif mk in got and unk:
            unknown.append(cid)
        else:
            wrong.append(cid)
    declared_ids = {str(i.get("component_id")) for i in declared}
    extra = [c for c in records if c not in declared_ids]
    if wrong or extra:
        d.reject("component_mapping_mismatch", "组件编号与型号对应不一致：" + "、".join(wrong + extra), evs)
    elif unknown:
        d.unknown("component_mapping_unknown", "组件对应关系不可读：" + "、".join(unknown), evs)
    else:
        d.ok("component_mapping_ok", "组件编号与型号逐项对应", evs)


def _read_matrix(v):
    """Legend matrix: header row of models, first column of component IDs, dots = records, hatched = unknown."""
    cells = [r for r in v.scene["rects"] if r.get("src") == "contour" and r.get("fill") in ("white", "light")]
    texts = v.content_texts
    if len(cells) < 4 or not any("矩阵" in (v.header_face or "") or "黑点" in t["text"] or "斜纹" in t["text"] for t in texts):
        return None
    # grid cells: small rects with common sizes
    sizes = {}
    for r in cells:
        b = r["bbox"]
        key = (round(b[2] - b[0], 2), round(b[3] - b[1], 2))
        sizes.setdefault(key, []).append(r)
    grid = max(sizes.values(), key=len)
    if len(grid) < 4:
        return None
    xs = sorted({round((r["bbox"][0] + r["bbox"][2]) / 2, 3) for r in grid})
    ys = sorted({round((r["bbox"][1] + r["bbox"][3]) / 2, 3) for r in grid})
    def cluster(vals):
        out = []
        for x in vals:
            if out and abs(x - out[-1][-1]) < 0.02:
                out[-1].append(x)
            else:
                out.append([x])
        return [sum(c) / len(c) for c in out]
    cols, rows = cluster(xs), cluster(ys)
    gx1 = min(r["bbox"][0] for r in grid); gy1 = min(r["bbox"][1] for r in grid)
    gx2 = max(r["bbox"][2] for r in grid); gy2 = max(r["bbox"][3] for r in grid)
    cw = (gx2 - gx1) / max(1, len(cols)); rh = (gy2 - gy1) / max(1, len(rows))
    col_names, row_names = {}, {}
    for t in texts:
        cx, cy = (t["bbox"][0] + t["bbox"][2]) / 2, (t["bbox"][1] + t["bbox"][3]) / 2
        s = T.nfkc(t["text"])
        if cy < gy1 and cy > gy1 - 0.08 and gx1 <= cx <= gx2:
            j = min(range(len(cols)), key=lambda k: abs(cols[k] - cx))
            col_names[j] = s
        elif cx < gx1 and gy1 <= cy <= gy2:
            i = min(range(len(rows)), key=lambda k: abs(rows[k] - cy))
            row_names[i] = s
    result, evs = {}, []
    dots = [m for m in v.marks if m["shape"] in ("dot", "circle") and m["filled"]]
    dots += [{"bbox": t["bbox"]} for t in texts if T.nfkc(t["text"]) in ("●", "•")]
    for i, ry in enumerate(rows):
        for j, cx in enumerate(cols):
            cb = [cx - cw / 2, ry - rh / 2, cx + cw / 2, ry + rh / 2]
            state = "empty"
            if any(o["bbox"][0] < cb[2] - 0.01 and o["bbox"][2] > cb[0] + 0.01 and o["bbox"][1] < cb[3] - 0.01 and o["bbox"][3] > cb[1] + 0.01
                   and (min(o["bbox"][2], cb[2]) - max(o["bbox"][0], cb[0])) * (min(o["bbox"][3], cb[3]) - max(o["bbox"][1], cb[1])) > 0.3 * cw * rh
                   for o in v.occluders):
                state = "unknown"
            elif any(cb[0] <= (m["bbox"][0] + m["bbox"][2]) / 2 <= cb[2] and cb[1] <= (m["bbox"][1] + m["bbox"][3]) / 2 <= cb[3] for m in dots):
                state = "record"
            rn, cn = row_names.get(i), col_names.get(j)
            if rn is None or cn is None:
                continue
            result[(rn, T.model_key(cn))] = state
            if state != "empty":
                evs.append(ev(v.material_id, v.page_index,
                              f"矩阵单元 {rn}×{cn}：{'有记录' if state == 'record' else '斜纹不可读'}", cb))
    return {"cells": result, "evidence": evs}


def old_model_mapping(ctx, d, p):
    old = ctx.m(p["old"])
    new = ctx.m(p["new"])
    if old is None:
        d.not_applicable("任务未给出旧型号，本条不施加约束。")
        return
    pk = ctx.fields(p["package_field"], ctx.packages())
    readable = [f for f in pk if f.readable]
    if not readable:
        if pk:
            d.unknown("package_model_unreadable", "包装型号不可读，无法确认是否使用旧型号", [ev_field(f) for f in pk])
        else:
            d.unknown("package_model_missing", "未见包装型号")
        return
    uses_old = any(T.model_equal(f.value, old) for f in readable)
    if not uses_old:
        d.not_applicable("包装未使用旧型号，本条不施加约束。")
        return
    certs = ctx.certs()
    if not certs:
        d.reject("certificate_missing", "包装使用旧型号但未提交证明文件", [ev_field(f) for f in readable])
        return
    rel = re.compile(r"(→|->|=>|替代为|替换为|更换为|由.*替代|改为|升级为|被.*替代)")
    found, listed, evs = False, False, [ev_field(f) for f in readable]
    for v in certs:
        for t in v.content_texts:
            s = T.nfkc(t["text"])
            ks = T.model_key(s)
            has_old, has_new = T.model_key(old) in ks, (new is not None and T.model_key(new) in ks)
            if has_old and has_new:
                listed = True
                io, inew = ks.find(T.model_key(old)), ks.find(T.model_key(new))
                if rel.search(s) and (("由" in s and "替代" in s) or io < inew):
                    found = True
                    evs.append(ev(v.material_id, v.page_index, s, t["bbox"]))
        if any(f.status == "unreadable" for f in v.fields):
            if not found:
                d.unknown("mapping_unreadable", "证明文件替代关系区域不可读", [ev_field(f) for f in v.fields if f.status == "unreadable"])
                return
    if found:
        d.ok("mapping_found", f"证明文件明确写出{old}→{new}一对一替代关系", evs)
    else:
        d.reject("mapping_missing", "证明文件未明确写出旧型号到申报型号的替代关系" + ("（仅同时列出两个型号）" if listed else ""), evs)


# ------------------------------------------------------------------ numbers

def quantity_equals(ctx, d, p):
    declared = ctx.m(p["declared"])
    fs = require_field(ctx, d, p["field"], ctx.packages())
    if declared is None:
        d.unknown("declared_value_missing", f"任务未提供{p['declared']}")
        return
    for f in fs:
        val, st = U.to_base(f.value, p["units"])
        if st == "bad_unit":
            d.reject("unit_not_allowed", f"{f.key}“{f.value}”使用了不允许的单位", [ev_field(f)])
        elif st != "ok":
            d.unknown("value_unparseable", f"{f.key}“{f.value}”无法解析", [ev_field(f)])
        elif val == Decimal(str(declared)):
            d.ok("value_equal", f"{f.key}“{f.value}”换算后等于申报值{declared}", [ev_field(f)])
        else:
            d.reject("value_mismatch", f"{f.key}“{f.value}”换算后与申报值{declared}不一致", [ev_field(f)])


def ordered_pair(ctx, d, p):
    """small_field <= big_field, both positive, allowed units only."""
    views = ctx.packages()
    a = ctx.fields(p["small_field"], views)
    b = ctx.fields(p["big_field"], views)
    if not a or not b:
        d.not_applicable(f"包装未同时给出{p['small_field']}和{p['big_field']}，本条不施加约束。")
        return
    ra, rb = [f for f in a if f.readable], [f for f in b if f.readable]
    if not ra or not rb:
        d.unknown("value_unreadable", "重量值不可读", [ev_field(f) for f in a + b if not f.readable])
        return
    va, sa = U.to_base(ra[0].value, p["units"])
    vb, sb = U.to_base(rb[0].value, p["units"])
    evs = [ev_field(ra[0]), ev_field(rb[0])]
    if "bad_unit" in (sa, sb):
        d.reject("unit_not_allowed", "使用了不允许的单位", evs)
    elif sa != "ok" or sb != "ok":
        d.unknown("value_unparseable", "数值无法解析", evs)
    elif va <= 0 or vb <= 0:
        d.reject("non_positive", "净重或总重不是正数", evs)
    elif va > vb:
        d.reject("order_violated", f"{p['small_field']}大于{p['big_field']}", evs)
    else:
        d.ok("order_ok", f"{p['small_field']}不大于{p['big_field']}", evs)


def range_contains(ctx, d, p):
    declared = ctx.m(p["declared"])
    fs = require_field(ctx, d, p["field"], ctx.packages())
    if declared is None:
        d.unknown("declared_value_missing", f"任务未提供{p['declared']}")
        return
    for f in fs:
        lo, hi, st = U.parse_range(f.value, p["units"])
        if st == "bad_unit":
            d.reject("unit_not_allowed", f"{f.key}“{f.value}”使用了不允许的单位", [ev_field(f)])
        elif st != "ok":
            d.unknown("range_unparseable", f"{f.key}“{f.value}”无法解析为区间", [ev_field(f)])
        elif lo <= Decimal(str(declared)) <= hi:
            d.ok("range_contains", f"区间{f.value}包含申报值{declared}", [ev_field(f)])
        else:
            d.reject("range_excludes", f"区间{f.value}不包含申报值{declared}", [ev_field(f)])


def percent_sum(ctx, d, p):
    views = ctx.packages()
    fs = [f for f in ctx.fields([f.key for v in views for f in v.fields], views) if re.search(p["key_pattern"], f.key)]
    if not fs:
        if ctx.scope_clear(views):
            d.reject("percent_fields_missing", "未见填充物百分比字段")
        else:
            d.unknown("percent_region_unclear", "百分比区域不完整")
        return
    unreadable = [f for f in fs if not f.readable]
    vals = []
    for f in fs:
        if f.readable:
            x = U.percent(f.value)
            if x is None:
                d.reject("percent_invalid", f"{f.key}“{f.value}”不是百分比数值", [ev_field(f)])
                return
            if x < 0 or x > 100:
                d.reject("percent_out_of_range", f"{f.key}“{f.value}”不在0至100之间", [ev_field(f)])
                return
            vals.append((f, x))
    if unreadable:
        d.unknown("percent_unreadable", "存在不可读百分比，不能按零处理", [ev_field(f) for f in unreadable])
        return
    if len(vals) < p.get("count", 3):
        d.reject("percent_count", f"仅见{len(vals)}类百分比，缺失值不能按零处理", [ev_field(f) for f, _ in vals])
        return
    tot = sum(x for _, x in vals)
    evs = [ev_field(f) for f, _ in vals]
    if tot == 100:
        d.ok("percent_sum_100", "三类百分比合计恰好为100%", evs)
    else:
        d.reject("percent_sum_wrong", f"百分比合计为{tot}%而非100%", evs)


def two_face_tolerance(ctx, d, p):
    views = ctx.packages()
    def face_of(v):
        f = v.face_id
        if f is None:
            hf = v.header_face or ""
            f = "front" if "正" in hf else "back" if "背" in hf else None
        return f
    got = {}
    for face in ("front", "back"):
        vs = [v for v in views if face_of(v) == face]
        if not vs:
            d.reject("face_missing", f"未提交{'正面' if face == 'front' else '背面'}材料")
            continue
        fs = ctx.fields(p["field"], vs)
        if not fs:
            d.unknown("weight_missing", f"{'正面' if face == 'front' else '背面'}未见{p['field']}")
            continue
        r = [f for f in fs if f.readable]
        if not r:
            d.unknown("weight_unreadable", f"{'正面' if face == 'front' else '背面'}{p['field']}不可读", [ev_field(f) for f in fs])
            continue
        val, st = U.to_base(r[0].value, p["units"])
        if st == "bad_unit":
            d.reject("unit_not_allowed", f"{r[0].value}单位不允许", [ev_field(r[0])])
        elif st != "ok":
            d.unknown("weight_unparseable", f"{r[0].value}无法解析", [ev_field(r[0])])
        else:
            got[face] = (val, r[0])
    if len(got) < 2 or d.rejects or d.unknowns:
        return
    (a, fa), (b, fb) = got["front"], got["back"]
    evs = [ev_field(fa), ev_field(fb)]
    if a <= 0 or b <= 0:
        d.reject("non_positive", "重量须大于零", evs)
        return
    tol = max(a, b) * Decimal(str(p["tolerance"]))
    if abs(a - b) <= tol:
        d.ok("within_tolerance", f"正背面换算为{a}g与{b}g，差值{abs(a - b)}g不超过较大值的{p['tolerance_text']}", evs)
    else:
        d.reject("over_tolerance", f"正背面换算为{a}g与{b}g，差值{abs(a - b)}g超过较大值的{p['tolerance_text']}", evs)
