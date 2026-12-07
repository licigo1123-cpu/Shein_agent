"""Version registry: registered build dirs, parents, active pointer and an append-only history.

Stored in $AUDIT_HOME/registry.json (default ./var).  Activation/rollback move the pointer only;
artifacts are never overwritten.  Every pointer move records the artifact root digest.
"""
import os
import time
from pathlib import Path

from artifact_hash import path_digest

from .io import read_json, write_json


def home():
    d = Path(os.environ.get("AUDIT_HOME") or (Path(__file__).resolve().parents[2] / "var"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path():
    return home() / "registry.json"


def load():
    p = _path()
    if p.exists():
        return read_json(p)
    return {"versions": {}, "active": None, "history": []}


def save(reg):
    write_json(_path(), reg)


def register(build_dir, name=None, parent=None, kind="baseline"):
    reg = load()
    bd = str(Path(build_dir).resolve())
    digest = path_digest(bd)
    for n, v in reg["versions"].items():
        if v["dir"] == bd and v["sha256"] == digest:
            return n, reg  # idempotent
    name = name or f"v{len(reg['versions']) + 1}"
    if name in reg["versions"]:
        raise ValueError("version_name_exists")
    reg["versions"][name] = {"dir": bd, "sha256": digest, "parent": parent, "kind": kind,
                             "registered_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    reg["history"].append({"event": "register", "version": name, "sha256": digest, "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
    save(reg)
    return name, reg


def activate(name, event="activate"):
    reg = load()
    if name not in reg["versions"]:
        raise ValueError("unknown_version")
    v = reg["versions"][name]
    digest = path_digest(v["dir"])
    if digest != v["sha256"]:
        raise ValueError("artifact_digest_changed_since_registration")
    prev = reg["active"]
    reg["active"] = name
    reg["history"].append({"event": event, "version": name, "from": prev, "sha256": digest, "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
    save(reg)
    return reg


def rollback(name=None):
    reg = load()
    if name is None:
        # previous active from history
        acts = [h for h in reg["history"] if h["event"] in ("activate", "rollback")]
        if len(acts) < 2:
            raise ValueError("no_previous_version")
        name = acts[-2]["version"]
    return activate(name, event="rollback")


def active_dir():
    reg = load()
    if not reg["active"]:
        return None
    return reg["versions"][reg["active"]]["dir"]


def cli(args):
    if args.action == "list":
        return load()
    if args.action == "register":
        n, reg = register(args.dir, args.name, args.parent)
        return {"registered": n, "entry": reg["versions"][n]}
    if args.action == "activate":
        return activate(args.name)
    if args.action == "rollback":
        return rollback(args.name)
