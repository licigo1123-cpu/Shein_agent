"""Build: completeness, determinism, per-rule isolation, resume, version coexistence, impact."""
import csv
import json

from artifact_hash import path_digest
from conftest import ROOT, cli, rows

from auditor.build import impact, run_build, version_diff
from auditor.io import read_json


def test_full_build_has_all_rules(build_dir):
    man = read_json(build_dir / "artifact_manifest.json")["entries"]
    keys = {(e["rule_id"], e["rule_version"]) for e in man}
    assert len(keys) == 62 and ("B001", "3.0") in keys and ("B001", "3.1") in keys
    assert {k[0] for k in keys if k[0] != "B001"} == {f"R{i:03d}" for i in range(1, 61)}
    for e in man:  # every entry hash verifies with the public hash spec
        assert path_digest(build_dir / e["path"]) == e["sha256"]
    ledger = list(csv.DictReader(open(build_dir / "ledger.csv", encoding="utf-8")))
    assert len(ledger) == 60


def test_rebuild_is_deterministic(build_dir, tmp_path):
    out = tmp_path / "again"
    cli("build", "--rules", ROOT / "rules/rules.jsonl", "--config", ROOT / "config/build_config.json", "--out", out)
    assert (out / "artifact_manifest.json").read_bytes() == (build_dir / "artifact_manifest.json").read_bytes()


def test_bad_records_are_isolated(tmp_path):
    good = (ROOT / "rules/rules.jsonl").read_text(encoding="utf-8").splitlines()
    bad = good[:3] + ["{not json", '{"version": "3.0", "rule_text": "x"}', '{"rule_id": "R999", "version": "1", "rule_text": "x"}']
    p = tmp_path / "rules.jsonl"
    p.write_text("\n".join(bad) + "\n", encoding="utf-8")
    meta = run_build(p, ROOT / "config/build_config.json", tmp_path / "out")
    errs = read_json(tmp_path / "out/build_errors.json")["errors"]
    assert meta["counts"]["built"] == 3
    assert {e["line"] for e in errs} == {4, 5, 6}


def test_failed_rule_does_not_block_others_and_resume_completes(tmp_path):
    out = tmp_path / "out"
    meta = run_build(ROOT / "rules/rules.jsonl", ROOT / "config/build_config.json", out, fail_rules=("R007@3.0",))
    st = read_json(out / "build_state.json")["rules"]
    assert st["R007@3.0"]["status"] == "error" and meta["counts"]["built"] == 61
    assert not (out / "rules/R007/3.0").exists()
    meta = run_build(ROOT / "rules/rules.jsonl", ROOT / "config/build_config.json", out)
    assert meta["counts"]["built"] == 62 and meta["counts"]["error"] == 0


def test_b001_versions_coexist_with_their_own_threshold(build_dir):
    d = version_diff(build_dir, "B001", "3.0", "3.1")
    assert d["param_changes"]["threshold_mm"] == [100, 80]
    s30 = read_json(build_dir / "rules/B001/3.0/spec.json")
    s31 = read_json(build_dir / "rules/B001/3.1/spec.json")
    assert s30["params"]["threshold_mm"] == 100 and s31["params"]["threshold_mm"] == 80


def test_impact_of_single_rule_change(build_dir, tmp_path):
    src = rows(ROOT / "rules/rules.jsonl")
    for r in src:
        if r["rule_id"] == "R015":
            r["rule_text"] += "（修订：补充说明）"
    p = tmp_path / "rules.jsonl"
    p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in src), encoding="utf-8")
    out = tmp_path / "b2"
    cli("build", "--rules", p, "--config", ROOT / "config/build_config.json", "--out", out, "--reuse", build_dir)
    rep = impact(build_dir, out)
    assert rep["affected"] == ["R015@3.0"]
    assert rep["changed_engine_files"] == []
    assert sum(r["status"] == "reused" for r in rep["rules"]) == 61
