# Components

```python
from ngapp.components import *   # Q components, helpers, Show / For / Dynamic
```

## Quasar components

Every Quasar component exists as `Q<Name>` (`QBtn`, `QInput`, `QSelect`,
`QCard`, `QTable`, `QDialog`, `QTabs`, ...). Rules:

- Children are positional: `QCard(QCardSection("Title"), QCardActions(btn))`.
  Strings are text children, also in inputs: `QInput("City")` shows the text
  next to the field, the label of a field is `ui_label="City"`.
- Props are keyword arguments `ui_<prop>` in snake_case; the names are the
  ones of the Quasar documentation (https://quasar.dev/vue-components):
  `label` is `ui_label`, `model-value` is `ui_model_value`, `no-caps` is
  `ui_no_caps`. Every component also takes `ui_class`, `ui_style` and `id`.
- A prop set after creation is an attribute: `btn.ui_disable = True`. Prefer
  binding: `QBtn("Run", ui_disable=computed(lambda: not valid.value))`.
- Events are `on_<event>` methods (`on_click`, `on_update_model_value`),
  generic form `comp.on("event-name", handler)`. They return the component.
  The handler takes no argument or an event: `ev.value` (the new value of
  `update:model-value`), `ev.component`.
- Named slots: `QInput(ui_slots={"append": [QIcon(ui_name="search")]})`.
- Icons are names of Material Icons (`"save"`) or Material Design Icons
  (`"mdi-content-save"`).
- Look up the props of a component in its signature and docstring
  (`help(QSelect)`, `inspect.signature(QSelect)`).

Inputs:

```python
name = self.state.ref("name", "")
QInput(ui_label="Name", ui_model_value=name)                      # two-way
QInput(ui_label="Count", ui_type="number", ui_model_value=self.state.ref("n", 3, int))
NumberInput(ui_label="Length", ui_model_value=self.state.ref("length", 1.0, float))
QSelect(ui_label="Kind", ui_options=["steel", "wood"], ui_model_value=self.state.ref("kind", "steel"))
QCheckbox(ui_label="Symmetric", ui_model_value=self.state.ref("sym", False))
QSlider(ui_min=0, ui_max=10, ui_step=0.5, ui_model_value=self.state.ref("x", 1.0, float))
```

An input of `ui_type="number"` delivers text: give the ref a converter
(`int`, `float`). Options with labels: `ui_options=[{"label": "Steel",
"value": "steel"}]` together with `ui_emit_value=True, ui_map_options=True`;
without these two the model value is the whole option object, not its
`value`.

## Layout helpers

| Component | Use |
|---|---|
| `Div(*children)`, `Span(...)` | plain containers |
| `Row(*children, weights=[4, 8])` | horizontal, weights are columns of a 12 column grid |
| `Col(*children, weights=[...])` | vertical |
| `Centered(*children)` | column with centered content |
| `Heading(text, level=2)` | `text-h<level>` |
| `Label(text_or_observable)` | text, updated in place when bound |
| `Br()` | line break |

Spacing and typography come from Quasar's CSS classes
(https://quasar.dev/style/spacing): `ui_class="q-pa-md q-gutter-sm"`,
`"row items-center"`, `"text-h6"`, `"text-grey-7"`. Inline CSS goes into
`ui_style="max-width: 600px"`. Use the theme colors (`primary`, `secondary`,
`positive`, `negative`, `warning`) instead of fixed colors, so the app works
in the dark theme.

## Tables

```python
rows = computed(lambda: [{"day": d, "t": f"{t:.1f} °C"} for d, t in self.state.get("data", [])])
QTable(
    ui_rows=rows,
    ui_columns=[
        {"name": "day", "label": "Day", "field": "day", "align": "left"},
        {"name": "t", "label": "Temperature", "field": "t"},
    ],
    ui_row_key="day", ui_flat=True, ui_dense=True,
    ui_pagination={"rowsPerPage": 0},
)
```

Without `ui_pagination` a QTable shows 5 rows per page; `rowsPerPage: 0` shows
all rows. Rows hold display values: format numbers in Python (a `format` function of a
column cannot be a Python function). `Table(ui_header=[...], ui_rows=[[...],
...])` takes lists of lists and has no pagination.

## Messages and dialogs

Only after mount, so from event handlers, `on_mounted` or `effect`:

```python
self.quasar.notify({"type": "positive", "message": "Saved"})     # also negative, warning, info
self.quasar.dialog({"title": "Delete", "message": "Sure?", "cancel": True}).onOk(self.delete)
```

A dialog with components is a `QDialog` built once in the constructor and
opened by its model value:

```python
open_ = Observable(False)
dialog = QDialog(QCard(QCardSection("Details"), ...), ui_model_value=open_)
QBtn("Details").on_click(lambda: setattr(open_, "value", True))
```

A permanent message is a bound component: `Show(lambda: error.value,
lambda: QBanner(error, ui_class="bg-negative text-white"))`.

## Upload and download

```python
upload = FileUpload(id="input_file", ui_label="Data file", ui_accept=".csv")
upload.on_upload_complete(self.read)      # then upload.filename, upload.file_data (bytes)
                                          # several files: ui_multiple=True, upload.files

def export(self):
    self.download_file(data=text.encode(), filename="result.csv", mime_type="text/csv")
QBtn("Export", ui_icon="download").on_click(export)
```

`download_file` is a method of every component and of the app.

## Own components

Subclass a container and build the content in the constructor; give
reusable parts with state their own `id` (and `namespace=True` if the ids
inside repeat):

```python
class Field(Div):
    def __init__(self, label, ref, unit=""):
        super().__init__(
            QInput(ui_label=label, ui_type="number", ui_suffix=unit, ui_model_value=ref),
            ui_class="q-mb-sm",
        )
```
