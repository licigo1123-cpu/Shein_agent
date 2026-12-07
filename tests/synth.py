"""Synthetic fixture renderer in the visual style of the public dev set (1440x1080, header bar,
white label box with "key：value" lines, footer decorations, solid gray occluders).

Used for rules that have no public sample: every case carries an expected label written from the
rule text by hand (never from engine output).  Run `python tests/synth.py OUT_DIR` to materialise
the set as a protocol-shaped tasks.jsonl + references.jsonl.
"""
import hashlib
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT_CANDIDATES = [
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
]


def font_path():
    for f in FONT_CANDIDATES:
        if Path(f).exists():
            return f
    return None


def _font(size):
    return ImageFont.truetype(font_path(), size)


OCC = "__OCCLUDED__"


def render(lines, path, header="包装资料  /  正面", seed=0):
    """lines: list of "key：value" strings; a value equal to OCC is covered by a gray occluder."""
    W, H = 1440, 1080
    im = Image.new("RGB", (W, H), (232, 235, 237))
    d = ImageDraw.Draw(im)
    d.rectangle([70, 152, 1369, 994], fill=(248, 245, 239), outline=(86, 92, 98), width=4)
    d.rectangle([70, 90, 1369, 153], fill=(221, 230, 232))
    d.text((106, 104), header, font=_font(26), fill=(40, 48, 58))
    d.text((1032, 116), f"档案 {400000 + seed * 7919 % 99999}", font=_font(20), fill=(50, 60, 70))
    f = _font(32)
    top = 230
    h = 40 + 56 * len(lines)
    d.rectangle([105, top, 1120, top + h], fill=(255, 255, 255), outline=(98, 110, 118), width=3)
    y = top + 22
    for ln in lines:
        key, _, val = ln.partition("：")
        if val == OCC:
            d.text((121, y), key + "：", font=f, fill=(25, 30, 36))
            kx = 121 + d.textlength(key + "：", font=f)
            d.rectangle([kx + 4, y - 4, kx + 260, y + 40], fill=(139, 145, 144))
        else:
            d.text((121, y), ln, font=f, fill=(25, 30, 36))
        y += 56
    sf = _font(20)
    d.text((106, 950), f"运输记录  {300000 + seed * 104729 % 99999}     批次备注  K{seed % 90 + 10}", font=sf, fill=(80, 88, 96))
    d.text((106, 1022), "练习资料  ·  请以指定规则和申报条件核验", font=sf, fill=(80, 88, 96))
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path)


# rule, version, metadata, label lines, expected (label, applicability), note
CASES = [
    ("R007", {"declared_model": "EDU-753"}, ["型号：EDU-753"], ("pass", "applicable"), "型号与申报一致"),
    ("R007", {"declared_model": "EDU-753"}, ["型号：EDU-735"], ("reject", "applicable"), "型号与申报不一致"),
    ("R007", {"declared_model": "EDU-753"}, ["型号：" + OCC], ("ambiguous", "applicable"), "型号被遮挡"),
    ("R013", {}, ["材料编号：QLAB-123456"], ("pass", "applicable"), "格式正确"),
    ("R013", {}, ["材料编号：QLAB-12345"], ("reject", "applicable"), "只有5位数字"),
    ("R015", {}, ["件数：2件"], ("pass", "applicable"), "正整数+件"),
    ("R015", {}, ["件数：0件"], ("reject", "applicable"), "0 不是正整数"),
    ("R016", {}, ["支持地址：https://help.example.com/a"], ("pass", "applicable"), "https"),
    ("R016", {}, ["支持地址：http://help.example.com/a"], ("reject", "applicable"), "http 非 https"),
    ("R017", {}, ["启用日：2027-01-01", "截止日：2027-06-01"], ("pass", "applicable"), "顺序正确"),
    ("R017", {}, ["启用日：2027-06-01", "截止日：2027-01-01"], ("reject", "applicable"), "截止早于启用"),
    ("R037", {"declared_capacity_ml": 500}, ["容量：0.5L"], ("pass", "applicable"), "单位换算后相等"),
    ("R037", {"declared_capacity_ml": 500}, ["容量：450mL"], ("reject", "applicable"), "容量不符"),
    ("R038", {}, ["净重：800g", "总重：1kg"], ("pass", "applicable"), "净重小于总重"),
    ("R038", {}, ["净重：1.2kg", "总重：900g"], ("reject", "applicable"), "净重大于总重"),
    ("R039", {"declared_height_cm": 50}, ["可调高度：40-60cm"], ("pass", "applicable"), "申报值在范围内"),
    ("R039", {"declared_height_cm": 70}, ["可调高度：40-60cm"], ("reject", "applicable"), "申报值超出范围"),
    ("R031", {}, ["提示：仅供练习使用"], ("pass", "applicable"), "含固定短语"),
    ("R031", {}, ["提示：请妥善保管"], ("reject", "applicable"), "缺固定短语"),
    ("R055", {"category": "收纳盒", "power_mode": "无电源"}, ["提示：请妥善保管"], ("pass", "not_applicable"), "非桌面灯不适用"),
]


def materialise(out_dir):
    out = Path(out_dir)
    tasks, refs = [], []
    for i, (rid, meta, lines, (label, app), note) in enumerate(CASES):
        sid = "s" + hashlib.sha256(f"synth-{i}".encode()).hexdigest()[:32]
        mid = "m" + hashlib.sha256(f"synth-m-{i}".encode()).hexdigest()[:32]
        rel = f"assets/{sid}/front.png"
        render(lines, out / rel, seed=i)
        metadata = dict(meta)
        metadata["material_context"] = {mid: {"face_id": "front", "source_type": "photo", "is_standard_front_view": True}}
        uid = "u" + hashlib.sha256(f"synth-u-{i}".encode()).hexdigest()[:32]
        tasks.append({"audit_unit_id": uid, "sample_id": sid, "rule_id": rid, "rule_version": "3.0", "review_date": "2027-03-01",
                      "metadata": metadata, "materials": [{"material_id": mid, "role": "package_photos", "relative_path": rel,
                                                             "media_type": "image/png", "page_index": 1}]})
        refs.append({"audit_unit_id": uid, "sample_id": sid, "rule_id": rid, "rule_version": "3.0", "label": label,
                     "applicability": app, "case_name": note, "split": "synthetic"})
    (out / "audit_inputs.jsonl").write_text("".join(json.dumps(t, ensure_ascii=False) + "\n" for t in tasks), encoding="utf-8")
    (out / "references.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in refs), encoding="utf-8")
    return out / "audit_inputs.jsonl", out / "references.jsonl"


if __name__ == "__main__":
    print(materialise(sys.argv[1] if len(sys.argv) > 1 else "runs/synthetic"))
