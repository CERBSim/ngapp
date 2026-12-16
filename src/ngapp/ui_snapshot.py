"""Init data of an app's component tree as the browser gets it from create_app of a new case.
Deploys store it with the release; the browser shows it while Python is still loading and
create_app hands the browser's compIds of it over to the new components (adopt).

    python -m ngapp.ui_snapshot <output.json> [--no-case]   (AppConfig dump as JSON on stdin)
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from . import utils


def _plain(wrapper):
    """Wrapper props without the component objects"""
    init = wrapper.get("init")
    if not init:
        return wrapper
    init = {k: v for k, v in init.items() if k != "comp"}
    init["slots"] = {
        key: [_plain(w) for w in slot] if isinstance(slot, list) else slot
        for key, slot in init["slots"].items()
    }
    return {**wrapper, "init": init}


def create(config: dict, case: bool = True) -> str:
    """Snapshot of the app of config (an AppConfig dump), as JSON; case: with the session of a
    new case (FULL mode), the store is not contacted before a save"""
    from .app import create_app

    # the browser's environment, without a link
    env = utils.set_environment(utils.EnvironmentType.PYODIDE, case)
    env.frontend.protocol = 1
    if case:
        env.set_backend("http://127.0.0.1:9/api", "")
    app = create_app(config, {"case_id": None} if case else {})
    props = _plain(app._get_wrapper_props([utils._INLINE_MAX_COMPONENTS]))
    props["css"] = app._css
    return json.dumps(props, separators=(",", ":"))


def build(config, case: bool = True, timeout: float = 120) -> str | None:
    """Snapshot of the app of config (AppConfig) created in a fresh interpreter (the app modules
    of the caller may be outdated), None if the app fails to start without a browser"""
    dump = config.model_dump_json(exclude={"frontend_package", "python_packages"})
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "snapshot.json"
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "ngapp.ui_snapshot", str(out)]
                + ([] if case else ["--no-case"]),
                input=dump,
                text=True,
                capture_output=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            print("Warning: no UI snapshot, the app did not start in time")
            return None
        if proc.returncode != 0 or not out.exists():
            tail = "\n".join(proc.stderr.strip().splitlines()[-5:])
            print(f"Warning: no UI snapshot, the app did not start:\n{tail}")
            return None
        return out.read_text()


def _text_index(wrapper):
    cid = wrapper.get("compId")
    if isinstance(cid, str) and "text" in wrapper and cid[1:].isdigit():
        return int(cid[1:])
    return None


def _match(live, snap, base, ids, taken, components):
    lt = _text_index(live)
    if lt is not None:
        st = _text_index(snap)
        if st is not None:
            _take(lt, st + base, ids, taken, components)
        return
    lid, sid = live.get("compId"), snap.get("compId")
    if not isinstance(lid, int) or not isinstance(sid, int):
        return
    li, si = live.get("init"), snap.get("init")
    if not li or not si or li["type"] != si["type"]:
        return
    _take(lid, sid + base, ids, taken, components)
    for key, slot in li["slots"].items():
        other = si["slots"].get(key)
        if isinstance(slot, list) and isinstance(other, list):
            for a, b in zip(slot, other):
                _match(a, b, base, ids, taken, components)


def _take(old, new, ids, taken, components):
    # a component shown twice keeps its first id, a used id stays with its component
    if old in ids or new in taken or new in components:
        return
    ids[old] = new
    taken.add(new)


def _rename(wrapper, ids):
    cid = wrapper.get("compId")
    t = _text_index(wrapper)
    if t is not None:
        if t in ids:
            wrapper["compId"] = f"t{ids[t]}"
    elif isinstance(cid, int) and cid in ids:
        wrapper["compId"] = ids[cid]
    init = wrapper.get("init")
    if init:
        for slot in init["slots"].values():
            if isinstance(slot, list):
                for w in slot:
                    _rename(w, ids)


def adopt(root, text: str, base) -> dict:
    """Wrapper props of root (with init data) after its components took over the ids of the
    snapshot the browser shows (text, its ids shifted by base) where both trees agree. The
    browser speaks protocol 1: it renders the snapshot without the handshake"""
    from .components import basecomponent as bc

    utils.get_environment().frontend.protocol = 1
    props = root._get_wrapper_props([utils._INLINE_MAX_COMPONENTS])
    try:
        snap = json.loads(text)
    except (TypeError, ValueError):
        return props
    ids = {}
    _match(props, snap, int(base), ids, set(), bc._components)
    for old, new in ids.items():
        comp = bc._components.pop(old)
        comp._index = new
        bc._components[new] = comp
        if old in bc._frontend_known:
            bc._frontend_known.discard(old)
            bc._frontend_known.add(new)
    _rename(props, ids)
    return props


if __name__ == "__main__":
    case = "--no-case" not in sys.argv
    Path(sys.argv[1]).write_text(create(json.loads(sys.stdin.read()), case))
