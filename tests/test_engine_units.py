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
