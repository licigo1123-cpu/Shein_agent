"""Version-comparison plugin: fixed / newly wrong / unchanged sets between a baseline and a candidate.

Joint correctness (legal + label + applicability) per unit; units are compared only within the same
(rule_id, rule_version); records of other versions never mix.  Without references the plugin reports
label changes only.
"""
from collections import defaultdict

from contracts import ContractError
from quality import metric

PLUGIN_ID, PLUGIN_VERSION = "compare", "1.0.0"


def _outcome_sets(refs, preds, inputs):
    m = metric(refs, preds, inputs)
    return set(m["correct_ids"]), m


def evaluate(inputs, outputs, references, context):
    base = context.get("baseline_outputs")
    if base is None:
        return {"plugin_id": PLUGIN_ID, "plugin_version": PLUGIN_VERSION, "input_schema_version": "1.3.1", "metrics": {},
                "diagnostics": [], "errors": [{"code": "baseline_outputs_missing", "detail": "use --baseline-outputs"}]}
    groups = defaultdict(list)
    for r in references:
        groups[(r["rule_id"], r["rule_version"])].append(r)
    result, totals = {}, {"fixed": 0, "new_errors": 0, "unchanged_correct": 0, "unchanged_wrong": 0}
    diag = []
    try:
        if references:
            for (rid, ver), refs in sorted(groups.items()):
                ids = {r["audit_unit_id"] for r in refs}
                b_ok, _ = _outcome_sets(refs, base, inputs)
                c_ok, _ = _outcome_sets(refs, outputs, inputs)
                fixed, new_err = sorted(c_ok - b_ok), sorted(b_ok - c_ok)
                same_ok, same_bad = sorted(b_ok & c_ok), sorted(ids - b_ok - c_ok)
                result[f"{rid}@{ver}"] = {"fixed": fixed, "new_errors": new_err, "unchanged_correct": same_ok, "unchanged_wrong": same_bad}
                totals["fixed"] += len(fixed)
                totals["new_errors"] += len(new_err)
                totals["unchanged_correct"] += len(same_ok)
                totals["unchanged_wrong"] += len(same_bad)
        else:
            bb = {p["audit_unit_id"]: p for p in base if isinstance(p, dict)}
            for p in outputs:
                q = bb.get(p.get("audit_unit_id"))
                if q and (q.get("label"), q.get("applicability")) != (p.get("label"), p.get("applicability")):
                    diag.append({"audit_unit_id": p["audit_unit_id"], "from": [q.get("label"), q.get("applicability")], "to": [p.get("label"), p.get("applicability")]})
            totals = {"label_changes": len(diag)}
    except ContractError as e:
        return {"plugin_id": PLUGIN_ID, "plugin_version": PLUGIN_VERSION, "input_schema_version": "1.3.1", "metrics": {},
                "diagnostics": [], "errors": [{"code": "invalid_reference_or_input", "detail": str(e)}]}
    totals["unchanged"] = totals.get("unchanged_correct", 0) + totals.get("unchanged_wrong", 0)
    return {"plugin_id": PLUGIN_ID, "plugin_version": PLUGIN_VERSION, "input_schema_version": "1.3.1",
            "metrics": totals, "sets": result, "diagnostics": diag, "errors": []}
