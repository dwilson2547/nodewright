"""The read-only document audit (design §20, phase 1)."""

from nodewright import audit

from .conftest import H
from .test_phase2 import first_canvas


def _n(id, **extra):
    return {"id": id, "type": "text", "text": id, "x": 0, "y": 0, "width": 80, "height": 80, **extra}


PINS = [{"id": "1", "side": "left", "at": 0.5}, {"id": "2", "side": "right", "at": 0.5}]
SCHEMATIC = {
    "colorByNet": True,
    "nodes": [
        _n("r1", icon="icons/sym-resistor/Resistor.svg", ports=PINS,
           styleAttributes={"rotate": "90"}),
        _n("j", icon="icons/sym-junction/Junction.svg", ports=PINS),
        _n("mine", icon="icons/" + "a" * 32 + "/Thing.svg", ports=PINS),
        _n("vcc", ports=[{"id": "net", "side": "left", "at": 0.5}], styleAttributes={"shape": "net"}),
        _n("plain"),
    ],
    "edges": [
        {"id": "w1", "fromNode": "r1", "fromPort": "2", "toNode": "vcc", "toPort": "net"},
        {"id": "w2", "fromNode": "j", "fromPort": "1", "toNode": "mine", "toPort": "2"},
        # direct lines were never wires, nor lines to an ordinary node
        {"id": "d", "fromNode": "r1", "fromPort": "1", "toNode": "j", "toPort": "2",
         "styleAttributes": {"pathfindingMethod": "direct"}},
        {"id": "x", "fromNode": "r1", "toNode": "plain"},
    ],
}


def test_check_finds_schematic_features():
    f = audit.check(SCHEMATIC)
    assert f["spec"] == []
    assert dict(f["schematic"]) == {"symbol": 1, "junction": 1, "icon_with_pins": 1, "net_label": 1,
                                    "rotate_or_mirror": 1, "wire": 2, "color_by_net": 1}
    assert f["extensions"]["ports"] == 4 and f["extensions"]["icon"] == 1
    assert f["extensions"]["style.rotate"] == 1


def test_check_plain_and_spec_issues():
    clean = {"nodes": [_n("a", color="#12abEF"), _n("b", color="3"),
                       {"id": "f", "type": "file", "file": "Other.canvas", "subpath": "#a",
                        "x": 0, "y": 0, "width": 10, "height": 10}],
             "edges": [{"id": "e", "fromNode": "a", "toNode": "b", "color": "#fff"}]}
    f = audit.check(clean)
    assert f["spec"] == [] and not f["schematic"] and not f["extensions"]

    bad = {"nodes": [_n("a", color="red"),
                     {"id": "f", "type": "file", "file": "x.canvas", "subpath": "a",
                      "x": 0, "y": 0, "width": 10, "height": 10},
                     {"id": "g", "type": "group", "backgroundStyle": "tile",
                      "x": 0, "y": 0, "width": 10, "height": 10}],
           "edges": [{"id": "e", "fromNode": "a", "toNode": "f", "color": "7"}]}
    assert len(audit.check(bad)["spec"]) == 4


def test_run_over_database(app_and_provider, client, capsys):
    app, _ = app_and_provider
    _, tab = first_canvas(client)
    url = f"/api/canvases/{tab['id']}"
    r = client.put(url, json={"base_revision": 1, "data": SCHEMATIC}, headers=H)
    assert r.status_code == 200, r.text
    r = client.put(url, json={"base_revision": 2, "data": {"nodes": [_n("a")], "edges": []}}, headers=H)
    assert r.status_code == 200, r.text
    page = {"nodes": [_n("p", color="blue")], "edges": []}
    assert client.post("/api/templates", json={"name": "P", "kind": "page", "data": page},
                       headers=H).status_code in (200, 201)

    current = audit.run(app.state.db)
    assert current["documents"]["canvas"] == 1 and current["documents"]["template"] == 1
    assert current["schematic_docs"] == []  # the schematic version is only in history
    assert [d["kind"] for d in current["spec_issues"]] == ["template"]

    full = audit.run(app.state.db, include_revisions=True)
    assert [d["doc"].endswith("(rev 2)") for d in full["schematic_docs"]] == [True]
    audit._print(full)
    assert "rev 2): color_by_net x1" in capsys.readouterr().out
