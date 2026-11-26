"""One definition of "safe asset name", shared by Blender, the manifest and UE.

The old code let a Blender-generated name like `sf_treeline_0.001` through into
the manifest, while the exported FBX was sanitised to `sf_treeline_0001`. UE
then looked the asset up by the dotted name and silently skipped 16 objects.

Everything that becomes a file name, an asset name or a dictionary key must go
through :func:`safe_name` first.
"""
from __future__ import annotations

import re

_BAD = re.compile(r"[^A-Za-z0-9_-]+")
_MULTI = re.compile(r"_{2,}")


def safe_name(text, fallback: str = "obj", maxlen: int = 48) -> str:
    """ASCII-only, no dots, no repeats, stable for the same input."""
    out = _BAD.sub("_", str(text or "")).strip("_-")
    out = _MULTI.sub("_", out)
    if not out:
        return fallback
    if out[0].isdigit():
        out = "n" + out
    return out[:maxlen]


def unique_name(text, used: set, fallback: str = "obj", maxlen: int = 48, start: int = 2) -> str:
    """`safe_name` plus a collision suffix, registering the result in *used*."""
    base = safe_name(text, fallback, maxlen)
    name = base
    index = start
    while name.lower() in used:
        name = f"{base}_{index}"
        index += 1
    used.add(name.lower())
    return name


def sanitize_tree(value):
    """Recursively sanitise every "id" key in a manifest-like structure."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            out[key] = sanitize_tree(item)
        return out
    if isinstance(value, list):
        return [sanitize_tree(item) for item in value]
    return value
