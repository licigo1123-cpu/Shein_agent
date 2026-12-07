"""Plugin framework: registered identity, isolation, failure codes, disabled = not invoked, empty set."""
import json

import pytest
from conftest import PKG, ROOT, needs_pkg

from auditor.evaluate import run_evaluate
from auditor.io import read_json

BAD = '''
import time
def crash(i, o, r, c): raise RuntimeError("boom")
def slow(i, o, r, c): time.sleep(30)
def invalid(i, o, r, c): return {"metrics": float("nan")}
def mutate(i, o, r, c):
    o.clear()
    return {"metrics": {}, "diagnostics": [], "errors": []}
'''


@pytest.fixture
def files(tmp_path):
    t = {"audit_unit_id": "u1", "sample_id": "s1", "rule_id": "R015", "rule_version": "3.0", "review_date": "2027-01-01", "metadata": {},
         "materials": [{"material_id": "m1", "role": "package_photos", "relative_path": "a.png", "media_type": "image/png", "page_index": 1}]}
    p = {"schema_version": "1.3.1", "audit_unit_id": "u1", "rule_id": "R015", "rule_version": "3.0", "artifact_version": "x",
         "execution_status": "completed", "label": "ambiguous", "applicability": "applicable", "reason_code": "x", "reason": "x",
         "evidence": [], "trace_id": "t", "elapsed_ms": 0, "cost_units": None}
    r = {"audit_unit_id": "u1", "sample_id": "s1", "rule_id": "R015", "rule_version": "3.0", "label": "ambiguous", "applicability": "applicable"}
    out = {}
    for k, v in (("in", t), ("out", p), ("ref", r)):
        out[k] = tmp_path / f"{k}.jsonl"
        out[k].write_text(json.dumps(v) + "\n", encoding="utf-8")
    (tmp_path / "badplug.py").write_text(BAD, encoding="utf-8")
    return out


def _cfg(tmp_path, entry, enabled=True, timeout=5):
    cfg = {"plugins": [{"plugin_id": "x", "plugin_version": "9.9.9", "entrypoint": entry, "enabled": enabled,
                        "timeout_seconds": timeout, "input_schema_version": "1.3.1"}]}
    p = tmp_path / "plugins.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


@pytest.mark.parametrize("entry,code", [("badplug:crash", "plugin_failed"), ("badplug:slow", "plugin_timeout"),
                                        ("badplug:invalid", "plugin_invalid_output"), ("badplug:mutate", "plugin_mutated_input")])
def test_plugin_failures_are_coded(files, tmp_path, monkeypatch, entry, code):
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    rep = run_evaluate("x", files["in"], files["out"], files["ref"], tmp_path / "r.json", plugins_config=_cfg(tmp_path, entry, timeout=2))
    assert rep["plugin_id"] == "x" and rep["plugin_version"] == "9.9.9"
    assert code in [e["code"] for e in rep["errors"]]


def test_disabled_plugin_is_not_called(files, tmp_path):
    rep = run_evaluate("x", files["in"], files["out"], files["ref"], tmp_path / "r.json",
                       plugins_config=_cfg(tmp_path, "auditor.plugins.quality:evaluate", enabled=False))
    assert rep["errors"][0]["code"] == "plugin_disabled" and rep["framework"]["invoked"] is False
    calls = tmp_path / "home" / "plugin_calls.json"
    assert not calls.exists() or read_json(calls).get("x", 0) == 0


def test_quality_plugin_empty_set_is_null(files, tmp_path):
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    rep = run_evaluate("quality", empty, empty, empty, tmp_path / "r.json", plugins_config=ROOT / "config/plugins.json")
    assert rep["metrics"]["accuracy"] is None and rep["metrics"]["quality"] is None


@needs_pkg
def test_quality_and_grounding_on_dev(dev_preds, tmp_path):
    dev = PKG / "03_公开开发集"
    q = run_evaluate("quality", dev / "inputs/audit_inputs.jsonl", dev_preds, dev / "references/audit_gold.jsonl", tmp_path / "q.json",
                     plugins_config=ROOT / "config/plugins.json")
    assert q["errors"] == [] and q["metrics"]["all"] == 64
    c = run_evaluate("compare", dev / "inputs/audit_inputs.jsonl", dev_preds, dev / "references/audit_gold.jsonl", tmp_path / "c.json",
                     baseline_outputs=dev_preds, plugins_config=ROOT / "config/plugins.json")
    assert c["metrics"]["fixed"] == 0 and c["metrics"]["new_errors"] == 0
