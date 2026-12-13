"""Avro schema compatibility check for telemetry events (ADR-011) — no registry needed.

Two layers of rules, checked for the current schema against EVERY earlier version
(``BACKWARD_TRANSITIVE``), so that a replay from offset 0 can decode any event
ever written:

1. **Avro schema resolution** (reader = new schema, writer = old schema), per the
   Avro specification: a reader field missing from the writer needs a default;
   types must match or be promotable; enum symbols, unions, arrays, maps and
   fixed types must resolve.
2. **STAS authoring rules**, stricter than Avro: never remove, rename or change
   the type of a field (Avro would allow removal and promotions; STAS does not,
   because downstream code and replays still read those fields).

CLI (used by CI)::

    python -m pipelines.kafka.schema_compat                   # vs history/ only
    python -m pipelines.kafka.schema_compat --base origin/master

For every ``schemas/*.avsc`` the earlier versions are ``schemas/history/<name>.vN.avsc``
plus, with ``--base``, the file as it is on that git ref.  A schema that changed
since the base must also add the base version to ``history/`` (the decoder
fallback and the registry bootstrap read it from there).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

SCHEMA_DIR = Path(__file__).parent / "schemas"
HISTORY_DIR = SCHEMA_DIR / "history"

PRIMITIVES = {"null", "boolean", "int", "long", "float", "double", "bytes", "string"}
# writer type → reader types it can be read as (Avro specification, "Schema Resolution")
PROMOTIONS = {
    "int": {"long", "float", "double"},
    "long": {"float", "double"},
    "float": {"double"},
    "string": {"bytes"},
    "bytes": {"string"},
}

Schema = Any  # str | dict | list (raw Avro JSON)


# ── Named types ───────────────────────────────────────────────────────────────


def _fullname(schema: dict, namespace: str | None) -> str:
    name = schema["name"]
    if "." in name:
        return name
    ns = schema.get("namespace", namespace)
    return f"{ns}.{name}" if ns else name


def _collect_names(schema: Schema, namespace: str | None, names: dict[str, dict]) -> None:
    if isinstance(schema, list):
        for branch in schema:
            _collect_names(branch, namespace, names)
    elif isinstance(schema, dict):
        t = schema.get("type")
        if t in ("record", "error", "enum", "fixed"):
            full = _fullname(schema, namespace)
            names[full] = schema
            names.setdefault(schema["name"].rsplit(".", 1)[-1], schema)
            namespace = full.rsplit(".", 1)[0] if "." in full else namespace
            for f in schema.get("fields", []):
                _collect_names(f["type"], namespace, names)
        elif t == "array":
            _collect_names(schema["items"], namespace, names)
        elif t == "map":
            _collect_names(schema["values"], namespace, names)
        elif isinstance(t, dict | list):
            _collect_names(t, namespace, names)


class _Resolver:
    def __init__(self, reader: Schema, writer: Schema) -> None:
        self.r_names: dict[str, dict] = {}
        self.w_names: dict[str, dict] = {}
        _collect_names(reader, None, self.r_names)
        _collect_names(writer, None, self.w_names)
        self._seen: set[tuple[int, int]] = set()

    def _deref(self, schema: Schema, names: dict[str, dict]) -> Schema:
        if isinstance(schema, str) and schema not in PRIMITIVES:
            return names.get(schema, names.get(schema.rsplit(".", 1)[-1], schema))
        if isinstance(schema, dict) and not isinstance(schema.get("type"), str):
            return self._deref(schema["type"], names)
        if isinstance(schema, dict) and schema.get("type") in PRIMITIVES:
            return schema["type"]  # {"type": "long", "logicalType": ...} → "long"
        return schema

    @staticmethod
    def _kind(schema: Schema) -> str:
        if isinstance(schema, list):
            return "union"
        if isinstance(schema, str):
            return schema
        return schema["type"]

    def errors(self, reader: Schema, writer: Schema, path: str) -> list[str]:
        r = self._deref(reader, self.r_names)
        w = self._deref(writer, self.w_names)
        rk, wk = self._kind(r), self._kind(w)

        if wk == "union":
            # every writer branch must be readable
            out = []
            for branch in w:
                errs = self.errors(r, branch, path)
                if errs:
                    out.append(f"{path}: writer union branch {self._label(branch)} unreadable")
            return out
        if rk == "union":
            for branch in r:
                if not self.errors(branch, w, path):
                    return []
            return [f"{path}: {self._label(w)} matches no branch of reader union"]

        if rk != wk:
            if wk in PROMOTIONS and rk in PROMOTIONS[wk]:
                return []
            return [f"{path}: type {wk} cannot be read as {rk}"]

        if rk == "record":
            key = (id(r), id(w))
            if key in self._seen:  # recursive types
                return []
            self._seen.add(key)
            if not self._same_name(r, w):
                return [f"{path}: record {w['name']} cannot be read as {r['name']}"]
            out = []
            w_fields = {f["name"]: f for f in w.get("fields", [])}
            for f in r.get("fields", []):
                candidates = [f["name"], *f.get("aliases", [])]
                wf = next((w_fields[n] for n in candidates if n in w_fields), None)
                fpath = f"{path}.{f['name']}"
                if wf is None:
                    if "default" not in f:
                        out.append(f"{fpath}: added without a default")
                else:
                    out += self.errors(f["type"], wf["type"], fpath)
            return out
        if rk == "enum":
            if not self._same_name(r, w):
                return [f"{path}: enum {w['name']} cannot be read as {r['name']}"]
            missing = set(w["symbols"]) - set(r["symbols"])
            if missing and "default" not in r:
                return [f"{path}: enum symbols {sorted(missing)} removed without a default"]
            return []
        if rk == "fixed":
            if not self._same_name(r, w) or r["size"] != w["size"]:
                return [f"{path}: fixed {w['name']}({w['size']}) is not {r['name']}({r['size']})"]
            return []
        if rk == "array":
            return self.errors(r["items"], w["items"], f"{path}[]")
        if rk == "map":
            return self.errors(r["values"], w["values"], f"{path}{{}}")
        return []

    @staticmethod
    def _same_name(r: dict, w: dict) -> bool:
        short = w["name"].rsplit(".", 1)[-1]
        aliases = (a.rsplit(".", 1)[-1] for a in r.get("aliases", []))
        names = {r["name"].rsplit(".", 1)[-1], *aliases}
        return short in names

    @staticmethod
    def _label(schema: Schema) -> str:
        if isinstance(schema, dict):
            return schema.get("name", schema.get("type", "?"))
        return str(schema)


def avro_backward_errors(new: Schema, old: Schema) -> list[str]:
    """Problems reading data written with ``old`` using ``new`` (Avro resolution)."""
    return _Resolver(new, old).errors(new, old, _root(new))


# ── STAS authoring rules ──────────────────────────────────────────────────────


def _canonical_type(schema: Schema) -> str:
    """Type of a field for change detection; docs, defaults and order are ignored."""

    def strip(s: Schema) -> Schema:
        if isinstance(s, list):
            return [strip(b) for b in s]
        if isinstance(s, dict):
            keep = {k: v for k, v in s.items() if k not in ("doc", "default", "aliases", "order")}
            if "fields" in keep:
                keep["fields"] = [
                    {"name": f["name"], "type": strip(f["type"])} for f in keep["fields"]
                ]
            for k in ("items", "values", "type"):
                if k in keep and not isinstance(keep[k], str):
                    keep[k] = strip(keep[k])
            return keep
        return s

    return json.dumps(strip(schema), sort_keys=True)


def policy_errors(new: Schema, old: Schema) -> list[str]:
    """STAS rules: no field removed, renamed or retyped, at any depth.

    Allowed: new fields with defaults (checked by Avro resolution), new enum symbols,
    documentation changes.  A promotion (int → long) or a logical-type change is a
    type change.
    """
    out: list[str] = []

    def same_type(n: Schema, o: Schema, path: str) -> None:
        nd, od = isinstance(n, dict), isinstance(o, dict)
        nt = n.get("type") if nd else None
        ot = o.get("type") if od else None
        if nd and od and nt == ot == "record":
            record(n, o, path)
        elif nd and od and nt == ot == "enum" and n.get("name") == o.get("name"):
            removed = set(o["symbols"]) - set(n["symbols"])
            if removed:
                out.append(f"{path}: enum symbols {sorted(removed)} removed")
        elif nd and od and nt == ot == "array":
            same_type(n["items"], o["items"], f"{path}[]")
        elif nd and od and nt == ot == "map":
            same_type(n["values"], o["values"], f"{path}{{}}")
        elif _canonical_type(n) != _canonical_type(o):
            out.append(f"{path}: type changed (never change a field's type)")

    def record(n: dict, o: dict, path: str) -> None:
        new_fields = {f["name"]: f for f in n.get("fields", [])}
        for f in o.get("fields", []):
            fpath = f"{path}.{f['name']}"
            nf = new_fields.get(f["name"])
            if nf is None:
                renamed = [x["name"] for x in n["fields"] if f["name"] in x.get("aliases", [])]
                why = f"renamed to {renamed[0]}" if renamed else "removed"
                out.append(f"{fpath}: field {why} (never remove or rename a field)")
            else:
                same_type(nf["type"], f["type"], fpath)

    if isinstance(new, dict) and isinstance(old, dict):
        same_type(new, old, _root(new))
    return out


def _root(schema: Schema) -> str:
    return schema.get("name", "schema") if isinstance(schema, dict) else "schema"


def compatibility_errors(new: Schema, olds: Iterable[tuple[str, Schema]]) -> list[str]:
    """All violations of ``new`` against each ``(label, old)`` version."""
    out = []
    for label, old in olds:
        for e in avro_backward_errors(new, old) + policy_errors(new, old):
            out.append(f"vs {label}: {e}")
    return out


# ── Repository check (CI) ─────────────────────────────────────────────────────


def history_versions(name: str, history_dir: Path = HISTORY_DIR) -> list[tuple[str, Schema]]:
    """``(label, schema)`` for ``history/<stem>.vN.avsc``, oldest first."""
    stem = name.removesuffix(".avsc")
    paths = sorted(
        history_dir.glob(f"{stem}.v*.avsc"), key=lambda p: int(p.stem.rsplit(".v", 1)[1])
    )
    return [(f"history/{p.name}", json.loads(p.read_text("utf-8"))) for p in paths]


def _git_show(ref: str, path: Path) -> Schema | None:
    try:
        rel = path.resolve().relative_to(Path.cwd().resolve()).as_posix()
        out = subprocess.run(["git", "show", f"{ref}:{rel}"], capture_output=True, check=True)
    except (subprocess.CalledProcessError, ValueError, FileNotFoundError):
        return None  # new file, or not in a git checkout
    return json.loads(out.stdout.decode("utf-8"))


def check_repository(
    schema_dir: Path = SCHEMA_DIR,
    history_dir: Path | None = None,
    base: dict[str, Schema] | None = None,
) -> dict[str, list[str]]:
    """Errors per schema file. ``base`` maps file name → schema on the base ref."""
    history_dir = history_dir or schema_dir / "history"
    report: dict[str, list[str]] = {}
    for path in sorted(schema_dir.glob("*.avsc")):
        current = json.loads(path.read_text("utf-8"))
        olds = history_versions(path.name, history_dir)
        errors: list[str] = []
        previous = (base or {}).get(path.name)
        if previous is not None and _canonical(previous) != _canonical(current):
            olds.append(("base", previous))
            if not any(_canonical(o) == _canonical(previous) for _, o in olds[:-1]):
                stem = path.name.removesuffix(".avsc")
                errors.append(
                    f"changed since base: copy the base version to "
                    f"history/{stem}.v{len(olds)}.avsc"
                )
        errors += compatibility_errors(current, olds)
        report[path.name] = errors
    return report


def _canonical(schema: Schema) -> str:
    return json.dumps(schema, sort_keys=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", help="git ref to compare against, e.g. origin/master")
    parser.add_argument("--schema-dir", type=Path, default=SCHEMA_DIR)
    args = parser.parse_args(argv)

    base = None
    if args.base:
        base = {}
        for path in args.schema_dir.glob("*.avsc"):
            previous = _git_show(args.base, path)
            if previous is not None:
                base[path.name] = previous

    report = check_repository(args.schema_dir, base=base)
    failed = False
    for name, errors in report.items():
        if errors:
            failed = True
            for e in errors:
                print(f"::error file={args.schema_dir.name}/{name}::{name}: {e}")
        else:
            print(f"ok  {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
