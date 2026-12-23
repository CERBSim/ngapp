"""End-to-end WebGPU visual regression tests for ngapp.

Starts the demo app once, reads back the rendered frame via the active
render backend (JS engine or the legacy Python path), and runs all
assertions in a single test to avoid port conflicts between consecutive
in-process app launches.
"""

from __future__ import annotations

from playwright.sync_api import Page

from ngapp.e2e import app_test
from ngapp.e2e_webgpu import assert_matches_baseline, capture_canvas


@app_test("tests.local_app_webgpu_demo")
def test_webgpu_triangle(page: Page, app) -> None:
    """The demo app should render a visible triangle that matches a baseline."""
    img = capture_canvas(page, app.canvas)

    # The canvas must not be blank
    assert img.std() > 5, (
        f"Canvas appears blank (std={img.std():.1f}) "
        "– the scene probably did not render."
    )

    # Compare against the stored baseline
    assert_matches_baseline(page, app.canvas, "triangle.png")


def test_hidden_view_builds_its_scene_when_shown(monkeypatch):
    import threading
    from types import SimpleNamespace

    import webgpu.draw
    from ngapp.components.visualization import WebgpuComponent, run_when_idle
    from ngapp.observable import Observable, effect

    built, started, release = [], threading.Event(), threading.Event()

    def build(scene, canvas):
        built.append(scene.name)
        started.set()
        assert release.wait(5)
        return scene

    def scene(name):
        handler = SimpleNamespace(**{k: lambda *a: None for k in (
            "set_canvas", "on_mousedown", "on_mouseup", "on_mouseout", "on_click")})
        return SimpleNamespace(name=name, canvas=None, input_handler=handler)

    monkeypatch.setattr(webgpu.draw, "Draw", build)
    visible = Observable(False)
    view = WebgpuComponent(visible=visible)
    view.canvas = SimpleNamespace(canvas=object())
    draws = []

    def draw():
        draws.append(1)
        view.draw(scene("first"))
        view.draw(scene("second"))

    effect(draw)
    assert built == []
    visible.value = True
    assert started.wait(5)
    # background work waits for the scene
    idle = threading.Thread(target=run_when_idle, args=(lambda: built.append("idle"),))
    idle.start()
    idle.join(0.1)
    assert built == ["second"]
    release.set()
    idle.join(5)
    assert built == ["second", "idle"]
    assert len(draws) == 1  # visible is no dependency of the drawing effect
