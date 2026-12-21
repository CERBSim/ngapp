# Writing ngapp apps

Notes for coding agents and authors of ngapp apps. This file holds what every
app needs; the files in `agent_docs/` (next to this file, in the installed
package) hold the details. Read the one that fits before you write code for
its topic:

| File | Read it when |
|---|---|
| `agent_docs/runtime.md` | the app does more than UI: HTTP requests, long running work, files, extra packages, JavaScript. Says what the browser runtime (pyodide) cannot do |
| `agent_docs/components.md` | building the UI: Quasar components, props, events, slots, layout, tables, dialogs, notifications, upload and download |
| `agent_docs/state.md` | the app has more than a few inputs: typed state with validation, nested state, what is stored in a case |
| `agent_docs/visualization.md` | plots (plotly) and 3D views |
| `agent_docs/compute.md` | `@compute` functions and compute environments |
| `agent_docs/testing.md` | tests of an app without a browser |

Human documentation with tutorials: the `docs/` directory of the ngapp
repository (not part of the installed package).

## Basics that are easy to get wrong

- App code runs in the browser (pyodide, Python in WebAssembly) on the
  platform and in static sites, and natively with `python -m <app> --dev`.
  Code that works natively can fail in the browser: no threads, no
  subprocesses, no sockets. A plain blocking call in an event handler is
  fine there (`urllib3.request(...)`, `time.sleep`). See
  `agent_docs/runtime.md`.
- Quasar components are `Q<Name>` in `ngapp.components`. Children are
  positional arguments, every Quasar prop is a keyword argument with the
  prefix `ui_` in snake_case: `QInput(ui_label="Amount", ui_type="number",
  ui_model_value=ref)`. Props without `ui_` (`dense=True`) raise `TypeError`.
  A string as child of an input is text next to it, not its label.
- Events are methods that return the component: `QBtn("Run").on_click(run)`,
  `inp.on_update_model_value(changed)`. A handler takes no argument or the
  event (`ev.value`, `ev.component`).
- Lifecycle hooks are registered, not overridden: `self.on_mounted(fn)`,
  `comp.on_unmount(fn)`, `comp.effect(fn)`. A method named `on_mounted` in
  your class replaces the registration function and breaks the component.
- Text and props change through observables, not through attributes:
  `self.message = Observable("")`, `Label(self.message)`, later
  `self.message.value = "Done"`. Assigning `label.value` or `label.text` sets
  a Python attribute nobody reads, without an error. The same holds for
  results: keep them in an `Observable` (or the state) and read it in the
  `computed` or `effect` that shows them; an effect that reads plain
  attributes (`self.mesh`) never runs again.
- `Show`, `For` and `Dynamic` take functions that build components
  (`lambda: Div(...)`), never components.
- `self.state["key"]` raises `KeyError` while the key is not set; the default
  of `self.state.ref("key", default)` is not written to the state. Read with
  `self.state.get("key", default)` or through the ref.
- Python functions inside prop values (for example `format` of a `QTable`
  column) are called asynchronously by the browser and cannot produce
  display values. Prepare display values in Python, for example formatted
  strings in the rows of a table.
- `self.js` and `self.quasar` (notifications, dialogs) only work once the
  component is mounted: in event handlers, `on_mounted` and `effect`, not in
  constructors.
- Packages besides the standard library, ngapp, numpy and urllib3 are named
  in `frontend_pip_dependencies` of the `AppConfig` (pure Python wheels or
  packages built for pyodide).

## The rule

> Build components once. Show changing values by binding observables or
> `computed` values. Change structure only with `Show`, `For` or `Dynamic`.
> Put imperative updates (figures, viewers) in `effect`. Expensive content is
> built in `on_mounted` or `effect`, never in a constructor.

What follows from it:

- The constructor of the app builds the whole component tree, including the
  content of `Show`, `For` and `Dynamic`. It runs in every environment, also
  in compute jobs, where compute functions are found by component path. Keep
  it cheap: no meshes, figures, solves, file or network access. A constructor
  that takes longer than 0.1 s (own time) or an app constructor that takes
  longer than 1 s logs a `Slow constructor` warning.
- Only what happens on mount is skipped in jobs: `on_mounted`,
  `component.effect` and the evaluation of props and text children bound to
  a `computed`. Those are evaluated when a browser shows the component.
- Keep the case data in `self.state` and read it inside `computed`, `Show`,
  `For`, `Dynamic` and `effect`: they follow the keys they read, whoever
  changes them (the user, a loaded case, a job result, another tab).
- State values are replaced, not mutated: `state["items"] = [*items, new]`.
  After an in-place change call `state.notify("items")`.
- Never write `ui_children = [...]` or create components in an event handler
  to show new values. Never toggle visibility with
  `ui_style="display: none"`.

## API

```python
from ngapp.app import App
from ngapp.components import Show, For, Dynamic, Label, QInput
from ngapp.observable import Observable, computed, effect, untracked, batch
from ngapp import flush_updates
```

| Name | Use |
|---|---|
| `Observable(value, name="", converter=None, formatter=None)` | a value with listeners; `.value`, `.peek()`, `.on_change(cb(new, old))` |
| `computed(fn, name="", equal=None)` | read-only derived value; lazy, follows what `fn` reads, notifies only when the result changed |
| `self.state.ref(key, default=None, converter=None)` | observable view of a state key; as `ui_model_value` it binds an input two-way to the key |
| `self.state[key]`, `self.state.get(key, default)` | tracked reads inside computed, structures and effects |
| `self.state.notify(key)` | report an in-place change of a value |
| `class S(StateModel): x: float = 1.0`, `class MyApp(App[S])` | typed `self.state`: fields validated by pydantic, reads followed like keys |
| `ref(lambda: s.x)` / `s.ref("x")` | `state.ref` of a field with its validation; `.error` holds why an input value was rejected |
| `ui_<prop>=observable_or_computed` | bound prop; a plain `Observable` on `ui_model_value` is two-way |
| `Label(computed(...))`, `Div("x = ", obs)` | bound text, updated in place |
| `Show(when, build, otherwise=None, keep=True)` | conditional content; with `keep=True` it is hidden, not destroyed |
| `For(items, render, key=None, otherwise=None, reactive=False)` | keyed list; rows of keys that stay keep their components |
| `Dynamic(build)` | region rebuilt when what `build` read changed |
| `component.effect(fn) -> dispose` | runs on mount and after its dependencies changed, while mounted; never in jobs |
| `untracked(fn)` / `with untracked():` | read without creating a dependency |
| `batch()` | group changes made outside an event handler; handlers are batched already |
| `flush_updates()` | send pending updates now (progress inside a long handler) |

- `when`, `items` and `build` accept an observable or a function. `build`,
  `render` and `otherwise` return a component, a string, an observable or a
  list of these.
- `For` keys default to the item (must be hashable). Components with an `id`
  inside a row need an id unique per row, for example a row component with
  `namespace=True` and `id=<key>`.
- Assigning a plain value to a prop bound to a `computed` removes the
  binding and logs a warning.

## Before and after

Before (rebuilds on every keystroke, flickers, loses focus):

```python
class Tank(App):
    def __init__(self):
        super().__init__()
        self.radius = QInput(ui_label="Radius", ui_model_value=1.0)
        self.radius.on_update_model_value(self.refresh)
        self.body = Div()
        self.plot = PlotlyComponent()
        self.component = Div(self.radius, self.body, self.plot)
        self.refresh()

    def refresh(self):
        r = float(self.radius.ui_model_value)
        warnings = check(r)
        self.body.ui_children = [
            Label(f"Volume: {volume(r):.3g}"),
            Div(*[Label(w) for w in warnings]),
        ]
        self.plot.draw(profile(r))
```

After:

```python
class Tank(App):
    def __init__(self):
        super().__init__()
        radius = self.state.ref("radius", 1.0, float)
        warnings = computed(lambda: check(radius.value))
        plot = PlotlyComponent()
        plot.effect(lambda: plot.draw(profile(radius.value)))
        self.radius_input = QInput(ui_label="Radius", ui_model_value=radius)
        self.component = Div(
            self.radius_input,
            Label(computed(lambda: f"Volume: {volume(radius.value):.3g}")),
            For(warnings, Label, otherwise=lambda: "No warnings"),
            plot,
        )
```

A complete reference app: `tests/local_app_reactive/app.py` in the ngapp
repository.

## Warnings

Logged on logger `ngapp.components`, once per class and creation site:

- `Slow constructor: ...`: move the work into `on_mounted` or an `effect`.
  Limits: `NGAPP_SLOW_INIT` (default 0.1 s), `NGAPP_SLOW_APP_INIT` (default
  1 s), `0` disables.
- `<Class>.ui_children replaced <n> times within 2 s with the same component
  types`: bind the changing values or use `Show` / `For` / `Dynamic`.
- `Handler of <Class> '<event>' created <n> components`: a parameter change
  should update values, not rebuild the UI. Content built by `Show`, `For`
  and `Dynamic` does not count; a handler that opens new UI on purpose (a
  view, a dialog) creates it inside `with creating_ui():`.
- `<Class>.<prop> bound to a computed was overwritten with a plain value`.

`NGAPP_DEV_WARNINGS=0` disables the last three. `NGAPP_BATCH_UPDATES=0`
sends every update at once instead of one message per event (debugging).
