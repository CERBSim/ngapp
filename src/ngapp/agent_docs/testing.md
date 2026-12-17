# Testing an app without a browser

`ngapp.test_utils` mounts an app against a stand-in for the browser that
speaks the real protocol. The tests run in native Python (pytest), so they
check the logic and the update behaviour of the UI, not what the browser
runtime (pyodide) supports; see `runtime.md` for that. They need the package
`deepdiff`.

```python
from ngapp.test_utils import assert_stable, mount, standalone_app_test

@standalone_app_test
def test_radius():
    app = Tank()
    fe = mount(app)              # browser stand-in speaking the real protocol
    fe.messages.clear()
    with assert_stable(app):     # fails if components were recreated
        fe.event(app.radius_input, "update:model-value", "2")
    assert len(fe.messages) == 1 # one update message per event
```

- `fe.props(comp)`, `fe.children(comp)` (components and texts),
  `fe.mounted`, `fe.unmount(comp)`, `fe.mount(comp)`, `fe.calls` show what
  the browser would see.
- `fe.event` takes the browser's event name: `"update:model-value"` for
  inputs, `"click.stop"` for `on_click`; `fe.events(comp)` lists them.
- `assert_stable(app, allow=(panel,))` lets components inside `panel`
  (components or ids) be recreated. Content of `Show`, `For` and `Dynamic`
  is not checked; adding or removing components alone does not fail.

