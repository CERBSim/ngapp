# pylint: disable=import-outside-toplevel
"""Components for data visualization"""
import asyncio
import base64
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any, Callable

import numpy as np

from ..observable import untracked
from ..utils import (
    EnvironmentType,
    get_environment,
    is_pyodide,
    print_exception,
    read_file,
    write_file,
)
from .basecomponent import Component
from .helper_components import Col, Div, Event, NumberInput, Row
from .qcomponents import QBtn, QBtnGroup, QInput, QSlider, QToggle, QTooltip


class WebguiComponent(Component):
    """Webgui component"""

    def __init__(
        self,
        id: str = "",
        caption: str | None = None,
        webgui_data: dict[str, Any] | None = None,
        **kwargs,
    ):
        super().__init__(id=id, component="WebguiComponent", **kwargs)

        self._canvas_buttons = []
        self._caption = caption
        self._canvas_buttons_callbacks = []
        self._webgui_data = webgui_data or {}

        self._settings = {}
        self._default_settings = {}

        self._props["style"] = "min-width: 500px; height: 500px"

        self.on("mounted", self.__on_mounted)
        self.on("load", self.__on_load)
        self.on("update_settings", self.update_settings)

    async def _create_screenshot(self, width: int, height: int) -> None:
        filename = self._fullid
        screenshot = await _generate_webgui_screenshot(
            filename, self.webgui_data, width, height
        )
        self.storage.set("screenshot", screenshot)
        self.storage.save()
        self._update_frontend()

    def create_screenshot(self, width: int = 1042, height: int = 852) -> None:
        """
        Create a screenshot of the webgui. The image is stored in the storage as a base64 encoded string.

        :param width: (int) Width of the screenshot. Defaults to 1042.
        :param height: (int) Height of the screenshot. Defaults to 852.
        :param depends_on: (list[str] | None) List of job IDs that this job depends on.
        """
        asyncio.run(self._create_screenshot(width=width, height=height))

    @property
    def screenshot(self):
        """Get the webgui screenshot"""
        return self.storage.get("screenshot")

    @property
    def webgui_data(self) -> dict[str, Any]:
        """get webgui data (either from file, input or dynamic data)"""
        data = self._webgui_data
        if "gui_settings" not in data:
            data["gui_settings"] = {}
        data["gui_settings"].update(self._settings)
        return data

    @property
    def radius(self) -> float:
        """Return characteristic radius from webgui data.

        Falls back to ``1.0`` if no ``mesh_radius`` entry is present.
        """
        value = self._webgui_data.get("mesh_radius", 1.0)
        try:
            return float(value)
        except (TypeError, ValueError):
            return 1.0

    def update_settings(self, event: Event) -> None:
        try:
            normal_settings = event.value["settings"]
            default_settings = event.value.get("default_settings", None)
            self._settings.update(normal_settings)
            if default_settings is not None:
                self._default_settings.update(default_settings)
        except Exception as e:
            print("error in WebguiComponent.update_settings", type(e), str(e))

    def on_click(self, callback):
        self.on("clickWebgui", callback)

    def __on_load(self):
        if self._js_component is None:
            return

        self._webgui_data = self.storage.get("webgui_data") or {}
        self._settings = self.storage.get("settings") or {}
        if self._webgui_data:
            self._update_frontend(method="Redraw", data=self.webgui_data)

    def __on_mounted(self) -> None:
        self._webgui_data = self.storage.get("webgui_data") or {}
        self._settings = self.storage.get("settings") or {}

        if self._webgui_data:
            self._update_frontend(method="Redraw", data=self.webgui_data)

    @staticmethod
    def canvas_button(
        ui_icon: str = "",
        ui_label: str = "",
        ui_tooltip: str = "",
        on_click: Callable[[Any], None] | None = None,
        **kwargs,
    ) -> QBtn:
        """
        Create a canvas button

        :param ui_icon: Icon name
        :param ui_label: Button label
        :param ui_tooltip: Tooltip text
        :param on_click: Callback function
        :param kwargs: Additional arguments for QBtn
        """
        kwargs["ui_dense"] = kwargs.get("ui_dense", True)
        kwargs["ui_size"] = kwargs.get("ui_size", "12px")
        kwargs["ui_flat"] = kwargs.get("ui_flat", True)
        kwargs["ui_color"] = kwargs.get("ui_color", "secondary")
        kwargs["ui_icon"] = ui_icon
        kwargs["ui_label"] = ui_label
        button = QBtn(QTooltip(ui_tooltip), **kwargs)
        if on_click is not None:
            return button.on_click(on_click)
        return button

    @property
    def slot_buttons(self) -> list[Component]:
        """Get custom components to webgui buttons"""
        return self.ui_slots.get("buttons", [])

    @slot_buttons.setter
    def slot_buttons(self, components: list[Component]) -> None:
        self._set_slot("buttons", components)

    @property
    def slot_canvas(self) -> list[Component]:
        """Get custom components to webgui canvas"""
        return self.ui_slots.get("canvas_components", [])

    @slot_canvas.setter
    def slot_canvas(self, components: list[Component]) -> None:
        self._set_slot("canvas_components", components)

    def clear(self):
        """Clear webgui canvas"""
        self._js_callback("Clear")

    def draw(
        self, *args, data: dict | None = None, redraw=False, **kwargs
    ) -> dict:
        """draw object (arguments compatible with netgen.webgui.Draw)"""
        from netgen.webgui import Draw

        if data is None:
            scene = Draw(*args, **kwargs)
            data = scene.GetData()

        self._settings = data["gui_settings"]
        self._webgui_data = data
        self.storage.set("settings", self._settings)
        self.storage.set("webgui_data", self._webgui_data)
        if get_environment().type == EnvironmentType.COMPUTE:
            # save the data files immediately, so they can be fetched by the frontend
            self.storage.save()
            self._update_frontend({"storage": self.storage._dump_metadata()})
        method = "Redraw" if redraw else "Draw"
        self._js_callback(method, data)
        self._handle("draw")
        return self._webgui_data

    def toggle_fullscreen(self) -> None:
        """Toggle fullscreen"""
        self._js_callback("ToggleFullScreen")

    def toggle_mesh(self) -> None:
        """Toggle mesh"""
        self._js_callback("ToggleMesh")

    def set_camera(self, data: dict | None = None) -> None:
        """Set camera"""
        self._js_callback("SetCamera", data)

    def set_colormap(self, data: dict | None = None) -> None:
        """Set colormap.

        ``data`` should contain keys such as ``min`` and ``max``. If
        omitted, an empty payload is sent so that the front-end can
        decide on sensible defaults.
        """
        self._js_callback("SetColormap", data)

    def set_clipping_plane(self, data: dict) -> None:
        """Set clipping plane"""
        self._js_callback("SetClippingPlane", data)

    def set_color(
        self,
        *,
        faces: dict[int, list[float]] | list[float] | None = None,
        edges: dict[int, list[float]] | list[list[float]] | None = None,
    ) -> None:
        """Set color of faces and edges"""
        data = {}
        if faces is not None:
            data["faces"] = faces
        if edges is not None:
            data["edges"] = edges
        self._js_callback("SetColor", data)

    def update_camera_settings(self):
        """Request updated camera settings from the front-end."""
        self._js_callback("GetCameraSettings")

    def on_draw(self, callback: Callable) -> None:
        """Set callback for draw event"""
        self.on("draw", callback)


class Clipping(Col):
    """Clipping component"""

    def __init__(self, webgui: WebguiComponent, *args, **kwargs):
        self._webgui = webgui
        label = Div("Clip", ui_class="q-mx-xs")
        self.switch = QToggle(
            id="clippingenable", ui_model_value=False, ui_dense=True
        ).on_update_model_value(self._clippingenable)
        self.buttons = QBtnGroup(
            QBtn(
                ui_label="XY",
                ui_disable=True,
            ).on_click(self.__on_button_click),
            QBtn(
                ui_label="XZ",
                ui_disable=True,
            ).on_click(self.__on_button_click),
            QBtn(
                ui_label="YZ",
                ui_disable=True,
            ).on_click(self.__on_button_click),
        )

        self.slider = QSlider(
            id="clippingslider",
            ui_step=0.001,
            ui_min=0,
            ui_max=1,
            ui_model_value=0.5,
            ui_disable=True,
            ui_style="width: 150px;",
        ).on_update_model_value(self._on_slider_change)
        ui_class = kwargs.pop("ui_class", "")
        ui_class = f"q-ma-sm {ui_class}"
        super().__init__(
            Row(label, self.switch),
            self.buttons,
            Col(self.slider),
            ui_class=ui_class,
            *args,
            **kwargs,
        )

    def __on_button_click(self, args: dict[str, Any]) -> None:
        plane = args["comp"].ui_label
        clip_dir = {"XY": 2, "XZ": 1, "YZ": 0}.get(plane, 2)
        clip = self._webgui._settings["Clipping"]
        n_current = np.array(
            [clip["x"], clip["y"], clip["z"]], dtype=np.float64
        )
        n_new = np.array([0.0, 0.0, 0.0], dtype=np.float64)
        n_new[clip_dir] = 1.0
        if np.dot(n_current, n_new) > 0.5:
            n_new = -n_new

        self._webgui.set_clipping_plane({"vec": list(n_new)})

    def _on_slider_change(self, args: dict[str, Any]) -> None:
        comp = args["comp"]
        clip = self._webgui._settings["Clipping"]
        n = np.array(
            [
                clip["x"],
                clip["y"],
                clip["z"],
            ],
            dtype=np.float64,
        )
        r = self._webgui.radius
        p0 = -r * n
        p1 = r * n
        d0 = np.dot(n, p0)
        d1 = np.dot(n, p1)
        dist = d0 + comp.ui_model_value * (d1 - d0)
        self._webgui.set_clipping_plane({"dist": dist})

    def _clippingenable(self, args: dict[str, Any]) -> None:
        enable = args["comp"].ui_model_value
        self._webgui.set_clipping_plane({"enable": enable})
        self.slider.ui_disable = not enable
        for button in self.buttons.ui_children:
            button.ui_disable = not enable


class CameraView(Col):
    """Camera view component"""

    def __init__(
        self,
        webgui: WebguiComponent,
        *args,
        **kwargs,
    ):

        self._webgui = webgui
        self.buttons = QBtnGroup(
            QBtn(
                id="cameraplane_xy",
                ui_label="XY",
            ).on_click(self.__cameraplane),
            QBtn(
                id="cameraplane_xz",
                ui_label="XZ",
            ).on_click(self.__cameraplane),
            QBtn(
                id="cameraplane_yz",
                ui_label="YZ",
            ).on_click(self.__cameraplane),
        )
        ui_class = kwargs.pop("ui_class", "")
        ui_class = f"q-ma-sm {ui_class}"
        super().__init__(
            Div("View", ui_class="q-mx-xs"),
            self.buttons,
            ui_class=ui_class,
            *args,
            **kwargs,
        )

    def __cameraplane(self, args: dict[str, Any]) -> None:
        plane = args["comp"].ui_label
        transformations = []
        if plane == "XZ":
            transformations = [
                {
                    "type": "rotateX",
                    "angle": -90,
                }
            ]
        if plane == "YZ":
            transformations = [
                {
                    "type": "rotateY",
                    "angle": 90,
                }
            ]
        self._webgui.set_camera(
            {"reset": True, "transformations": transformations}
        )


class Colormap(Col):
    """Colormap component"""

    def __init__(self, webgui: WebguiComponent, *args, **kwargs):

        self._webgui = webgui
        self._webgui.on("mounted", self._update_colormap_from_webgui)
        self.colormap_min = NumberInput(
            id="colormap_min",
            ui_label="Colormap Min",
            ui_model_value=0.0,
            ui_dense=True,
            ui_style="width: 150px;",
            ui_class="",
        ).on_update_model_value(self._update_colormap)
        self.colormap_max = NumberInput(
            id="colormap_max",
            ui_label="Colormap Max",
            ui_model_value=1.0,
            ui_dense=True,
            ui_style="width: 150px;",
            ui_class="",
        ).on_update_model_value(self._update_colormap)
        ui_class = kwargs.pop("ui_class", "")
        ui_class = f"q-ma-sm {ui_class}"
        super().__init__(
            self.colormap_min,
            self.colormap_max,
            ui_class=ui_class,
            *args,
            **kwargs,
        )
        self._webgui.on_draw(self._update_colormap_from_webgui)
        self._webgui.on_mounted(self._update_colormap)

    def _update_colormap(self) -> None:
        self._webgui.set_colormap(
            {
                "min": self.colormap_min.ui_model_value,
                "max": self.colormap_max.ui_model_value,
            }
        )

    def _update_colormap_from_webgui(self) -> None:
        if "funcmin" not in self._webgui._webgui_data:
            return
        colormap_min = self._webgui._webgui_data["funcmin"]
        colormap_max = self._webgui._webgui_data["funcmax"]

        cmin = self.colormap_min
        if cmin.ui_model_value != colormap_min:
            cmin.ui_model_value = round(colormap_min, 4)

        cmax = self.colormap_max
        if cmax.ui_model_value != colormap_max:
            cmax.ui_model_value = round(colormap_max, 4)

    def set_colormap(self, min: float | None = None, max: float | None = None):
        """Update colormap range.

        If either *min* or *max* is provided, only those values are
        updated and the new range is pushed to the webgui. If both are
        omitted, the default range from the current webgui data is
        restored and sent to the front-end.
        """

        if min is not None:
            self.colormap_min.ui_model_value = min
        if max is not None:
            self.colormap_max.ui_model_value = max

        if min is not None or max is not None:
            self._update_colormap()
        elif min is None and max is None:
            default_colormap = self._webgui.webgui_data
            self.colormap_min.ui_model_value = round(
                default_colormap["funcmin"], 4
            )
            self.colormap_max.ui_model_value = round(
                default_colormap["funcmax"], 4
            )
            self._update_colormap()


class GeometryWebgui(Row):
    """Geometry webgui component"""

    def __init__(
        self,
        id: str = "",
        caption: str | None = None,
        namespace: bool = True,
        **kwargs,
    ):

        self._webgui = WebguiComponent(id="webgui", caption=caption, **kwargs)
        self._webgui.slot_buttons = [
            WebguiComponent.canvas_button(
                ui_icon="mdi-fullscreen",
                ui_tooltip="Fullscreen",
                on_click=lambda _: self._webgui.toggle_fullscreen(),
            ),
            WebguiComponent.canvas_button(
                ui_icon="mdi-eye-refresh-outline",
                ui_tooltip="Reset View",
                on_click=lambda _: self._webgui.set_camera(),
            ),
        ]
        super().__init__(
            self._webgui,
            Col(CameraView(self._webgui), Clipping(self._webgui)),
            id=id,
            namespace=namespace,
            **kwargs,
        )

    async def _get_markdown(self) -> str:
        return await self._webgui._get_markdown()

    def __getattr__(self, name):
        return getattr(self._webgui, name)


def _webgui_default_settings(webgui, colormap):
    webgui.set_camera()
    colormap.set_colormap()


class SolutionWebgui(Row):
    """Solution webgui component"""

    def __init__(
        self,
        id: str = "",
        caption: str | None = None,
        namespace: bool = True,
        show_clipping: bool = True,
        show_view: bool = True,
        **kwargs,
    ):

        self._webgui = WebguiComponent(id="webgui", caption=caption, **kwargs)
        self._colormap = Colormap(self._webgui, id="colormap")
        self._cameraview = CameraView(self._webgui)
        self._clipping = Clipping(self._webgui)
        self._cameraview.ui_hidden = not show_view
        self._clipping.ui_hidden = not show_clipping
        self._webgui.slot_buttons = [
            WebguiComponent.canvas_button(
                ui_icon="mdi-fullscreen",
                ui_tooltip="Fullscreen",
                on_click=lambda _: self._webgui.toggle_fullscreen(),
            ),
            WebguiComponent.canvas_button(
                ui_icon="mdi-eye-refresh-outline",
                ui_tooltip="Reset View",
                on_click=lambda _: self._webgui.set_camera(),
            ),
            WebguiComponent.canvas_button(
                ui_icon="mdi-grid",
                ui_tooltip="Show Mesh",
                on_click=lambda _: self._webgui.toggle_mesh(),
            ),
            WebguiComponent.canvas_button(
                ui_icon="mdi-format-color-fill",
                ui_tooltip="Reset Colormap",
                on_click=lambda _: self._colormap.set_colormap(),
            ),
            WebguiComponent.canvas_button(
                ui_icon="mdi-arrow-left-right",
                ui_tooltip="Reset To Default Settings",
                on_click=lambda _: _webgui_default_settings(
                    self._webgui, self._colormap
                ),
            ),
        ]

        super().__init__(
            self._webgui,
            Col(
                self._colormap,
                self._cameraview,
                self._clipping,
            ),
            id=id,
            namespace=namespace,
            **kwargs,
        )

    def clear(self):
        self._webgui.clear()

    def draw(self, *args, data: dict | None = None, **kwargs) -> None:
        if data is None:
            import ngsolve.webgui

            data = ngsolve.webgui.Draw(*args, **kwargs).GetData()
        self._webgui.draw(*args, data=data, **kwargs)

    def __getattr__(self, name):
        return getattr(self._webgui, name)

    async def _get_markdown(self) -> str:
        return "solution webgui:\n\n" + await self._webgui._get_markdown()

    async def generate_markdown(self) -> str:
        return await self._get_markdown()



def _json_fallback(obj):
    """Make numpy arrays/scalars JSON-serializable for plain dict figures."""
    tolist = getattr(obj, "tolist", None)
    if tolist is not None:
        return tolist()
    item = getattr(obj, "item", None)
    if item is not None:
        return item()
    raise TypeError(f"not JSON serializable: {type(obj)!r}")


# Follows the size of the plot element (container resized, shown after being
# hidden), not only window resizes; runs in the page, no round trip to Python.
_PLOTLY_RESIZE_JS = """
const ro = new ResizeObserver(() => {
  if (!el.offsetWidth || !el.offsetHeight || !el._fullLayout || !window.Plotly) return;
  const fl = el._fullLayout;
  if (Math.abs(fl.width - el.clientWidth) < 1 && Math.abs(fl.height - el.clientHeight) < 1) return;
  window.Plotly.Plots.resize(el).catch(() => {});
});
ro.observe(el);
return ro;
"""


class PlotlyComponent(Div):
    """Plotly plot component.

    Loads plotly.js from a CDN once (shared across instances) and renders via
    ``Plotly.react`` over the JS bridge. The plot themes
    itself to the active page theme (``<html data-theme>``) and re-renders on
    theme changes via a self-installed ``MutationObserver``.

    Two modes:

    1. **Inline mode** (no ``filename``): ``draw(fig)`` renders in the browser.
    2. **File mode** (``filename`` set): ``draw(fig)`` writes ``<filename>.png``
       and the Plotly JSON to disk (for docs / reports); nothing is rendered live.

    Basic usage (inline)::

        from ngapp.components.visualization import PlotlyComponent
        import plotly.graph_objects as go

        fig = go.Figure(data=[go.Scatter(y=[1, 3, 2, 4])])
        plot = PlotlyComponent(id="my_plot")
        plot.draw(fig)

    File-based usage (for docs and reports)::

        plot = PlotlyComponent(filename="results/my_plot")
        plot.draw(fig)
    """

    _SRC = "https://cdn.jsdelivr.net/npm/plotly.js-dist-min@2.35.2/plotly.min.js"
    _state = "none"      # shared lib-load state: "none" | "loading" | "ready"
    _waiting: list = []  # instances queued until the lib has loaded
    _plotly = None       # cached window.Plotly proxy (resolved once, on load)

    def __init__(self, id: str = "", filename: str = "", **kwargs):
        id = id or filename
        kwargs.setdefault("ui_style", "width: 100%; height: 480px")
        super().__init__(id=id, **kwargs)
        self.filename = filename
        self.data = None          # back-compat: last drawn figure as a dict
        self._figure = None
        self._dark = False        # cached theme (refreshed on the main thread)
        self._theme_observer = None
        self._theme_mql = None
        self._theme_proxy = None
        self._onload_proxy = None
        self._resize_observer = None
        self.on_mounted(lambda *a: self.call_js(self._setup))
        self.on("unmount", self._on_unmount)

    def draw(self, figure) -> None:
        """Render *figure* inline, or export it to ``<filename>.png`` + JSON."""
        if self.filename:
            self.data = None
            figure.write_image(f"{self.filename}.png")
            write_file(self.filename, figure.to_json())
            return
        self._figure = figure
        try:
            self.data = figure.to_dict() if hasattr(figure, "to_dict") else dict(figure)
        except Exception:
            self.data = None
        self.redraw()

    def redraw(self) -> None:
        """Re-render the current figure.

        Fire-and-forget with no blocking bridge round-trips (uses the cached
        ``Plotly`` proxy and ``self._dark``), so it is safe to call from worker
        threads — e.g. a background solve loop — just like the previous
        component's ``_update_frontend`` was.
        """
        if self._figure is None or self._js_component is None:
            return
        if PlotlyComponent._state != "ready" or PlotlyComponent._plotly is None:
            return  # mount / onload renders once the lib is ready
        try:
            d = self._themed_dict()
            PlotlyComponent._plotly._call_method_ignore_return(
                "react",
                [self._js_component, d["data"], d["layout"],
                 {"responsive": True, "displaylogo": False}],
            )
        except Exception as e:
            print(f"PlotlyComponent: render failed: {e}")

    def _get_markdown(self) -> str:
        return f"![{self._id}]({self._id + '.png'})\n" if self._id else ""

    def _setup(self, js):
        import webgpu.platform as pl

        self._dark = self._is_dark(js)
        if self._resize_observer is None:
            try:
                self._resize_observer = js.Function("el", _PLOTLY_RESIZE_JS)(
                    self._js_component
                )
            except Exception as e:
                print(f"PlotlyComponent: resize observer setup failed: {e}")
        if self._theme_observer is None:
            try:
                self._theme_proxy = pl.create_proxy(self._on_theme_change)
                observer = js.MutationObserver._new(self._theme_proxy)
                observer.observe(
                    js.document.documentElement,
                    {"attributes": True, "attributeFilter": ["data-theme"]},
                )
                self._theme_observer = observer
                mql = js.window.matchMedia("(prefers-color-scheme: dark)")
                mql.addEventListener("change", self._theme_proxy)
                self._theme_mql = mql
            except Exception as e:
                print(f"PlotlyComponent: theme observer setup failed: {e}")

        cls = PlotlyComponent
        if cls._state == "ready" and not js.window.Plotly:
            # a new page (reload, second tab of a local app): load it there
            cls._state, cls._plotly = "none", None
        if cls._state == "ready":
            self.redraw()
            return
        cls._waiting.append(self)
        if cls._state == "loading":
            return
        cls._state = "loading"
        self._onload_proxy = pl.create_proxy(self._on_lib_loaded)
        script = js.document.createElement("script")
        script.crossOrigin = "anonymous"
        script.src = cls._SRC
        script.onload = self._onload_proxy
        js.document.head.appendChild(script)

    def _on_lib_loaded(self, *_args):
        import webgpu.platform as pl

        cls = PlotlyComponent
        try:
            cls._plotly = pl.js.window.Plotly
        except Exception as e:
            print(f"PlotlyComponent: could not resolve Plotly: {e}")
            return
        cls._state = "ready"
        waiting, cls._waiting = cls._waiting, []
        for comp in waiting:
            try:
                comp.redraw()
            except Exception as e:
                print(f"PlotlyComponent: render failed: {e}")

    def _on_theme_change(self, *_args):
        def _apply(js):
            self._dark = self._is_dark(js)
            self.redraw()

        try:
            self.call_js(_apply)
        except Exception:
            pass

    def _on_unmount(self):
        obs, mql, proxy = self._theme_observer, self._theme_mql, self._theme_proxy
        ro, self._resize_observer = self._resize_observer, None
        self._theme_observer = self._theme_mql = None
        if obs is None and mql is None and ro is None:
            return

        def _cleanup(js):
            if ro is not None:
                ro.disconnect()
            if obs is not None:
                obs.disconnect()
            if mql is not None and proxy is not None:
                mql.removeEventListener("change", proxy)

        try:
            self.call_js(_cleanup)
        except Exception:
            pass

    def _themed_dict(self) -> dict:
        import json

        fig = self._figure
        if isinstance(fig, dict):
            d = json.loads(json.dumps(fig, default=_json_fallback))
        else:
            import plotly.graph_objects as go
            import plotly.io as pio

            figure = fig if isinstance(fig, go.Figure) else go.Figure(fig)
            d = json.loads(pio.to_json(figure))  # JSON-safe (handles numpy)
        d["layout"] = self._theme_layout(d.get("layout", {}), self._dark)
        return d

    @staticmethod
    def _theme_layout(layout: dict, dark: bool) -> dict:
        fg = "#d3dae3" if dark else "#1b222d"
        grid = "#3a4450" if dark else "#dde2e9"
        line = "#828d9c" if dark else "#6b7689"
        out = dict(layout or {})
        out["paper_bgcolor"] = "rgba(0,0,0,0)"
        out["plot_bgcolor"] = "rgba(0,0,0,0)"
        out["font"] = {**out.get("font", {}), "color": fg}
        if "legend" in out:
            out["legend"] = {**out["legend"], "bgcolor": "rgba(0,0,0,0)", "bordercolor": grid}
        for k in list(out.keys()):
            if (k.startswith("xaxis") or k.startswith("yaxis")) and isinstance(out[k], dict):
                out[k] = {**out[k], "gridcolor": grid, "zerolinecolor": grid, "linecolor": line}
        return out

    @staticmethod
    def _is_dark(js) -> bool:
        try:
            t = js.document.documentElement.getAttribute("data-theme")
            t = str(t) if t is not None else None
        except Exception:
            t = None
        if t == "dark":
            return True
        if t == "light":
            return False
        # Fall back to the body class, e.g. <body class="desktop no-touch body--light">
        try:
            classes = js.document.body.classList
            if classes.contains("body--dark"):
                return True
            if classes.contains("body--light"):
                return False
        except Exception:
            pass
        # Last resort: honor the OS/browser color-scheme preference.
        try:
            return bool(js.window.matchMedia("(prefers-color-scheme: dark)").matches)
        except Exception:
            return False


canvas_counter = 0


# Static on purpose: an animated (SMIL) background repaints every frame, also
# behind a drawn canvas, and Chrome then starves the WebGPU promises of a page
# (requestAdapter, createRenderPipelineAsync) while another window renders.
_LOADING_BACKGROUND = (
    "background: center / 160px 30px no-repeat "
    "url(\"data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='160' height='30' viewBox='0 0 160 30'><text x='80' y='20' text-anchor='middle' font-family='sans-serif' font-size='14' fill='%23888'>Loading...</text></svg>\")"
)


# Scene builds run one at a time: in parallel they compete for the GIL and the
# data their scenes share, and each would take as long as all together.
_scene_lock = threading.RLock()
_scene_waiting = 0
_scene_cond = threading.Condition()
_scene_builder = ThreadPoolExecutor(1, thread_name_prefix="scene-build")


@contextmanager
def _scene_build():
    global _scene_waiting
    if is_pyodide():
        # one thread: a handler that runs while a build awaits the browser cannot wait for it
        yield
        return
    with _scene_cond:
        _scene_waiting += 1
    try:
        with _scene_lock:
            yield
    finally:
        with _scene_cond:
            _scene_waiting -= 1
            _scene_cond.notify_all()


def run_when_idle(fn: Callable[[], Any]):
    """Wait until no :class:`WebgpuComponent` builds a scene, run ``fn`` and
    return its result. Scene builds wait for ``fn``, so split background work
    into short steps. Call it from a thread of your own, not from an event
    handler. In pyodide (no threads) it just runs ``fn``.

    >>> def prepare():
    ...     for data in datasets:
    ...         run_when_idle(data.compute)
    >>> threading.Thread(target=prepare, daemon=True).start()
    """
    if is_pyodide():
        return fn()
    while True:
        with _scene_cond:
            _scene_cond.wait_for(lambda: _scene_waiting == 0)
        with _scene_lock:
            with _scene_cond:
                if _scene_waiting:
                    continue
            return fn()


class WebgpuComponent(Component):
    """GPU-accelerated 3D canvas for interactive scientific visualization.

    This component integrates with the
    `webgpu <https://github.com/CERBSim/webgpu>`_ Python package to
    render 3D scenes directly in the browser using WebGPU. It provides
    a high-performance canvas for custom 3D scenes, supporting
    real-time updates and user interaction.

    Key features
    ------------

    - Integrates with the webgpu Python ecosystem for advanced
        graphics.
    - Supports storing and restoring scenes, camera, and lighting
        state via the internal storage.
    - Handles mounting, unmounting, and frontend synchronization
        automatically.
    - Allows custom event handling for mouse and interaction events via
        :meth:`click`, :meth:`mousedown`, :meth:`mouseup`, and
        :meth:`mouseout` methods.

    Minimal example
    ----------------

    .. code-block:: python

            from ngapp.components.visualization import WebgpuComponent
            from webgpu import shapes, Scene

            # Create the canvas component
            canvas = WebgpuComponent(width="800px", height="600px")

            # Build a simple scene using the built-in ShapeRenderer
            shape = shapes.generate_cylinder(32, radius=1.0, height=2.0)
            renderer = shapes.ShapeRenderer(shape)
            scene = Scene([renderer])

            # Render the scene on the canvas
            canvas.draw(scene)

    Several views
    -------------

    Views that are not shown all the time (tabs, dialogs) take an observable
    ``visible``. A scene drawn while it is False is kept and built when it
    becomes True, so hidden views cost nothing:

    .. code-block:: python

            view = WebgpuComponent(visible=computed(lambda: tab.value == "mesh"))

    Without it the view always counts as visible. The scenes of all views are
    built one after the other. Use :func:`run_when_idle` for background work
    that should give way to them.

    You can subclass :class:`WebgpuComponent` and override
    :meth:`click`, :meth:`mousedown`, :meth:`mouseup`, or
    :meth:`mouseout` to react to user input on the canvas.
    """

    # canvas background per theme (matches ngsolve_gui's VIEWPORT_CLEAR)
    _THEME_CLEAR = {"light": (0.933, 0.945, 0.961), "dark": (0.290, 0.333, 0.400)}

    def __init__(self, width="800px", height="600px", auto_theme=True, visible=None,
                 **kwargs):
        global canvas_counter
        super().__init__("canvas", **kwargs)
        if "ui_style" not in kwargs:
            self.ui_style = f"width:{width}; height:{height};"
        if "width" not in self.ui_style:
            self.ui_style = f"width:{width};" + kwargs["ui_style"]
        if "height" not in self.ui_style:
            self.ui_style = f"height:{height};" + kwargs["ui_style"]
        # loading spinner, the canvas is transparent until the first frame covers it
        self.ui_style = self.ui_style.rstrip("; ") + "; " + _LOADING_BACKGROUND
        canvas_counter += 1
        # scene must be set in draw
        self.scene = None
        self.canvas = None
        self._scene_pending = False  # drawn, but not built on the canvas yet
        self._visible = visible
        if visible is not None:
            visible.on_change(self._visible_changed)
        self.auto_theme = auto_theme
        self._theme_observer = None
        self._theme_proxy = None
        # User input handlers (event, callback, modifiers), re-applied in draw().
        self._event_handlers = []
        self.on("mounted", self.connect_webgpu)
        self.on("unmount", self.__on_unmount)
        self.on_load(self.__on_load)

    def __on_load(self):
        env = get_environment()
        if env.type == EnvironmentType.COMPUTE:
            return
        scene = self.storage.get("scene")
        if scene is not None:
            self.draw(scene)

    def __on_unmount(self):
        if self.scene is not None and self.scene.canvas is not None:
            self.scene.cleanup()
        if self.canvas is not None:
            self.canvas.update_html_canvas(None)
        obs = self._theme_observer
        self._theme_observer = None
        if obs is not None:
            def _cleanup(js):
                try:
                    obs.disconnect()
                except Exception:
                    pass
            try:
                self.call_js(_cleanup)
            except Exception:
                pass

    @staticmethod
    def _is_dark(js) -> bool:
        try:
            t = js.document.documentElement.getAttribute("data-theme")
            t = str(t) if t is not None else None
        except Exception:
            t = None
        if t == "dark":
            return True
        if t == "light":
            return False
        try:
            return bool(js.window.matchMedia("(prefers-color-scheme: dark)").matches)
        except Exception:
            return False

    def _apply_theme_clear(self, js=None):
        """Tint the canvas background for the active light/dark theme."""
        from webgpu.webgpu_api import Color

        def _do(jss):
            if self.canvas is None:
                return
            key = "dark" if self._is_dark(jss) else "light"
            self.canvas.clear_color = Color(*self._THEME_CLEAR[key], 1)
            if self.scene is not None:
                try:
                    self.scene.render()
                except Exception:
                    pass

        if js is not None:
            _do(js)
        else:
            try:
                self.call_js(_do)
            except Exception:
                pass

    def _setup_theme_observer(self):
        if self._theme_observer is not None:
            return

        def _install(js):
            import webgpu.platform as pl
            try:
                self._theme_proxy = pl.create_proxy(
                    lambda *a: self._apply_theme_clear())
                obs = js.MutationObserver._new(self._theme_proxy)
                obs.observe(js.document.documentElement,
                            {"attributes": True, "attributeFilter": ["data-theme"]})
                self._theme_observer = obs
            except Exception:
                pass

        try:
            self.call_js(_install)
        except Exception:
            pass

    def connect_webgpu(self):
        from webgpu import canvas, platform, utils

        # no browser link (the FakeFrontend of ngapp.test_utils): no device to draw with
        if platform.js is None:
            return

        html_canvas = self._js_component

        if self.canvas:
            self.canvas.update_html_canvas(html_canvas)
            if self._scene_pending:
                self._build_scene()
                return
            # Lightweight reconnect: re-wire callbacks + reinstall JS engine
            # without rebuilding render pipelines.
            if self.scene is not None:
                self.scene.reconnect(self.canvas)
                self.scene.render()
            return

        utils.init_device_sync()
        self.canvas = canvas.Canvas(utils.get_device(), html_canvas)

        if self.auto_theme:
            self._apply_theme_clear()       # initial background
            self._setup_theme_observer()    # follow later theme switches

        scene = self.storage.get("scene")
        if self.scene is not None:
            self.draw(self.scene)
        elif scene is not None:
            self.draw(scene)



    def draw(self, scene, camera=None, light=None, use_js_engine=None,
             show_gui_controls=False):
        """
        Render a 3D scene on the webgpu canvas. Go to the webgpu documentation for more details on how to create scenes.

        Args:
            scene: A webgpu.scene.Scene, BaseRenderer, or list of renderers.
            camera: Optional camera settings.
            light: Optional lighting settings.
            use_js_engine: True = JS engine drives rendering/camera; False =
                legacy Python path (custom camera movement); None = default.
            show_gui_controls: Show the JS engine's built-in lil-gui panel.
                Defaults to False in ngapp (apps provide their own UI).
        Returns:
            The active scene object.
        """
        from webgpu import draw

        if isinstance(scene, draw.BaseRenderer):
            scene = draw.Scene([scene], camera=camera, light=light,
                               use_js_engine=use_js_engine, show_gui_controls=show_gui_controls)
        elif isinstance(scene, list):
            scene = draw.Scene(scene, camera=camera, light=light,
                               use_js_engine=use_js_engine, show_gui_controls=show_gui_controls)
        else:
            # An already-built Scene was passed — honor overrides.
            if use_js_engine is not None:
                scene._use_js_engine = bool(use_js_engine)
            scene._show_gui_controls = bool(show_gui_controls)

        # env = self.context.env
        env = get_environment()
        if env.type == EnvironmentType.COMPUTE:
            # we store the scene in storage for later retrieval
            if self._id:
                self.storage.set("scene", scene, use_pickle=True)
                self.storage.save()
                self._update_frontend(
                    {"storage": self.storage._dump_metadata()}
                )
            self.scene = scene
        else:
            old, self.scene = self.scene, scene
            if old not in [None, scene] and old.canvas is not None:
                old.cleanup()
            self._scene_pending = True
            if self.canvas:
                self._build_scene()
        return self.scene

    def _build_scene(self):
        """Build the pending scene on the canvas, unless the view is hidden."""
        from webgpu import draw

        if self._visible is not None and not untracked(lambda: self._visible.value):
            return
        with _scene_build():
            if not self._scene_pending:
                return
            self._scene_pending = False
            scene = draw.Draw(self.scene, self.canvas)
            scene.input_handler.set_canvas(self.canvas.canvas)
            scene.input_handler.on_mousedown(self.mousedown)
            scene.input_handler.on_mouseup(self.mouseup)
            scene.input_handler.on_mouseout(self.mouseout)
            scene.input_handler.on_click(self.click)
            # (Re-)apply user handlers registered via on_click/on_hover/etc.
            for event, cb, mods in self._event_handlers:
                self._wire_event(event, cb, mods)

    def _visible_changed(self, visible, _old):
        # without an html canvas (not mounted) connect_webgpu builds the scene
        if not visible or not self._scene_pending:
            return
        if self.canvas is None or self.canvas.canvas is None:
            return
        if is_pyodide():
            self._build_scene()
            return

        def build():
            try:
                self._build_scene()
            except Exception as e:
                print_exception(e)

        _scene_builder.submit(build)

    # -- Input event API --

    def _wire_event(self, event, cb, mods):
        self.scene.input_handler.on(
            event, cb, mods.get("alt"), mods.get("shift"), mods.get("ctrl")
        )

    def _add_event_handler(self, event, cb, mods):
        self._event_handlers.append((event, cb, mods))
        if self.scene is not None and self.scene.input_handler is not None:
            self._wire_event(event, cb, mods)

    def on_click(self, callback, *, ctrl=None, shift=None, alt=None):
        """Call ``callback(event)`` on click (event has button, canvasX/Y, x/y, modifiers)."""
        self._add_event_handler("click", callback, {"ctrl": ctrl, "shift": shift, "alt": alt})

    def on_dblclick(self, callback, *, ctrl=None, shift=None, alt=None):
        """Call ``callback(event)`` on double-click."""
        self._add_event_handler("dblclick", callback, {"ctrl": ctrl, "shift": shift, "alt": alt})

    def on_hover(self, callback):
        """Call ``callback(event)`` on mouse move with no button pressed."""
        self._add_event_handler("mousemove", callback, {})

    def on_pick(self, callback):
        """Call ``callback(world_point, event)`` on left-click; ``world_point``
        is the 3D point under the cursor or None. For element identity use
        ``renderer.on_select`` or :meth:`select`."""

        def _handler(event):
            if event.get("button", 0) != 0:
                return
            point = None
            try:
                point = self.scene.get_position(event["canvasX"], event["canvasY"])
            except Exception:
                point = None
            callback(point, event)

        self._add_event_handler("click", _handler, {})

    def select(self, x, y):
        """Run GPU selection at canvas pixel (x, y), dispatching ``on_select``
        on the renderer under the cursor. See ``renderer.on_select``."""
        if self.scene is not None:
            return self.scene.select(x, y)

    def get_position(self, x, y):
        """Return the 3D world point under canvas pixel (x, y), or None."""
        if self.scene is not None:
            return self.scene.get_position(x, y)
        return None

    def click(self, event):
        pass

    def mousedown(self, event):
        pass

    def mouseup(self, event):
        pass

    def mouseout(self, event):
        pass

    def screenshot(self):
        """
        Capture the current canvas as a GPU texture (raw image data).

        Returns:
            The image data as a numpy array or backend-specific object.
        """
        from webgpu import utils

        return utils.read_texture(self.canvas.target_texture)

    def screenshot_as_image(self, format="png"):
        """
        Get a screenshot of the canvas as an image (e.g., PIL Image).

        Args:
            format: Image format, e.g., "png" or "jpeg".
        Returns:
            Image object.
        """
        import io
        from PIL import Image

        buf = io.BytesIO()
        Image.fromarray(self.screenshot(), mode="RGBA").save(
            buf, format=format.upper()
        )
        return buf.getvalue()

    def screenshot_as_data_url(self, format="image/png"):
        """
        Get a screenshot of the canvas as a data URL (e.g., for embedding in HTML).

        Args:
            format: Image format, e.g., "image/png".
        Returns:
            Data URL string containing the image.
        """
        data = self.screenshot()
        canvas = self.js.document.createElement("canvas")
        canvas.width = self.canvas.width
        canvas.height = self.canvas.height
        ctx = canvas.getContext("2d")
        u8 = self.js.Uint8ClampedArray._new(data.tobytes())
        image_data = self.js.ImageData._new(
            u8, self.canvas.width, self.canvas.height
        )
        ctx.putImageData(image_data, 0, 0)
        url = canvas.toDataURL(format)
        canvas.remove()
        return url


_vtk_script = None


class BaseVtkComponent(Div):
    def __init__(self, id, width="600px", height="400px"):
        self.width = width
        self.height = height
        super().__init__(
            id=id, ui_style=f"min-width: {width}; min-height: {height};"
        )
        self.on_mounted(self.setup_vtk)

    def setup_vtk(self):
        global _vtk_script
        if _vtk_script is None:
            _vtk_script = self.js.document.createElement("script")
            _vtk_script.src = "https://unpkg.com/vtk.js"
            _vtk_script.onload = self.init_vtk
            self.js.document.head.appendChild(_vtk_script)
        else:
            self.init_vtk()

    def init_vtk(self, *_):
        self.vtk = self.js.window.vtk
        while self._js_component.firstChild:
            self._js_component.removeChild(self._js_component.firstChild)
        vtkFullScreenRenderWindow = (
            self.vtk.Rendering.Misc.vtkFullScreenRenderWindow.newInstance(
                {
                    "rootContainer": self._js_component,
                    "containerStyle": {
                        "height": f"{self.height}",
                        "width": f"{self.width}",
                        "position": "relative",
                    },
                }
            )
        )
        self.renderer = vtkFullScreenRenderWindow.getRenderer()
        self.renderWindow = vtkFullScreenRenderWindow.getRenderWindow()
        self.draw()

    def draw(self):
        raise NotImplementedError("Subclasses must implement the draw method.")


def _encode_b64(data=None, file=None):
    """Encodes the given data or file as base64 for webgui."""
    if data is None:
        data = read_file(file)
    if isinstance(data, str):
        data = data.encode("utf-8")
    return base64.b64encode(data).decode("utf-8")


_webgui_js_code = None


def _get_webgui_js_code():
    global _webgui_js_code
    if _webgui_js_code is None:
        import urllib.request

        try:
            with urllib.request.urlopen(
                "https://cdn.jsdelivr.net/npm/webgui@0.2.37/dist/webgui.js"
            ) as f:
                _webgui_js_code = f.read().decode("utf-8")
        except Exception as exc:  # pragma: no cover - network failures
            raise RuntimeError(
                "Failed to download webgui JavaScript bundle"
            ) from exc
    return _webgui_js_code


def generate_webgui_html(data, filename):
    """Generates an html file with the given webgui data."""
    template = _HTML_TEMPLATE.replace(
        "{{webgui_code}}",
        _encode_b64(_get_webgui_js_code()),
    )
    html = template.replace("{render}", f"var render_data = {data}\n")
    write_file(filename, html)


async def _make_html_screenshot(html_file, width=800, height=600):
    """Uses playwright to make a screenshot of the given html file."""
    # pylint: disable=import-outside-toplevel
    from playwright.async_api import async_playwright

    async with async_playwright() as play:
        browser = await play.chromium.launch()
        page = await browser.new_page(
            viewport={"width": width, "height": height}
        )
        await page.goto(f"file://{os.path.abspath(html_file)}")
        # wait a second for the page to load
        await page.wait_for_timeout(1000)
        await page.locator("canvas").wait_for(state="attached")
        await page.screenshot(path=html_file.replace(".html", ".png"))
        await browser.close()

    with open(html_file.replace(".html", ".png"), "rb") as f:
        return f.read()


async def _generate_webgui_screenshot(name, data, width, height):
    """Generates a screenshot for the given webgui data file."""
    html_file = name + ".html"
    # Avoid mutating the original data structure passed in by callers.
    data = dict(data)
    data["on_init"] = "scene.gui.hide()"
    import numpy
    import orjson

    def default(obj):
        if isinstance(obj, numpy.float64):
            return float(obj)
        raise TypeError

    generate_webgui_html(
        orjson.dumps(data, default=default).decode(), html_file
    )
    return await _make_html_screenshot(html_file, width=width, height=height)


_HTML_TEMPLATE = """
<!DOCTYPE html>
<html>
    <head>
        <title>NGSolve WebGUI</title>
        <meta name='viewport' content='width=device-width, user-scalable=no' charset='utf-8'/>
        <style>
            body{
                margin:0;
                overflow:hidden;
            }
            canvas{
                cursor:grab;
                cursor:-webkit-grab;
                cursor:-moz-grab;
            }
            canvas:active{
                cursor:grabbing;
                cursor:-webkit-grabbing;
                cursor:-moz-grabbing;
            }
        </style>
    </head>
    <body>
          <script>
            const webgui_code = atob("{{webgui_code}}")
            const func = Function("module", "exports", webgui_code)
            let module = {exports: {}};
            func.call(module, module, module.exports);
            const webgui =  module.exports;
            {render}
            const scene = new webgui.Scene();
            scene.init(document.body, render_data, {preserveDrawingBuffer: true});
            scene.camera = scene.orthographic_camera;
          </script>
    </body>
</html>
"""
