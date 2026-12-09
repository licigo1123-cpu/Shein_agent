"""human_cases: CSV + uploaded images -> tasks, blind-test locking, agreement report."""
import csv
import json
import shutil
from pathlib import Path

import pytest

from conftest import ROOT, cli
from auditor.human_cases import CaseError, parse_images, parse_params, run_cases

ART = ROOT / "results" / "artifacts"
H = ["用例编号", "规则", "规则版本", "审核日期", "包装图片", "证明图片", "申报参数", "期望结论", "期望适用性", "备注"]
B001 = "market=Q; category=桌面灯; power_mode=可充电; declared_model=EDU-753; package_longest_edge_mm=150"

pytestmark = pytest.mark.skipif(not (ART / "artifact_manifest.json").exists(), reason="results/artifacts missing")


def _folder(tmp_path, rows, encoding="utf-8-sig"):
    d = tmp_path / "hc"
    (d / "images").mkdir(parents=True)
    _examples(d / "images")
    _write(d, rows, encoding)
    return d


def _examples(dst):
    from stress import L, render
    render(dst / "示例_件数正确.png", [L("件数：2件")], seed=101)
    render(dst / "示例_件数为零.png", [L("件数：0件")], seed=102)
    render(dst / "示例_型号.png", [L("型号：EDU-753", "材料编号：QLAB-753826")], seed=103)
    render(dst / "示例_证明.png", [L("材料编号：QLAB-753826", "覆盖型号：EDU-753", "有效起始日：2029-01-01",
                                    "有效截止日：2029-12-31")], header="证明文件  /  第 1 页", seed=104)


def _write(d, rows, encoding="utf-8-sig"):
    with open(d / "cases.csv", "w", encoding=encoding, newline="") as f:
        w = csv.writer(f)
        w.writerow(H)
        w.writerows(rows)


def _run(d, **kw):
    return run_cases(d, ART, progress=lambda *_: None, **kw)


def test_parse_params_and_images():
    assert parse_params("declared_model=EDU-753; package_longest_edge_mm=150；scenario.is_practice_box=是") == \
        {"declared_model": "EDU-753", "package_longest_edge_mm": 150, "scenario": {"is_practice_box": True}}
    assert parse_params('{"a": 1}') == {"a": 1}
    assert parse_images("a.png; 侧面.jpg@left") == [("a.png", "front"), ("侧面.jpg", "left")]
    for bad in ("declared_model", "Bad-Key=1"):
        with pytest.raises(CaseError):
            parse_params(bad)
    for bad in ("../x.png", "a.png@sideways"):
        with pytest.raises(CaseError):
            parse_images(bad)


def test_agreement_errors_and_observe_only(tmp_path):
    d = _folder(tmp_path, [
        ["a1", "R015", "", "2027-03-01", "示例_件数正确.png", "", "", "通过", "适用", ""],
        ["a2", "R015", "", "2027-03-01", "示例_件数为零.png", "", "", "通过", "", "期望故意写错"],
        ["a3", "B001", "3.1", "2029-07-12", "示例_型号.png", "示例_证明.png", B001, "通过", "适用", ""],
        ["o1", "R015", "", "", "示例_件数为零.png", "", "", "", "", "只观察"],
        ["e1", "R999", "", "", "示例_件数正确.png", "", "", "", "", ""],
        ["e2", "R015", "", "2027/03/01", "示例_件数正确.png", "", "", "", "", ""],
        ["e3", "R015", "", "", "不存在.png", "", "", "", "", ""],
        ["e4", "R015", "", "", "示例_件数正确.png", "", "", "大概行", "", ""],
        ["a1", "R015", "", "", "示例_件数正确.png", "", "", "", "", "重复编号"],
    ])
    s, rows, problems = _run(d)
    by = {r["id"]: r for r in rows}
    assert by["a2"]["verdict"] == "不一致" and by["a3"]["verdict"] == "一致" and by["o1"]["verdict"] == "仅观察"
    assert "a1" not in by  # duplicate ids are both dropped
    assert {p["id"] for p in problems} == {"e1", "e2", "e3", "e4", "a1"}
    assert s["disagree"] == 1 and s["observe_only"] == 1
    tasks = [json.loads(x) for x in (d / "out" / "tasks.jsonl").read_text().splitlines()]
    a3 = next(t for t in tasks if t["audit_unit_id"] == "h-a3")
    assert [m["role"] for m in a3["materials"]] == ["package_photos", "certificate_pages"]
    assert all((d / "out" / m["relative_path"]).exists() for m in a3["materials"])
    assert (d / "out" / "report.md").exists() and (d / "out" / "report.csv").read_bytes().startswith(b"\xef\xbb\xbf")


def test_lock_detects_edit_after_run_and_relock(tmp_path):
    row = ["k1", "R015", "", "2027-03-01", "示例_件数为零.png", "", "", "通过", "适用", ""]
    d = _folder(tmp_path, [row])
    _, rows, _ = _run(d)
    assert rows[0]["lock"] == "new" and rows[0]["verdict"] == "不一致"
    _, rows, _ = _run(d)
    assert rows[0]["lock"] == "ok"
    _write(d, [row[:7] + ["不通过"] + row[8:]])  # change the answer after seeing the result
    s, rows, _ = _run(d)
    assert rows[0]["lock"] == "changed" and s["changed_after_lock"] == 1
    assert "锁定后被修改" in (d / "out" / "report.md").read_text()
    shutil.copy(d / "images" / "示例_件数正确.png", d / "images" / "示例_件数为零.png")  # swapping the image also counts
    _, rows, _ = _run(d)
    assert rows[0]["lock"] == "changed"
    _, rows, _ = _run(d, relock=True)
    lock = json.loads((d / "locks.json").read_text())["k1"]
    assert rows[0]["lock"] == "relocked" and lock["relocked"] and lock["first_locked_at"] <= lock["locked_at"]
    _, rows, _ = _run(d)
    assert rows[0]["lock"] == "ok"


def test_gbk_csv_and_cli(tmp_path):
    d = _folder(tmp_path, [["g1", "R015", "", "2027-03-01", "示例_件数正确.png", "", "", "通过", "", ""]], encoding="gb18030")
    r = cli("cases", "--dir", d, "--artifacts", ART)
    assert "一致 1" in r.stdout
    assert (d / "规则参数对照.md").read_text().count("| R0") > 40
    r = cli("cases", "--dir", tmp_path / "fresh", "--artifacts", ART, check=False)
    assert r.returncode == 2 and "cases.csv" in r.stderr  # first run creates the skeleton and stops
    assert (tmp_path / "fresh" / "images").is_dir() and (tmp_path / "fresh" / "规则参数对照.md").exists()
    assert (tmp_path / "fresh" / "cases.csv").read_text(encoding="utf-8-sig").startswith("用例编号,规则")
