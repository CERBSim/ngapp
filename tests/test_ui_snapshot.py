import json

from local_app_reactive import config

from ngapp import ui_snapshot
from ngapp.app import create_app
from ngapp.components import basecomponent as bc


def _ids(w, out):
    out.append(w["compId"])
    for slot in (w.get("init") or {}).get("slots", {}).values():
        if isinstance(slot, list):
            for c in slot:
                _ids(c, out)
    return out


def test_adopt_takes_over_snapshot_ids():
    """A new app shown from the snapshot keeps its ids: Python's components take them over"""
    dump = config.model_dump(exclude={"frontend_package"})
    text = ui_snapshot.create(dump)
    assert '"comp"' not in text
    base = 5 * 2**32
    snap = _ids(json.loads(text), [])

    app = create_app(dump, {})
    props = ui_snapshot.adopt(app, text, base)

    shifted = [
        i + base if isinstance(i, int) else f"t{int(i[1:]) + base}" if i[1:].isdigit() else i
        for i in snap
    ]
    assert _ids(props, []) == shifted
    assert any(isinstance(i, str) and i.startswith("t") for i in shifted)
    assert all(bc._components[i]._index == i for i in bc._components)
    assert bc._components[props["compId"]] is app
