"""Conclusion-quality plugin.  Uses the public quality.metric (joint label+applicability, legal output).

Handles: missing, duplicate (unit invalid, no best-pick), execution errors (kept in `all`),
illegal labels, wrong rule version (invalid), extra IDs (reported separately, never enlarging the
denominator) and empty sets (core metrics null, never 0/1).
"""
from collections import defaultdict

from contracts import ContractError
from quality import metric

PLUGIN_ID, PLUGIN_VERSION = "quality", "1.0.0"


def _summary(m):
    keys = ("all", "correct", "pass", "reject", "ambiguous", "error", "invalid", "missing", "extraneous",
            "unidentified_invalid_records", "accuracy", "machine_review_rate", "machine_accuracy",
            "applicability_accuracy", "label_only_accuracy", "correct_decisive_coverage", "quality")
    return {k: m.get(k) for k in keys}


def evaluate(inputs, outputs, references, context):
    errors, diagnostics = [], []
    try:
        m = metric(references, outputs, inputs)
    except ContractError as e:
        return {"plugin_id": PLUGIN_ID, "plugin_version": PLUGIN_VERSION, "input_schema_version": "1.3.1",
                "metrics": {"accuracy": None, "machine_review_rate": None, "machine_accuracy": None, "quality": None},
                "diagnostics": [], "errors": [{"code": "invalid_reference_or_input", "detail": str(e)}]}
    metrics = _summary(m)
    if not references:
        metrics["note"] = "empty set: core metrics are null (N/A), not 0 or 1"
    # per rule/version breakdown (versions are never mixed)
    by = defaultdict(list)
    for r in references:
        by[(r["rule_id"], r["rule_version"])].append(r)
    per_rule = {}
    for (rid, ver), refs in sorted(by.items()):
        mm = metric(refs, outputs, inputs)
        per_rule[f"{rid}@{ver}"] = {"all": mm["all"], "accuracy": mm["accuracy"], "quality": mm["quality"],
                                    "invalid": mm["invalid"], "missing": mm["missing"], "error": mm["error"]}
    metrics["per_rule"] = per_rule
    ref_ids = {r["audit_unit_id"] for r in references}
    extra = sorted({p.get("audit_unit_id") for p in outputs if isinstance(p, dict) and p.get("audit_unit_id") not in ref_ids})
    for uid, out in sorted(m["outcomes"].items()):
        diagnostics.append({"audit_unit_id": uid, "outcome": out, "correct": uid in set(m["correct_ids"]),
                            "issues": m["issues"].get(uid, [])})
    return {"plugin_id": PLUGIN_ID, "plugin_version": PLUGIN_VERSION, "input_schema_version": "1.3.1",
            "metrics": metrics, "diagnostics": diagnostics, "extraneous_ids": [x for x in extra if x],
            "label_confusion_matrix": m["label_confusion_matrix"], "errors": errors,
            "note": "label_only_accuracy is diagnostic only; official totals come from organizer trusted code."}
