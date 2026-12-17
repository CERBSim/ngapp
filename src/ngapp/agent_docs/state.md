# State of an app

The case data of an app lives in `self.state` (of the app and of every
component). It is what a saved case stores and what compute jobs receive.

## Plain state

```python
radius = self.state.ref("radius", 1.0, float)   # observable view of a key
QInput(ui_label="Radius", ui_type="number", ui_model_value=radius)
Label(computed(lambda: f"Area: {3.14159 * radius.value ** 2:.3g}"))
```

- `state.ref(key, default, converter)`: the same object per key. Its value is
  the default while the key is not set; assigning sets the key to
  `converter(value)`. As `ui_model_value` it binds an input two-way.
- `state[key]` raises `KeyError` while the key is not set, `state.get(key,
  default)` does not. Both are followed inside `computed`, `Show`, `For`,
  `Dynamic` and `effect`.
- Values are replaced, not mutated: `state["items"] = [*items, new]`. After
  an in-place change call `state.notify("items")`.
- Store numbers, strings, lists and dicts. Large or binary data belongs in
  `self.storage` of a component with an `id`
  (`self.storage.set("file", data)`, `self.storage.get("file")`).
- Values that are not case data (a busy flag, the open tab) are plain
  `Observable(value)` objects, not state keys.

## Typed state

Declare the case data in a `StateModel` (`from ngapp.state_model import
StateModel, ref`) and use it as `App[MyState]` / `Component[MyState]`;
`self.state` is then typed:

```python
class TankState(StateModel):
    radius: Annotated[float, Gt(0)] = 1.0         # pydantic constraints
    layers: int = Field(3, ge=1, title="Layers")  # or pydantic.Field
    curves: dict[str, Curve] = {}                 # TypedDict values stay dicts

class Tank(App[TankState]):
    def __init__(self):
        super().__init__()
        s = self.state
        radius = ref(lambda: s.radius)
        QInput(ui_model_value=radius,
               ui_error=computed(lambda: bool(radius.error.value)),
               ui_error_message=radius.error)
```

- Every field needs a default; a key that is not set reads as its default,
  so there is no need to write the defaults into the state.
- Use types the case store saves (numbers, strings, lists, dicts,
  `TypedDict`, `Literal`); values are stored as validated.
- Setting an invalid value raises `ValueError`; setting an attribute that is
  no field raises `AttributeError`. An invalid stored value (an old case) is
  read as the default and logged.
- Input text that does not validate is not stored, so the state never holds
  half-typed text. Show `ref.error` at the input and treat it as an error of
  the input (block runs on it).
- Replace values, do not change them in place:
  `s.curves = {**s.curves, key: curve}`.
- Model functions take the state (`def params(c: Case)`); jobs get the same
  typed state. `state.dump()` gives all fields (for fingerprints of inputs:
  undeclared keys never end up in them).
- A field typed with another `StateModel` (`wall: Wall`, no default) is a
  nested state stored in the namespace `wall/`; every nested field is
  followed on its own. Use it for groups of inputs; lists of records stay
  plain values (`list[MyTypedDict]`) or rows of components with their own
  `Component[RowState]`. Turning an existing field into a nested state
  changes where it is stored (old cases read the defaults).
- Field names must not be names of state methods (`get`, `keys`, `ns`,
  `ref`, `dump`, ...); the class raises `TypeError` otherwise.

