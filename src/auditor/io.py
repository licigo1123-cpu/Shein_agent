"""Strict JSON/JSONL IO shared by all commands (UTF-8, duplicate keys rejected, no NaN)."""
import json
import os
from pathlib import Path

from contracts import ContractError, read_rows, strict_loads  # noqa: F401  (public validator)


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False)


def write_json(path, obj, indent=2):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=indent, allow_nan=False, sort_keys=False) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def write_jsonl(path, rows):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text("".join(dump(r) + "\n" for r in rows), encoding="utf-8")
    os.replace(tmp, p)


def append_jsonl(path, row):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(dump(row) + "\n")
        f.flush()
        os.fsync(f.fileno())


def read_json(path):
    return strict_loads(Path(path).read_text(encoding="utf-8"))


def read_jsonl_lenient(path):
    """Line-by-line parse that keeps going: returns (rows, errors[{line, error}])."""
    rows, errors = [], []
    text = Path(path).read_text(encoding="utf-8")
    for i, line in enumerate(text.split("\n"), 1):
        if not line.strip():
            continue
        try:
            rows.append((i, strict_loads(line)))
        except ContractError as e:
            errors.append({"line": i, "error_code": "malformed_json", "detail": str(e)})
    return rows, errors
