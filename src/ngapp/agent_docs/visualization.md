# Plots and 3D views

## Plotly

`PlotlyComponent` shows a plotly figure. Add `"plotly"` to
`frontend_pip_dependencies` and import plotly inside the function that draws
(the import is slow, the constructor of the app must stay cheap).

```python
plot = PlotlyComponent(ui_style="width: 100%; height: 420px")

def draw():
    import plotly.graph_objects as go

    xs = curve(radius.value)              # reads decide when it is redrawn
    fig = go.Figure(go.Scatter(x=xs, y=[f(x) for x in xs], mode="lines"))
    fig.update_layout(margin=dict(l=40, r=10, t=10, b=40), xaxis_title="x")
    plot.draw(fig)

plot.effect(draw)
```

- Draw in `plot.effect(...)`: it runs when the plot is mounted and again
  when an observable or state key it read changed. Never draw in the
  constructor or by replacing the component.
- `draw` takes a `plotly.graph_objects.Figure`, a `plotly.express` figure or
  the figure as dict. The plot follows the light and dark theme itself; do
  not set paper or font colors.
- Without the plotly package a figure can be passed as dict:
  `plot.draw({"data": [{"type": "scatter", "y": [1, 3, 2]}], "layout": {}})`.
- The plotly JavaScript library is loaded from a CDN by the browser.

matplotlib (`"matplotlib"` in `frontend_pip_dependencies`) works for images:
render to PNG bytes with `fig.savefig(buffer, format="png")` and show them
with `QImg(ui_src="data:image/png;base64," + b64)`. Prefer plotly for
interactive plots.

## 3D

`WebgpuComponent` renders scenes of the `webgpu` package on the GPU of the
user (needs a browser with WebGPU). `webgpu` comes with ngapp, also in the
browser.

```python
from ngapp.components.visualization import WebgpuComponent

view = WebgpuComponent(width="700px", height="450px")

def draw():
    from webgpu import Scene, Colormap, Colorbar
    from webgpu.shapes import ShapeRenderer, generate_cylinder

    h = heights.value                         # reads decide when it is redrawn
    colormap = Colormap(colormap="viridis")
    bars = ShapeRenderer(generate_cylinder(16, radius=0.1, height=1.0, top_face=True),
                         positions=[[0.3 * i, 0, 0] for i in range(len(h))],
                         directions=[[0, 0, hi] for hi in h],
                         values=[v for hi in h for v in (hi, hi)], colormap=colormap)
    view.draw(Scene([bars, Colorbar(colormap)]))

view.effect(draw)
```

- Build scenes in `view.effect(...)` or in an event handler, never in a
  constructor. `view.draw` takes a `Scene`, a renderer or a list of renderers;
  the scene is `view.scene` afterwards.
- For a change of values keep the renderers, change their data and call
  `view.scene.render()` (or `view.scene.redraw()` when the data behind them
  changed in place). A new scene resets the camera of the user.
- Views in tabs or dialogs: `WebgpuComponent(visible=computed(lambda: tab.value == "mesh"))`.
  A scene drawn while `visible` is False is built when it becomes True. Scenes
  of all views are built one after the other; `run_when_idle(fn)` (same module)
  runs a short step of background work, from your own thread, when none is built.
- `view.on_click(cb)`, `on_hover(cb)`, `on_pick(cb(point, event))` report
  clicks on the canvas.
- NGSolve meshes and fields: renderers of `ngsolve_webgpu`
  (`frontend_pip_dependencies=["ngsolve", "ngsolve_webgpu"]`). NGSolve loads
  for about 20 s in the browser and has one thread there; larger computations
  belong in compute functions.
- Both packages have an `AGENTS.md` for coding agents with the renderers, the
  usual scenes and the pitfalls (3D fields: surfaces of the parts plus a
  section plane). Read them before writing a 3D view.
