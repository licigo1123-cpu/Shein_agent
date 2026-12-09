"""Unified command adapter: build | infer | annotate | iterate | evaluate  (+ ops helpers)."""
import argparse
import json
import os
import sys
from pathlib import Path

from . import PROTOCOL_VERSION


def main(argv=None):
    p = argparse.ArgumentParser(prog="run.sh", description=f"AI 商品审核官 (protocol {PROTOCOL_VERSION})")
    sp = p.add_subparsers(dest="command", required=True)
    b = sp.add_parser("build")
    b.add_argument("--rules", required=True)
    b.add_argument("--config", required=True)
    b.add_argument("--out", required=True)
    b.add_argument("--only", default=None, help="comma separated rule ids or rule@version (single-rule build)")
    b.add_argument("--reuse", default=None, help="previous BUILD_DIR for selective rebuild/impact accounting")
    i = sp.add_parser("infer")
    i.add_argument("--input", required=True)
    i.add_argument("--artifacts", required=True)
    i.add_argument("--out", required=True)
    i.add_argument("--no-resume", action="store_true")
    i.add_argument("--no-cache", action="store_true")
    i.add_argument("--assist-mode", choices=["artifact", "off", "shadow", "gated"], default="artifact",
                   help="vision second reading: use the build's setting (default) or override it for this run")
    i.add_argument("--assist-model", default=None, help="model name for the override (endpoint/key come from the environment)")
    i.add_argument("--assist-triggers", default=None, help="comma list of triggers allowed to change labels in gated mode")
    a = sp.add_parser("annotate")
    a.add_argument("--input", required=True)
    a.add_argument("--targets", required=True)
    a.add_argument("--artifacts", required=True)
    a.add_argument("--out", required=True)
    it = sp.add_parser("iterate")
    it.add_argument("--base", required=True)
    it.add_argument("--feedback", required=True)
    it.add_argument("--input", required=True)
    it.add_argument("--out", required=True)
    e = sp.add_parser("evaluate")
    e.add_argument("--plugin", required=True)
    e.add_argument("--inputs", required=True)
    e.add_argument("--outputs", required=True)
    e.add_argument("--references", required=True)
    e.add_argument("--out", required=True)
    e.add_argument("--baseline-outputs", default=None, help="optional second prediction file for version comparison")
    e.add_argument("--plugins-config", default=None)
    im = sp.add_parser("impact", help="change analysis between two builds")
    im.add_argument("--old", required=True)
    im.add_argument("--new", required=True)
    vd = sp.add_parser("version-diff", help="compare two versions of a rule in one build")
    vd.add_argument("--artifacts", required=True)
    vd.add_argument("--rule", default="B001")
    vd.add_argument("--from", dest="v1", default="3.0")
    vd.add_argument("--to", dest="v2", default="3.1")
    rg = sp.add_parser("registry", help="version registry: list | register | activate | rollback")
    rg.add_argument("action", choices=["list", "register", "activate", "rollback"])
    rg.add_argument("--dir", default=None)
    rg.add_argument("--name", default=None)
    rg.add_argument("--parent", default=None)
    ar = sp.add_parser("assist-report", help="calibrate the optional vision second reading from a shadow run")
    ar.add_argument("--outputs", required=True, help="predictions of an infer run with vision_assist.mode=shadow|gated")
    ar.add_argument("--references", required=True)
    ar.add_argument("--inputs", required=True)
    ar.add_argument("--out", default=None)
    hc = sp.add_parser("cases", help="run human-made cases from a folder of uploaded images + cases.csv")
    hc.add_argument("--dir", default=str(Path(__file__).resolve().parents[2] / "human_cases"))
    hc.add_argument("--artifacts", default=None)
    hc.add_argument("--relock", action="store_true", help="accept edited expectations and lock them again")
    hc.add_argument("--no-cache", action="store_true")
    hc.add_argument("--assist-mode", choices=["artifact", "off", "shadow", "gated"], default="artifact")
    hc.add_argument("--assist-model", default=None)
    sv = sp.add_parser("serve", help="start the operator console")
    sv.add_argument("--port", type=int, default=int(os.environ.get("AUDIT_PORT", 8765)))
    sv.add_argument("--host", default="127.0.0.1")
    args = p.parse_args(argv)

    if args.command == "build":
        from .build import run_build
        only = set(args.only.split(",")) if args.only else None
        meta = run_build(args.rules, args.config, args.out, only=only, reuse=args.reuse)
        print(json.dumps(meta["counts"], ensure_ascii=False))
        return 0 if meta["counts"]["error"] == 0 else 2
    if args.command == "infer":
        from .infer import run_infer
        override = None
        if args.assist_mode != "artifact":
            override = {"mode": args.assist_mode, "model": args.assist_model,
                        "gated_triggers": [t for t in args.assist_triggers.split(",") if t] if args.assist_triggers is not None else None}
        res, meta = run_infer(args.input, args.artifacts, args.out, resume=not args.no_resume, use_cache=not args.no_cache,
                              assist_override=override)
        print(json.dumps(meta["stats"], ensure_ascii=False))
        return 0
    if args.command == "annotate":
        from .annotate import run_annotate
        out = run_annotate(args.input, args.targets, args.artifacts, args.out)
        print(json.dumps({"annotations": len(out)}, ensure_ascii=False))
        return 0
    if args.command == "iterate":
        from .iterate import run_iterate
        rep = run_iterate(args.base, args.feedback, args.input, args.out)
        print(json.dumps({"action": rep["action"], "decisions": len(rep["decisions"])}, ensure_ascii=False))
        return 0
    if args.command == "evaluate":
        from .evaluate import run_evaluate
        rep = run_evaluate(args.plugin, args.inputs, args.outputs, args.references, args.out,
                           baseline_outputs=args.baseline_outputs, plugins_config=args.plugins_config)
        print(json.dumps({"plugin_id": rep.get("plugin_id"), "errors": len(rep.get("errors", []))}, ensure_ascii=False))
        return 0
    if args.command == "impact":
        from .build import impact
        print(json.dumps(impact(args.old, args.new), ensure_ascii=False, indent=2))
        return 0
    if args.command == "version-diff":
        from .build import version_diff
        print(json.dumps(version_diff(args.artifacts, args.rule, args.v1, args.v2), ensure_ascii=False, indent=2))
        return 0
    if args.command == "assist-report":
        from .assist_report import assist_report
        rep = assist_report(args.outputs, args.references, args.inputs, args.out)
        print(json.dumps({k: rep[k] for k in ("units_with_assist", "local", "assisted", "fixed", "broken",
                                              "recommended_gated_triggers")}, ensure_ascii=False))
        return 0
    if args.command == "registry":
        from . import registry
        print(json.dumps(registry.cli(args), ensure_ascii=False, indent=2))
        return 0
    if args.command == "cases":
        from .human_cases import CaseError, run_cases, write_param_sheet, ROOT as _R
        override = None
        if args.assist_mode != "artifact":
            override = {"mode": args.assist_mode, "model": args.assist_model, "gated_triggers": None}
        try:
            s, rows, problems = run_cases(args.dir, args.artifacts, relock=args.relock, use_cache=not args.no_cache,
                                          assist_override=override)
        except CaseError as e:
            print(f"错误：{e}", file=sys.stderr)
            return 2
        write_param_sheet(args.artifacts or _R / "results" / "artifacts", Path(args.dir).expanduser() / "规则参数对照.md")
        for r in rows:
            print(f"  {r['id']:<16} {r['rule']:<10} 期望 {r['expected']:<10} 系统 {r['actual']:<10} {r['verdict']}")
        for p in problems:
            print(f"  第 {p['row']} 行 {p['id']}：{p['error']}" if p["row"] else f"  {p['id']}：{p['error']}")
        print(f"一致 {s['agree']} / 不一致 {s['disagree']} / 执行失败 {s['failed']} / 仅观察 {s['observe_only']} / 行错误 {s['row_errors']}"
              + (f" / ⚠ 锁定后被修改 {s['changed_after_lock']}" if s["changed_after_lock"] else ""))
        print(f"报告：{Path(args.dir).expanduser() / 'out' / 'report.md'}")
        return 0
    if args.command == "serve":
        from .product.server import serve
        serve(args.host, args.port)
        return 0


if __name__ == "__main__":
    sys.exit(main())
