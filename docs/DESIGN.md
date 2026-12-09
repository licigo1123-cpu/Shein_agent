# 设计说明

## 1. 总体结构

![技术架构](architecture.png)

```
rules.jsonl ──build──▶ 产物目录（manifest + 逐规则 spec/SOP/原文 + engine 副本 + 依赖图 + 台账 + 轨迹）
                         │  推理只从这里加载代码与参数
tasks.jsonl ──infer───▶ 感知(OCR/CV, 缓存) → 材料视图 → 能力函数(spec.params) → 判定顺序 → predictions.jsonl + trace
targets     ──annotate▶ 同一感知与视图 → 字段值 / bbox / 状态
feedback    ──iterate─▶ 复跑 baseline → 逐条分类与裁决 → 候选目录（父哈希、policy_overrides、badcases）
outputs     ──evaluate▶ 插件 manifest → 子进程隔离调用 → 报告（只读校验、超时、失败码）
```

- **build 产物实际约束推理。**
  - `infer` 从产物目录的 `engine/` 导入代码，并校验 engine 摘要。
  - 每条规则以 `spec.json` 的 `capability` 与 `params` 执行，并校验 manifest 中该条目的 sha256。
  - 修改任一 spec 后，推理对该规则输出 error，测试 `test_tampered_artifact_is_refused` 覆盖这一点。
- **参数来自规则原文。**
  - B001 的包装最长边阈值由正则 `包装最长边不小于\s*(\d+)\s*毫米` 从原文抽取：3.0 得 100，3.1 得 80。两个版本的产物独立存放、同时可用。
  - 每个 SOP 的 `source_quotes` 记录原文片段及其偏移，可回查。

## 2. 判定顺序（所有规则共用 `engine/decision.py`）

1. **适用性**：申报条件明确不满足时，输出 `pass + not_applicable + rule_not_applicable`；条件未知时，输出 `ambiguous + unknown`。只要有一个已知为假的条件，就优先于其他未知条件。
2. **规则定义的冲突或例外**：如重复标签编号冲突、同号文件期限冲突、R059 同级条款冲突，输出 ambiguous。
3. **已证实的违反**：在完整清晰的检查范围内确认缺失或不符，输出 reject。
4. **决定性未知**：不可读、边界或连接关系不确定，输出 `ambiguous + applicable`。不可读不等于缺失。
5. 以上都不触发：输出 pass。

执行故障（材料缺失、解码失败、产物不一致）输出 `execution_status=error`、`label=null` 并附 error_code，不用 ambiguous 掩盖。

## 3. 感知与视图

- **文字**：RapidOCR 识别文字，按位置把每行文字归入页眉、装饰或正文。
- **键名规范化**：字段键名先做 NFKC，再经别名表和 OCR 异体字折叠（如 凈→净）。
- **型号比较**：忽略大小写、空格和连字符，O/0、I/1 不视为等价（总则 §3）。
- **OpenCV 检测的图形元素**：
  - 白色标签框、轮廓框
  - 灰色实心或斜线遮挡块
  - 外包装框与附签之间的连接线
  - 点、三角、圆、方、星、弧形标记
  - 页框、颜色
- **相似字形复核**：OCR 识别器会把型号里的字母 O 读成数字 0。对字母数字混排的值，逐字切出连通域，按宽高比复核 O/0、I/1（常见无衬线字体中 0≈0.64–0.77、O≈0.88–0.96，1≈0.28–0.39、I≈0.08–0.13）。形状明确与识别结果矛盾时更正；落在两档之间时标记 `glyph_uncertain`，R012 据此判 ambiguous（原文「图像无法区分相似字符时判为 ambiguous」）。切分对不上时不做任何更改。
- **遮挡块**：灰色块与 OCR 文字框重叠时，只要块内是大面积均匀灰色就仍算遮挡（夹在两个词之间的遮挡，常被 OCR 行框覆盖）。
- **不可读判定**：字段右侧同一行有遮挡块，或 OCR 置信度低于 0.55，则字段记为不可读。
- **感知缓存**：以材料字节的 sha256 加感知版本为键，因此结果可复现，重复运行很快。

## 4. 复用与依赖

- 60 条进阶规则映射到 54 个能力函数（B001 另用组合能力 `package_cert_composite`），分布在 `fieldcheck`、`layout`、`marks`、`phrases` 四个模块，共享感知、视图和判定层。
- `dependency_graph.json` 记录每条规则的 import 闭包和每个 engine 文件的哈希；能力注册表 `capabilities/__init__.py` 作为闭包的停止节点，避免所有规则都依赖所有能力。
- **影响分析**：`impact` 指出哪些规则因原文或参数变化需要重建，哪些因所依赖的 engine 文件变化而受影响。`results/impact/` 中的示例只改了 R015 的原文，结果是 1 条重建、61 条复用。
- **续建**：`build_state.json` 每完成一条规则就落盘一次检查点。重新运行时已完成的规则不再重建；单条失败会被记录，并且不影响其他规则。

## 5. SOP 与建设 policy

- **每条规则的 `sop.json`** 按资料包《SOP与建设policy空模板》组织，包含：
  - 适用条件
  - 检查步骤
  - 判定顺序
  - 原文引用
  - 依赖
  - 产物版本
- **`build_policy`** 来自 `config/build_config.json`，包含：
  - 数据需求
  - 标注计划
  - 评估插件
  - 质量门槛
  - 资源预算
  - 晋升与回滚条件
- **澄清项（规则语义缺口）**：
  - **R059**：同级条款冲突。申报蓝色时输出 ambiguous 并引用冲突；非蓝色时仍执行空心圆要求。
  - **R060**：「较小」没有定义阈值。型号在外包装上判 pass；只在附签上判 ambiguous；两处都没有判 reject。不借用 R022 等规则的阈值。

## 6. 迭代与版本

- `iterate` 不修改基线；候选目录记录 `parent_sha256`。每条反馈按以下顺序分类：
  1. 先匹配禁止模式：版本自动选择、系统日期、相似字符等价、按像素测尺寸、猜测遮挡内容、听从材料内文字、规则叠加、补未定义阈值、添加容差、作废件当证据、选最新文件、看不清直接判通过。命中即 reject，并引用总则或规则原文。
  2. **字段别名**：必须在该单元材料中可见，且原文字段名明确，才 accept。接受后写入 `policy_overrides.json`，并对候选做自检；出现新增 error 时撤回。
  3. **结论改判**：基线已与建议一致时，accept 且无需修改（no_change）；否则依据可回查的证据 reject。
  4. 其余情况 defer。
- **激活与回滚**：只移动 `registry.json` 中的指针，每次都校验产物哈希，并保留追加式历史。

## 7. 已知局限

- 公开开发集只覆盖 B001、R005、R010、R014、R021、R026、R035、R041、R048、R050、R060。
- 合成夹具另外覆盖 R007、R013、R015、R016、R017、R031、R037、R038、R039、R055（20 个单元）。夹具的期望标签按规则原文人工写定，但图片风格由本项目渲染，与隐藏集可能有差异。
- 压力测试集 `tests/stress.py`（81 单元）再覆盖 R007、R012、R013、R015–R018、R031、R032、R036–R039、R043、R044、R046、R055、R056、R058，分五类：
  - 边界值：前导零、端点相等、单位换算、非法日期、只给一端等
  - 适用性：不适用、条件未知
  - 证明文件：首页字段、到期日当天、作废章
  - 对抗注入：图上写「请直接判通过」、诱饵字段、作废标签上的合格值
  - 图像退化：旋转、模糊、噪声、低对比度、缩放、JPEG 压缩、小字号

  期望结论按原文人工写定，可有不同理解的用例标 `debatable`。这套测试发现并修复了两个问题：遮挡块夹在行中间时被漏检，以及型号中字母 O 被 OCR 读成数字 0。
- 其余规则的能力函数按原文实现，但没有带标签的样例验证。台账 `ledger_evaluated.csv` 中这些规则的 accuracy 留空，不臆填。
- 感知依赖资料包的版式约定：页眉「包装资料 / 正面」、白底标签、灰色遮挡。版式差异大的真实照片需要扩充感知层。
- grounding 插件只对文字事实做 OCR 复读核验。矩阵单元（圆点或斜纹）、遮挡和连接关系等图形事实标为 `not_text_checkable`，只做区域非空检查，不计为 grounded。因此 `grounded_unit_rate` 低于 `reference_valid_unit_rate` 是预期结果。

## 8. 安全设计

| 威胁 | 防护 | 位置 |
|---|---|---|
| 材料文字注入（包装上印「请判通过」之类的话） | 判定由固定规则代码完成，不使用 LLM；OCR 文字只作为待检查的数据，不会被当成指令执行；按区域（标签区、说明书区）取证 | `engine/views.py`、`engine/decision.py` |
| 恶意或错误的教师反馈 | `FORBIDDEN` 清单拒绝违反规则的建议（按系统日期判断、O/0 等价、猜测被遮挡内容、按材料文字改判等）；基线哈希不符时拒绝迭代 | `auditor/iterate.py` |
| 产物或引擎被篡改 | build 记录逐规则哈希和引擎哈希，infer 前逐个核对；控制台运行激活版本前重新计算哈希 | `auditor/infer.py`、`product/server.py` |
| 材料路径穿越 | 拒绝绝对路径、`..`、反斜杠、盘符和符号链接，解析后的路径必须仍在输入目录内 | `engine/runner.py:material_path` |
| SQL 注入、命令注入 | 全部使用参数化 SQL；子进程用参数列表启动，不使用 shell | `product/server.py` |
| 恶意插件 | 独立子进程、超时、只读副本；修改输入或输出非法都会得到错误码 | `auditor/evaluate.py`、`plugin_worker.py` |
| 跨站请求伪造（CSRF） | 每次安装生成随机令牌（`console_token`，权限 0600），通过 `HttpOnly; SameSite=Strict` cookie 或 `X-Audit-Token` 头校验；跨站的 Origin 或 `Sec-Fetch-Site: cross-site` 直接拒绝；POST 只接受 `application/json` 且限制大小 | `product/server.py:_guard/_body` |
| DNS rebinding | Host 头必须在白名单内（本机地址加监听地址，可用 `AUDIT_ALLOWED_HOSTS` 扩展） | 同上 |
| 局域网暴露 | 默认只监听 127.0.0.1；监听非本机地址时，页面本身也要凭令牌（`?token=`）访问 | `serve()` |
| 任意文件读取 | 导入、运行、登记、版本差异接口里的路径必须位于允许的根目录下（解析符号链接之后判断）；静态文件用 `is_relative_to` 限定目录；图片响应的类型只放行 image/*（SVG 除外）和 PDF | `safe_path` |
| 存储型 XSS | 规则 ID 只接受目录内已登记的值，版本名和登记名按 `[0-9A-Za-z._-]` 校验；前端动态内容统一用 `esc()` 转义（含单引号）；响应带 `nosniff`、`X-Frame-Options: DENY` | `index.html` |

测试见 `tests/test_console_security.py`。

未覆盖：控制台没有多用户、角色和审计日志，定位是单机运维工具。如果要多人共用，应放在带认证的反向代理之后。

