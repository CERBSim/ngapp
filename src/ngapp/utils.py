"""Utility functions for the ngapp module"""

import base64
import contextvars
import dataclasses
import datetime
import functools
import hashlib
import importlib.util
import io
import json
import math
import os
import shutil
import sys
import tempfile
import threading
import time
import traceback
import typing
from contextlib import contextmanager
from enum import Enum
from importlib import import_module
from pathlib import Path
from zipfile import ZipFile

import orjson
import pydantic
from platformdirs import user_config_dir
from webgpu.link.base import LinkBase

from . import api
from . import observable as _observable

_TRACING = False


def calc_hash(*data):
    hash_ = hashlib.sha256()
    for d in data:
        hash_.update(d)
    return hash_.hexdigest()


_counts = {}


def _count_calls(f):
    if not _TRACING:
        return f

    def wrapper(*args, **kwargs):
        _counts[f.__name__] = _counts.get(f.__name__, 0) + 1
        return f(*args, **kwargs)

    return wrapper


def _reset_counts():
    if not _TRACING:
        return
    _counts.clear()


def _print_counts():
    if not _TRACING:
        return
    for name in sorted(_counts):
        print(f"\t{name:<30}: {_counts[name]}")


def _trace_call(name):
    if not _TRACING:
        return
    _counts[name] = _counts.get(name, 0) + 1


# components that may carry their init data in one message (protocol >= 1)
_INLINE_MAX_COMPONENTS = 2000
# seconds an update is held back while a handler runs
_BATCH_MAX_HOLD = 0.05
_BATCH_UPDATES = os.environ.get("NGAPP_BATCH_UPDATES", "1") != "0"
_MERGE_KEYS = frozenset(("props", "slots", "type", "text", "events", "source"))


def _json_safe(value):
    """value with float NaN/Inf replaced by None (they break JSON.parse of
    the whole message), containers are copied only if needed"""
    if value is None or isinstance(value, (str, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        if len(value) > 64 and _json_checked(value):
            return value
        out = None
        for k, v in value.items():
            w = _json_safe(v)
            if w is not v:
                if out is None:
                    out = dict(value)
                out[k] = w
        return value if out is None else out
    if isinstance(value, (list, tuple)):
        if len(value) > 64 and _json_checked(value):
            return value
        out = None
        for i, v in enumerate(value):
            w = _json_safe(v)
            if w is not v:
                if out is None:
                    out = list(value)
                out[i] = w
        return value if out is None else out
    return value


def _json_checked(value):
    """True if the fast encoder shows that value holds no NaN/Inf"""
    try:
        text = json.dumps(value, default=_json_other)
    except Exception:
        return False
    return "NaN" not in text and "Infinity" not in text


def _json_other(_):
    return None


class BaseFrontend:
    """Base class for the frontend"""

    link: LinkBase = None
    app = None
    # wire protocol of the connected frontend (0: no handshake)
    protocol = 0

    def __init__(self, link: LinkBase):
        self.link = link

    def update_component(self, comp, data, method, blocking=True):
        raise NotImplementedError()

    def flush(self, wait=True):
        """Send buffered component updates"""

    def reset_app(self, app):
        raise NotImplementedError("Calling reset from invalid environment!")

    def get_query_parameter(self, name: str):
        """Get a query parameter from the URL"""
        raise NotImplementedError()


class BrowserFrontend(BaseFrontend):
    def __init__(self, link: LinkBase):
        super().__init__(link)
        # compId -> [component, merged data, full resend, failed attempts]
        self._pending = {}
        # time of the oldest buffered update
        self._pending_since = None
        self._buffer_lock = threading.Lock()
        self._send_lock = threading.RLock()
        self._sending = False
        _wrap_link(link)

    @_count_calls
    def update_component(self, comp, data, method, blocking=True):
        if self.protocol < 1:
            return self._send_direct(comp, data, method, blocking)
        if (
            method != "update_frontend"
            or blocking
            or not (data is None or _MERGE_KEYS.issuperset(data))
        ):
            self.flush()
            return self._send_direct(comp, data, method, blocking)
        if not comp._frontend_known:
            return
        since = self._enqueue(comp, data)
        if _observable.current_batch() is None or not _BATCH_UPDATES:
            self.flush(wait=False)
        elif time.monotonic() - since > _BATCH_MAX_HOLD:
            # a long handler must not hide its progress
            self.flush(wait=False)
        else:
            _watch()

    def _send_direct(self, comp, data, method, blocking):
        if method not in comp._js_callbacks:
            return

        if comp._js_component is None:
            return

        if data is None:
            data = {
                "slots": comp._get_js_slots(),
                "props": comp._get_js_props(),
                "type": comp._component_name,
            }

        if "source" not in data:
            data["source"] = "frontend"

        ctx = comp.context
        if (
            data["source"] == "frontend"
            and ctx is not None
            and ctx.capture_events
        ):
            data["debug"] = comp._get_debug_data(
                method=method,
                **data,
            )

        comp._js_callbacks[method](data, _ignore_result=not blocking)

    def _enqueue(self, comp, data):
        text = data is not None and "text" in data
        key = f"t{comp._index}" if text else comp._index
        debug = None
        ctx = comp.context
        if ctx is not None and ctx.capture_events:
            debug = comp._get_debug_data(
                method="update_frontend", **(data or {})
            )
        with self._buffer_lock:
            item = self._pending.get(key)
            if item is None:
                item = self._pending[key] = [comp, {}, False, 0]
                if self._pending_since is None:
                    self._pending_since = time.monotonic()
            else:
                item[0] = comp
            merged = item[1]
            if data is None:
                item[2] = True
            else:
                for name, value in data.items():
                    if name == "props" or name == "slots":
                        if name in merged:
                            merged[name].update(value)
                        else:
                            merged[name] = dict(value)
                    elif name != "source":
                        merged[name] = value
            if debug is not None:
                merged["debug"] = debug
            return self._pending_since

    def flush(self, wait=True):
        """Send the buffered updates as one message. With wait=False a
        flush running in another thread is not waited for, it sends the
        updates of this thread too"""
        while self._pending:
            if not self._send_lock.acquire(wait):
                return
            try:
                if self._sending:
                    # called while this thread builds a message
                    return
                self._sending = True
                try:
                    self._send_pending()
                finally:
                    self._sending = False
            finally:
                self._send_lock.release()

    def _send_pending(self):
        with self._buffer_lock:
            pending, self._pending = self._pending, {}
            self._pending_since = None
        budget = [_INLINE_MAX_COMPONENTS]
        entries = []
        for key, item in pending.items():
            try:
                data = self._entry_data(*item[:3], budget)
            except Exception as e:
                # the component may be changing in another thread right now
                item[3] += 1
                if item[3] > 2:
                    print_exception(e)
                else:
                    self._requeue(key, item)
                continue
            if data:
                entries.append({"compId": key, "data": data})
        if entries and self.link is not None:
            self.link.call_method_ignore_return(
                id="updateComponents", args=[entries]
            )

    def _requeue(self, key, item):
        with self._buffer_lock:
            newer = self._pending.get(key)
            if newer is not None:
                for name, value in newer[1].items():
                    if name == "props" or name == "slots":
                        item[1].setdefault(name, {}).update(value)
                    else:
                        item[1][name] = value
                item[0] = newer[0]
                item[2] = item[2] or newer[2]
            self._pending[key] = item
            if self._pending_since is None:
                self._pending_since = time.monotonic()

    @staticmethod
    def _entry_data(comp, merged, full, budget):
        """Data of one entry, slots are serialised from the current state
        of the component (new children carry their init data)"""
        data = {}
        if full:
            data["slots"] = comp._get_js_slots(budget)
            data["props"] = _json_safe(dict(comp._get_js_props()))
            data["type"] = comp._component_name
        else:
            if "props" in merged:
                data["props"] = _json_safe(merged["props"])
            if "slots" in merged:
                data["slots"] = {
                    key: comp._serialize_slot(key, budget)
                    for key in merged["slots"]
                    if key in comp.ui_slots
                }
            if "type" in merged:
                data["type"] = merged["type"]
        if "text" in merged:
            data["text"] = merged["text"]
        if "events" in merged:
            data["events"] = comp._get_frontend_events()
        if "debug" in merged:
            data["source"] = "frontend"
            data["debug"] = merged["debug"]
        return data

    def reset_app(self, app):
        budget = [_INLINE_MAX_COMPONENTS] if self.protocol >= 1 else None
        self.link.call_method_ignore_return(
            id="resetApp", args=[app._get_wrapper_props(budget)]
        )
        self.app = app

    def open_case(self, case_id: int | None):
        """Open another case of the app in this tab (None: a new case); the
        platform saves the open case first (FULL mode)"""
        self.link.call_method_ignore_return(id="openCase", args=[case_id])

    def get_query_parameter(self, name: str, default=None):
        return self.link.get("router").currentRoute.value.query.get(
            name, default
        )

    def set_query_parameter(self, name: str, value: str):
        router = self.link.get("router")
        q = router.currentRoute.value.query
        q[name] = value
        router.replace({"query": q})

    @property
    def url_hash(self):
        h = self.link.get("router").currentRoute.value.hash or "#"
        return h[1:]

    @url_hash.setter
    def url_hash(self, value):
        return self.link.get("router").replace({"hash": "#" + value})

    @property
    def app_id(self):
        return self.get_query_parameter("appId", None)


def _wrap_link(link):
    """Buffered updates leave before any other message of the link"""
    send = getattr(link, "_split_and_send", None)
    if send is None or getattr(send, "_ngapp_flush", False):
        return

    def _split_and_send(data, key=None):
        frontend = _environment.frontend if _environment else None
        if (
            isinstance(frontend, BrowserFrontend)
            and frontend.protocol >= 1
            and frontend.link is link
        ):
            # also waits for a message another thread is sending
            with frontend._send_lock:
                frontend.flush()
        return send(data, key)

    _split_and_send._ngapp_flush = True
    link._split_and_send = _split_and_send


_watchdog = None
_watchdog_wake = threading.Event()


def _watch():
    """Sends updates that a running handler holds back for too long"""
    global _watchdog
    if _watchdog is None:
        if is_pyodide():
            return
        _watchdog = threading.Thread(
            target=_watchdog_run, name="ngapp-updates", daemon=True
        )
        _watchdog.start()
    if not _watchdog_wake.is_set():
        _watchdog_wake.set()


def _watchdog_run():
    while True:
        _watchdog_wake.wait()
        _watchdog_wake.clear()
        try:
            while True:
                frontend = _environment.frontend if _environment else None
                since = getattr(frontend, "_pending_since", None)
                if since is None:
                    break
                delay = since + _BATCH_MAX_HOLD - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                else:
                    frontend.flush()
        except Exception as e:
            print_exception(e)


def _flush_frontend():
    if _environment is not None:
        frontend = _environment.frontend
        if getattr(frontend, "_pending", None):
            frontend.flush()


# after the effects: one message per event
_observable.add_flush_hook(_flush_frontend, "effect")


def flush_updates():
    """Run pending reactions and send the component updates collected so
    far to the browser now (they are sent when the running event handler
    returns otherwise). Use it before raw JavaScript calls that rely on the
    updated page and for progress inside a long handler."""
    _observable.flush()
    if _environment is not None:
        _environment.frontend.flush()


def _has_component_ids(slot):
    return isinstance(slot, list) and any(
        isinstance(c, dict) and isinstance(c.get("compId"), int) for c in slot
    )


class ComputeFrontend(BaseFrontend):
    def update_component(self, comp, data, method, blocking=True):
        try:
            if comp._block_frontend_update:
                return

            if comp.context is None:
                return

            if comp.context.app is None:
                return

            if data is None:
                data = {
                    "data": comp._dump(),
                    "storage": comp.storage._dump_metadata(),
                }
            elif "slots" in data:
                # component ids of this process mean nothing to a browser
                slots = {
                    key: slot
                    for key, slot in data["slots"].items()
                    if not _has_component_ids(slot)
                }
                data = {k: v for k, v in data.items() if k != "slots"}
                if slots:
                    data["slots"] = slots
                elif not data:
                    return

            data["source"] = "backend"

            if comp.context.capture_events:
                data["debug"] = comp._get_debug_data(
                    method=method,
                    **data,
                )

            file_id = comp.context.app.metadata["id"]
            if file_id is None:
                return
            component_id = comp._fullid
            if component_id:
                api.post(
                    "/update_frontend",
                    data={
                        "file_id": file_id,
                        "component_id": component_id,
                        "method": method,
                        "data": data,
                    },
                )
        except Exception as e:
            print_exception(e, file=sys.stdout)


class EnvironmentType(str, Enum):
    """
    Environment type
    PYODIDE: Environment is a frontend (running with pyodide in the browser)
    COMPUTE: We are running a compute function on a separate compute node
    LOCAL_APP: Backend serves one app locally
    STANDALONE: Standalone mode with no frontend, used for testing
    """

    BACKEND = "Backend"
    PYODIDE = "Pyodide"
    COMPUTE = "Compute"
    LOCAL_APP = "LocalApp"
    STANDALONE = "Standalone"


class Environment:
    """Environment class to store the current environment

    Following situations are possible:

    1.) Pyodide environment
        type = EnvironmentType.PYODIDE
        have_backend = True | False

        This python instance is running in the browser in a web worker and communicates with the main thread via web worker postMessage interface.

        The backend might be:
            - No backend (frontend-only apps)
            - A full backend with http + websocket interface

    2.) Local App environment
        type = EnvironmentType.LOCAL_APP

        This python instance is running on a local machine and communicates with the frontend (also running locally) via websockets.

    3.) Compute environment
        type = EnvironmentType.COMPUTE

        This is a compute node running a compute function. It communicates with the full backend via http api interface.

    4.) Standalone environment
        type = EnvironmentType.STANDALONE


    """

    BACKEND = EnvironmentType.BACKEND
    PYODIDE = EnvironmentType.PYODIDE
    COMPUTE = EnvironmentType.COMPUTE
    LOCAL_APP = EnvironmentType.LOCAL_APP
    STANDALONE = EnvironmentType.STANDALONE

    type: EnvironmentType
    have_backend: bool = False
    # Storage maps onto component state and props are persisted through a
    # case store (ngapp.state.CaseSession)
    data_layer: bool = False
    # cases of the local app mode (ngapp.local_cases.LocalCases)
    local_cases = None
    # counts pages replaced by a reload or new window (local app mode), the
    # objects of the previous page are dead once it changes
    page: int = 0

    frontend: BaseFrontend
    backend_api_url: str = ""
    backend_api_token: str = ""
    backend_api_client_id: str = ""

    loaded_file_name: str = ""

    def __init__(self, type: EnvironmentType, have_backend: bool, link=None):
        self.type = type
        self.have_backend = have_backend

        match type:
            case EnvironmentType.PYODIDE:
                self.frontend = BrowserFrontend(link)
            case EnvironmentType.LOCAL_APP:
                self.frontend = BrowserFrontend(link)
            case EnvironmentType.COMPUTE:
                self.frontend = ComputeFrontend(link)
            case EnvironmentType.STANDALONE:
                self.frontend = BaseFrontend(link)

    @classmethod
    def set_backend(cls, api_url: str, api_token: str, client_id: str = ""):
        cls.backend_api_url = api_url
        cls.backend_api_token = api_token
        cls.backend_api_client_id = client_id
        cls.have_backend = bool(len(api_url))

    @property
    def link(self):
        return self.frontend.link

    @property
    def js(self):
        return self.link.get(None, None)

    @property
    def is_backend(self) -> bool:
        return (
            self.type == EnvironmentType.BACKEND
            or self.type == EnvironmentType.COMPUTE
        )

    def _update_python_component(
        self,
        file_id: int,
        method: str,
        data: dict,
        component_id: int | None = None,
    ):
        """This function is called from JS when updates are received via websocket messages from the backend"""

        if self.type != EnvironmentType.PYODIDE:
            raise RuntimeError(
                "update_component is only available in pyodide or local app environment"
            )
        app = self.frontend.app
        if app is None or app.context.file_id != file_id:
            return

        with _observable.batch(defer_listeners=False):
            if component_id is None:
                app._load_app(data)
                return

            comp = app[component_id]

            if not data:
                return

            changed = None
            if method == "update_frontend":
                if "data" in data:
                    comp._load(data["data"])
                if "props" in data:
                    comp._props.update(data["props"])
                if "storage" in data:
                    changed = comp.storage._load_metadata(data["storage"])

            if method in comp._js_callbacks:
                comp._js_callbacks[method](data)

            if changed:
                comp.storage._notify(changed)

    def load_file_local(self, options: dict | None = None):
        """(name, bytes) of a file chosen in the browser, None if cancelled"""
        options = {"multiple": False, "accept": ".sav"} | (options or {})
        try:
            pick = self.js.showOpenFilePicker(options)
        except Exception:
            return None
        handle = pick[0]
        try:
            Environment.loaded_file_name = str(handle.name)
        except Exception:
            Environment.loaded_file_name = ""
        return Environment.loaded_file_name, handle.getFile().arrayBuffer()

    def load_data_local(self, options: dict | None = None):
        import pickle

        picked = self.load_file_local(options)
        return None if picked is None else pickle.loads(picked[1])

    def reset_app(self, app):
        self.frontend.reset_app(app)

    def save_file_local(
        self, data: bytes | str, filename: str, options: dict | None = None
    ) -> None:
        write = self.begin_save_file_local(filename, options)
        if write is None:
            return
        write(data)

    def begin_save_file_local(
        self, filename: str, options: dict | None = None
    ):
        """Open the save file picker and return a writer callback.
        """
        options = options or {}
        if "suggestedName" not in options:
            options["suggestedName"] = filename

        try:
            pick = self.js.showSaveFilePicker(options)
        except Exception:
            return None

        def write(data: bytes | str) -> None:
            stream = pick.createWritable()
            stream.write(data)
            stream.close()

        return write

    def delete(cls, path):
        get_environment().delete(path)

    @property
    def is_pyodide(self) -> bool:
        return self.type == Environment.PYODIDE


_environment = None


def set_environment(
    type: EnvironmentType, have_backend: bool = True, link: LinkBase = None
):
    global _environment
    _environment = Environment(type, have_backend, link)
    if type == Environment.PYODIDE:
        import webgpu.platform
    return _environment


def get_environment() -> Environment:
    if _environment is None:
        raise RuntimeError("Environment not set")
    return _environment


@functools.cache
def is_pyodide() -> bool:
    """Check if the code is executed in pyodide (cached, a failed import is not)"""
    try:
        import pyodide.ffi
    except ImportError:
        return False
    return True


def is_production() -> bool:
    """Check if the code is executed in pyodide"""
    if not is_pyodide():
        return False
    return webapp_frontend.prod


def log(*args) -> None:
    """Log a message to the console"""
    if is_production():
        return
    message = " ".join(map(str, args))
    if is_pyodide():
        import webapp_frontend

        webapp_frontend.log(message)
    else:
        print("Log:", message)


def warning(*args) -> None:
    """Log a warning to the console"""
    if is_production():
        return
    message = " ".join(map(str, args))
    if is_pyodide():
        import webapp_frontend

        webapp_frontend.warning(message)
    else:
        print("Warning:", message)


def error(*args) -> None:
    """Log an message to the console"""
    message = " ".join(map(str, args))
    if is_pyodide():
        import webapp_frontend

        webapp_frontend.error(message)
        webapp_frontend.dialog({"type": "error", "message": message})
    else:
        print("Error:", message)


def confirm(title="", message="", on_ok=None, on_cancel=None):
    raise RuntimeError(
        "confirm is deprecated, use component.quasar.dialog instead"
    )


def call_js(func, *args, **kwargs):
    """Call a javascript function in the frontend"""
    import webgpu.platform as pl

    if pl.js is None:
        if args or kwargs:
            pl.execute_when_init(lambda js: func(js, *args, **kwargs))
        else:
            pl.execute_when_init(func)
    else:
        func(pl.js, *args, **kwargs)


def read_json(filename: str | Path) -> dict:
    """Read a file from the filesystem"""
    return orjson.loads(Path(filename).read_bytes())


def write_json(data: dict, filename: str | Path) -> None:
    """Write a file from the filesystem"""
    Path(filename).write_bytes(orjson.dumps(data))


def _get_user_config_dir(app_name: str = "ngapp") -> Path:
    """Return a cross-platform user configuration directory for ngapp.

    This uses platformdirs.user_config_dir, which follows the
    appropriate conventions on each supported operating system.
    """

    return Path(user_config_dir(app_name))


def _sanitize_app_id(app_id: str) -> str:
    """Sanitize an app identifier so it can be used as a folder name."""

    # Replace path separators and a few other problematic characters
    for ch in (os.sep, os.altsep, ":", " "):
        if ch:
            app_id = app_id.replace(ch, "_")
    return app_id


def default_usersettings_dir(app_id: str, app_name: str = "ngapp") -> Path:
    """Return the default directory for storing user-wide settings of an app.

    The directory is placed inside the ngapp user config directory and named
    after the given app_id (sanitized to be filesystem-safe).
    """

    safe_id = _sanitize_app_id(app_id)
    return _get_user_config_dir(app_name) / safe_id


def default_usersettings_path(app_id: str, app_name: str = "ngapp") -> Path:
    """Return the default *config.json* path for an app's user settings."""

    return default_usersettings_dir(app_id, app_name) / "config.json"


class SettingsFile:
    """JSON-backed key/value store for small settings files.

    This is a generic helper that loads and saves a JSON file on demand
    and exposes ``get``, ``set`` and ``update`` utilities. It is used by
    :class:`UserSettings` for both the main ``config.json`` and any
    additional JSON settings files in the app's settings directory.
    """

    def __init__(self, path: Path):
        self._path = path
        self._data: dict = {}
        self._loaded = False
        self._refs: dict = {}

    @property
    def path(self) -> Path:
        return self._path

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            if self._path.exists():
                self._data = orjson.loads(self._path.read_bytes())
            else:
                self._data = {}
        except Exception:
            # On any error, fall back to empty settings to avoid
            # breaking the UI.
            self._data = {}

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_bytes(orjson.dumps(self._data))

    def get(self, key: str, default=None):
        """Get a setting by key, returning default if missing."""

        self._load()
        return self._data.get(key, default)

    def set(self, key: str, value, *, autosave: bool = True) -> None:
        """Set a setting value and persist it (by default)."""

        self._load()
        self._data[key] = value
        if autosave:
            self._save()
        obs = self._refs.get(key)
        if obs is not None:
            obs.value = value

    def ref(self, key: str, default=None, converter=None):
        """Observable of a setting: writing it stores the setting, and
        :meth:`set` updates it, so bound inputs and views follow.

        >>> QToggle(ui_model_value=app.usersettings.ref("axes", True))
        """

        obs = self._refs.get(key)
        if obs is None:
            obs = _observable.Observable(
                self.get(key, default), f"settings.{key}", converter=converter
            )
            self._refs[key] = obs

            def store(value, _old):
                if self._data.get(key, default) != value:
                    self.set(key, value)

            obs.on_change(store)
        return obs

    def update(self, key: str):
        """Return a handler suitable for on_update_model_value.

        Example::

            nthreads = QInput(
                ui_label="Number of Threads",
                ui_model_value=app.usersettings.get("nthreads", default=None),
            )
            nthreads.on_update_model_value(
                app.usersettings.update("nthreads")
            )
        """

        def _handler(event):
            # Components usually pass an Event with a .value attribute,
            # but allow raw values as well for flexibility.
            value = getattr(event, "value", event)
            self.set(key, value)

        return _handler


class BackendSettingsFile(SettingsFile):
    """SettingsFile kept as user data of the backend (one record per name):
    the settings of an app in the browser, whose file system is not persistent"""

    DATA_TYPE = "ngapp_settings"

    def __init__(self, name: str):
        super().__init__(Path(name))
        self._name = name
        self._id = None

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        from . import api

        try:
            rows = api.get(f"/user_data/{self.DATA_TYPE}")
            row = next((r for r in rows if r.get("name") == self._name), None)
            if row is not None:
                self._id = row["id"]
                self._data = dict(row.get("data") or {})
        except Exception as e:
            print(f"loading user settings failed: {e}", file=sys.stderr)

    def _save(self) -> None:
        from . import api

        body = {"data": self._data, "name": self._name}
        try:
            if self._id is None:
                self._id = api.put(f"/user_data/{self.DATA_TYPE}", body)
            else:
                api.post(f"/user_data/{self._id}?data_type={self.DATA_TYPE}", body)
        except Exception as e:
            print(f"saving user settings failed: {e}", file=sys.stderr)


class BackendUserSettings(BackendSettingsFile):
    """UserSettings of an app in the browser with a backend"""

    def __init__(self, app_id: str):
        super().__init__(app_id)
        self.app_id = app_id

    def json_file(self, name: str) -> "SettingsFile":
        return BackendSettingsFile(f"{self.app_id}/{name.removesuffix('.json')}")


class UserSettings(SettingsFile):
    """Simple persistent storage for user-wide, per-app settings.

    Each app gets its own subfolder within the ngapp user config directory,
    and the main settings are stored in ``config.json`` inside that folder.

    Additional JSON settings files for the same app can be created via
    :meth:`json_file`.
    """

    def __init__(
        self,
        app_id: str,
        path: Path | None = None,
        app_name: str = "ngapp",
    ):
        self.app_id = app_id
        self._dir = default_usersettings_dir(app_id, app_name)
        settings_path = path or (self._dir / "config.json")
        super().__init__(settings_path)

    @property
    def directory(self) -> Path:
        """Directory that contains this app's JSON settings files."""

        return self._dir

    def json_file(self, name: str) -> "SettingsFile":
        """Return a SettingsFile wrapper for an additional JSON file.

        The file is created on first save. ``.json`` is appended to
        *name* if it does not already end with it.
        """

        if not name.endswith(".json"):
            name = f"{name}.json"
        return SettingsFile(self._dir / name)


def read_file(filename: str | Path) -> str:
    """Read a file from the filesystem"""
    with open(filename, "r", encoding="utf-8") as file:
        return file.read()


def read_file_binary(filename: str | Path) -> bytes:
    """Read a binary file from the filesystem"""
    with open(filename, "rb") as file:
        return file.read()


def write_file(
    filename: str | Path, data: str | bytes, binary: bool = False
) -> int:
    """Write a file to the filesystem"""
    with open(
        filename, "wb" if binary else "w", encoding=None if binary else "utf-8"
    ) as file:
        return file.write(data)


def time_now() -> float:
    """Return the current time as a timestamp"""
    return datetime.datetime.now().timestamp()


def load_image(filename: Path | str) -> str:
    filename = Path(filename)
    """Load an image from the filesystem and return it as a base64 encoded string"""
    with open(filename, "rb") as file:
        pic_enc = base64.b64encode(file.read()).decode("ascii")

    file_format = filename.suffix[1:].lower()
    if file_format == "svg":
        file_format = "svg+xml"

    return f"data:image/{file_format};base64," + pic_enc


@contextmanager
def set_directory(path: str):
    """Context manager to change the current working directory"""
    origin = Path().absolute()
    try:
        os.chdir(path)
        yield
    finally:
        os.chdir(origin)


def zip_directory(path: str, ignore: str = "*backend*") -> bytes:
    """Zip a directory and return the zip file as a bytes object"""
    root = os.path.dirname(path)
    base_dir = os.path.basename(path)
    with tempfile.TemporaryDirectory() as temp_dir:
        shutil.copytree(
            path,
            os.path.join(temp_dir, base_dir),
            ignore=shutil.ignore_patterns(ignore),
        )
        temp = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
        shutil.make_archive(temp.name[:-4], "zip", temp_dir, base_dir)
        data = read_file_binary(temp.name)
        os.remove(temp.name)
        return data


def _write_dist_info(root: str, module_name: str):
    """Minimal dist-info of the installed distribution of a module (name and
    version, no dependencies), so that micropip takes it as installed and
    does not fetch it again from PyPI as dependency of another package"""
    import importlib.metadata

    try:
        dist = importlib.metadata.distribution(module_name)
    except importlib.metadata.PackageNotFoundError:
        names = importlib.metadata.packages_distributions().get(module_name)
        if not names:
            return
        dist = importlib.metadata.distribution(names[0])
    name = dist.metadata["Name"]
    folder = Path(root, f"{name.replace('-', '_')}-{dist.version}.dist-info")
    folder.mkdir()
    (folder / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {name}\nVersion: {dist.version}\n"
    )
    (folder / "INSTALLER").write_text("webapp\n")


def zip_modules(
    modules: list[str], dist_info: bool = False, hide_backend: str | None = None
) -> bytes:
    """Zip a list of python modules and return the zip file as a bytes object;
    with dist_info the zip carries the metadata of their distributions,
    hide_backend (the app of a browser package) drops its subpackage <app>/backend"""
    pycache = shutil.ignore_patterns("*__pycache__*")
    with tempfile.TemporaryDirectory() as root:
        for module_name in modules:
            spec = importlib.util.find_spec(module_name)
            if spec is None:
                raise ModuleNotFoundError(f"Module {module_name} not found")
            for path in spec.submodule_search_locations:

                def ignore(directory, names, path=path, hide=module_name == hide_backend):
                    skip = pycache(directory, names)
                    if hide and os.path.samefile(directory, path):
                        skip |= {"backend"} & set(names)
                    return skip

                shutil.copytree(path, os.path.join(root, os.path.basename(path)), ignore=ignore)
            if dist_info:
                _write_dist_info(root, module_name)
        with tempfile.NamedTemporaryFile(suffix=".zip") as temp:
            pass
        with ZipFile(temp.name, mode="w") as zipfile:
            for dirname, _, files in os.walk(root):
                for file in files:
                    fn = Path(dirname, file)
                    afn = fn.relative_to(root)
                    zipfile.write(fn.absolute(), arcname=afn)
        data = read_file_binary(temp.name)
        os.remove(temp.name)
        return data


@dataclasses.dataclass
class JSFile:
    name: str
    lastModified: int
    type: str
    size: int
    data: bytes

    @staticmethod
    def from_js(js_file) -> "JSFile":
        if isinstance(js_file, JSFile):
            return js_file
        return JSFile(
            name=js_file.name,
            lastModified=js_file.lastModified,
            type=js_file.type,
            size=js_file.size,
            data=js_file.arrayBuffer(),
        )

    def to_js(self, js):
        return js.File._new(
            b"",
            self.name,
            {
                "lastModified": self.lastModified,
                "type": self.type,
            },
        )

    @property
    def lastModifiedDate(self) -> datetime.datetime:
        return datetime.datetime.fromtimestamp(self.lastModified)


@contextmanager
def temp_dir_with_files(
    data: dict[str, bytes | JSFile], extract_zip: bool = False, return_list=True
) -> list[Path] | Path:
    """Context manager to handle files stored in a dictionary

    :param data: The dictionary containing the file names and data
    :param extract_zip: Whether to extract zip files
    :param return_list: Whether to return a single file as list, or the file directly
    :yields: A list containing the file paths objects
    """

    def handle_zip(data: bytes, tmp_path: Path, files: list[Path]):
        byte_stream = io.BytesIO(data)
        with ZipFile(byte_stream, "r") as zip_ref:
            zip_ref.extractall(tmp_path)
            extracted_file_names = zip_ref.namelist()
            for extracted_file_name in extracted_file_names:
                files.append(tmp_path / extracted_file_name)

    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)
        file_paths = []
        for filename, file_data in data.items():
            if isinstance(file_data, JSFile):
                file_data = file_data.data

            if filename.endswith(".zip") and extract_zip:
                handle_zip(file_data, tmpdir, file_paths)
            else:
                file_path = tmpdir / filename
                with open(file_path, "wb") as file:
                    file.write(file_data)
                file_paths.append(file_path)
        if len(file_paths) == 1 and return_list is False:
            file_paths = file_paths[0]
        yield file_paths


class Job(pydantic.BaseModel):
    id: int

    def abort(self):
        api.post(f"/job/cancel/{self.id}", {})

    def get_status(self) -> dict:
        return api.get(f"/job/status/{self.id}")


class LocalJob:
    """Handle for a compute function running on the local machine.

    Mirrors the interface of :class:`Job` (the handle returned in the browser)
    so app code can treat both the same. In ``LOCAL_APP`` the function runs in
    a background thread, in ``STANDALONE`` it runs synchronously.
    """

    id = None

    def __init__(self, func, instance, args, kwargs, job_component=None):
        self._func = func
        self._instance = instance
        self._args = args
        self._kwargs = kwargs
        self._job_component = job_component
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._status = "queued"
        self._exception: BaseException | None = None

    def _run(self, depends_on=None):
        global _job_component
        for job in depends_on or []:
            if isinstance(job, LocalJob):
                job.wait()
        if self._cancel.is_set():
            self._status = "stopped"
            return
        self._status = "started"
        token = _current_job.set(self)
        _job_component = self._job_component
        try:
            self._func(self._instance, *self._args, **self._kwargs)
            self._status = "stopped" if self._cancel.is_set() else "finished"
        except BaseException as e:  # noqa: BLE001 - reported via get_status
            self._exception = e
            self._status = "stopped" if self._cancel.is_set() else "failed"
            print_exception(e)
        finally:
            _current_job.reset(token)
            _job_component = None
            if self._job_component is not None:
                self._job_component._reset_button()

    def start(self, threaded=True, depends_on=None):
        if threaded:
            self._thread = threading.Thread(
                target=self._run, args=(depends_on,), daemon=True
            )
            self._thread.start()
        else:
            self._run(depends_on)
        return self

    def abort(self):
        """Request cancellation. The compute function must poll `is_cancelled`."""
        self._cancel.set()

    def wait(self, timeout=None):
        if self._thread is not None:
            self._thread.join(timeout)

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def get_status(self) -> dict:
        return {
            "status": self._status,
            "exc_info": (
                "".join(
                    traceback.format_exception(
                        type(self._exception),
                        self._exception,
                        self._exception.__traceback__,
                    )
                )
                if self._exception is not None
                else None
            ),
        }


_current_job: contextvars.ContextVar[LocalJob | None] = contextvars.ContextVar(
    "ngapp_current_job", default=None
)


def get_current_job() -> LocalJob | None:
    """Get the handle of the compute function running in this thread, if any.

    Only local jobs have a handle; on a compute node the job runs in its own
    process and is stopped by killing it.
    """
    return _current_job.get()


def is_cancelled() -> bool:
    """Whether the running compute function was asked to stop.

    Long running compute functions should poll this and return early (saving
    what they have) when it turns true. On a compute node the process is killed
    instead, so this always returns False there.
    """
    job = _current_job.get()
    return job is not None and job.cancelled


_job_component = None


def get_job_component():
    """Get the current job component of the running job"""
    global _job_component
    return _job_component


DEFAULT_DOCKERFILE = """
FROM ubuntu:25.10
ENV DEBIAN_FRONTEND=noninteractive
RUN apt update && apt-get -y upgrade
RUN apt install -y python3 python3-pip python3-venv
RUN python3 -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
"""

__PDF_DOCKERFILE__ = """
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt update && apt-get -y upgrade
RUN apt install -y python3 python3-pip python3-venv pandoc texlive texlive-xetex texlive-latex-base texlive-latex-extra
RUN python3 -m venv /opt/venv
RUN . /opt/venv/bin/activate && \
pip install --upgrade pip && \
pip install playwright && \
playwright install-deps chromium && \
playwright install chromium && \
pip install docxtpl && \
pip install jinja2\n
ENV PATH="/opt/venv/bin:$PATH"
"""


def parse_memory(value) -> int:
    """Memory-like quantity in MB: 512 (MB), "512M", "8G", "1T", "16GiB" """
    import re

    if isinstance(value, (int, float)):
        return int(value)
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([kmgt]?)i?b?\s*", str(value).lower())
    if m is None:
        raise ValueError(f"invalid memory {value!r}, e.g. 512 (MB), '512M' or '8G'")
    factor = {"k": 1 / 1024, "": 1, "m": 1, "g": 1024, "t": 1024**2}[m.group(2)]
    return max(1, int(float(m.group(1)) * factor))


class ComputeEnvironment(pydantic.BaseModel):
    """Defines the resources of compute environments on the backend; memory values are in MB,
    strings like "512M" or "8G" are accepted"""

    model_config = pydantic.ConfigDict(extra="forbid")

    name: str = "default"
    # the most a job may use; a call gets cpus/memory by default and may only reduce
    # them, gpu memory and scratch are only reserved when a call asks (0 = not available)
    cpus: int = 1
    memory: int = 1024
    gpu_memory: int = 0
    scratch: int = 0
    env_type: typing.Literal["venv", "docker", "local"] = "venv"
    dockerfile: str = DEFAULT_DOCKERFILE
    pip_dependencies: list[str] = []
    # python version of the image ("3.14"), checked by the image build; compiled
    # compute_dependencies of the app are built for it, venv envs use it as base image
    python: str = pydantic.Field("", pattern=r"^(\d+\.\d+)?$")
    # api = True: a persistent service answers compute_node calls synchronously
    # (frontend -> backend -> service), for frequent short computations
    api: bool = False
    api_workers: int = 1
    api_timeout: int = 30  # seconds per call

    @pydantic.field_validator("memory", "gpu_memory", "scratch", mode="before")
    @classmethod
    def _mb(cls, value):
        return parse_memory(value)

    def __call__(self, *args, **kwargs):
        return compute_node(*args, **kwargs, compute_env=self)


pdf_compute_env = ComputeEnvironment(
    name="_internal_pdf",
    cpus=1,
    memory="1G",
    env_type="docker",
    dockerfile=__PDF_DOCKERFILE__,
)

webgui_compute_env = pdf_compute_env


def compute_node(
    _func=None,
    *,
    compute_env: str | ComputeEnvironment = "default",
    job_timeout: int | None = None,
    background: bool = False,
):
    """Compatibility alias of ngapp.jobs.compute"""
    from .jobs import compute

    legacy = _legacy_compute_node(
        compute_env=compute_env, job_timeout=job_timeout, background=background
    )
    decorator = compute(compute_env, timeout=job_timeout, _legacy=legacy)
    return decorator if _func is None else decorator(_func)


def _legacy_compute_node(
    _func=None,
    *,
    compute_env: str | ComputeEnvironment = "default",
    job_timeout: int | None = None,
    background: bool = False,
):
    """Run the decorated method on a compute node (without a case store).

    :param compute_env: name of the compute environment to run in
    :param job_timeout: how long the job may run (seconds) before the backend
        stops it. Defaults to the backend default (one hour). Only queued jobs
        are limited, a run on the local machine is never stopped by a timeout.
    :param background: in a compute environment with ``api = True`` calls are
        synchronous and return the result; set True to queue a job instead
        (long running functions).
    """
    from .app import App
    from .components.basecomponent import Component

    if isinstance(compute_env, ComputeEnvironment):
        compute_env = compute_env.name

    def decorator(f):
        try:
            environment = get_environment()
        except RuntimeError:
            return f
        match environment.type:
            case Environment.STANDALONE | Environment.LOCAL_APP:
                threaded = environment.type == Environment.LOCAL_APP

                @functools.wraps(f)
                def wrapper_local(
                    self: App | Component,
                    _job_component=None,
                    depends_on: list["Job | LocalJob"] | None = None,
                    *args,
                    **kwargs,
                ):
                    job = LocalJob(f, self, args, kwargs, _job_component)
                    if _job_component is not None:
                        _job_component.job = job
                    return job.start(threaded=threaded, depends_on=depends_on)

                wrapper_local.__is_compute_node_function = True
                wrapper_local.__compute_env = compute_env
                return wrapper_local

            case Environment.PYODIDE:

                @functools.wraps(f)
                def wrapper(
                    self: App | Component,
                    _job_component=None,
                    depends_on: list[str | int | Job] | None = None,
                    *args,
                    **kwargs,
                ):
                    app = self.context.app
                    comp_id = None
                    kwargs["job_component_id"] = (
                        _job_component._fullid if _job_component else ""
                    )
                    if issubclass(type(self), Component):
                        # compute node called from component function
                        comp_id = self._fullid
                        if comp_id is None:
                            raise RuntimeError(
                                f"Component needs `id` set to use compute node."
                            )
                    app.save()

                    if not background and _env_has_api(app, compute_env):
                        # synchronous call to the environment's service
                        return _call_api_service(
                            f"/app/{app._config.id}/call/{f.__name__}",
                            {
                                "file_id": app.context.file_id,
                                "compute_env": compute_env,
                                "comp_id": comp_id,
                                "args": args,
                                "kwargs": kwargs,
                            },
                        )

                    if depends_on:
                        for i, job in enumerate(depends_on):
                            if isinstance(job, Job):
                                job = job.id
                            depends_on[i] = str(job)

                    # TODO: self.lock() # lock the object to prevent changes during the computation
                    job = Job.model_validate(
                        api.post(
                            "/job",
                            {
                                "file_id": app.context.file_id,
                                "compute_env": compute_env,
                                "comp_id": comp_id,
                                "func": f.__name__,
                                "job_timeout": job_timeout,
                                "status": {
                                    "capture_events": app.context.capture_events,
                                    "capture_call_stack": app.context.capture_call_stack,
                                },
                                "depends_on": depends_on,
                                "args": args,
                                "kwargs": kwargs,
                            },
                        )
                    )
                    return job

                return wrapper

            case Environment.COMPUTE:

                @functools.wraps(f)
                def wrap(
                    self: App | Component,
                    *args,
                    job_id: int | None = None,
                    job_component_id: str = "",
                    **kwargs,
                ):
                    global _job_component

                    app = self.context.app
                    # job_id is None for synchronous api calls (no job, no job component)
                    _job_component = (
                        app[job_component_id]
                        if job_component_id and job_id is not None
                        else None
                    )
                    if _job_component:
                        _job_component.set_job_from_id(job_id=job_id)
                        _job_component.update_job_status()
                        app.save()

                    ret = f(self, *args, **kwargs)

                    # workaound the issue https://github.com/rq/rq/issues/1631,
                    # once fixed use update_job_status in on_succes callback
                    if _job_component:
                        _job_component._reset_button()

                    return ret

                # mark this function as a compute node function (for security checks on the server side)
                wrap.__is_compute_node_function = True
                wrap.__compute_env = compute_env
                return wrap

    # support both @compute_node and @compute_node()
    if _func is None:
        return decorator
    else:
        return decorator(_func)


def _call_api_service(url: str, body: dict, retries: int = 10):
    """POST to the backend, waiting while the service is (re)starting (503)"""
    for attempt in range(retries):
        try:
            return api.post(url, body)
        except RuntimeError as e:
            if "503" not in str(e.args[0]) or attempt == retries - 1:
                raise
            time.sleep(1)


def _env_has_api(app, env_name: str) -> bool:
    for env in getattr(app._config, "compute_environments", []):
        if env.name == env_name:
            return env.api
    return False


def replace_app(new_app):
    """Replace the current app instance with a new one"""
    env = get_environment().frontend
    env.reset_app(new_app)
    return new_app


def new_file(app, data=None):
    """Create a new file"""
    new_app = app.__class__()
    data = data or {}
    new_app._load_app(data)
    replace_app(new_app)
    return new_app


def load_file_backend(file_id: str):
    """Load a file from backend with given file id"""
    from .app import create_app

    data = api.get(f"/model/{file_id}")
    app_id = data["metadata"]["app_id"]
    app = create_app(app_id, data)
    replace_app(app)
    return app


def copy_file(app):
    """Create a new file and copy the data"""
    data = app._dump_app()
    name = data["metadata"].get("name", "")
    if name:
        name += " (copy)"
    data["metadata"]["name"] = name
    data["metadata"].pop("file_id", None)
    data["metadata"].pop("id", None)
    return new_file(app, data)


def print_exception(ex, file=sys.stderr):
    """Prints the exception and the traceback in red"""
    try:
        if is_pyodide():
            print(f"ERROR:  {ex}")
        else:
            from colorama import Fore

            print(Fore.RED + f"ERROR:  {ex}")
        if not isinstance(ex, str):
            traceback.print_exception(*sys.exc_info(), file=file)
    finally:
        if not is_pyodide():
            print(Fore.RESET)


def _get_app_assets(app_name: str):
    app_path = Path(import_module(app_name).__file__).parent
    for file in app_path.rglob("assets/*"):
        with open(file, "rb") as f:
            yield file.name, f.read()


def save_file_local(
    data: bytes | str, filename: str, options: dict | None = None
) -> None:
    get_environment().save_file_local(data, filename, options)
