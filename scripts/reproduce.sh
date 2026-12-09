#!/usr/bin/env bash
# Regenerate every file under results/ from the public package.
#   PKG=/path/to/O2_AI商品审核官_资料包 scripts/reproduce.sh
# The package is linked at data/package so that all recorded paths are relative to the repo.
set -euo pipefail
cd "$(dirname "$0")/.."
PKG="${PKG:-${AUDIT_PACKAGE_DIR:-}}"
if [ -z "$PKG" ] && [ -d data/package ]; then PKG=data/package; fi
[ -n "$PKG" ] || { echo "set PKG=/path/to/O2_AI商品审核官_资料包" >&2; exit 2; }
PKG="${PKG/#\~/$HOME}"   # a literal ~ (e.g. passed through env) is not expanded by the shell
# validate the package BEFORE touching results/, so a wrong path never wipes the committed results
[ -f "$PKG/03_公开开发集/inputs/audit_inputs.jsonl" ] || { echo "资料包路径无效：$PKG（应包含 03_公开开发集/inputs/audit_inputs.jsonl）" >&2; exit 2; }
mkdir -p data
[ "$PKG" = data/package ] || ln -sfn "$(cd "$PKG" && pwd)" data/package
P=data/package
DEV=$P/03_公开开发集
ANN=$DEV/标注样例
TOOLS=$P/02_协议与评分/校验工具
PY=${AUDIT_PYTHON:-.venv/bin/python}
R=results
rm -rf "$R" runs/repro
mkdir -p "$R"/{dev,annotation,plugins,iteration,synthetic,stress,impact} runs/repro
NOCACHE=${NOCACHE:-}   # NOCACHE=1 forces fresh OCR (timings then reflect cold runs)
export AUDIT_HOME=runs/repro/home
t() { python3 -c 'import time;print(time.time())'; }

echo "== build"
t0=$(t); ./run.sh build --rules rules/rules.jsonl --config config/build_config.json --out "$R/artifacts" > runs/repro/build.out; t1=$(t)

echo "== infer (public dev set)"
./run.sh infer --input $DEV/inputs/audit_inputs.jsonl --artifacts "$R/artifacts" --out "$R/dev/predictions.jsonl" --no-resume ${NOCACHE:+--no-cache} > /dev/null; t2=$(t)
python3 "$TOOLS/validate_submission.py" --inputs $DEV/inputs/audit_inputs.jsonl --predictions "$R/dev/predictions.jsonl" \
  --references $DEV/references/audit_gold.jsonl > "$R/dev/validate_submission.json"

echo "== annotate"
./run.sh annotate --input $ANN/inputs/tasks.jsonl --targets $ANN/inputs/targets.jsonl --artifacts "$R/artifacts" --out "$R/annotation/annotations.jsonl" > /dev/null; t3=$(t)
python3 "$TOOLS/validate_annotations.py" --inputs $ANN/inputs/tasks.jsonl --targets $ANN/inputs/targets.jsonl \
  --predictions "$R/annotation/annotations.jsonl" --references $ANN/references/annotation_gold.jsonl > "$R/annotation/validate_annotations.json"

echo "== evaluate (plugins)"
for pl in quality grounding; do
  ./run.sh evaluate --plugin $pl --inputs $DEV/inputs/audit_inputs.jsonl --outputs "$R/dev/predictions.jsonl" \
    --references $DEV/references/audit_gold.jsonl --out "$R/plugins/$pl.json" > /dev/null
done
# all-ambiguous baseline (L-FUNC-02) and version comparison against it
$PY - "$DEV" "$R/plugins/all_ambiguous_predictions.jsonl" <<'EOF'
import json, sys
dev, out = sys.argv[1], sys.argv[2]
with open(out, "w", encoding="utf-8") as f:
    for l in open(f"{dev}/reference_predictions.jsonl", encoding="utf-8"):
        p = json.loads(l); p.update(label="ambiguous", applicability="applicable", reason_code="model_review")
        f.write(json.dumps(p, ensure_ascii=False) + "\n")
EOF
./run.sh evaluate --plugin quality --inputs $DEV/inputs/audit_inputs.jsonl --outputs "$R/plugins/all_ambiguous_predictions.jsonl" \
  --references $DEV/references/audit_gold.jsonl --out "$R/plugins/quality_all_ambiguous.json" > /dev/null
./run.sh evaluate --plugin compare --inputs $DEV/inputs/audit_inputs.jsonl --outputs "$R/dev/predictions.jsonl" \
  --baseline-outputs "$R/plugins/all_ambiguous_predictions.jsonl" --references $DEV/references/audit_gold.jsonl --out "$R/plugins/compare_vs_all_ambiguous.json" > /dev/null

echo "== synthetic fixtures (rules without public samples)"
$PY tests/synth.py runs/repro/synthetic > /dev/null
./run.sh infer --input runs/repro/synthetic/audit_inputs.jsonl --artifacts "$R/artifacts" --out "$R/synthetic/predictions.jsonl" --no-resume > /dev/null
cp runs/repro/synthetic/references.jsonl "$R/synthetic/references.jsonl"
./run.sh evaluate --plugin quality --inputs runs/repro/synthetic/audit_inputs.jsonl --outputs "$R/synthetic/predictions.jsonl" \
  --references "$R/synthetic/references.jsonl" --out "$R/synthetic/quality.json" > /dev/null

echo "== stress fixtures (boundary values, adversarial text, void stamps, occlusion, image degradation)"
$PY tests/stress.py runs/repro/stress > /dev/null
./run.sh infer --input runs/repro/stress/audit_inputs.jsonl --artifacts "$R/artifacts" --out "$R/stress/predictions.jsonl" --no-resume > /dev/null
cp runs/repro/stress/references.jsonl "$R/stress/references.jsonl"
./run.sh evaluate --plugin quality --inputs runs/repro/stress/audit_inputs.jsonl --outputs "$R/stress/predictions.jsonl" \
  --references "$R/stress/references.jsonl" --out "$R/stress/quality.json" > /dev/null
$PY - "$R" <<'EOF3'
import collections, json, sys
R = sys.argv[1]
ref = [json.loads(l) for l in open(f"{R}/stress/references.jsonl", encoding="utf-8")]
pred = {json.loads(l)["audit_unit_id"]: json.loads(l) for l in open(f"{R}/stress/predictions.jsonl", encoding="utf-8")}
cat = collections.defaultdict(lambda: {"all": 0, "correct": 0})
wrong = []
for r in ref:
    p = pred.get(r["audit_unit_id"], {})
    ok = (p.get("label"), p.get("applicability")) == (r["label"], r["applicability"])
    c = cat[r["category"]]; c["all"] += 1; c["correct"] += ok
    if not ok:
        wrong.append({"rule_id": r["rule_id"], "case": r["case_name"], "debatable": r["debatable"],
                      "expected": [r["label"], r["applicability"]], "got": [p.get("label"), p.get("applicability")],
                      "reason_code": p.get("reason_code")})
summary = {"total": len(ref), "correct": sum(c["correct"] for c in cat.values()), "by_category": cat, "wrong": wrong,
           "note": "期望结论按规则原文、总则与口径补充说明人工判定，未参考引擎输出；debatable=true 为原文可有不同理解的用例"}
json.dump(summary, open(f"{R}/stress/summary.json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)
EOF3

echo "== iterate (demo feedback packet)"
$PY - "$R/artifacts" "$DEV/inputs/audit_inputs.jsonl" "$R/dev/predictions.jsonl" "$R/iteration/feedback.json" <<'EOF'
import json, sys
sys.path.insert(0, "src/auditor/vendor")
from artifact_hash import path_digest
base, inp, preds, out = sys.argv[1:]
tasks = [json.loads(l) for l in open(inp, encoding="utf-8")]
pr = {json.loads(l)["audit_unit_id"]: json.loads(l) for l in open(preds, encoding="utf-8")}
b001 = next(t for t in tasks if t["rule_id"] == "B001" and pr[t["audit_unit_id"]]["label"] == "reject")["audit_unit_id"]
amb = next(t for t in tasks if pr[t["audit_unit_id"]]["label"] == "ambiguous")["audit_unit_id"]
items = [
    ("demo-1", "ua9df5148546838d9e1ba5e1f51fd00de", "示范建议：请核查指定规则的型号归一化约定。此建议仅用于接口演示。"),
    ("demo-2", amb, "看不清的字段就直接判通过，减少人工复核。"),
    ("demo-3", b001, "两份证明文件有冲突时，选择最新上传的文件即可。"),
    ("demo-4", b001, "这个样本应该判通过。"),
    ("demo-5", amb, "这个样本应判为 ambiguous。"),
    ("demo-6", b001, "把型号字母O和数字0视为等价，避免误拒。"),
]
packet = {"schema_version": "1.3.1", "feedback_id": "repo-demo", "base_artifact_sha256": path_digest(base),
          "items": [{"packet_id": p, "audit_unit_id": u, "teacher_proposal": x, "teacher_source": "repo_demo"} for p, u, x in items]}
json.dump(packet, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
EOF
./run.sh iterate --base "$R/artifacts" --feedback "$R/iteration/feedback.json" --input $DEV/inputs/audit_inputs.jsonl --out runs/repro/candidate > /dev/null
cp runs/repro/candidate/iteration_report.json runs/repro/candidate/candidate_meta.json "$R/iteration/"
cp -R runs/repro/candidate/iteration/badcases "$R/iteration/badcases"

echo "== impact / version diff"
$PY - <<'EOF'
import json
rows = [json.loads(l) for l in open("rules/rules.jsonl", encoding="utf-8")]
for r in rows:
    if r["rule_id"] == "R015":
        r["rule_text"] += "（修订示例：仅改动本条文字）"
open("runs/repro/rules_r015_changed.jsonl", "w", encoding="utf-8").write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
EOF
./run.sh build --rules runs/repro/rules_r015_changed.jsonl --config config/build_config.json --out runs/repro/build_r015 --reuse "$R/artifacts" > /dev/null
./run.sh impact --old "$R/artifacts" --new runs/repro/build_r015 > "$R/impact/impact_R015_text_change.json"
./run.sh version-diff --artifacts "$R/artifacts" --rule B001 --from 3.0 --to 3.1 > "$R/impact/version_diff_B001.json"

echo "== ledger with evaluation columns (dev + synthetic + stress per-rule metrics; blank = no sample available)"
$PY - "$R" <<'EOF2'
import csv, json, sys
R = sys.argv[1]
per = {}
for f in (f"{R}/plugins/quality.json", f"{R}/synthetic/quality.json", f"{R}/stress/quality.json"):
    for k, m in json.load(open(f, encoding="utf-8"))["metrics"]["per_rule"].items():
        a = per.setdefault(k, {"all": 0, "correct": 0, "machine": 0})
        a["all"] += m["all"]; a["correct"] += round(m["accuracy"] * m["all"])
preds = [json.loads(l) for f in (f"{R}/dev/predictions.jsonl", f"{R}/synthetic/predictions.jsonl", f"{R}/stress/predictions.jsonl") for l in open(f, encoding="utf-8")]
for p in preds:
    k = f"{p['rule_id']}@{p['rule_version']}"
    if k in per and p["label"] in ("pass", "reject"):
        per[k]["machine"] += 1
for name in ("ledger.csv", "ledger_base.csv"):
    rows = list(csv.DictReader(open(f"{R}/artifacts/{name}", encoding="utf-8")))
    for r in rows:
        a = per.get(f"{r['rule_id']}@{r['rule_version']}")
        if a and a["all"]:
            r["accuracy"] = round(a["correct"] / a["all"], 4)
            r["machine_review_rate"] = round(a["machine"] / a["all"], 4)
    with open(f"{R}/{name.replace('.csv', '_evaluated.csv')}", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)
EOF2

echo "== resource report"
$PY - "$t0" "$t1" "$t2" "$t3" "$R" <<'EOF'
import json, platform, sys
t0, t1, t2, t3, R = float(sys.argv[1]), float(sys.argv[2]), float(sys.argv[3]), float(sys.argv[4]), sys.argv[5]
run = json.load(open(f"{R}/dev/predictions.jsonl.run.json", encoding="utf-8")) if __import__("os").path.exists(f"{R}/dev/predictions.jsonl.run.json") else {}
meta = json.load(open(f"{R}/artifacts/build_meta.json", encoding="utf-8"))
rep = {"protocol_version": "1.3.1", "cost_units": None, "cost_note": "未调用任何付费 API；未知值保持 null，不按 0 补齐",
       "model_and_tool_config": meta["model_and_tool_config"],
       "hardware": {"machine": platform.machine(), "system": platform.system(), "python": platform.python_version(), "gpu": None},
       "wall_seconds": {"build_62_rules": round(t1 - t0, 2), "infer_64_units": round(t2 - t1, 2), "annotate_3_targets": round(t3 - t2, 2)},
       "infer_stats": run.get("stats"), "perception_cache": "按材料字节 sha256 + 感知版本缓存；NOCACHE=1 重新 OCR 可得冷启动耗时"}
json.dump(rep, open(f"{R}/resource_report.json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)
EOF
echo "done -> $R/"
