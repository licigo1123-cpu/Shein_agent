#!/usr/bin/env python3
"""Pack the build & evaluation bundle from the committed tree (git HEAD).

    python3 scripts/make_bundle.py [--out dist]

The bundle is exactly the committed source + committed results/ plus three generated files:
BUNDLE_README.md (运行说明与交付物索引), BUNDLE_MANIFEST.json (per-file SHA-256, artifact root digest)
and the verification script.  Uncommitted files, local caches, runs/, var/, .venv and human_cases/
are never included.
"""
import argparse
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tarfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src" / "auditor" / "vendor"))
import artifact_hash  # noqa: E402

EXTRA = ["scripts/verify_bundle.py", "scripts/make_bundle.py"]  # shipped even if not yet committed


def git(*a):
    return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, check=True).stdout


def load(p):
    return json.loads((ROOT / p).read_text(encoding="utf-8"))


def facts():
    q = load("results/plugins/quality.json")["metrics"]
    ann = load("results/annotation/validate_annotations.json")["score7"]
    st = load("results/stress/summary.json")
    syn = load("results/synthetic/quality.json")["metrics"]
    meta = load("results/artifacts/build_meta.json")
    return {"dev": f"{q['correct']}/{q['all']}", "quality": q["quality"], "mrr": q["machine_review_rate"], "score7": ann,
            "stress": f"{st['correct']}/{st['total']}", "syn": f"{syn['correct']}/{syn['all']}",
            "entries": len(load("results/artifacts/artifact_manifest.json")["entries"]),
            "perception": meta.get("model_and_tool_config", {}).get("perception_version", "")}


README = """# AI 商品审核官 · 建设与评估产物包

- 源码版本：`{commit}`（{repo}，main 分支）
- 打包时间：{created}
- 执行协议：1.3.1；感知层版本：{perception}
- 随包结果：开发集 {dev}，quality {quality}，机审率 {mrr}；标注 score7 = {score7}；合成集 {syn}；压力集 {stress}

本包是上述提交的完整快照，另加本说明、`BUNDLE_MANIFEST.json`（逐文件 SHA-256 和产物根目录摘要）和校验脚本。
**不包含**主办方资料包：复现开发集结果时，请另外准备 `O2_AI商品审核官_资料包`。

---

## 1 交付物索引

| 学生包要求的内容 | 本包中的位置 | 说明 |
|---|---|---|
| 源码 | `src/engine/`（感知、视图、判定、能力函数库）<br>`src/auditor/`（五类命令、版本登记、插件框架、控制台） | 推理时只加载产物里的引擎副本 `results/artifacts/engine/`，与源码逐字节一致，由哈希绑定 |
| 依赖锁定 | `requirements.lock`（完整锁定，含传递依赖）<br>`requirements.txt` / `requirements-dev.txt`（直接依赖）<br>`Dockerfile`（参考镜像） | 验证环境：Python 3.11.16，macOS arm64，只用 CPU |
| 运行说明 | 本文件第 3、4 节；完整说明见 `README.md`；设计与局限见 `docs/DESIGN.md` | |
| SOP 与 policy | `results/artifacts/rules/<规则>/<版本>/sop.json`（字段 `sop` 和 `build_policy`，按学生包空模板的结构）<br>B001 两个版本：`results/artifacts/rules/B001/3.0/sop.json`、`.../3.1/sop.json` | 共 {entries} 份，每份带规则原文引用 `source_quotes` |
| 建设台账 | `results/artifacts/ledger.csv`（按学生包台账模板的列）<br>`results/ledger_evaluated.csv`（补上逐规则的评估列） | `ledger_base.csv` 为基线台账 |
| 可执行产物 | `results/artifacts/`：`artifact_manifest.json`（{entries} 个条目，含 rule_id / rule_version / artifact_version / path / sha256）、`rules/`（每条规则的 spec、SOP、原文）、`engine/`（引擎副本）、`dependency_graph.json`、`build_meta.json`（模型与工具配置） | 条目哈希和根目录摘要都按《产物目录哈希规范》，用官方 `artifact_hash.py` 计算 |
| 轨迹 | 构建轨迹：`results/artifacts/traces/build/<规则>_<版本>.json`<br>推理轨迹：`results/dev/predictions.jsonl.trace.jsonl`（逐单元判定步骤，`trace_id` 与输出一一对应）、`.journal.jsonl`、`.run.json`<br>迭代轨迹：`results/iteration/` | |
| 评估插件 | 插件 manifest：`config/plugins.json`<br>实现：`src/auditor/plugins/`（quality、grounding、compare）<br>插件框架：`src/auditor/evaluate.py`、`plugin_worker.py`（独立子进程、超时、只读副本）<br>报告：`results/plugins/` | |
| 其他结果 | `results/dev/`（开发集预测和官方校验输出）、`results/annotation/`（标注和官方校验）、`results/synthetic/`、`results/stress/`（自建测试集）、`results/impact/`（变更影响）、`results/resource_report.json`（资源） | |

---

## 2 命令适配器（按《执行与评分协议》第 1 节）

统一入口是 `./run.sh`，Docker 镜像中为 `/app/run.sh`。参数与协议完全一致：

| 协议命令 | 本包中的调用 |
|---|---|
| `build --rules RULES_JSONL --config CONFIG_JSON --out BUILD_DIR` | `./run.sh build --rules rules/rules.jsonl --config config/build_config.json --out BUILD_DIR` |
| `infer --input INPUT_JSONL --artifacts BUILD_DIR --out PREDICTIONS_JSONL` | `./run.sh infer --input INPUT_JSONL --artifacts results/artifacts --out PREDICTIONS_JSONL` |
| `annotate --input INPUT_JSONL --targets TARGETS_JSONL --artifacts BUILD_DIR --out ANNOTATIONS_JSONL` | `./run.sh annotate --input ... --targets ... --artifacts results/artifacts --out ...` |
| `iterate --base BUILD_DIR --feedback FEEDBACK_JSON --input REPAIR_JSONL --out CANDIDATE_DIR` | `./run.sh iterate --base results/artifacts --feedback ... --input ... --out CANDIDATE_DIR` |
| `evaluate --plugin PLUGIN_ID --inputs INPUT_JSONL --outputs PREDICTIONS_JSONL --references REFERENCES_JSONL --out REPORT_JSON` | `./run.sh evaluate --plugin quality --inputs ... --outputs ... --references ... --out ...`（PLUGIN_ID 取 `config/plugins.json` 中的 quality / grounding / compare） |

- build / infer / annotate / iterate 不读取参考答案；
- 图片 `relative_path` 相对任务 JSONL 所在目录解析；
- 推理只加载 `--artifacts` 指定的产物，引擎哈希不符即拒绝运行；
- 默认不联网、不调用大模型；可选的视觉复核在 `config/build_config.json` 中为 `off`。

---

## 3 在其他设备上复现

**环境要求**：Python 3.11 或 3.12（3.13 及以上暂无 onnxruntime 安装包）；已在 macOS arm64 上验证，Linux / x86 尚未实测；只用 CPU，不需要 GPU 和 API Key。在 Linux 上渲染测试图需要中文字体（如 `fonts-noto-cjk`）。

**方式 A：本机虚拟环境**

```bash
cd Shein_agent_bundle
python3.11 -m venv .venv && .venv/bin/pip install -r requirements.lock   # 需要联网，约 1–2 分钟
python3 scripts/verify_bundle.py --rebuild --rerun /path/to/O2_AI商品审核官_资料包
```

`requirements.lock` 锁定的是 macOS arm64 环境；在 Linux 或 x86 机器上若个别传递依赖装不上，改用 `pip install -r requirements-dev.txt`，直接依赖的版本相同。

**方式 B：Docker 参考镜像**

```bash
docker build -t shein-auditor .
docker run --rm -v /path/to/O2_AI商品审核官_资料包:/pkg:ro -v $PWD/out:/outputs shein-auditor \\
  infer --input /pkg/03_公开开发集/inputs/audit_inputs.jsonl --artifacts /app/results/artifacts --out /outputs/predictions.jsonl
```

**完整重新生成全部结果**（会覆盖 `results/`，适合在副本中运行）：

```bash
PKG=/path/to/O2_AI商品审核官_资料包 scripts/reproduce.sh
.venv/bin/python -m pytest -q tests
```

---

## 4 校验（`scripts/verify_bundle.py`）

| 级别 | 命令 | 检查内容 | 依赖 |
|---|---|---|---|
| 1 | `python3 scripts/verify_bundle.py` | 全部文件与 `BUNDLE_MANIFEST.json` 的 SHA-256 一致；产物根目录摘要；`artifact_manifest.json` 每个条目与实际字节一致 | 只需 Python 标准库 |
| 2 | 加 `--rebuild` | 从规则包重新构建，{entries} 个产物条目的哈希与随包产物逐一相同 | 安装依赖 |
| 3 | 加 `--rerun 资料包路径` | 用随包产物在开发集上冷启动重跑 infer、annotate、evaluate：结论、适用性、原因码、产物版本逐单元一致，证据坐标误差 ≤ 0.01，quality 与随包报告相同 | 安装依赖 + 资料包 |

所有重跑都写入临时目录，不修改 `results/`。退出码为 0 表示全部通过。

**打包机上的校验结果**：{verify_note}

---

## 5 需要说明的限制

- 只在 macOS arm64 上实际验证过；Linux / x86 和 `Dockerfile` 尚未实际运行。
- 只有安装依赖需要联网；运行时完全离线，OCR 模型随 rapidocr 安装包附带。
- 耗时数据（`results/resource_report.json`）来自 Apple M5，单机 CPU；其他机器会不同。
- 证据坐标来自 OCR，不同 CPU 架构上的 onnxruntime 可能有极小的数值差异，所以第 3 级校验对坐标留了 0.01 的容差；结论必须完全一致。
- 主办方资料包（规则原文以外的开发集、标注样例、校验工具）不随包分发。协议校验函数 `contracts.py`、`quality.py`、`artifact_hash.py` 原样附在 `src/auditor/vendor/`。
- 本包不含任何密钥、令牌或个人数据；`human_cases/`（人工用例照片）不在本包内。
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT.parent / "dist"))
    ap.add_argument("--verify-note", default="（打包后运行校验，见下方说明）")
    a = ap.parse_args()
    if git("status", "--porcelain", "--untracked-files=no").strip():
        sys.exit("已跟踪的文件有未提交的改动：请先提交，保证产物包与仓库提交一致")
    commit = git("rev-parse", "--short", "HEAD").decode().strip()
    name = f"Shein_agent_bundle_{commit}"
    out = Path(a.out).expanduser().resolve()
    stage = out / name
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True)
    tar = tarfile.open(fileobj=io.BytesIO(git("archive", "--format=tar", "HEAD")))
    tar.extractall(stage, filter="data")
    for rel in EXTRA:
        (stage / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, stage / rel)
    for junk in list(stage.rglob(".DS_Store")) + list(stage.rglob("__pycache__")):
        shutil.rmtree(junk) if junk.is_dir() else junk.unlink()
    f = facts()
    remote = git("remote", "get-url", "origin").decode().strip()
    (stage / "BUNDLE_README.md").write_text(README.format(
        commit=git("rev-parse", "HEAD").decode().strip(), repo=remote,
        created=datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        verify_note=a.verify_note, **f), encoding="utf-8")
    files = {str(p.relative_to(stage)).replace("\\", "/"): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in sorted(stage.rglob("*")) if p.is_file()}
    manifest = {"bundle": name, "commit": git("rev-parse", "HEAD").decode().strip(), "protocol_version": "1.3.1",
                "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "artifact_root_sha256": artifact_hash.tree_digest(stage / "results" / "artifacts"),
                "artifact_entries": f["entries"], "file_count": len(files), "files": files}
    (stage / "BUNDLE_MANIFEST.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    zpath = out / f"{name}.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(stage.rglob("*")):
            if p.is_file():
                zi = zipfile.ZipInfo(f"{name}/{p.relative_to(stage)}", date_time=(2026, 1, 1, 0, 0, 0))
                zi.external_attr = (0o755 if p.stat().st_mode & 0o111 else 0o644) << 16
                zi.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(zi, p.read_bytes())
    digest = hashlib.sha256(zpath.read_bytes()).hexdigest()
    (out / f"{name}.zip.sha256").write_text(f"{digest}  {zpath.name}\n")
    print(json.dumps({"bundle_dir": str(stage), "zip": str(zpath), "zip_sha256": digest, "files": len(files),
                      "artifact_root_sha256": manifest["artifact_root_sha256"]}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
