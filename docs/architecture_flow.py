"""Generate the overall architecture flowchart (SVG)."""
import sys
from html import escape

W, H = 1600, 2110
FONT = "PingFang SC, Hiragino Sans GB, Microsoft YaHei, sans-serif"
C = {
    "ink": "#1f2933", "sub": "#52606d", "line": "#7b8794",
    "det": "#eef2f7", "det_b": "#9aa5b1",
    "ai": "#f1ecfb", "ai_b": "#8b6fd6",
    "dec": "#fff6e0", "dec_b": "#e0a526",
    "io": "#ffffff", "io_b": "#52606d",
    "store": "#e8f4f8", "store_b": "#3d8eaa",
    "pass": "#e3f6ea", "pass_b": "#2f9e5b",
    "rej": "#fde8e8", "rej_b": "#d64545",
    "amb": "#f0f0f0", "amb_b": "#7b8794",
    "opt": "#faf7ff",
}
out = []


def t(x, y, s, size=15, weight=400, color=None, anchor="middle", rot=None):
    tr = f' transform="rotate({rot} {x} {y})"' if rot else ""
    out.append(f'<text{tr} x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" fill="{color or C["ink"]}" '
               f'text-anchor="{anchor}">{escape(s)}</text>')


def lines(cx, top, rows, first_size=17):
    """rows: list of str; first row bold."""
    y = top
    for i, r in enumerate(rows):
        if i == 0:
            t(cx, y, r, first_size, 600)
            y += first_size + 9
        else:
            t(cx, y, r, 13.5, 400, C["sub"])
            y += 21


def box(x, y, w, h, rows, kind="det", r=10, dash=False):
    fill, stroke = C[kind], C[kind + "_b"] if kind + "_b" in C else C["det_b"]
    if kind == "opt":
        fill, stroke = C["opt"], C["ai_b"]
    d = ' stroke-dasharray="6 4"' if dash else ""
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{fill}" stroke="{stroke}" stroke-width="1.6"{d}/>')
    n = len(rows)
    content_h = 17 + (n - 1) * 21 if n else 0
    lines(x + w / 2, y + (h - content_h) / 2 + 14, rows)
    return (x, y, w, h)


def io(x, y, w, h, rows):
    """input/output: parallelogram"""
    s = 16
    out.append(f'<polygon points="{x+s},{y} {x+w},{y} {x+w-s},{y+h} {x},{y+h}" fill="{C["io"]}" '
               f'stroke="{C["io_b"]}" stroke-width="1.6"/>')
    n = len(rows)
    lines(x + w / 2, y + (h - (17 + (n - 1) * 21)) / 2 + 14, rows)


def store(x, y, w, h, rows):
    """data store: cylinder"""
    e = 10
    out.append(f'<path d="M{x},{y+e} A{w/2},{e} 0 0 1 {x+w},{y+e} L{x+w},{y+h-e} A{w/2},{e} 0 0 1 {x},{y+h-e} Z" '
               f'fill="{C["store"]}" stroke="{C["store_b"]}" stroke-width="1.6"/>')
    out.append(f'<path d="M{x},{y+e} A{w/2},{e} 0 0 0 {x+w},{y+e}" fill="none" stroke="{C["store_b"]}" stroke-width="1.6"/>')
    n = len(rows)
    lines(x + w / 2, y + e + (h - e - (17 + (n - 1) * 21)) / 2 + 14, rows)


def diamond(cx, cy, w, h, rows):
    out.append(f'<polygon points="{cx},{cy-h/2} {cx+w/2},{cy} {cx},{cy+h/2} {cx-w/2},{cy}" fill="{C["dec"]}" '
               f'stroke="{C["dec_b"]}" stroke-width="1.6"/>')
    y = cy - (len(rows) - 1) * 10 + 5
    for r in rows:
        t(cx, y, r, 14.5, 600)
        y += 20


def pill(x, y, w, h, text, kind):
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{h/2}" fill="{C[kind]}" stroke="{C[kind+"_b"]}" stroke-width="1.6"/>')
    t(x + w / 2, y + h / 2 + 5, text, 14, 600, C[kind + "_b"] if kind != "amb" else C["ink"])


def arrow(pts, label=None, lpos=None, dash=False, color=None):
    d = "M" + " L".join(f"{x},{y}" for x, y in pts)
    ds = ' stroke-dasharray="6 5"' if dash else ""
    out.append(f'<path d="{d}" fill="none" stroke="{color or C["line"]}" stroke-width="1.8"{ds} marker-end="url(#ah)"/>')
    if label:
        lx, ly = lpos
        t(lx, ly, label, 13, 600, C["sub"])


def band(y, h, title):
    out.append(f'<rect x="30" y="{y}" width="{W-60}" height="{h}" rx="14" fill="#f8fafc" stroke="#d9e2ec" stroke-width="1.2"/>')
    t(52, y + 26, title, 13, 700, "#829ab1", "start")


# ---------------------------------------------------------------- frame
out.append(f'<rect width="{W}" height="{H}" fill="#ffffff"/>')
t(W / 2, 52, "AI 商品审核官 · 整体架构流程图", 30, 700)
t(W / 2, 84, "规则先编译成可审计的产物；本地 AI 只负责「看见」，判定由可复现的规则代码完成；看不清就判存疑，绝不猜测", 15, 400, C["sub"])
# legend
lx = 330
for kind, name in (("ai", "AI 模型环节（本地 OCR / 可选视觉模型）"), ("det", "确定性代码"), ("dec", "判断"), ("store", "产物 / 数据")):
    out.append(f'<rect x="{lx}" y="104" width="18" height="14" rx="3" fill="{C[kind]}" stroke="{C[kind+"_b"]}" stroke-width="1.4"/>')
    t(lx + 26, 116, name, 13, 400, C["sub"], "start")
    lx += 26 + len(name) * 13.5 + 34

# column titles
band(140, 1620, "")
for x, s in ((260, "① 规则编译与版本"), (800, "② 审核推理（每个审核单元）"), (1340, "③ 标注 · 人工用例 · 评测")):
    t(x, 172, s, 16, 700, "#486581")

# ---------------------------------------------------------------- left column: build / registry / iterate
LX, LW = 70, 380
LC = LX + LW / 2
io(LX, 195, LW, 70, ["规则包", "B001 3.0/3.1 + R001–R060（62 条）+ 总则"])
arrow([(LC, 265), (LC, 295)])
box(LX, 295, LW, 92, ["build 规则编译", "逐条解析原文 → 规格 spec + 审核步骤 SOP", "坏记录隔离 · 失败可续建 · 只重建改动的规则"])
arrow([(LC, 387), (LC, 420)])
store(LX, 420, LW, 130, ["产物目录（可执行 + 可审计）", "spec · SOP · 原文引用", "manifest 逐条 SHA-256", "引擎副本 + 依赖图"])
arrow([(LC, 550), (LC, 585)])
box(LX, 585, LW, 78, ["版本登记 registry", "版本对比 · 激活 · 回滚 · 影响分析"])

io(LX, 735, LW, 70, ["教师反馈包", "badcase 建议 + 基线产物哈希"])
arrow([(LC, 805), (LC, 835)])
box(LX, 835, LW, 62, ["iterate 反馈闸门"])
arrow([(LC, 897), (LC, 925)])
diamond(LC - 50, 990, 270, 130, ["建议违反规则原文？", "或基线哈希不符？"])
pill(LX + 292, 970, 86, 40, "拒绝", "rej")
arrow([(LC + 85, 990), (LX + 290, 990)], "是", (LC + 98, 982))
arrow([(LC - 50, 1055), (LC - 50, 1100)], "否", (LC - 32, 1082))
box(LX, 1100, LW - 80, 92, ["候选产物", "逐条变更报告 + badcase", "原产物不受影响"])
# candidate -> registry (up the left edge)
arrow([(LX, 1146), (45, 1146), (45, 624), (LX - 2, 624)], dash=True)
t(38, 900, "提交激活", 13, 600, C["sub"], "middle", rot=-90)

# ---------------------------------------------------------------- center column: infer
CX, CW = 545, 510
CC = CX + CW / 2
io(CX, 195, CW, 70, ["审核任务", "包装 / 附签 / 证明文件图片 + 申报元数据"])
arrow([(CC, 265), (CC, 295)])
box(CX, 295, CW, 62, ["infer 推理：加载产物内的引擎副本"])
# artifact -> infer
arrow([(LX + LW, 485), (500, 485), (500, 326), (CX - 2, 326)])
t(514, 405, "加载产物", 13, 600, C["sub"], "middle", rot=90)
arrow([(CC, 357), (CC, 380)])
diamond(CC, 432, 250, 104, ["产物哈希一致？"])
pill(CX + CW - 105, 412, 105, 40, "拒绝运行", "rej")
arrow([(CC + 125, 432), (CX + CW - 107, 432)], "否", (CC + 145, 424))
arrow([(CC, 484), (CC, 515)], "是", (CC + 16, 504))
box(CX, 515, CW, 142, ["感知（本地 AI，无需联网）",
                       "RapidOCR · PP-OCR ONNX 识别文字",
                       "OpenCV：标签框 / 遮挡块 / 连接线 / 印章 / 图形",
                       "字形复核 O/0、I/1 · 拍照标签（浅色纸、重叠标签）",
                       "只记录看得见的事实，不用申报信息补图"], kind="ai")
arrow([(CC, 657), (CC, 685)])
diamond(CC, 742, 290, 114, ["读数拿不准？", "（低置信 / 形近字 / 缺字段）"])
box(CX + CW + 45, 690, 420, 106, ["可选：视觉模型转写复核", "off（默认）· shadow 只作参考 · gated",
                                  "两路读数一致才采用，只许更谨慎", "无端点时用本地兜底：疑似误读 → 存疑"], kind="opt", dash=True)
arrow([(CC + 145, 742), (CX + CW + 43, 742)], "是", (CC + 165, 734))
arrow([(CX + CW + 255, 796), (CX + CW + 255, 820), (CC + 30, 820), (CC + 30, 842)], dash=True, color=C["ai_b"])
arrow([(CC, 799), (CC, 842)], "否", (CC - 18, 826))
box(CX, 842, CW, 100, ["视图：字段 · 标签 · 面 · 附签关系",
                       "NFKC 归一 · 键名别名 · 异体字折叠",
                       "遮挡 / 低置信 → 不可读 · 作废章按单张标签生效"])
arrow([(CC, 942), (CC, 970)])
box(CX, 970, CW, 80, ["能力函数库（约 20 类，被 62 条规则复用）",
                      "字段比对 · 格式 · 日期 · 单位换算 · 位置 · 图形；参数来自 spec"])
arrow([(CC, 1050), (CC, 1078)])
t(CC, 1072 - 2, "", 1)
# decision order
DY = [1128, 1248, 1368, 1488]
DQ = [["规则适用？"], ["有冲突或例外？"], ["已证明违规？"], ["关键信息", "不可读或缺失？"]]
PX = CX + CW + 30
for i, (y, q) in enumerate(zip(DY, DQ)):
    diamond(CC, y, 280, 96, q)
    if i < 3:
        arrow([(CC, y + 48), (CC, DY[i + 1] - 48)], "是" if i == 0 else "否", (CC + 16, y + 68))
pill(PX, DY[0] - 20, 250, 40, "pass · 不适用", "pass")
arrow([(CC + 140, DY[0]), (PX - 2, DY[0])], "否", (CC + 162, DY[0] - 8))
pill(PX, DY[1] - 20, 250, 40, "按规则写明的例外处理", "amb")
arrow([(CC + 140, DY[1]), (PX - 2, DY[1])], "是", (CC + 162, DY[1] - 8))
pill(PX, DY[2] - 20, 250, 40, "reject 不通过", "rej")
arrow([(CC + 140, DY[2]), (PX - 2, DY[2])], "是", (CC + 162, DY[2] - 8))
pill(PX, DY[3] - 20, 250, 40, "ambiguous 存疑", "amb")
arrow([(CC + 140, DY[3]), (PX - 2, DY[3])], "是", (CC + 162, DY[3] - 8))
arrow([(CC, DY[3] + 48), (CC, 1572)], "否", (CC + 16, DY[3] + 68))
pill(CC - 110, 1572, 220, 40, "pass 通过", "pass")
t(CX + 8, DY[0] - 6, "判定顺序", 14, 700, "#b7791f", "start")
t(CX + 8, DY[0] + 14, "（固定）", 13, 600, "#b7791f", "start")
# output record
arrow([(CC, 1612), (CC, 1640)])
io(CX - 10, 1640, CW + 20, 92, ["输出记录（每个审核单元一条）",
                                "label · applicability · 原因代码与说明",
                                "证据坐标 · 规则原文引用 · 完整轨迹；异常记 error"])
t(PX + 125, DY[0] - 34, "每个结论都写入下方输出记录", 12.5, 400, C["sub"])

# ---------------------------------------------------------------- right column
RX, RW = 1140, 400
RC = RX + RW / 2
io(RX, 195, RW, 70, ["人工用例 human_cases", "images/ 放图片 + cases.csv 每行一个用例"])
arrow([(RC, 265), (RC, 295)])
box(RX, 295, RW, 80, ["运行前锁定期望指纹", "答案 · 图片 · 参数一起算哈希 → 生成审核任务"])
arrow([(RX, 335), (1100, 335), (1100, 230), (CX + CW - 14, 230)], dash=True)

io(RX, 445, RW, 70, ["标注任务", "tasks + targets（框选关键信息）"])
arrow([(RC, 515), (RC, 545)])
box(RX, 545, RW, 80, ["annotate 标注", "复用感知结果框选目标 · score7 = 7.0"])
arrow([(RX, 585), (CX + CW + 2, 585)], "复用感知", (1098, 577), dash=True)

# evaluate + report at bottom right
box(RX, 1548, RW, 110, ["evaluate 评测插件", "quality · grounding · compare",
                        "独立子进程 · 超时 · 只读副本", "插件出错只记错误，不改审核结果"])
box(RX, 1674, RW, 80, ["人工用例对比报告", "一致 / 不一致 · 锁定后被修改会标红"])
arrow([(CX + CW + 12, 1686), (1110, 1686), (1110, 1603), (RX - 2, 1603)])
arrow([(1110, 1686), (1110, 1714), (RX - 2, 1714)])

# ---------------------------------------------------------------- bottom bands
band(1780, 130, "PRODUCT · 运维控制台")
items = ["规则导入（幂等）", "构建 / 续跑", "审核 + 原图证据框", "版本对比 / 激活 / 回滚", "插件开关", "AI 复核开关", "导出 CSV / JSONL"]
x = 60
for s in items:
    w = len(s) * 14 + 34
    out.append(f'<rect x="{x}" y="1818" width="{w}" height="38" rx="8" fill="#ffffff" stroke="{C["det_b"]}" stroke-width="1.3"/>')
    t(x + w / 2, 1842, s, 14, 500)
    x += w + 14
t(60, 1888, "本地 HTTP + SQLite · 任务以真实子进程运行 · 访问令牌 / Host·Origin 校验 / 路径白名单（防跨站请求伪造和越权读文件）",
  13.5, 400, C["sub"], "start")

band(1930, 150, "ASSURANCE · 可复现与验证")
stats = [("开发集", "64 / 64"), ("标注得分", "7.0 / 7"), ("合成集", "20 / 20"), ("压力测试", "81 / 81"),
         ("自动化测试", "70 通过"), ("大模型调用", "默认 0 次")]
x = 60
for k, v in stats:
    out.append(f'<rect x="{x}" y="1966" width="228" height="62" rx="10" fill="#ffffff" stroke="#d9e2ec" stroke-width="1.3"/>')
    t(x + 114, 1992, v, 20, 700, "#2f6f9f")
    t(x + 114, 2015, k, 13, 400, C["sub"])
    x += 246
t(60, 2058, "scripts/reproduce.sh 一键重建全部结果 · 期望结论按规则原文人工写定，不参考引擎输出 · 改动感知层后回放全部图片，确认只影响目标",
  13.5, 400, C["sub"], "start")

svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" font-family="{FONT}">'
       '<defs><marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
       f'<path d="M0,0 L10,5 L0,10 z" fill="{C["line"]}"/></marker></defs>' + "".join(out) + "</svg>")
open(sys.argv[1], "w", encoding="utf-8").write(svg)
