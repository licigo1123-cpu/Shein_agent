"""Worker process for one plugin call.  Exit 3 = the plugin mutated its read-only arguments."""
import importlib
import json
import sys


def main():
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    p = json.load(sys.stdin)
    module, name = p["entry"].rsplit(":", 1)
    fn = getattr(importlib.import_module(module), name)
    args = [p[k] for k in ("inputs", "outputs", "references", "context")]
    before = json.dumps(args, sort_keys=True, ensure_ascii=False)
    result = fn(*args)
    if json.dumps(args, sort_keys=True, ensure_ascii=False) != before:
        sys.stderr.write("plugin mutated read-only input objects")
        sys.exit(3)
    try:
        text = json.dumps(result, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as e:
        sys.stderr.write(f"plugin report is not strict JSON: {e}")
        sys.exit(4)
    print(text)


if __name__ == "__main__":
    main()
