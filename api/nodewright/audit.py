"""Read-only audit of stored documents (design §20, phase 1).

For each canvas, template and (with --revisions) past revision, reports:

- spec: JSON Canvas 1.0 rules that canvas_format.validate leaves alone (it only
  rejects what would make a document unusable): colour format, file-node
  subpath, group backgroundStyle.
- schematic: the §15–17 features removed in 0.24.0 (built-in symbols, any icon
  node with pins, which the editor drew as a symbol, rotate/mirror, net labels,
  wires between such parts, colour by net).
- extensions: nodewright-only keys, which Obsidian ignores.

    python -m nodewright.audit [--revisions] [--json]

Reads DATABASE_URL like the app and never writes. Prints names and counts,
never document text.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter

from sqlalchemy import select

from . import styles

COLOR_RE = re.compile(r"^(#[0-9a-fA-F]{6}|#[0-9a-fA-F]{3}|[1-6])$")
BACKGROUND_STYLES = {"cover", "ratio", "repeat"}
SYMBOL_ICON_RE = re.compile(r"^icons/sym-([a-z0-9-]+)/")
# styleAttributes keys Obsidian's Advanced Canvas plugin draws; the rest are ours.
OWN_STYLE_KEYS = {"lineWidth", "cornerRadius", "iconColors", "rotate", "mirror"}


def _style(obj: dict) -> dict:
    sa = obj.get(styles.KEY)
    return sa if isinstance(sa, dict) else {}


def _is_part(node: dict) -> bool:
    """What the 0.16–0.23 editor treated as a schematic part (ui nodes.tsx
    isSymbol, plus net labels): wires ran between these."""
    return (bool(node.get("icon")) and bool(node.get("ports"))) or _style(node).get("shape") == "net"


def check(doc: dict) -> dict:
    """Findings for one document: {"spec": [str], "schematic": Counter, "extensions": Counter}."""
    spec: list[str] = []
    schematic: Counter = Counter()
    ext: Counter = Counter()
    nodes = [n for n in doc.get("nodes") or [] if isinstance(n, dict)]
    edges = [e for e in doc.get("edges") or [] if isinstance(e, dict)]
    by_id = {n.get("id"): n for n in nodes}

    for n in nodes:
        nid = n.get("id")
        if "color" in n and not COLOR_RE.match(str(n["color"])):
            spec.append(f"node {nid}: color {n['color']!r} is not #rrggbb or 1-6")
        if n.get("type") == "file" and "subpath" in n and not str(n["subpath"]).startswith("#"):
            spec.append(f"node {nid}: subpath {n['subpath']!r} does not start with #")
        if n.get("type") == "group" and "backgroundStyle" in n and n["backgroundStyle"] not in BACKGROUND_STYLES:
            spec.append(f"node {nid}: backgroundStyle {n['backgroundStyle']!r} is not cover|ratio|repeat")

        sa = _style(n)
        icon = n.get("icon")
        m = SYMBOL_ICON_RE.match(icon) if isinstance(icon, str) else None
        if m:
            schematic["junction" if m.group(1) == "junction" else "symbol"] += 1
        elif icon and n.get("ports"):
            schematic["icon_with_pins"] += 1
        if sa.get("shape") == "net":
            schematic["net_label"] += 1
        if sa.get("rotate") or sa.get("mirror"):
            schematic["rotate_or_mirror"] += 1

        if icon and not m:
            ext["icon"] += 1
        if n.get("ports"):
            ext["ports"] += 1
        if "schema" in n:
            ext["schema"] += 1
        for k in OWN_STYLE_KEYS & sa.keys():
            ext[f"style.{k}"] += 1

    for e in edges:
        eid = e.get("id")
        if "color" in e and not COLOR_RE.match(str(e["color"])):
            spec.append(f"edge {eid}: color {e['color']!r} is not #rrggbb or 1-6")
        sa = _style(e)
        if ("fromPort" in e and "toPort" in e and _is_part(by_id.get(e.get("fromNode")) or {})
                and _is_part(by_id.get(e.get("toNode")) or {}) and sa.get("pathfindingMethod") != "direct"):
            schematic["wire"] += 1
        if "fromPort" in e or "toPort" in e:
            ext["edge_ports"] += 1
        if e.get("waypoints"):
            ext["waypoints"] += 1
        for k in OWN_STYLE_KEYS & sa.keys():
            ext[f"style.{k}"] += 1

    if doc.get("colorByNet") is True:
        schematic["color_by_net"] += 1
    return {"spec": spec, "schematic": schematic, "extensions": ext}


def _rows(s, include_revisions: bool):
    """(kind, label, data) for every stored document."""
    from .models import Canvas, CanvasRevision, Template, User, Workspace

    users = {u.id: (u.username or u.id) for u in s.scalars(select(User))}
    tabs = {}
    q = select(Canvas, Workspace).join(Workspace, Workspace.id == Canvas.workspace_id)
    for c, w in s.execute(q):
        label = f"{users.get(w.owner_id, '?')} / {w.name} / {c.name}"
        tabs[c.id] = label
        yield "canvas", f"{label} (rev {c.revision})", c.data
    for t in s.scalars(select(Template)):
        yield "template", f"{users.get(t.owner_id, '?')} / {t.kind} '{t.name}'", t.data
    if include_revisions:
        q = select(CanvasRevision).order_by(CanvasRevision.canvas_id, CanvasRevision.revision)
        for r in s.scalars(q.execution_options(yield_per=200)):
            yield "revision", f"{tabs.get(r.canvas_id, r.canvas_id)} (rev {r.revision})", r.data


def run(db, include_revisions: bool = False) -> dict:
    report = {"documents": Counter(), "schematic": Counter(), "extensions": Counter(),
              "spec_issues": [], "schematic_docs": []}
    with db.session() as s:
        for kind, label, data in _rows(s, include_revisions):
            report["documents"][kind] += 1
            f = check(data if isinstance(data, dict) else {})
            report["schematic"].update(f["schematic"])
            report["extensions"].update(f["extensions"])
            if f["spec"]:
                report["spec_issues"].append({"kind": kind, "doc": label, "issues": f["spec"]})
            if f["schematic"]:
                report["schematic_docs"].append({"kind": kind, "doc": label, "features": dict(f["schematic"])})
    return report


def _print(report: dict) -> None:
    plural = {"canvas": "canvases", "template": "templates", "revision": "revisions"}
    docs = ", ".join(f"{n} {k if n == 1 else plural[k]}" for k, n in sorted(report["documents"].items()))
    docs = docs or "no documents"
    print(f"Audited {docs}.")
    print("\nJSON Canvas spec issues:", "none" if not report["spec_issues"] else "")
    for d in report["spec_issues"]:
        print(f"  [{d['kind']}] {d['doc']}")
        for issue in d["issues"]:
            print(f"      {issue}")
    print("\nSchematic features (design §15-17):", "none" if not report["schematic_docs"] else "")
    for d in report["schematic_docs"]:
        feats = ", ".join(f"{k} x{v}" for k, v in sorted(d["features"].items()))
        print(f"  [{d['kind']}] {d['doc']}: {feats}")
    print("\nnodewright-only keys in use (Obsidian ignores them):")
    for k, v in sorted(report["extensions"].items()):
        print(f"  {k}: {v}")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m nodewright.audit", description=__doc__.split("\n\n")[0])
    p.add_argument("--revisions", action="store_true", help="also audit every past revision")
    p.add_argument("--json", action="store_true", help="print the report as JSON")
    args = p.parse_args(argv)

    from .config import Settings
    from .db import Database

    report = run(Database(Settings.from_env().database_url), args.revisions)
    if args.json:
        json.dump(report, sys.stdout, indent=2, default=dict)
        print()
    else:
        _print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
