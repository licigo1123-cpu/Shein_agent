import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "src" / "auditor" / "vendor"), str(ROOT / "tests")]


def _package_dir():
    cands = [os.environ.get("AUDIT_PACKAGE_DIR"), ROOT / "data" / "package", ROOT.parent / "O2_AI商品审核官_资料包",
             Path.home() / "Downloads" / "O2_AI商品审核官_资料包"]
    for c in cands:
        if c and (Path(c) / "03_公开开发集" / "inputs" / "audit_inputs.jsonl").exists():
            return Path(c)
    return None


PKG = _package_dir()
needs_pkg = pytest.mark.skipif(PKG is None, reason="资料包未找到：设置 AUDIT_PACKAGE_DIR")


def cli(*args, env=None, check=True):
    e = dict(os.environ)
    e["PYTHONPATH"] = str(ROOT / "src")
    e.update(env or {})
    r = subprocess.run([sys.executable, "-B", "-m", "auditor.cli", *map(str, args)], cwd=ROOT, env=e, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise AssertionError(f"cli {args} failed rc={r.returncode}\n{r.stdout}\n{r.stderr}")
    return r


def rows(p):
    return [json.loads(l) for l in Path(p).read_text(encoding="utf-8").splitlines() if l.strip()]


@pytest.fixture(scope="session")
def build_dir(tmp_path_factory):
    out = tmp_path_factory.mktemp("build") / "b"
    cli("build", "--rules", ROOT / "rules" / "rules.jsonl", "--config", ROOT / "config" / "build_config.json", "--out", out)
    return out


@pytest.fixture(scope="session")
def dev_preds(build_dir, tmp_path_factory):
    if PKG is None:
        pytest.skip("no package")
    out = tmp_path_factory.mktemp("dev") / "predictions.jsonl"
    cli("infer", "--input", PKG / "03_公开开发集/inputs/audit_inputs.jsonl", "--artifacts", build_dir, "--out", out)
    return out


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_HOME", str(tmp_path / "home"))
