"""Rule catalog: natural-language rule -> structured SOP + executable spec.

For each rule ID the catalog states which shared capability executes it, the rule-specific
parameters, the structured applicability expression, and the verbatim source quotes that
justify each element.  ``build`` verifies every quote is a substring of the rule text it is
given (原文溯源) and extracts numeric parameters (e.g. B001 threshold) from that text, so a
changed rule text changes the built artifact.
"""
import re

CODE_RE = r"QLAB-[0-9]{6}"
WEIGHT_UNITS = {"g": 1, "kg": 1000}

APP_B001 = {"all": [
    {"path": "market", "op": "eq", "value": "Q", "desc": "市场不是Q"},
    {"path": "category", "op": "eq", "value": "桌面灯", "desc": "类别不是桌面灯"},
    {"path": "power_mode", "op": "eq", "value": "可充电", "desc": "供电方式不是可充电"},
]}


def b001_params(rule_text):
    m = re.search(r"包装最长边不小于\s*(\d+)\s*毫米", rule_text)
    if not m:
        raise ValueError("cannot extract small-package threshold from B001 text")
    return {
        "applicability": APP_B001,
        "threshold_mm": int(m.group(1)),
        "model_field": "型号", "code_field": "材料编号", "coverage_field": "覆盖型号",
        "start_field": "有效起始日", "end_field": "有效截止日",
        "declared_model": "declared_model", "size_field": "package_longest_edge_mm",
        "code_regex": CODE_RE,
    }


# Each entry: capability, params (or callable(rule_text)->params), quotes, sop dict.
CATALOG = {
    "B001": {
        "capability": "package_cert_composite",
        "params": b001_params,
        "quotes": ["在练习市场 Q，申报类别为“桌面灯”且供电方式为“可充电”的单件商品",
                   "适用性无法确定时，判为 ambiguous 并列出缺失条件，不得依据图片猜测",
                   "包装上应清晰展示一个“型号”字段和一个“材料编号”字段",
                   "材料编号应采用 QLAB- 后接 6 位十进制数字的形式，前缀必须大写",
                   "上述两个字段应出现在同一张标签上",
                   "实拍图必须同时显示附签与该包装的连接关系",
                   "包装尺寸只读取申报值，不从照片测量",
                   "证明文件应具有“材料编号”“覆盖型号”“有效起始日”“有效截止日”四个字段",
                   "不接受通配符、系列简称或外观相似替代",
                   "审核基准日期应位于该有效期间内，包含起止日",
                   "清楚标注“作废”的旧标签或旧文件不作为有效证据",
                   "先检查第 5 项定义的冲突；这些冲突优先判为 ambiguous",
                   "其他规则或材料中的文字不得自行覆盖这些要求"],
        "facts": ["市场/类别/供电方式（元数据）", "包装标签型号与材料编号", "标签载体（外包装/附签）及连接关系",
                  "证明文件四字段", "有效期与审核基准日期", "作废标记与重复标签/同号文件冲突"],
    },
    "R001": {"capability": "main_view_bounds", "params": {"applicability": {"all": [{"path": "scenario.has_outer_package", "op": "is_true", "desc": "商品无外包装"}]}},
             "quotes": ["须提交一张可见包装主面四个边界的实拍图", "遮挡导致不能确认边界时判为 ambiguous"]},
    "R002": {"capability": "face_coverage", "params": {"required": "required_faces"},
             "quotes": ["每个包装检查面都须提交实拍图", "明确少一面即判为 reject"]},
    "R003": {"capability": "page_coverage", "params": {"count_field": "expected_page_count"},
             "quotes": ["须提交第 1 至 N 页且每页页码可核对", "页码不可读判为 ambiguous"]},
    "R004": {"capability": "tag_connection", "params": {"applicability": {"all": [{"path": "scenario.uses_tag", "op": "is_true", "desc": "未使用附签承载审核字段"}]}},
             "quotes": ["至少一张图须同时显示附签、连接件和相连的商品或包装", "只提交脱离载体的附签照片判为 reject"]},
    "R005": {"capability": "occlusion_supplement", "params": {"target_field": "target_field"},
             "quotes": ["须提供同一字段无遮挡的补充视图", "补图是否同一字段不能确认判为 ambiguous"]},
    "R006": {"capability": "source_type", "params": {"fields": ["批次号", "序列号", "批次"]},
             "quotes": ["批次号和序列号只能由实拍图作为本任务证据", "文件来源类型未知判为 ambiguous"]},
    "R007": {"capability": "field_match_declared", "params": {"field": "型号", "declared": "declared_model", "compare": "model"},
             "quotes": ["包装中标为“型号”的字段须与 declared_model 按总则型号规则一致", "读不清判为 ambiguous"]},
    "R008": {"capability": "component_set", "params": {"declared": "declared_component_models", "fields": ["组件型号", "组件", "内含型号", "包含型号"]},
             "quotes": ["重复出现不增加覆盖", "列表不完整可见时判为 ambiguous"]},
    "R009": {"capability": "serial_unique", "params": {"field": "序列号", "applicability": {"all": [{"path": "scenario.independent_sale", "op": "is_true", "desc": "未申报独立销售"}]}},
             "quotes": ["每件须有可读序列号且各序列号互不相同", "因图像质量无法确认时判为 ambiguous"]},
    "R010": {"capability": "primary_vs_compatible", "params": {"declared": "declared_model", "primary_field": "主型号", "compatible_field": "兼容型号"},
             "quotes": ["declared_model 必须与“主型号”字段匹配", "只出现在“兼容型号”列表中不满足要求"]},
    "R011": {"capability": "old_model_mapping", "params": {"old": "old_model", "new": "declared_model", "package_field": ["型号", "主型号"]},
             "quotes": ["证明文件须明确写出 old_model 到 declared_model 的一对一替代关系", "只同时列出两个型号而无替代关系不满足要求"]},
    "R012": {"capability": "field_match_declared",
             "params": {"field": "型号", "declared": "declared_model", "compare": "model", "strict_similar": True,
                        "applicability": {"all": [{"path": "declared_model", "op": "matches", "value": "[01]", "desc": "申报型号不含数字0或1"}]}},
             "quotes": ["不接受字母 O 或 I 替代", "图像无法区分相似字符时判为 ambiguous"]},
    "R013": {"capability": "field_format", "params": {"field": "材料编号", "format": "regex", "regex": CODE_RE, "why": "不是大写QLAB-后接恰好6位数字"},
             "quotes": ["须为大写 QLAB- 后接恰好 6 位数字", "字段清晰但格式不符判为 reject"]},
    "R014": {"capability": "field_format", "params": {"field": "批次号", "format": "date_serial"},
             "quotes": ["须为真实公历日期 YYYYMMDD、一个半角连字符、3 位数字流水号", "非法日期或字段结构错误判为 reject"]},
    "R015": {"capability": "field_format", "params": {"field": "件数", "format": "positive_int_unit", "unit": "件"},
             "quotes": ["须为不带小数点的正整数，后接“件”"]},
    "R016": {"capability": "field_format", "params": {"field": "支持地址", "format": "https_url"},
             "quotes": ["须以 https:// 开头并具有非空主机名", "只印二维码而无可见地址文字不满足本条"]},
    "R017": {"capability": "date_pair_order", "params": {"start_field": "启用日", "end_field": "截止日"},
             "quotes": ["两者须为合法日期且启用日不晚于截止日", "只给出一端不满足要求"]},
    "R018": {"capability": "fields_nonempty",
             "params": {"fields": ["产品名称", "Product Name"], "applicability": {"all": [{"path": "language_mode", "op": "eq", "value": "双语", "desc": "包装不是双语版"}]}},
             "quotes": ["须同时提供“产品名称”和“Product Name”两个非空字段"]},
    "R019": {"capability": "label_on_face", "params": {"face": "front", "fields": ["主型号", "型号"]},
             "quotes": ["主型号标签应位于任务指定的包装正面", "正面视图未提交按证据不足处理"]},
    "R020": {"capability": "mark_on_body", "params": {"fields": ["序列号"]},
             "quotes": ["序列号应直接标记或固定在商品本体上", "仅出现在外包装或可自由取下的说明纸上不满足要求"]},
    "R021": {"capability": "same_label", "params": {"fields": ["型号", "材料编号"]},
             "quotes": ["须位于同一张具有可辨认边界的标签中", "分散在两张标签上，即使同框也不满足要求"]},
    "R022": {"capability": "carrier_threshold", "params": {"field": "材料编号", "size_field": "package_longest_edge_mm", "threshold": 80},
             "quotes": ["package_longest_edge_mm 小于 80 时，材料编号可位于固定附签", "尺寸缺失判为 ambiguous，不从照片估计"]},
    "R023": {"capability": "cut_line", "params": {"fields": ["型号", "材料编号"], "cuts": "opening_cut_lines"},
             "quotes": ["两字段都不得被任务标明的开封切线穿过", "切线只穿过空白边缘可接受"]},
    "R024": {"capability": "mark_upper_half", "params": {"mark_text": "练习标志"},
             "quotes": ["练习标志的中心点须位于展示面上半区，正好在水平中线允许", "非标准正视图不足以判定比例时判为 ambiguous"]},
    "R025": {"capability": "hollow_circle",
             "params": {"applicability": {"all": [{"path": "scenario.declared_mark_type", "op": "eq", "value": "圆标", "desc": "未申报使用圆标"}]}},
             "quotes": ["须展示一个闭合空心圆，圆内不得有文字", "遮挡无法确认判为 ambiguous"]},
    "R026": {"capability": "triangle_dot", "params": {},
             "quotes": ["由闭合三角形边框与框内一个实心点组成", "缺少任一元素、点在框外或有多个点不符合"]},
    "R027": {"capability": "pair_order", "params": {},
             "quotes": ["圆标中心位于方标中心左侧", "上下排列但横坐标相同不符合"]},
    "R028": {"capability": "color_dot", "params": {"declared": "scenario.declared_color_version", "colors": ["blue", "yellow"]},
             "quotes": ["声明“蓝版”的包装标识区须包含蓝色圆点", "黑白照片无法判断颜色时判为 ambiguous"]},
    "R029": {"capability": "star_count", "params": {"count": 3},
             "quotes": ["须恰好出现三个未作废的实心星形标志", "主面未完整展示时不能认定数量满足"]},
    "R030": {"capability": "relative_height", "params": {"ratio": 1.5, "text_fields": ["型号", "主型号"], "mark_text": "练习标志"},
             "quotes": ["练习标志高度须不小于同组型号文字字符高度的 1.5 倍", "透视或遮挡影响测量时判为 ambiguous"]},
    "R031": {"capability": "phrase_required", "params": {"phrases": ["仅供练习使用"]},
             "quotes": ["包装须完整出现“仅供练习使用”六个汉字，允许字符间换行"]},
    "R032": {"capability": "phrase_conflict", "params": {"phrase_a": "仅供室内使用", "phrase_b": "适合室外长期放置"},
             "quotes": ["两句均明确可见即判为 reject"]},
    "R033": {"capability": "steps_order", "params": {"steps": [[1, "连接底座"], [2, "固定主体"], [3, "检查连接"]], "scope": "instruction"},
             "quotes": ["组装说明须按顺序标明“1 连接底座”“2 固定主体”“3 检查连接”", "步骤缺失、重复编号或次序颠倒不符合"]},
    "R034": {"capability": "paired_phrases",
             "params": {"phrases": ["使用时不可拆卸", "收纳时可拆卸"], "swapped": ["使用时可拆卸", "收纳时不可拆卸"], "scope": "instruction",
                        "applicability": {"all": [{"path": "scenario.can_disassemble_in_storage", "op": "is_true", "desc": "未申报收纳状态可拆卸"}]}},
             "quotes": ["说明须同时给出“使用时不可拆卸”和“收纳时可拆卸”", "缺失任一条件或将两条件互换不符合"]},
    "R035": {"capability": "language_sentences",
             "params": {"mode_field": "language_mode", "modes": {"中文": ["保持干燥"], "英文": ["Keep dry"], "双语": ["保持干燥", "Keep dry"]}},
             "quotes": ["language_mode 为中文时须有“保持干燥”", "英文大小写按原文精确比较"]},
    "R036": {"capability": "negation_phrase", "params": {"phrase": "请勿倒置", "core": "倒置"},
             "quotes": ["不能仅显示“请倒置”或“倒置”", "否定词被遮挡导致无法辨认判为 ambiguous"]},
    "R037": {"capability": "quantity_equals", "params": {"field": "容量", "declared": "declared_capacity_ml", "units": {"mL": 1, "ml": 1, "L": 1000}},
             "quotes": ["允许 1 L 等于 1000 mL 的换算，不允许其他单位或额外误差"]},
    "R038": {"capability": "ordered_pair", "params": {"small_field": "净重", "big_field": "总重", "units": WEIGHT_UNITS},
             "quotes": ["须为正数，且净重不大于总重", "仅允许 g 与 kg 按 1000 倍换算"]},
    "R039": {"capability": "range_contains", "params": {"field": "可调高度", "declared": "declared_height_cm", "units": {"cm": 1, "mm": 0.1}},
             "quotes": ["区间端点允许等于申报值", "只允许 cm 与 mm 按 10 倍换算"]},
    "R040": {"capability": "percent_sum", "params": {"key_pattern": "填充物|填充|比例|占比", "count": 3},
             "quotes": ["须均在 0 至 100 之间，且合计恰好为 100%", "不允许把缺失值当作零"]},
    "R041": {"capability": "two_face_tolerance", "params": {"field": "标称重量", "units": WEIGHT_UNITS, "tolerance": "0.01", "tolerance_text": "1%"},
             "quotes": ["相差不得超过较大值的 1%", "两个值均须大于零，恰好 1% 允许"]},
    "R042": {"capability": "production_window", "params": {"days": 30, "date_fields": ["生产日期", "生产日"]},
             "quotes": ["审核基准日期须不早于生产日且不晚于生产日加 30 个自然日"]},
    "R043": {"capability": "cert_first_page_field", "params": {"field": "材料编号"},
             "quotes": ["证明文件首页须有非空“材料编号”字段", "不能用文件名、二维码或页脚流水号替代首页字段"]},
    "R044": {"capability": "cert_validity", "params": {"start_field": "有效起始日", "end_field": "有效截止日"},
             "quotes": ["审核基准日期须位于闭区间内", "到期日当天仍满足本条"]},
    "R045": {"capability": "coverage_list", "params": {"field": "覆盖型号", "declared": "declared_model"},
             "quotes": ["须逐项列出完整型号并包含 declared_model", "通配符、系列名和“全部型号”不满足要求"]},
    "R046": {"capability": "cert_void", "params": {},
             "quotes": ["证明文件出现清晰“作废”标记时，不论有效期是否覆盖审核日，均判为 reject", "模糊到无法确认是否为作废标记时判为 ambiguous"]},
    "R047": {"capability": "doc_version", "params": {"field": "版本", "declared": "required_document_version"},
             "quotes": ["证明文件“版本”须与 required_document_version 完全一致", "不允许用更新版本自行覆盖指定版本"]},
    "R048": {"capability": "withdrawal_boundary",
             "params": {"withdrawal": "withdrawal_date", "issue_field": "签发日", "start_field": "有效起始日", "end_field": "有效截止日",
                        "applicability": {"all": [{"path": "withdrawal_date", "op": "exists_flag", "desc": "任务未提供撤回日期"}]}},
             "quotes": ["在撤回日当天及之后判为 reject", "撤回日合法但早于签发日则判为 ambiguous"]},
    "R049": {"capability": "cross_code_three_way", "params": {"field": "材料编号", "declared": "declared_material_number"},
             "quotes": ["包装、证明首页和商品申报的材料编号须三方一致", "仅任意两方一致不能满足本条"]},
    "R050": {"capability": "component_mapping", "params": {"declared": "declared_components"},
             "quotes": ["证明文件组件表中的 component_id 与型号配对须和申报清单逐项一致", "型号集合相同但对应到不同组件 ID 仍不符合"]},
    "R051": {"capability": "batch_in_range", "params": {"package_field": ["批次号", "批次"], "range_field": ["批次区间", "批次范围", "允许批次"]},
             "quotes": ["包装数字批次号须位于证明给出的数字闭区间内", "前导零不影响本条数值比较"]},
    "R052": {"capability": "spec_by_model", "params": {"package_field": "规格"},
             "quotes": ["declared_model 对应规格须等于包装规格，不得借用同文件另一型号的规格"]},
    "R053": {"capability": "anchor_match", "params": {"anchors": {"model": ["主型号", "型号"], "code": ["材料编号"]}},
             "quotes": ["包装实拍图上的主型号和材料编号须同时与证明附图中的可见字段匹配", "只有图案、颜色或版式相似不满足要求"]},
    "R054": {"capability": "same_code_party_conflict", "params": {"code_field": "材料编号", "party_field": "联系方"},
             "quotes": ["如果联系方名称不同，应判为 ambiguous 并指出冲突，不自行选择最新上传文件"]},
    "R055": {"capability": "phrase_required",
             "params": {"phrases": ["充电前阅读说明"], "applicability": {"all": [
                 {"path": "category", "op": "eq", "value": "桌面灯", "desc": "类别不是桌面灯"},
                 {"path": "power_mode", "op": "eq", "value": "可充电", "desc": "供电方式不是可充电"}]}},
             "quotes": ["仅当 category 为“桌面灯”且 power_mode 为“可充电”时，包装须包含“充电前阅读说明”"]},
    "R056": {"capability": "phrase_required",
             "params": {"phrases": ["内含物"], "applicability": {"all": [{"path": "declared_quantity", "op": "int_gt", "value": 1, "desc": "申报数量等于1"}]}},
             "quotes": ["declared_quantity 大于 1 时包装须有“内含物”清单", "数量缺失或不是正整数时判为 ambiguous"]},
    "R057": {"capability": "either_carrier", "params": {"field": "材料编号"},
             "quotes": ["任一方案完整满足即可，不得拼接两个不完整方案"]},
    "R058": {"capability": "prefix_by_date", "params": {"field": ["型号", "主型号"], "cutoff": "2026-01-01", "before_prefix": "OLD-", "after_prefix": "NEW-"},
             "quotes": ["生产日期早于 2026-01-01 时型号前缀要求 OLD-，当天及之后要求 NEW-", "前缀大小写精确比较，不按审核日期选版本"]},
    "R059": {"capability": "clause_conflict",
             "params": {"applicability": {"all": [{"path": "scenario.is_practice_box", "op": "is_true", "desc": "不是练习盒"}]},
                        "color_field": "declared_color_name", "conflict_values": ["蓝"],
                        "conflict_text": "“所有练习盒正面展示空心圆”与“蓝色练习盒正面不得出现空心圆”同级且无优先级"},
             "quotes": ["两项为同级要求，未指定例外或优先级"]},
    "R060": {"capability": "undefined_threshold",
             "params": {"field": "型号", "undefined_term": "较小",
                        "applicability": {"all": [{"path": "scenario.is_practice_box", "op": "is_true", "desc": "不是练习盒"}]}},
             "quotes": ["本规则及任务附件未定义“较小”的尺寸范围或判别方法"]},
}

CLARIFICATIONS = {
    "R059": [{"type": "same_level_conflict", "status": "open", "behaviour": "申报蓝色练习盒时判 ambiguous 并引用冲突；非蓝色仍执行空心圆要求"}],
    "R060": [{"type": "undefined_threshold", "status": "open", "behaviour": "型号在外包装→pass；仅在附签→ambiguous；两处都无→reject；不借用R022等阈值"}],
}

DECISION_ORDER = ["applicability", "rule_specific_conflict_or_exception", "proven_violation", "decisive_unknown", "all_satisfied"]


def params_for(rule_id, rule_text):
    entry = CATALOG[rule_id]
    p = entry["params"]
    return p(rule_text) if callable(p) else dict(p)
