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
