"""Fixed-wording capabilities: exact phrase presence (line breaks allowed), contradictions,
ordered steps, paired conditions, language-mode sentences and negation preservation."""
import re

from .. import text as T
from .common import applicability, ev, ev_view

VERSION = "phrases-1.0"


def _views(ctx, scope):
    if scope == "instruction":
        return ctx.of_kind("instruction") or ctx.packages()
    return ctx.packages()


def _lines(v):
    out = []
    for t in sorted(v.content_texts, key=lambda t: (round(t["bbox"][1], 3), t["bbox"][0])):
        out.append((T.squash(t["text"]), t))
    return out


def _find(views, phrase, case_sensitive=True):
    """Find a phrase in a view's text, allowing it to wrap across consecutive lines."""
    want = T.squash(phrase)
    for v in views:
        lines = _lines(v)
        for i in range(len(lines)):
            acc, boxes = "", []
            for j in range(i, min(len(lines), i + 4)):
                acc += lines[j][0]
                boxes.append(lines[j][1]["bbox"])
                hay, nd = (acc, want) if case_sensitive else (acc.lower(), want.lower())
                if nd in hay:
                    bb = [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]
                    return v, bb, acc
    return None


def _occluded(views):
    return [(v, o) for v in views for o in v.occluders if o.get("kind") == "solid" or True]


def phrase_required(ctx, d, p):
    if p.get("applicability") and not applicability(ctx, d, p["applicability"]):
        return
    views = _views(ctx, p.get("scope", "package"))
    for ph in p["phrases"]:
        hit = _find(views, ph, p.get("case_sensitive", True))
        if hit:
            v, bb, _ = hit
            d.ok("phrase_present", f"包装完整出现“{ph}”", [ev(v.material_id, v.page_index, ph, bb)])
            continue
        partial = _partial(views, ph)
        occ = _occluded(views)
        if occ and (partial or not ctx.scope_clear(views)):
            v, o = occ[0]
            d.unknown("phrase_occluded", f"“{ph}”所在区域被遮挡，无法确认", [ev_view(v, "文案区域被遮挡", o["bbox"])])
        else:
            evs = [ev(v.material_id, v.page_index, f"可见文字：{t['text']}", t["bbox"]) for v, t in partial[:2]] or \
                  [ev_view(v, f"未见“{ph}”") for v in views[:1]]
            d.reject("phrase_missing", f"未完整出现指定文字“{ph}”" + ("（仅见近似或不完整文字）" if partial else ""), evs)


def _partial(views, phrase):
    """Lines sharing a meaningful part of the phrase (e.g. 练习用, 请倒置)."""
    want = T.squash(phrase)
    out = []
    for v in views:
        for s, t in _lines(v):
            common = max((len(a) for a in _common_substrings(s, want)), default=0)
            if common >= min(2, len(want)):
                out.append((v, t))
    return out


def _common_substrings(a, b):
    out = []
    for i in range(len(a)):
        for j in range(i + 2, len(a) + 1):
            if a[i:j] in b:
                out.append(a[i:j])
    return out


def phrase_conflict(ctx, d, p):
    views = _views(ctx, "package")
    a = _find(views, p["phrase_a"])
    b = _find(views, p["phrase_b"])
    if a and b:
        d.reject("contradictory_phrases", f"同时明确出现“{p['phrase_a']}”和“{p['phrase_b']}”",
                 [ev(a[0].material_id, a[0].page_index, p["phrase_a"], a[1]), ev(b[0].material_id, b[0].page_index, p["phrase_b"], b[1])])
    elif a or b:
        hit = a or b
        if views and any(v.occluders for v in views) and not ctx.scope_clear(views):
            d.unknown("partly_occluded", "另一限制文案区域被遮挡，无法确认", [ev(hit[0].material_id, hit[0].page_index, "可见文案", hit[1])])
        else:
            d.ok("no_contradiction", "未同时出现两句矛盾文案", [ev(hit[0].material_id, hit[0].page_index, (p["phrase_a"] if a else p["phrase_b"]), hit[1])])
    else:
        d.ok("no_contradiction", "未出现矛盾文案", [ev_view(v, "未见矛盾文案") for v in views[:1]])


def steps_order(ctx, d, p):
    views = _views(ctx, p.get("scope", "instruction"))
    steps = []
    for v in views:
        for s, t in _lines(v):
            m = re.match(r"^(?:第)?(\d+)[\.、．:：)）步]?\s*(.+)$", s)
            if m:
                steps.append((int(m.group(1)), m.group(2), v, t))
    want = p["steps"]  # list of [n, text]
    evs = [ev(v.material_id, v.page_index, f"{n} {txt}", t["bbox"]) for n, txt, v, t in steps]
    if not steps:
        if any(v.occluders for v in views):
            d.unknown("steps_occluded", "说明步骤区域被遮挡", [ev_view(v, "遮挡", v.occluders[0]["bbox"]) for v in views if v.occluders][:1])
        else:
            d.reject("steps_missing", "未见按序编号的组装步骤", [ev_view(v, "未见组装步骤") for v in views[:1]])
        return
    nums = [n for n, *_ in steps]
    if len(nums) != len(set(nums)):
        d.reject("steps_duplicate", "步骤编号重复", evs)
        return
    got = [(n, T.squash(txt)) for n, txt, *_ in steps]
    exp = [(int(n), T.squash(txt)) for n, txt in want]
    if got == exp:
        d.ok("steps_ok", "组装步骤按顺序完整标明", evs)
        return
    if any(v.occluders for v in views) and len(got) < len(exp):
        d.unknown("steps_occluded", "部分步骤被遮挡", evs)
        return
    d.reject("steps_wrong", "步骤缺失、编号错误或次序颠倒", evs)


def paired_phrases(ctx, d, p):
    if not applicability(ctx, d, p["applicability"]):
        return
    views = _views(ctx, p.get("scope", "instruction"))
    hits, missing = [], []
    for ph in p["phrases"]:
        h = _find(views, ph)
        (hits.append((ph, h)) if h else missing.append(ph))
    swapped = [ph for ph in p.get("swapped", []) if _find(views, ph)]
    evs = [ev(h[0].material_id, h[0].page_index, ph, h[1]) for ph, h in hits]
    if swapped:
        d.reject("conditions_swapped", "两个条件被互换：" + "、".join(swapped), evs)
    elif missing:
        if any(v.occluders for v in views) and not ctx.scope_clear(views):
            d.unknown("condition_occluded", "条件说明区域被遮挡", evs)
        else:
            d.reject("condition_missing", "缺少条件说明：" + "、".join(missing), evs or [ev_view(v, "未见条件说明") for v in views[:1]])
    else:
        d.ok("conditions_ok", "同时给出两个条件说明", evs)


def language_sentences(ctx, d, p):
    mode = ctx.m(p["mode_field"])
    if mode is None:
        d.applicability_unknown([p["mode_field"]], "未声明语言模式")
        return
    table = p["modes"]
    if T.nfkc(mode) not in table:
        d.not_applicable(f"语言模式“{mode}”不在本条约束范围内。")
        return
    phrase_required(ctx, d, {"phrases": table[T.nfkc(mode)], "case_sensitive": True})


def negation_phrase(ctx, d, p):
    views = _views(ctx, "package")
    hit = _find(views, p["phrase"])
    if hit:
        d.ok("negation_kept", f"完整显示“{p['phrase']}”", [ev(hit[0].material_id, hit[0].page_index, p["phrase"], hit[1])])
        return
    core = _find(views, p["core"])
    if core:
        v, bb, s = core
        # where does the core word itself start?  The phrase may have been assembled from several OCR
        # pieces ("提示：请" + "倒置"), so locate the piece that holds the core word's first character.
        cx0 = bb[0]
        want = T.squash(p["core"])
        for sq, t in _lines(v):
            if want in sq and min(t["bbox"][3], bb[3]) - max(t["bbox"][1], bb[1]) > 0:
                tb = t["bbox"]
                cx0 = tb[0] + (tb[2] - tb[0]) * sq.index(want) / max(1, len(sq))
                break
        # an occluder on the same row, ending at or just before the core word -> negation unreadable
        occ = [o for o in v.occluders if bb[0] - 0.08 <= o["bbox"][2] <= cx0 + 0.05 and o["bbox"][0] < cx0
               and min(o["bbox"][3], bb[3]) - max(o["bbox"][1], bb[1]) > 0]
        if occ:
            d.unknown("negation_occluded", "否定词被遮挡，无法辨认", [ev(v.material_id, v.page_index, "否定词位置被遮挡", occ[0]["bbox"])])
        else:
            d.reject("negation_missing", f"仅显示“{s}”，缺少否定词", [ev(v.material_id, v.page_index, s, bb)])
        return
    if any(v.occluders for v in views):
        v = [v for v in views if v.occluders][0]
        d.unknown("negation_occluded", "警示文案被遮挡", [ev_view(v, "遮挡区域", v.occluders[0]["bbox"])])
    else:
        d.reject("phrase_missing", f"未见“{p['phrase']}”", [ev_view(v, "未见警示文案") for v in views[:1]])
