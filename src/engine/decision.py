"""Decision accumulator implementing the 总则 default order:

applicability -> rule-specific conflict / exception -> proven violation -> decisive unknown -> all satisfied.
Every finding carries evidence objects in the shared format (material_id, page_index, fact, bbox?).
"""
VERSION = "decision-1.0"


def ev(material_id, page_index, fact, bbox=None, quote=None):
    e = {"material_id": material_id, "page_index": int(page_index), "fact": str(fact).strip() or "见材料"}
    if bbox is not None:
        b = [round(max(0.0, min(1.0, float(x))), 6) for x in bbox]
        if b[0] < b[2] and b[1] < b[3]:
            e["bbox"] = b
    if quote:
        e["rule_quote"] = quote
    return e


def ev_field(f, fact=None):
    return ev(f.material_id, f.page_index, fact or f.fact(), f.bbox)


def ev_view(v, fact, bbox=None):
    return ev(v.material_id, v.page_index, fact, bbox)


class Decision:
    def __init__(self, quote=None):
        self.quote = quote
        self.applicability = "applicable"
        self.na_reason = None
        self.unknown_conditions = []
        self.conflicts, self.rejects, self.unknowns, self.oks = [], [], [], []
        self.clarifications = []
        self.steps = []

    # applicability ------------------------------------------------------
    def not_applicable(self, reason):
        self.applicability = "not_applicable"
        self.na_reason = reason
        return self

    def applicability_unknown(self, missing, reason):
        self.applicability = "unknown"
        self.unknown_conditions += list(missing)
        self.na_reason = reason
        return self

    # findings -----------------------------------------------------------
    def _add(self, bucket, code, reason, evidence):
        bucket.append({"code": code, "reason": reason, "evidence": [e for e in (evidence or []) if e]})
        self.steps.append({"bucket": {id(self.conflicts): "conflict", id(self.rejects): "reject",
                                      id(self.unknowns): "unknown", id(self.oks): "ok"}[id(bucket)],
                           "code": code, "reason": reason})

    def conflict(self, code, reason, evidence=None):
        self._add(self.conflicts, code, reason, evidence)

    def reject(self, code, reason, evidence=None):
        self._add(self.rejects, code, reason, evidence)

    def unknown(self, code, reason, evidence=None):
        self._add(self.unknowns, code, reason, evidence)

    def ok(self, code, reason, evidence=None):
        self._add(self.oks, code, reason, evidence)

    def clarify(self, item):
        self.clarifications.append(item)

    # resolution -------------------------------------------------------
    def resolve(self):
        def collect(items):
            seen, out = set(), []
            for it in items:
                for e in it["evidence"]:
                    k = (e["material_id"], e["page_index"], e["fact"], tuple(e.get("bbox", ())))
                    if k not in seen:
                        seen.add(k)
                        out.append(e)
            return out

        if self.applicability == "not_applicable":
            return dict(label="pass", applicability="not_applicable", reason_code="rule_not_applicable",
                        reason=self.na_reason or "规则明确不适用。", evidence=[])
        if self.applicability == "unknown":
            return dict(label="ambiguous", applicability="unknown", reason_code="applicability_unknown",
                        reason=(self.na_reason or "适用条件未知") + ("；缺失条件：" + "、".join(self.unknown_conditions) if self.unknown_conditions else ""),
                        evidence=[])
        if self.conflicts:
            c = self.conflicts[0]
            return dict(label="ambiguous", applicability="applicable", reason_code=c["code"],
                        reason="；".join(x["reason"] for x in self.conflicts), evidence=collect(self.conflicts + self.oks))
        if self.rejects:
            return dict(label="reject", applicability="applicable", reason_code=self.rejects[0]["code"],
                        reason="；".join(x["reason"] for x in self.rejects), evidence=collect(self.rejects + self.oks))
        if self.unknowns:
            return dict(label="ambiguous", applicability="applicable", reason_code=self.unknowns[0]["code"],
                        reason="；".join(x["reason"] for x in self.unknowns), evidence=collect(self.unknowns + self.oks))
        return dict(label="pass", applicability="applicable", reason_code="all_requirements_met",
                    reason="；".join(x["reason"] for x in self.oks) or "全部适用要求满足。", evidence=collect(self.oks))
