"""Convert a ComfyUI UI-format workflow JSON into an API ``/prompt`` payload.

ComfyUI's own frontend does this with ``app.graphToPrompt()`` in JavaScript.
SceneForge needs the same conversion server-side so a checked-in template can
be submitted over HTTP without a browser. The rules here were derived from the
official ``trellis_2_image2model.json`` template and verified against ComfyUI
0.41's ``/object_info``:

* links are resolved by id; ``Reroute`` nodes are flattened transitively;
* a node input that is a *pure* link (present in ``nodes[].inputs`` with a
  link and no ``widget`` field) takes its value from that link;
* an input present with a link **and** a ``widget`` field is a widget whose
  value was overridden by a link -- it still consumes its widget slot(s);
* all other inputs consume ``widgets_values`` in schema order;
* ``control_after_generate`` widgets (seed/value) consume two slots;
* ``COMFY_DYNAMICCOMBO_V3`` consumes one slot for the chosen key plus one per
  sub-input of that key; in the API payload the key is a **plain string** and
  each sub-input is a separate dotted top-level key (``sign_mode.fill``).
  ComfyUI's ``build_nested_inputs`` reassembles them before ``execute``;
  sending a nested dict instead makes V3 validation silently drop the whole
  input and the node fails with "missing required positional argument".
* ``LoadImage``'s upload widget consumes a trailing slot that is ignored.
"""
from __future__ import annotations

from typing import Any

SKIP_NODES = {"Reroute", "Note", "MarkdownNote"}
DYNAMIC_COMBO = "COMFY_DYNAMICCOMBO_V3"


def _spec_parts(spec: Any) -> tuple[str | list, dict]:
    if isinstance(spec, list) and spec:
        typ = spec[0]
        opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
        return typ, opts
    return spec, {}


def _dynamic_subs(opts: dict, key: str) -> list[str]:
    for option in opts.get("options") or []:
        if option.get("key") == key:
            return list((option.get("inputs") or {}).get("required") or {})
    return []


def ui_workflow_to_prompt(ui: dict, object_info: dict,
                          overrides: dict[str, dict[str, Any]] | None = None,
                          strict_overrides: bool = False) -> dict:
    """Return an API-format prompt.

    ``overrides`` maps a node id (as a string) or ``class_type`` to a mapping
    of input name -> value. Node-id overrides win over class-type ones, which
    makes it easy to swap the input image / output prefix without editing the
    checked-in template.

    With ``strict_overrides`` an override key that matches no node raises,
    instead of silently producing a workflow with default (24 GB) settings --
    important because ComfyUI template node ids change between releases.
    """
    overrides = overrides or {}
    matched_overrides: set[str] = set()
    links = {int(link[0]): (int(link[1]), int(link[2]))
             for link in ui.get("links", []) if len(link) >= 3}
    nodes = {int(n["id"]): n for n in ui.get("nodes", []) if "id" in n}

    def resolve_link(link_id: int | None, depth: int = 0):
        if link_id is None or link_id not in links or depth > 64:
            return None
        origin, slot = links[link_id]
        origin_node = nodes.get(origin)
        if origin_node and origin_node.get("type") == "Reroute":
            inputs = origin_node.get("inputs") or []
            return resolve_link(inputs[0].get("link") if inputs else None, depth + 1)
        return [str(origin), slot]

    def node_override(node_id: str, class_type: str) -> dict[str, Any]:
        if class_type in overrides:
            matched_overrides.add(class_type)
        if node_id in overrides:
            matched_overrides.add(node_id)
        merged = dict(overrides.get(class_type) or {})
        merged.update(overrides.get(node_id) or {})
        return merged

    prompt: dict[str, Any] = {}
    for node_id, node in nodes.items():
        class_type = node.get("type")
        if class_type in SKIP_NODES or int(node.get("mode") or 0) == 2:
            continue
        if class_type not in object_info:
            raise KeyError(f"node {node_id} ({class_type}) is not registered in ComfyUI")
        info = (object_info[class_type] or {}).get("input") or {}
        required = info.get("required") or {}
        optional = info.get("optional") or {}
        ordered = list(required) + list(optional)
        specs = {**required, **optional}
        node_inputs = {i.get("name"): i for i in (node.get("inputs") or []) if i.get("name")}
        widgets = list(node.get("widgets_values") or [])
        cursor = 0
        ov = node_override(str(node_id), class_type)

        def take(count: int = 1) -> list:
            nonlocal cursor
            values = widgets[cursor:cursor + count]
            cursor += count
            return values

        inputs: dict[str, Any] = {}
        for name in ordered:
            typ, opts = _spec_parts(specs[name])
            entry = node_inputs.get(name)
            has_link = bool(entry and entry.get("link") is not None)
            overridden_widget = bool(has_link and entry.get("widget"))
            if entry and not has_link and not entry.get("widget"):
                continue  # an unconnected (usually optional) link input

            dynamic = isinstance(typ, str) and typ == DYNAMIC_COMBO
            slots = 2 if opts.get("control_after_generate") else 1
            if opts.get("image_upload"):
                slots = 2  # LoadImage's hidden upload widget

            if dynamic:
                chosen = take(1)
                key = chosen[0] if chosen else None
                subs = _dynamic_subs(opts, key)
                sub_values = take(len(subs))
                # V3: the chosen option is a plain string, and every sub-input
                # of that option is a separate dotted top-level key.
                inputs[name] = key
                for i, sub in enumerate(subs):
                    if i < len(sub_values):
                        inputs[f"{name}.{sub}"] = sub_values[i]
                continue
            if has_link:
                value = resolve_link(entry["link"])
                if overridden_widget:
                    take(slots)  # the widget still occupies its slots
            else:
                taken = take(slots)
                if not taken and name in optional:
                    continue
                value = taken[0] if taken else None
            inputs[name] = value

        inputs.update(ov)
        prompt[str(node_id)] = {"class_type": class_type, "inputs": inputs}

    if strict_overrides:
        # An override that never reached a live node means the template changed
        # (or a node was skipped) and the 24 GB defaults would silently win.
        unmatched = [k for k in overrides if k not in matched_overrides]
        if unmatched:
            raise KeyError("workflow overrides matched no node: " + ", ".join(unmatched))
    return prompt


def find_output_nodes(prompt: dict, class_type: str) -> list[str]:
    return [nid for nid, node in prompt.items() if node["class_type"] == class_type]
