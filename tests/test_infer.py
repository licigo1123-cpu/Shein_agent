"""Inference on the public dev set (official validator), the all-ambiguous baseline (L-FUNC-02),
synthetic fixtures for rules without public samples, error records and tamper detection."""
import json
import subprocess
import sys

import pytest
from conftest import PKG, ROOT, cli, needs_pkg, rows
from contracts import read_rows
from quality import metric


@needs_pkg
def test_dev_set_official_validator(dev_preds):
    tool = PKG / "02_协议与评分/校验工具/validate_submission.py"
    dev = PKG / "03_公开开发集"
    r = subprocess.run([sys.executable, str(tool), "--inputs", dev / "inputs/audit_inputs.jsonl", "--predictions", dev_preds,
                        "--references", dev / "references/audit_gold.jsonl"], capture_output=True, text=True)
    rep = json.loads(r.stdout)
    assert rep["issues"] == [] and rep["missing_ids"] == []
    q = rep["quality_diagnostic"]
    assert q["all"] == 64 and q["invalid"] == 0
    assert q["correct"] >= 60


@needs_pkg
def test_all_ambiguous_baseline_matches_protocol_example():
    dev = PKG / "03_公开开发集"
    tasks = read_rows(dev / "inputs/audit_inputs.jsonl")
    preds = []
    for p in read_rows(dev.parent / "03_公开开发集/reference_predictions.jsonl"):
        p.update(label="ambiguous", applicability="applicable", reason_code="model_review")
        preds.append(p)
    m = metric(read_rows(dev / "references/audit_gold.jsonl"), preds, tasks)
    assert (m["all"], m["correct"]) == (64, 12)
    assert m["invalid"] == 0 and m["machine_review_rate"] == 0 and m["machine_accuracy"] is None
    assert abs(m["accuracy"] - 0.1875) < 1e-12 and abs(m["quality"] - 0.13125) < 1e-12


def test_synthetic_fixtures(build_dir, tmp_path):
    import synth
    if synth.font_path() is None:
        pytest.skip("no CJK font")
    inp, ref = synth.materialise(tmp_path / "syn")
    out = tmp_path / "pred.jsonl"
    cli("infer", "--input", inp, "--artifacts", build_dir, "--out", out)
    m = metric(read_rows(ref), read_rows(out), read_rows(inp))
    wrong = sorted(set(r["audit_unit_id"] for r in read_rows(ref)) - set(m["correct_ids"]))
    assert m["invalid"] == 0 and not wrong, wrong



def test_stress_fixtures(build_dir, tmp_path):
    """Boundary values, adversarial text on materials, void stamps, occlusion and image degradation."""
    import stress
    import synth
    if synth.font_path() is None:
        pytest.skip("no CJK font")
    inp, ref = stress.materialise(tmp_path / "stress")
    out = tmp_path / "pred.jsonl"
    cli("infer", "--input", inp, "--artifacts", build_dir, "--out", out)
    m = metric(read_rows(ref), read_rows(out), read_rows(inp))
    refs = {r["audit_unit_id"]: r for r in read_rows(ref)}
    wrong = sorted((refs[u]["rule_id"], refs[u]["case_name"]) for u in set(refs) - set(m["correct_ids"]))
    assert m["invalid"] == 0 and not wrong, wrong


def test_missing_material_is_an_error_record(build_dir, tmp_path):
    task = {"audit_unit_id": "u-missing", "sample_id": "s1", "rule_id": "R007", "rule_version": "3.0", "review_date": "2027-01-01",
            "metadata": {"declared_model": "EDU-753"},
            "materials": [{"material_id": "m1", "role": "package_photos", "relative_path": "assets/none.png", "media_type": "image/png", "page_index": 1}]}
    inp = tmp_path / "in.jsonl"
    inp.write_text(json.dumps(task, ensure_ascii=False) + "\n", encoding="utf-8")
    out = tmp_path / "p.jsonl"
    cli("infer", "--input", inp, "--artifacts", build_dir, "--out", out)
    p = rows(out)[0]
    assert p["execution_status"] == "error" and p["label"] is None and p["error_code"]


def test_tampered_artifact_is_refused(build_dir, tmp_path):
    import shutil
    b = tmp_path / "b"
    shutil.copytree(build_dir, b)
    spec = b / "rules/R015/3.0/spec.json"
    spec.write_text(spec.read_text(encoding="utf-8").replace('"件"', '"个"'), encoding="utf-8")
    task = {"audit_unit_id": "u1", "sample_id": "s1", "rule_id": "R015", "rule_version": "3.0", "review_date": "2027-01-01", "metadata": {},
            "materials": [{"material_id": "m1", "role": "package_photos", "relative_path": "assets/x.png", "media_type": "image/png", "page_index": 1}]}
    inp = tmp_path / "in.jsonl"
    inp.write_text(json.dumps(task) + "\n", encoding="utf-8")
    out = tmp_path / "p.jsonl"
    cli("infer", "--input", inp, "--artifacts", b, "--out", out, check=False)
    recs = rows(out) if out.exists() else []
    assert not recs or recs[0]["execution_status"] == "error"
