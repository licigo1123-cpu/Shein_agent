"""Semantic view over a perceived material: fields, labels, tags, packages, marks.

Shared by every rule.  Converts raw scene primitives into business-neutral facts:
  Field(key, value, status, bbox, label_id, void)   status: value|unreadable|empty
  Label(id, bbox, fields, void, complete, sides, carrier)  carrier: package|tag|unknown
"""
import re

from . import text as T

VERSION = "views-1.0"

KNOWN_KEYS = [
    "主型号", "兼容型号", "覆盖型号", "组件型号", "型号", "材料编号", "有效起始日", "有效截止日", "签发日", "撤回日",
    "批次号", "批次范围", "批次", "序列号", "件数", "支持地址", "启用日", "截止日", "产品名称", "Product Name",
    "容量", "净重", "总重", "可调高度", "标称重量", "生产日期", "生产日", "版本", "联系方", "规格", "内含物",
    "页码", "数量", "颜色", "替代关系", "填充物",
]

LOW_SCORE = 0.55  # OCR confidence below this -> value unreadable (unless a second reading confirms it)


def _inter(a, b):
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))


def _area(a):
    return max(0, a[2] - a[0]) * max(0, a[3] - a[1])


def _inside_center(b, outer):
    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    return outer[0] <= cx <= outer[2] and outer[1] <= cy <= outer[3]


def _union(a, b):
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]


KEY_ALIASES = {}  # candidate-policy overlay (iterate) may add verified synonyms


# OCR sometimes returns a traditional/variant glyph for a simplified key character
KEY_GLYPH_FOLD = str.maketrans({"凈": "净", "淨": "净", "總": "总", "號": "号", "標": "标", "簽": "签", "數": "数", "產": "产",
                                "廠": "厂", "說": "说", "書": "书", "證": "证", "編": "编", "碼": "码"})


def _edit1(a, b):
    """Levenshtein distance <= 1."""
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    if len(a) > len(b):
        a, b = b, a
    i = 0
    while i < len(a) and a[i] == b[i]:
        i += 1
    return a[i:] == b[i + 1:]


def parse_key(line):
    t = T.nfkc(line)
    k, v = T.split_field(t)
    if k is None:
        for key in sorted(KNOWN_KEYS, key=len, reverse=True):
            if t.startswith(key) and len(t) > len(key) and t[len(key)] in " ：:":
                k, v = key, t[len(key):].lstrip(" ：:")
                break
    if k is None:
        return None, t
    k = re.sub(r"\s+", " ", k).strip().translate(KEY_GLYPH_FOLD)
    return KEY_ALIASES.get(k, k), v


class Field:
    def __init__(self, key, value, status, bbox, text_bbox, label_id, raw, score, material_id, page_index):
        self.key, self.value, self.status = key, value, status
        self.bbox, self.text_bbox, self.label_id, self.raw, self.score = bbox, text_bbox, label_id, raw, score
        self.material_id, self.page_index = material_id, page_index
        self.void = False
        self.glyph_uncertain = False

    @property
    def readable(self):
        return self.status == "value"

    def fact(self):
        if self.status == "unreadable":
            return f"{self.key}字段值被遮挡或不可读"
        if self.status == "empty":
            return f"{self.key}字段值为空"
        return self.raw

    def __repr__(self):
        return f"Field({self.key}={self.value!r},{self.status})"


class Label:
    def __init__(self, rid, bbox, sides, material_id, page_index):
        self.id, self.bbox, self.sides = rid, bbox, sides
        self.fields, self.texts = [], []
        self.void = False
        self.carrier = "unknown"
        self.connected = None  # for tags: True / False / None(uncertain)
        self.unknown_lines = 0
        self.covered_by = []  # ids of labels lying on top of part of this one
        self.material_id, self.page_index = material_id, page_index

    @property
    def boundary_clear(self):
        return all(v == "border" for v in self.sides.values())

    def get(self, key):
        return [f for f in self.fields if f.key == key]

    def __repr__(self):
        return f"Label({self.id},{self.carrier},void={self.void},{self.fields})"


class MaterialView:
    """Everything the rules need about one (material_id, page_index)."""

    def __init__(self, material, scene, context):
        self.material = material
        self.material_id = material["material_id"]
        self.page_index = material["page_index"]
        self.role = material.get("role", "")
        self.scene = scene
        self.context = context or {}
        self.face_id = self.context.get("face_id")
        self.source_type = self.context.get("source_type")
        self.is_standard_front_view = self.context.get("is_standard_front_view")
        hdr = scene.get("header") or {}
        self.header_kind = hdr.get("kind")
        self.header_face = hdr.get("face")
        self.kind = self._kind()
        self._build()

    # ----------------------------------------------------------------- kind
    def _kind(self):
        hk = self.header_kind or ""
        if "证明" in hk or "文件" in hk or "证书" in hk:
            return "certificate"
        if "说明" in hk:
            return "instruction"
        if "本体" in hk or "商品" in hk:
            return "product"
        if "附签" in hk:
            return "tag"
        if "包装" in hk:
            return "package"
        r = self.role
        if "certificate" in r:
            return "certificate"
        if "tag" in r:
            return "tag"
        if "product" in r:
            return "product"
        if "instruction" in r or "manual" in r:
            return "instruction"
        return "package"

    # ----------------------------------------------------------------- build
    def _build(self):
        sc = self.scene
        rects = sc["rects"]
        self.occluders = sc.get("occluders", [])
        self.marks = sc.get("marks", [])
        self.connectors = sc.get("connectors", [])
        self.content_texts = [t for t in sc["texts"] if t["role"] == "content"]
        # containers: rects whose own text names them (外包装 / 商品本体 / 说明纸 / 附签 / 附图)
        self.containers = {}
        for r in rects:
            for t in self.content_texts:
                if _inside_center(t["bbox"], r["bbox"]) and r["bbox"][1] <= t["bbox"][1] <= r["bbox"][1] + 0.08:
                    name = T.nfkc(t["text"])
                    if re.fullmatch(r"(外包装|包装|包装盒|练习盒|商品本体|本体|商品|说明纸|说明书|附签|附图|证明附图|标识区|展示面)\S{0,4}", name):
                        self.containers[r["id"]] = name
        rect_by_id = {r["id"]: r for r in rects}
        # labels = white rects that contain at least one text line or are empty white boxes
        self.labels = []
        for r in rects:
            if r["fill"] != "white" or r["id"] in self.containers:
                continue
            if r["bbox"][2] - r["bbox"][0] > 0.85 and r["bbox"][3] - r["bbox"][1] > 0.75:
                continue  # whole page
            lab = Label(r["id"], r["bbox"], r.get("sides", {}), self.material_id, self.page_index)
            lab.parent = r.get("parent")
            lab.covered_by = r.get("covered_by") or []
            self.labels.append(lab)
        # assign texts to the smallest label containing their centre
        by_id = {lab.id: lab for lab in self.labels}

        def smallest_label(b):
            best = None
            for lab in self.labels:
                if any(c in by_id and _inside_center(b, by_id[c].bbox) for c in lab.covered_by):
                    continue  # this part of the label lies under the label covering it
                if _inside_center(b, lab.bbox) and (best is None or _area(lab.bbox) < _area(best.bbox)):
                    best = lab
            return best

        self.fields = []
        self.free_texts = []
        for t in self.content_texts:
            lab = smallest_label(t["bbox"])
            if lab is not None:
                lab.texts.append(t)
            else:
                self.free_texts.append(t)
            nt = T.nfkc(t["text"])
            if nt in ("作废", "已作废", "作废标签", "作废文件") or re.fullmatch(r"[【\[(（]?已?作废[】\])）]?", nt):
                if lab is not None:
                    lab.void = True
                else:
                    self.page_void = True
                continue
            key, val = parse_key(t["text"])
            if key is None:
                continue
            fb = list(t["bbox"])
            status = "value" if val else "empty"
            # occluder right next to / over the value region on the same row -> unreadable
            for o in self.occluders:
                ob = o["bbox"]
                h = fb[3] - fb[1]
                vov = max(0, min(fb[3], ob[3]) - max(fb[1], ob[1]))
                if vov >= 0.4 * h and ob[0] <= fb[2] + 0.03 and ob[2] >= fb[2] - 0.01:
                    status = "unreadable"
                    fb = _union(fb, ob)
            if status == "value" and t.get("score", 1) < LOW_SCORE and t.get("assist") != "confirmed":
                status = "unreadable"
            f = Field(key, val if status == "value" else (None if status == "unreadable" else ""), status, fb,
                      list(t["bbox"]), lab.id if lab else None, T.nfkc(t["text"]), t.get("score"), self.material_id,
                      self.page_index)
            f.glyph_uncertain = bool(t.get("glyph_uncertain"))
            f.assist = t.get("assist")
            self.fields.append(f)
            if lab is not None:
                lab.fields.append(f)
        for lab in self.labels:
            for f in lab.fields:
                f.void = lab.void
        # occluders fully inside a label that do not belong to a field line = unknown lines
        for o in self.occluders:
            lab = smallest_label(o["bbox"])
            if lab is None:
                continue
            if not any(f.status == "unreadable" and _inter(f.bbox, o["bbox"]) > 0 for f in lab.fields):
                lab.unknown_lines += 1
        # carrier: label inside / connected to a package container
        pkg_ids = [rid for rid, name in self.containers.items() if "包装" in name or "练习盒" in name]
        for lab in self.labels:
            if lab.parent in pkg_ids or any(_inside_center(lab.bbox, rect_by_id[p]["bbox"]) for p in pkg_ids):
                lab.carrier = "package"
                continue
            if pkg_ids:
                touching = [c for c in self.connectors if lab.id in c["touches"]]
                if any(set(c["touches"]) & set(pkg_ids) for c in touching):
                    lab.carrier, lab.connected = "tag", True
                elif any(c.get("occluded_end") for c in touching) or self._connection_occluded(lab, pkg_ids, rect_by_id):
                    lab.carrier, lab.connected = "tag", None
                else:
                    lab.carrier, lab.connected = "tag", False
            elif self.kind == "tag" or "tag" in self.role:
                lab.carrier, lab.connected = "tag", False
            elif self.kind in ("package",):
                lab.carrier = "package"
            else:
                lab.carrier = self.kind

    def _connection_occluded(self, lab, pkg_ids, rect_by_id):
        """An occluder sitting between the tag and the package box makes the link uncertain."""
        for p in pkg_ids:
            pb = rect_by_id[p]["bbox"]
            gap = [min(pb[2], lab.bbox[2]), min(pb[1], lab.bbox[1]), max(pb[0], lab.bbox[0]), max(pb[3], lab.bbox[3])]
            gap = [min(gap[0], gap[2]), gap[1], max(gap[0], gap[2]), gap[3]]
            for o in self.occluders:
                if _inter(gap, o["bbox"]) > 0:
                    return True
        return False

    # ----------------------------------------------------------------- queries
    def key_lookalikes(self, key):
        """Label lines that could be a misread of `key` (local, no network).

        * a parsed field whose key is one edit away from `key` and is not itself a known key, or
        * an unparsed low-confidence line whose start is one edit away from `key`.
        A clear scope with such a line is not evidence that the field is absent."""
        key = T.nfkc(key)
        if len(key) < 2:
            return []
        out = []
        for lab in self.labels:
            if lab.void:
                continue
            for t in lab.texts:
                k, _ = parse_key(t["text"])
                if k is not None:
                    if k != key and k not in KNOWN_KEYS and _edit1(k, key):
                        out.append(t)
                elif t.get("score", 1) < LOW_SCORE:
                    head = T.nfkc(t["text"]).replace(" ", "")[: len(key)]
                    if head != key and _edit1(head, key):
                        out.append(t)
        return out

    def find(self, key, include_void=False):
        return [f for f in self.fields if f.key == key and (include_void or not f.void)]

    def find_any(self, keys, include_void=False):
        return [f for f in self.fields if f.key in keys and (include_void or not f.void)]

    def text_blob(self, include_free=True):
        ts = []
        for lab in self.labels:
            ts += [t for t in sorted(lab.texts, key=lambda t: (t["bbox"][1], t["bbox"][0]))]
        if include_free:
            ts += self.free_texts
        return ts

    def joined(self):
        return "".join(T.squash(t["text"]) for t in self.text_blob())

    def page_bbox(self):
        return [0.0, 0.0, 1.0, 1.0]

    def describe(self):
        return {"material_id": self.material_id, "kind": self.kind, "face": self.face_id or self.header_face,
                "labels": [{"id": l.id, "carrier": l.carrier, "void": l.void, "connected": l.connected,
                            "fields": [(f.key, f.value, f.status) for f in l.fields]} for l in self.labels],
                "free": [t["text"] for t in self.free_texts]}
