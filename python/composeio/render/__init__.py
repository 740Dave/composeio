"""
ComposeUX Render Engine

Layer 1: drawing contract (canvas.py) + Skia backend (skia_backend.py,
         raster reference) + live window (window.py, M0).
Layer 2: platform-independent engine (engine/ — layout, hit-test, focus,
         animation, assets, .compose.yaml parser, runtime; M1).
Layer 3: widgets on the contract (widgets/).

Run a composition live:
    python -m composeio.render.run_compose path/to/app.compose.yaml

Conformance-check a backend against the Skia goldens:
    python -m composeio.render.conformance --verify

SkiaWindow (SDL2) is imported lazily — headless use of the engine does
not require SDL to be installed.
"""

# The exports below are resolved LAZILY (PEP 562). Importing any
# ``composeio.render.<submodule>`` runs this file first, so an eager import of
# the Skia backend here would pull numpy and skia-python into code that only
# needs a pure-Python module (the canvas contract, the DSL, the parser). The
# names are still importable as before: ``from composeio.render import
# SkiaCanvas`` loads the backend on first use. The Skia backend needs the
# ``render`` extra: pip install 'composeio[render]'.
_LAZY_EXPORTS = {
    "Canvas": ".canvas",
    "GradientStop": ".canvas",
    "PathCommand": ".canvas",
    "Size": ".canvas",
    "TextMetrics": ".canvas",
    "SkiaCanvas": ".skia_backend",
    "Constraints": ".widget",
    "Rect": ".widget",
    "Widget": ".widget",
    "CircleWidget": ".widgets",
    "GaugeWidget": ".widgets",
    "ImageWidget": ".widgets",
    "LabelWidget": ".widgets",
    "LEDWidget": ".widgets",
    "PlaceholderWidget": ".widgets",
    "RectangleWidget": ".widgets",
}


# Top-level modules supplied by the ``render`` extra.
_RENDER_EXTRA_MODULES = frozenset({"numpy", "skia", "freetype", "sdl2"})


def __getattr__(name):
    module = _LAZY_EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib
    try:
        imported = importlib.import_module(module, __name__)
    except ModuleNotFoundError as exc:
        if exc.name in _RENDER_EXTRA_MODULES:
            raise ModuleNotFoundError(
                f"composeio.render.{name} needs {exc.name!r}, which comes with the "
                "render extra: pip install 'composeio[render]'", name=exc.name) from exc
        raise
    value = getattr(imported, name)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(_LAZY_EXPORTS))


__all__ = [
    # Contract
    "Canvas",
    "GradientStop",
    "PathCommand",
    "Size",
    "TextMetrics",
    # Backend
    "SkiaCanvas",
    # Widget system
    "Constraints",
    "Rect",
    "Widget",
    # Widgets on the contract
    "GaugeWidget",
    "LEDWidget",
    "LabelWidget",
    "RectangleWidget",
    "CircleWidget",
    "PlaceholderWidget",
    "ImageWidget",
]
