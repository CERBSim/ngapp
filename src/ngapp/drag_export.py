"""Drag a component out of the app as a file (desktop, file manager, chat).

Chrome's ``DownloadURL`` drag data names a URL that is fetched on drop, so the
file is only written when a drop happens. The URLs are served by a server of
this process on localhost, with a random token per component.
"""

import os
import secrets
import shutil
import tempfile
import threading
import weakref
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import quote, unquote

from . import utils
from .observable import Observable, computed

_exports: "weakref.WeakValueDictionary[str, object]" = weakref.WeakValueDictionary()
_server = None
_lock = threading.Lock()

_DRAG_JS = """
if (!window.__ngappDragExport) {
  window.__ngappDragExport = true;
  document.addEventListener('dragstart', (e) => {
    const el = e.target.closest && e.target.closest('[data-ngapp-download]');
    if (!el) return;
    const d = el.getAttribute('data-ngapp-download');
    e.dataTransfer.setData('DownloadURL', d);
    e.dataTransfer.setData('text/uri-list', d.split(':').slice(2).join(':'));
    e.dataTransfer.effectAllowed = 'copy';
  });
}
"""


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        parts = self.path.lstrip("/").split("/", 1)
        comp = _exports.get(parts[0])
        if comp is None or len(parts) != 2:
            self.send_error(404)
            return
        filename = os.path.basename(unquote(parts[1]))
        tmpdir = tempfile.mkdtemp(prefix="ngapp_export_")
        path = os.path.join(tmpdir, filename)
        try:
            comp._drag_export_write(path)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(os.path.getsize(path)))
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(filename)}")
            self.end_headers()
            with open(path, "rb") as f:
                shutil.copyfileobj(f, self.wfile)
        except Exception as e:
            utils.print_exception(e)
            self.send_error(500, str(e))
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def log_message(self, *args):
        pass


def _port():
    global _server
    with _lock:
        if _server is None:
            _server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
            _server.daemon_threads = True
            threading.Thread(target=_server.serve_forever, daemon=True).start()
        return _server.server_address[1]


def _install_js(js):
    js.Function(_DRAG_JS)()


def drag_export(component, filename: str | Observable, write: Callable[[str], None],
                mime: str = "application/octet-stream"):
    """Make component draggable out of the app as the file filename, which
    write(path) creates when it is dropped. Only in the local app: the file
    is served on localhost"""
    if utils.get_environment().type != utils.EnvironmentType.LOCAL_APP:
        return
    token = secrets.token_urlsafe(16)
    _exports[token] = component
    component._drag_export_write = write
    base = f"http://127.0.0.1:{_port()}/{token}/"

    def download(name):
        name = name.replace(":", "_").replace("/", "_")
        return f"{mime}:{name}:{base}{quote(name)}"

    if isinstance(filename, Observable):
        value = computed(lambda: download(filename.value))
    else:
        value = download(filename)
    component._init_prop("draggable", "true")
    component._init_prop("data-ngapp-download", value)
    component.on_mounted(lambda: utils.call_js(_install_js))
