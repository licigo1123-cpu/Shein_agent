#!/usr/bin/env python3
"""Verify a build & evaluation bundle on another machine.

    python3 scripts/verify_bundle.py                      # level 1: file integrity + artifact hashes (stdlib only)
    python3 scripts/verify_bundle.py --rebuild            # + rebuild all rules, compare the 62 entry hashes
    python3 scripts/verify_bundle.py --rerun PKG_DIR      # + re-run infer/annotate/evaluate on the public dev set
                                                          #   with the shipped artifacts and compare with results/

Levels 2-3 need the dependencies (requirements.lock).  Nothing under results/ is modified: every rerun
writes to a temporary directory.  Exit code 0 = all checks passed.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src" / "auditor" / "vendor"))
import artifact_hash  # noqa: E402  (organiser's reference implementation, vendored unchanged)

ART = ROOT / "results" / "artifacts"
OK, BAD = "通过", "失败"
failures = []


def check(name, cond, detail=""):
    print(f"  [{OK if cond else BAD}] {name}" + (f"：{detail}" if detail else ""))
    if not cond:
        failures.append(name)


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def run(*args, env=None):
    e = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    e.update(env or {})
    r = subprocess.run([str(ROOT / "run.sh"), *map(str, args)], cwd=ROOT, env=e, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"命令失败：run.sh {' '.join(map(str, args))}\n{r.stdout}\n{r.stderr}")
    return r


def entries(build_dir):
    return {(e["rule_id"], e["rule_version"]): e for e in json.loads((Path(build_dir) / "artifact_manifest.json").read_text())["entries"]}


def rows(p):
    return [json.loads(l) for l in Path(p).read_text(encoding="utf-8").splitlines() if l.strip()]


# ------------------------------------------------------------------ level 1
def level1():
    print("1. 文件完整性与产物哈希")
    man = json.loads((ROOT / "BUNDLE_MANIFEST.json").read_text(encoding="utf-8"))
    files = man["files"]
    bad = [p for p, h in files.items() if not (ROOT / p).is_file() or sha(ROOT / p) != h]
    check(f"{len(files)} 个文件的 SHA-256 与清单一致", not bad, f"不一致或缺失 {len(bad)} 个：{bad[:5]}" if bad else "")
    extra = [str(p.relative_to(ROOT)) for p in (ROOT / "results" / "artifacts").rglob("*") if p.is_file()
             and str(p.relative_to(ROOT)) not in files]
    check("产物目录没有清单以外的文件", not extra, f"{extra[:5]}" if extra else "")
    root = artifact_hash.tree_digest(ART)
    check("产物根目录摘要（官方 artifact_hash.py）", root == man["artifact_root_sha256"], root)
    ents = entries(ART)
    wrong = [k for k, e in ents.items() if artifact_hash.path_digest(ART / e["path"]) != e["sha256"]]
    check(f"artifact_manifest.json 的 {len(ents)} 个条目与实际字节一致", not wrong, f"{wrong[:5]}" if wrong else "")


# ------------------------------------------------------------------ level 2
def level2(tmp):
    print("2. 重新构建，对比产物条目哈希")
    out = Path(tmp) / "rebuild"
    run("build", "--rules", ROOT / "rules" / "rules.jsonl", "--config", ROOT / "config" / "build_config.json", "--out", out)
    a, b = entries(ART), entries(out)
    same = sum(a[k]["sha256"] == b.get(k, {}).get("sha256") for k in a)
    check(f"重建后 {len(a)} 个规则产物的哈希与随包产物一致", same == len(a) and len(a) == len(b), f"{same}/{len(a)} 一致")


# ------------------------------------------------------------------ level 3
def _decision(p):
    return (p.get("execution_status"), p.get("label"), p.get("applicability"), p.get("reason_code"), p.get("artifact_version"))


def _boxes_close(a, b, tol=0.01):
    ea, eb = a.get("evidence") or [], b.get("evidence") or []
    if len(ea) != len(eb):
        return False
    for x, y in zip(ea, eb):
        if (x["material_id"], x["page_index"]) != (y["material_id"], y["page_index"]):
            return False
        bx, by = x.get("bbox"), y.get("bbox")
        if (bx is None) != (by is None) or bx and any(abs(u - v) > tol for u, v in zip(bx, by)):
            return False
    return True


def level3(tmp, pkg):
    print("3. 用随包产物在公开开发集上重跑并对比")
    pkg = Path(pkg).expanduser()
    dev = pkg / "03_公开开发集"
    if not (dev / "inputs" / "audit_inputs.jsonl").exists():
        raise SystemExit(f"资料包路径无效：{pkg}")
    env = {"AUDIT_HOME": str(Path(tmp) / "home"), "AUDIT_CACHE_DIR": str(Path(tmp) / "cache")}  # cold: no cached OCR
    pred = Path(tmp) / "predictions.jsonl"
    run("infer", "--input", dev / "inputs" / "audit_inputs.jsonl", "--artifacts", ART, "--out", pred, "--no-resume", env=env)
    old = {p["audit_unit_id"]: p for p in rows(ROOT / "results" / "dev" / "predictions.jsonl")}
    new = {p["audit_unit_id"]: p for p in rows(pred)}
    dec = [u for u in old if _decision(old[u]) != _decision(new.get(u, {}))]
    check(f"{len(old)} 个单元的结论、适用性、原因码、产物版本与随包结果一致", not dec and len(new) == len(old),
          f"不同 {len(dec)} 个：{dec[:3]}" if dec else "")
    box = [u for u in old if u in new and not _boxes_close(old[u], new[u])]
    check("证据材料、页码一致，坐标误差 ≤ 0.01", not box, f"不同 {len(box)} 个（OCR 平台差异时可能出现）" if box else "")
    rep = Path(tmp) / "quality.json"
    run("evaluate", "--plugin", "quality", "--inputs", dev / "inputs" / "audit_inputs.jsonl", "--outputs", pred,
        "--references", dev / "references" / "audit_gold.jsonl", "--out", rep, env=env)
    m = json.loads(rep.read_text())["metrics"]
    check("quality 插件：重跑结果的 quality 与随包报告一致",
          m.get("quality") == json.loads((ROOT / "results" / "plugins" / "quality.json").read_text())["metrics"].get("quality"),
          f"quality={m.get('quality')}，正确 {m.get('correct')}/{m.get('all')}")
    ann = dev / "标注样例"
    out = Path(tmp) / "annotations.jsonl"
    run("annotate", "--input", ann / "inputs" / "tasks.jsonl", "--targets", ann / "inputs" / "targets.jsonl",
        "--artifacts", ART, "--out", out, env=env)
    key = lambda r: (r["annotation_id"], r["status"], r.get("label"), json.dumps(r.get("value"), ensure_ascii=False))
    a, b = sorted(map(key, rows(ROOT / "results" / "annotation" / "annotations.jsonl"))), sorted(map(key, rows(out)))
    check("标注输出（目标、状态、结论、取值）与随包结果一致", a == b)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rebuild", action="store_true")
    ap.add_argument("--rerun", metavar="PKG_DIR")
    a = ap.parse_args()
    level1()
    if a.rebuild or a.rerun:
        with tempfile.TemporaryDirectory() as tmp:
            if a.rebuild:
                level2(tmp)
            if a.rerun:
                level3(tmp, a.rerun)
    print("\n全部检查通过" if not failures else f"\n{len(failures)} 项失败：{failures}")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
