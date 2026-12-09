# AI 商品审核官（O2 赛题实现）

按执行协议 1.3.1 实现的规则驱动审核系统，包括：

- 五类命令适配器（build / infer / annotate / iterate / evaluate）
- 本地可操作控制台
- 三个评估插件
- 可复跑的结果文件

感知全部在本地完成：RapidOCR（PP-OCR ONNX）负责文字，OpenCV 负责标签框、遮挡、标记和连接线。**不需要任何 API Key 或 GPU。**

![技术架构](docs/architecture.png)

> 架构图源文件：[docs/architecture.svg](docs/architecture.svg)

| 公开开发集（64 单元） | 结果 |
|---|---|
| 官方 `validate_submission.py` | correct 64/64，invalid 0，quality 1.0 |
| 官方 `validate_annotations.py`（3 个标注目标） | score7 = 7.0 |
| 全 ambiguous 基线（L-FUNC-02） | correct 12，accuracy 0.1875，quality 0.13125（与协议一致） |
| 自建合成夹具（11 条无公开样例的规则，20 单元） | 20/20 |
| 自建压力测试集（25 条规则，81 单元：边界值、适用性、证明文件、对抗注入、图像退化） | 81/81 |
| pytest | 37 passed |

> 公开开发集只覆盖 11 个规则组，其余规则仅靠合成夹具和规则原文验证，隐藏集上的表现以组织方评测为准，见 [docs/DESIGN.md](docs/DESIGN.md) 第 7 节「已知局限」。

---

## 1. 安装依赖

需要 Python 3.11（已在 3.11.16 / macOS arm64 上测试；Python 3.13 及以上暂无 onnxruntime 轮子）。

```bash
python3.11 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt     # 运行时依赖见 requirements.txt，完整锁定见 requirements.lock
```

OCR 模型文件随 `rapidocr` 包一起安装，首次运行无需联网下载。`run.sh` 会自动使用 `.venv/bin/python`；也可以用 `AUDIT_PYTHON=/path/to/python` 指定解释器。

Docker 参考镜像（入口 `/app/run.sh`，与资料包 04 的参考执行器约定一致）：

```bash
docker build -t shein-agent .
```

## 2. 五类命令入口

统一入口是 `./run.sh <子命令> ...`，参数与《执行与评分协议》一致。下面以资料包路径 `$PKG` 为例：

```bash
PKG=/path/to/O2_AI商品审核官_资料包
```

```bash
# build：规则 → 可执行产物（逐规则 spec/SOP/原文、manifest、依赖图、60 条台账、构建轨迹）
./run.sh build --rules rules/rules.jsonl --config config/build_config.json --out runs/build
```

```bash
# infer：审核单元 → predictions.jsonl（另写 .trace.jsonl 轨迹、.journal.jsonl 续跑日志、.run.json）
./run.sh infer --input $PKG/03_公开开发集/inputs/audit_inputs.jsonl --artifacts runs/build --out runs/dev/predictions.jsonl
```

```bash
# annotate：标注目标 → annotations.jsonl
./run.sh annotate --input $PKG/03_公开开发集/标注样例/inputs/tasks.jsonl --targets $PKG/03_公开开发集/标注样例/inputs/targets.jsonl --artifacts runs/build --out runs/ann/annotations.jsonl
```

```bash
# iterate：教师反馈包 → 候选产物目录（基线不修改；附 iteration_report.json 与 badcases）
./run.sh iterate --base runs/build --feedback results/iteration/feedback.json --input $PKG/03_公开开发集/inputs/audit_inputs.jsonl --out runs/candidate
```

```bash
# evaluate：插件 quality | grounding | compare（compare 需 --baseline-outputs）
./run.sh evaluate --plugin quality --inputs $PKG/03_公开开发集/inputs/audit_inputs.jsonl --outputs runs/dev/predictions.jsonl --references $PKG/03_公开开发集/references/audit_gold.jsonl --out runs/eval/quality.json
```

运维辅助命令：

- `./run.sh impact --old A --new B`：变更影响分析
- `./run.sh version-diff --artifacts runs/build --rule B001 --from 3.0 --to 3.1`
- `./run.sh registry list|register|activate|rollback`：版本登记、激活与回滚

说明：

- `iterate` 要求反馈包的 `base_artifact_sha256` 等于 `--base` 目录按公开 `artifact_hash.py` 算出的哈希。
- `infer` 默认按材料内容缓存感知结果（`~/.cache/shein_agent`，可用 `AUDIT_CACHE_DIR` 改位置）。加 `--no-cache` 强制重新 OCR，加 `--no-resume` 忽略续跑日志。

## 3. 打开可操作产品（控制台）

```bash
AUDIT_PACKAGE_DIR=$PKG ./run.sh serve --port 8765
```

然后浏览器打开 <http://127.0.0.1:8765/>。

- 状态保存在 `./var`（可用 `AUDIT_HOME` 修改）：SQLite 数据库、任务目录、版本登记表、插件配置。重启后规则、导入批次、任务和版本的 ID 都保持不变。
- `AUDIT_PACKAGE_DIR` 只用于给「审核运行」页预填开发集路径，可以不设。
- Docker 中运行：`docker run -p 8765:8765 shein-agent serve --host 0.0.0.0`。非本机地址监听时，页面只能用启动日志里带 `?token=` 的地址打开；如果用别的主机名或端口访问，需要设 `AUDIT_ALLOWED_HOSTS=名称:端口`。
- 安全：所有 `/api` 请求都要带访问令牌。打开页面时令牌会以 `HttpOnly; SameSite=Strict` cookie 下发；脚本调用时放在 `X-Audit-Token` 头里，令牌值在 `$AUDIT_HOME/console_token`（权限 0600），也可用 `AUDIT_CONSOLE_TOKEN` 指定。服务端还会：
  - 校验 Host 和 Origin，拒绝跨站请求（防 CSRF 和 DNS rebinding）
  - POST 只接受 JSON
  - 接口里的文件路径必须位于仓库目录、`AUDIT_HOME`、`AUDIT_PACKAGE_DIR` 或 `AUDIT_ALLOWED_DIRS`（多个用 `:` 分隔）之下

  详见 [docs/DESIGN.md](docs/DESIGN.md) 第 8 节。

| 视图 | 可完成的操作任务 |
|---|---|
| 规则管理 | P-TASK-01 导入（显示进阶规则唯一 ID 数和 B001 版本）、02 重复导入幂等、03 坏记录行号与错误码 |
| 构建状态 | 04 单条真实构建（子进程 + 产物目录 + manifest 哈希）、05 批量状态计数、06 失败过滤（坏记录、未构建、构建失败及原因码）、10 重试幂等（运行中的重复重试复用同一任务，旧记录保留）、11 中断与续跑 |
| 审核运行与证据 | 07 证据框叠加在原图上、08 规则原文与 SOP 引用追溯、12 CSV/JSONL 导出（含指标）；也可在此触发评测插件 |
| 版本对比与发布 | 09 两次运行对比（修复、新增错误、未变化，与 compare 插件同源）、13 候选登记与激活（未选产物时，新运行绑定激活版本，并校验哈希）、14 回滚、B001 3.0→3.1 差异 |
| 插件配置 | 15 启用和停用；停用的插件不会被调用，调用次数不变 |

## 4. 结果文件（`results/`）

所有文件都由 `scripts/reproduce.sh` 从资料包重新生成，评委可复跑核对：

```bash
PKG=/path/to/O2_AI商品审核官_资料包 scripts/reproduce.sh
```

加 `NOCACHE=1` 可强制冷启动 OCR。

| 路径 | 内容 |
|---|---|
| `results/artifacts/` | build 产物：`artifact_manifest.json`、逐规则 `rules/<ID>/<ver>/{spec,sop}.json` 与原文、`engine/`（推理实际加载的代码副本）、`dependency_graph.json`、`ledger.csv`（R001–R060）、`ledger_base.csv`（B001 两版本）、`traces/build/`、`build_meta.json` |
| `results/ledger_evaluated.csv`、`ledger_base_evaluated.csv` | 台账加 accuracy 与 machine_review_rate 两列（来自开发集、合成夹具和压力测试集；无样例的规则留空，不臆填） |
| `results/dev/` | 开发集 `predictions.jsonl` 及轨迹，官方校验器输出 `validate_submission.json` |
| `results/annotation/` | `annotations.jsonl`，官方校验器输出 `validate_annotations.json` |
| `results/plugins/` | quality 和 grounding 报告、全 ambiguous 基线的 quality 报告、compare（本系统对全 ambiguous 基线：fixed 52，new_errors 0） |
| `results/synthetic/` | 合成夹具的预测、人工参考答案和 quality 报告 |
| `results/stress/` | 压力测试集的预测、人工参考答案、quality 报告和分类汇总 `summary.json` |
| `results/iteration/` | 示例反馈包、`iteration_report.json`（逐条 accept/reject/defer 及引用）、`candidate_meta.json`、`badcases/` |
| `results/impact/` | R015 原文变更的影响分析（只重建 R015，其余 61 条复用）、B001 3.0→3.1 版本差异 |
| `results/resource_report.json` | 耗时、工具和模型配置；`cost_units` 为 null（无付费调用，未知不记 0） |

模型与工具配置记录在 `build_meta.json` 的 `model_and_tool_config` 字段。`config/build_config.json` 中 `model` 为 null，表示未使用 LLM；SOP 与建设 policy 见各规则的 `sop.json`。

## 5. 测试

```bash
.venv/bin/python -m pytest -q tests
```

测试用例覆盖：

- 构建完整性与确定性、坏记录隔离、单条失败与续建
- B001 双版本共存、单规则变更影响
- 开发集官方校验、L-FUNC-02、合成夹具、压力测试集（81 单元）
- 缺材料返回 error 记录、篡改产物被拒
- 标注满分、反馈中违反规则的建议被拒、基线哈希不符时拒绝迭代
- 插件崩溃、超时、非法输出、修改输入、停用、空集返回 null
- 控制台导入幂等与重启持久化
- 控制台安全：令牌、跨站/DNS rebinding、非 JSON 请求、越权路径与符号链接、静态目录穿越、恶意版本名

开发集相关测试通过环境变量 `AUDIT_PACKAGE_DIR` 定位资料包，找不到资料包时自动跳过。

## 6. 目录

```
run.sh                  统一入口
config/                 build 配置（policy / 门槛 / 资源预算）与插件 manifest
rules/rules.jsonl       公开规则（B001 3.0/3.1 + R001–R060）
src/engine/             感知、视图、判定顺序、能力库（build 时整体复制进产物，推理只加载产物内的副本）
src/auditor/            五类命令、版本登记、插件框架与插件、控制台（product/）
tests/                  pytest、合成夹具渲染器 synth.py、压力测试集 stress.py
scripts/reproduce.sh    结果复跑脚本
docs/DESIGN.md          设计、SOP/policy、复用与依赖、局限
```
