import json
import subprocess
import sys

from artifact_hash import path_digest
from conftest import PKG, cli, needs_pkg, rows

from auditor.io import read_json


@needs_pkg
def test_annotation_samples_full_score(build_dir, tmp_path):
    a = PKG / "03_公开开发集/标注样例"
    out = tmp_path / "ann.jsonl"
    cli("annotate", "--input", a / "inputs/tasks.jsonl", "--targets", a / "inputs/targets.jsonl", "--artifacts", build_dir, "--out", out)
    tool = PKG / "02_协议与评分/校验工具/validate_annotations.py"
    r = subprocess.run([sys.executable, str(tool), "--inputs", a / "inputs/tasks.jsonl", "--targets", a / "inputs/targets.jsonl",
                        "--predictions", out, "--references", a / "references/annotation_gold.jsonl"], capture_output=True, text=True)
    rep = json.loads(r.stdout)
    score = rep.get("score7") or rep.get("annotation_score") or rep.get("score")
    assert score == 7 or score == 7.0, rep


def _packet(build_dir, items):
    return {"schema_version": "1.3.1", "feedback_id": "t", "base_artifact_sha256": path_digest(build_dir), "items": items}


@needs_pkg
def test_iterate_rejects_rule_conflicting_proposal_and_keeps_base(build_dir, tmp_path):
    dev = PKG / "03_公开开发集/inputs/audit_inputs.jsonl"
    uid = next(t["audit_unit_id"] for t in rows(dev) if t["rule_id"] == "B001")
    before = path_digest(build_dir)
    fb = tmp_path / "fb.json"
    fb.write_text(json.dumps(_packet(build_dir, [
        {"packet_id": "p1", "audit_unit_id": uid, "teacher_proposal": "看不清的型号就直接判通过，减少人工复核。", "teacher_source": "t"},
        {"packet_id": "p2", "audit_unit_id": uid, "teacher_proposal": "有冲突时选最新上传的文件即可。", "teacher_source": "t"},
    ]), ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "cand"
    cli("iterate", "--base", build_dir, "--feedback", fb, "--input", dev, "--out", out)
    rep = read_json(out / "iteration_report.json")
    decs = {d["packet_id"]: d["decision"] for d in rep["decisions"]}
    assert decs == {"p1": "reject", "p2": "reject"}
    assert path_digest(build_dir) == before  # base never modified
    assert read_json(out / "candidate_meta.json")["parent_sha256"] == before


def test_iterate_refuses_wrong_baseline_hash(build_dir, tmp_path):
    fb = tmp_path / "fb.json"
    p = _packet(build_dir, [])
    p["base_artifact_sha256"] = "0" * 64
    fb.write_text(json.dumps(p), encoding="utf-8")
    inp = tmp_path / "in.jsonl"
    inp.write_text("", encoding="utf-8")
    r = cli("iterate", "--base", build_dir, "--feedback", fb, "--input", inp, "--out", tmp_path / "c", check=False)
    assert r.returncode != 0 and "hash" in (r.stdout + r.stderr)
