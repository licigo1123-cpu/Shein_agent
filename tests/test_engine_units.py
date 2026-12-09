from engine import dates as D
from engine import text as T
from engine import units as U
from engine.views import parse_key


def test_model_normalisation_keeps_similar_chars_distinct():
    assert T.model_equal("EDU-753", "edu 753")
    assert not T.model_equal("EDU-7O3", "EDU-703")
    assert not T.model_equal("EDU-1I3", "EDU-113")


def test_dates():
    assert D.parse("2027-01-01", False).status == "valid"
    assert D.parse("2027-02-30", False).status == "invalid"
    assert D.parse("", False).status == "missing"


def test_units_conversion_and_disallowed_unit():
    assert U.to_base("0.5L", {"mL": 1, "L": 1000})[0] == 500
    assert U.to_base("3oz", {"mL": 1, "L": 1000})[1] == "bad_unit"


def test_key_parsing_folds_ocr_variant_glyphs():
    assert parse_key("凈重：800g") == ("净重", "800g")
    assert parse_key("型号：EDU-753")[0] == "型号"


def _photo_label_image(path, paper=221, surface=150, labels=(("型号：EDU-753", "材料编号：QLAB-753826"),)):
    """Photo-like package: off-white paper labels (never digitally white) on a grey carton, inner frame line."""
    import numpy as np
    from PIL import Image, ImageDraw
    from synth import _font
    im = Image.new("RGB", (1330, 1000), (surface, surface - 2, surface - 1))
    a = np.asarray(im).astype(np.int16)
    a += np.random.default_rng(0).normal(0, 4, a.shape).astype(np.int16)  # carton texture
    im = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))
    d = ImageDraw.Draw(im)
    y = 120
    for lines in labels:
        h = 90 + 70 * len(lines)
        d.rectangle([260, y, 1070, y + h], fill=(paper, paper - 2, paper - 1))
        d.rectangle([290, y + 28, 1040, y + h - 28], outline=(20, 20, 20), width=3)
        for i, ln in enumerate(lines):
            d.text((330, y + 50 + 70 * i), ln, font=_font(46), fill=(15, 15, 15))
        y += h + 80
    im.save(path)


def _view(scene):
    from engine.views import MaterialView
    m = {"material_id": "m1", "role": "package_photos", "page_index": 1}
    return MaterialView(m, scene, {"face_id": "front", "source_type": "photo", "is_standard_front_view": True})


def test_photographed_off_white_label_is_a_label(tmp_path):
    from engine import perception as P
    p = tmp_path / "photo.png"
    _photo_label_image(p)
    sc = P.perceive(p)
    v = _view(sc)
    assert len(v.labels) == 1
    assert {f.key for f in v.labels[0].fields} >= {"型号", "材料编号"}


def test_photographed_labels_stay_separate_and_dim_paper_is_not_a_label(tmp_path):
    from engine import perception as P
    p = tmp_path / "two.png"
    _photo_label_image(p, labels=(("型号：EDU-753",), ("材料编号：QLAB-753826",)))
    v = _view(P.perceive(p))
    assert len(v.labels) == 2  # two physical labels are never merged into one
    q = tmp_path / "dim.png"
    _photo_label_image(q, paper=172, surface=150)  # barely brighter than the carton: not trusted as a label
    assert _view(P.perceive(q)).labels == []


def _light_bg_labels(path, labels, occluder=None, bg=208, paper=246, occluder_fill=(139, 145, 144)):
    """Paper labels with a printed frame on a light wall (paper edge barely darker than nothing)."""
    import numpy as np
    from PIL import Image, ImageDraw
    from synth import _font
    a = np.full((1000, 1400, 3), bg, np.int16)
    a += np.random.default_rng(1).normal(0, 3, a.shape).astype(np.int16)
    im = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))
    d = ImageDraw.Draw(im)
    for (x, y, w, h), lines in labels:  # drawn in order: later labels lie on top
        d.rectangle([x, y, x + w, y + h], fill=(paper, paper - 1, paper - 3))
        d.rectangle([x + 22, y + 22, x + w - 22, y + h - 22], outline=(30, 30, 30), width=3)
        for i, ln in enumerate(lines):
            d.text((x + 50, y + 45 + 60 * i), ln, font=_font(40), fill=(20, 20, 20))
    if occluder:
        d.rectangle(occluder, fill=occluder_fill)
    im.save(path)


def test_framed_label_on_light_background(tmp_path):
    from engine import perception as P
    p = tmp_path / "light.png"
    _light_bg_labels(p, [((250, 300, 800, 260), ["型号：EDU-753", "材料编号：QLAB-753826"])])
    v = _view(P.perceive(p))
    assert len(v.labels) == 1 and {f.key for f in v.labels[0].fields} == {"型号", "材料编号"}


def test_label_partly_under_another_label_stays_a_separate_label(tmp_path):
    from engine import perception as P
    p = tmp_path / "overlap.png"
    _light_bg_labels(p, [((200, 150, 760, 300), ["型号：EDU-753"]),
                         ((520, 380, 760, 300), ["材料编号：QLAB-753826"])])
    v = _view(P.perceive(p))
    keys = sorted(tuple(sorted(f.key for f in l.fields)) for l in v.labels)
    assert keys == [("型号",), ("材料编号",)] and all(l.boundary_clear for l in v.labels)


def test_frame_broken_by_occluder_is_not_recovered(tmp_path):
    from engine import perception as P
    p = tmp_path / "occ.png"
    # the gray occluder (not a label) hides the frame's lower-right corner: no clear boundary may be invented
    # (a separate, complete label elsewhere makes sure the "covered only by a label" check is what decides)
    _light_bg_labels(p, [((200, 150, 760, 300), ["型号：EDU-753"]), ((150, 680, 560, 220), ["件数：2件"])],
                     occluder=[760, 330, 1100, 600])
    v = _view(P.perceive(p))
    assert not any(l.get("型号") and l.boundary_clear for l in v.labels)


def test_frame_cut_by_image_edge_is_not_recovered(tmp_path):
    from engine import perception as P
    p = tmp_path / "edge.png"
    # the right part of the first label is outside the picture; a separate complete label is also present
    _light_bg_labels(p, [((850, 150, 760, 300), ["型号：EDU-753"]), ((150, 600, 560, 220), ["件数：2件"])])
    v = _view(P.perceive(p))
    assert not any(l.get("型号") and l.boundary_clear for l in v.labels)
    assert any(l.get("件数") and l.boundary_clear for l in v.labels)


def test_frame_hidden_by_a_non_label_sticker_is_not_recovered(tmp_path):
    from engine import perception as P
    p = tmp_path / "sticker.png"
    # a yellow sticky note (bright, not dark, not a label) hides the frame's lower-right corner
    _light_bg_labels(p, [((200, 150, 760, 300), ["型号：EDU-753"]), ((150, 680, 560, 220), ["件数：2件"])],
                     occluder=[760, 330, 1100, 600], occluder_fill=(250, 232, 140))
    v = _view(P.perceive(p))
    assert not any(l.get("型号") and l.boundary_clear for l in v.labels)
