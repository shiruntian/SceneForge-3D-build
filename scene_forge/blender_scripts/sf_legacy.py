"""ARCHIVED bytecode loader — not imported by the live pipeline.

The source reconstruction lives in `sf_core.py`; this file is kept only as
provenance for the 2024 source-loss incident. Do not add new callers.

Original SceneForge Blender worker, kept as executable bytecode.

Why this file exists: the readable source of the worker was destroyed by a bad
edit (docs/事故记录-sf_blender源码丢失.md). The compiled artifacts survived, so the
original implementation is executed into this module namespace and re-exported.

sf_blender.py adopts this namespace and overrides the functions that have been
rebuilt as source, one at a time. Anything not yet rebuilt still resolves here,
so the pipeline keeps working during the migration.
"""
import marshal
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_TAG = "cpython-%d%d" % sys.version_info[:2]


def _pyc_path():
    for folder in ("_recovered", "__pycache__"):
        path = os.path.join(_HERE, folder, "sf_blender.%s.pyc" % _TAG)
        if os.path.isfile(path) and os.path.getsize(path) > 20000:
            return path
    return None


def _load():
    path = _pyc_path()
    if not path:
        raise RuntimeError(
            "no recovered bytecode for %s; expected _recovered/sf_blender.%s.pyc"
            % (_TAG, _TAG))
    with open(path, "rb") as fh:
        header = fh.read(16)
        if len(header) < 16:
            raise RuntimeError("truncated pyc: " + path)
        return marshal.load(fh)


def load_namespace():
    """Execute the original module into a private namespace and return it."""
    module = sys.modules[__name__]
    namespace = {
        "__name__": "sf_blender_legacy",
        "__file__": os.path.join(_HERE, "sf_blender_original.py"),
        "__package__": None,
        "__builtins__": __builtins__,
    }
    exec(_load(), namespace)
    for key, value in namespace.items():
        if key.startswith("__"):
            continue
        setattr(module, key, value)
    module._LEGACY_NAMESPACE = namespace
    return namespace


_LEGACY_NAMESPACE = None
load_namespace()
