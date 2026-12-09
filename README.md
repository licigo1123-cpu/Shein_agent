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
| pytest | 65 passed |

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

### 可选：视觉模型复核（默认关闭）

本地 OCR 拿不准时，可以请一个兼容 OpenAI 接口的视觉模型「再看一眼」。模型**只转写文字、不判结论**，结论由规则代码给出。

配置在 `config/build_config.json` 的 `vision_assist` 段，共三档：

| `mode` | 输出的结论 | 用途 |
|---|---|---|
| `off`（默认） | 本地流程 | 不发生任何网络调用；上面的全部成绩都在此档得到 |
| `shadow` | **始终是本地流程的结论**；AI 辅助后的结论作为参考，写进轨迹，并在 reason 末尾注明；两者不同时标记「待复核」 | 上线前观察、积累校准数据 |
| `gated` | AI 辅助后的结论，但受两条约束（见下）；`gated_triggers` 限定哪些触发条件可以改变结论 | 校准报告确认有净收益之后 |

协议的预测记录不允许增加字段，所以 AI 参考只放在三个地方：轨迹 `assist`（本地结论、AI 辅助结论、逐条读数对比）、reason 的末尾备注、控制台（「AI 参考」列、「待复核」筛选、单元详情里的对比面板）。

**只在三种情况下触发**，每次只发送那一小块裁剪图；AI 只能让结论更谨慎，或者在两路读数一致时把「读不清」改为「读得清」：

| 触发条件 | 规则 |
|---|---|
| OCR 置信度低于 0.55 | 模型转写与 OCR 读数一致，才把这个值视为可读；不一致仍不可读 |
| O/0、I/1 字形无法区分 | 模型读法必须与本地字形分析的**倾向**一致才采用；本地没有倾向时，不论模型怎么读都保持存疑 |
| 必需字段 OCR 没读到 | 模型读到了就判存疑（两路不一致），不再直接判不通过；模型也没读到则维持不通过，并注明「视觉复核亦未见」 |

**开启方法**

1. 在 `vision_assist` 里设置 `mode`，并在顶层设置 `model`（视觉模型名）。
2. 端点和密钥只通过环境变量提供，不写进配置和输出：

   ```bash
   export OPENAI_BASE_URL=https://你的网关/v1 OPENAI_API_KEY=...
   ```

3. 重新运行 `build` 和 `infer`。

也可以不重新构建，按单次运行开关：

```bash
./run.sh infer ... --assist-mode shadow --assist-model 你的视觉模型名
```

`--assist-mode` 可选 `artifact`（默认，沿用构建产物里的设置）、`off`、`shadow`、`gated`；用 `--assist-triggers` 限定 gated 档下哪些触发条件可以改变结论。是否覆盖了构建产物的设置，记录在 `run.json` 的 `vision_assist_source` 字段。

**控制台开关**：页面右上角的「AI 复核」开关一键开或关；「审核运行与证据」页的「AI 视觉复核」卡片可以：

- 在关闭、参考模式、门控模式之间切换；
- 填写模型名；
- 勾选门控模式下允许改变结论的触发条件。

开关的作用范围：

- 只影响之后发起的运行。每次运行都会记下当时用的模式，重试时沿用原来的模式，不读当前开关。
- 设置保存在 `AUDIT_HOME/assist_settings.json`，控制台重启后保留。

关于端点和密钥：

- 页面不接收端点和密钥，只显示服务端是否已经设置。
- 服务端没有设置 `OPENAI_BASE_URL` 时，页面不允许开启。

如果要用一份开启了 AI 的构建配置，可以通过 `AUDIT_BUILD_CONFIG=配置路径` 指定。

**校准与放权**：一次 `shadow` 运行同时记录了本地结论和 AI 辅助结论，所以一次运行就能评估 `gated` 会带来什么变化：

```bash
./run.sh assist-report --outputs <shadow 运行的 predictions.jsonl> --references <参考答案> --inputs <audit_inputs.jsonl> --out assist_report.json
```

报告按触发条件统计 AI「修对」（fixed）和「改错」（broken）的单元数，并给出建议放开的触发条件。放开条件与 iterate 门禁一致：

- 没有改错任何单元；
- 至少修对一个单元；
- 整体质量不下降。

没有触发过的条件不放开。确认后把建议写进 `gated_triggers`，构建候选产物，仍要通过 `compare` 和 iterate 门禁才能激活。

**失败处理**：调用失败（未配置、超时、HTTP 错误）时：

- 记录在轨迹和 `run.json` 的 `stats.assist_errors` 里；
- reason 里注明「视觉复核调用失败」，受影响的读数回退到本地结果；
- 不会因为调用失败改判 ambiguous。

**复现与费用**：结果按「裁剪图 + 模型名 + 提示词版本 + 用途」缓存，温度为 0，复跑结果不变；`cost_units` 记为实时调用的 token 数，缓存命中不计。

**不联网也生效的本地兜底**：必需字段没读到，但标签里有一行文字疑似是它的误读时，判存疑（`field_key_unclear`），不判不通过。疑似误读指两种情况：

- 字段名与要求的字段名只差一个字，且本身不是已知字段；
- 或者是低置信度的一行，开头与字段名只差一个字。

**目前的证据**：用一个「过度热心」的假模型，在开发集（64）和压力集（81）上各跑了一次 `shadow`：

- 开发集触发 0 次；
- 压力集触发 2 次，都是「必需字段未读到」，模型也没读到；
- 两者都没有结论变化，报告因此不建议放开任何触发条件。

这说明现有样例里本地流程已经能处理，复核针对的是隐藏集里可能出现的版式和字形问题。它在真实模型上的收益尚未验证。

### 人工用例：用自己的图片检测

第一次运行 `./run.sh cases` 会新建 `human_cases/`，里面有 `images/`、带表头的 `cases.csv` 和自动生成的 `规则参数对照.md`。把图片放进 `images/`，在 `cases.csv` 里每个用例填一行，然后再次运行：

| 列 | 填法 |
|---|---|
| 用例编号 | 不重复的编号 |
| 规则 | 如 `R015` |
| 规则版本 | 空着表示最新版本 |
| 审核日期 | `YYYY-MM-DD` |
| 包装图片、证明图片 | 文件名，多张用 `;` 隔开；非正面加 `@back` 等 |
| 申报参数 | `名称=值; …` |
| 期望结论 | 通过 / 不通过 / 存疑，空着表示只观察 |
| 期望适用性 | 适用 / 不适用 / 未知 |
| 备注 | 随意填写 |

```bash
./run.sh cases
```

系统会逐条对比期望结论和自己的判定，报告写在 `human_cases/out/report.md` 和 `report.csv`。

- 期望结论在**首次运行之前**会被锁定指纹。之后改了答案、图片或参数，报告会标出「锁定后被修改」；确认是有意修改后，用 `--relock` 重新锁定。
- 整个 `human_cases/` 不进 Git，可以放真实照片。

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
- 视觉模型复核（本地假接口）：off/shadow/gated 三档、两路交叉核对、字形须与本地倾向一致、调用失败显式记录并回退本地结论、缓存复现、密钥不落盘、只发送裁剪图、校准报告的放权判定、控制台开关（无端点时拒绝开启、按运行生效、重试沿用原设置、密钥不落盘）；本地兜底规则（疑似误读的字段名判存疑）
- 人工用例：表格解析（UTF-8/GBK）、错误行隔离、重复编号、期望锁定与改动检测（含换图）、重新锁定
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
