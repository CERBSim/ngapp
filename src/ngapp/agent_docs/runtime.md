# Where app code runs

| Environment | Python | Used for |
|---|---|---|
| Browser (pyodide) | CPython in WebAssembly, in a web worker | apps on the platform, static sites (`ngapp.cli.build_website`) |
| Local | native CPython, the browser is only the display | `python -m <app> --dev` during development |
| Compute job | native CPython in a container | `@compute` functions (see `compute.md`) |

An app for the platform must work in the browser. Native Python allows more
than the browser, so "it runs locally" says little: test in pyodide.

## What the browser runtime cannot do

- No threads: `threading.Thread(...).start()` and `ThreadPoolExecutor`
  raise `RuntimeError: can't start new thread`. No `multiprocessing`, no
  `subprocess`.
- No sockets: `socket`, `urllib.request` (https fails with `TLS not
  supported`), `http.client`, `ftplib`, `smtplib`, database drivers.
- Requests are made by the browser, so the server must allow cross-origin
  requests (CORS). An API without CORS headers cannot be called from an app.
- The file system is in memory: files written with `open()` are gone after
  a reload and invisible to the user. Use upload and download components
  (`components.md`) and the state or storage of the app for data.
- Only pure Python wheels and packages built for pyodide can be installed.
  Packages with compiled extensions outside the pyodide distribution do not
  work.
- Do not start your own `asyncio` event loop and do not wrap blocking work
  into tasks or futures to "keep the UI responsive".

## What works, and how

- **Blocking code in event handlers.** Handlers, `on_mounted` and `effect`
  callbacks run as plain synchronous Python and may block: `time.sleep`,
  a synchronous HTTP request, a long loop. The browser page stays alive
  because Python runs in a worker.
- **HTTP requests**: call `urllib3` (always available) or `requests` (add
  `"requests"` to `frontend_pip_dependencies`) synchronously in the handler:

  ```python
  import urllib3

  def load(self):
      r = urllib3.request("GET", "https://api.example.org/data?x=1", timeout=10)
      if r.status != 200:
          self.error.value = f"The server answered {r.status}"
          return
      self.state["data"] = r.json()
  ```

  Not `urllib.request`, `httpx`, `aiohttp`, `pyodide-http`, `js.fetch` or
  threads. The same code runs natively.
- **Progress of long handlers.** Updates of one handler are sent when it
  returns. To show progress inside it, change the values and call
  `flush_updates()`:

  ```python
  from ngapp import flush_updates

  def run(self):
      self.busy.value = True
      flush_updates()
      for i in range(steps):
          work(i)
          self.progress.value = (i + 1) / steps
          flush_updates()
      self.busy.value = False
  ```

  Bind `busy` to `ui_loading` of the button or to a `Show` with a spinner.
- **Errors.** An exception in a handler is logged with its traceback to the
  browser console and does not reach the user. Catch what can fail
  (requests, parsing of user input) and show a message: a bound `QBanner`
  or `self.quasar.notify({"type": "negative", "message": text})`.
- **Packages.** Always available: the standard library, ngapp, numpy,
  pydantic, urllib3. Everything else is listed in the `AppConfig`:
  `frontend_pip_dependencies=["plotly", "scipy", "pandas", "requests"]`.
  Import heavy packages inside the function that needs them, not at module
  level, so the app starts fast.
- **JavaScript and browser APIs.** `self.js` is the JavaScript global
  object (`self.js.window`, `self.js.document`, `self.js.localStorage`),
  `self.quasar` the Quasar `$q` object. Both only after mount. In a
  constructor use `self.call_js(lambda js: ...)`, which runs once the page is
  ready. `new X(a)` of JavaScript is `self.js.X._new(a)`. Python
  callbacks for DOM events are wrapped with `self.create_event_handler(fn)`.

## Checking in the browser runtime

- Build the static site and open it: `python -m ngapp.cli.build_website -a
  <package>.appconfig -o html`, then serve `html/` with the headers
  `Cross-Origin-Opener-Policy: same-origin` and
  `Cross-Origin-Embedder-Policy: require-corp`.
- Click through the app there: an app that renders can still fail at the
  first click (a handler that starts a thread, a request without CORS).
- The Python output and tracebacks are in the browser console (of the
  worker).
