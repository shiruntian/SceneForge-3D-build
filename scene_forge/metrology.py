"""Single-image metrology and scale sanity for a planned scene.

Two things are computed here, and both are cheap on purpose:

* **Camera geometry** from the planned camera (position / look-at / fov): pitch,
  the horizon line as a fraction of the frame, focal length in pixels and the
  pixels-per-metre at any depth. This is what lets the app talk about real
  distances ("a 3.4 m storey at 20 m subtends this many pixels") instead of
  guessing twice — once in the layout and again in the camera.
* **Scale sanity**: storey heights snapped into the band a real building uses
  (2.7–4.2 m per floor), openings re-fitted into their storey, and footprints
  that are too thin to be a building flagged.

The vision model can contribute a horizon line and an assumed camera height
(`layout["metrology"]`); when it does not, the planned camera is the fallback,
so the numbers are always self-consistent even with no model at all.
"""
from __future__ import annotations

import math

FLOOR_MIN = 2.7
FLOOR_MAX = 4.2
DEFAULT_CAMERA_HEIGHT = 1.6
DEFAULT_HORIZON = 0.58


def _num(value, default: float) -> float:
    try:
        return float(value)
    except Exception:
        return default


def normalise_storeys(height: float, floor_min: float = FLOOR_MIN,
                      floor_max: float = FLOOR_MAX, max_storeys: int = 6) -> list[float]:
    """Split a planned height into floors a human would build.

    The planner happily returns a 12 m building with two 6 m storeys, which makes
    every window the height of a person and the facade read as a warehouse.
    """
    total = max(2.4, float(height))
    low = max(1, int(math.ceil(total / floor_max)))
    high = max(1, int(math.floor(total / floor_min)))
    if high < low:  # cannot be split into that band at all: keep the honest count
        high = low
    count = max(low, min(high, int(round(total / 3.2))))
    count = max(1, min(max_storeys, count))
    floor = total / count
    return [round(floor, 2) for _ in range(count)]


def camera_geometry(layout: dict, image_size: tuple[int, int] = (1024, 576)) -> dict:
    """Pitch, horizon, focal length and pixels-per-metre of the planned camera."""
    width_px, height_px = image_size
    cam = layout.get("camera") or {}
    pos = cam.get("position") or [0, -14, 3.4]
    look = cam.get("look_at") or [0, 8, 2.2]
    fov = max(20.0, min(100.0, _num(cam.get("fov"), 48.0)))
    dx = _num(look[0], 0) - _num(pos[0], 0)
    dy = _num(look[1], 0) - _num(pos[1], 0)
    dz = _num(look[2], 0) - _num(pos[2], 0)
    ground = math.hypot(dx, dy)
    pitch = math.degrees(math.atan2(dz, max(ground, 0.001)))
    hfov = math.radians(fov)
    vfov = 2 * math.atan(math.tan(hfov / 2) * (height_px / max(width_px, 1)))
    focal_px = (width_px / 2.0) / math.tan(hfov / 2)
    horizon = 0.5 + (math.radians(pitch) / vfov) if vfov > 0 else DEFAULT_HORIZON
    return {
        "camera_position": [round(_num(v, 0), 2) for v in pos],
        "camera_height_m": round(_num(pos[2], 3.0), 2),
        "pitch_deg": round(pitch, 2),
        "fov_deg": round(fov, 2),
        "vfov_deg": round(math.degrees(vfov), 2),
        "focal_px": round(focal_px, 1),
        "horizon": round(max(0.05, min(0.95, horizon)), 3),
    }


def pixels_per_metre(geometry: dict, depth_m: float) -> float:
    """How many pixels one metre spans at a given distance (pinhole model)."""
    depth = max(0.5, float(depth_m))
    return float(geometry.get("focal_px") or 900.0) / depth


def object_pixel_height(geometry: dict, height_m: float, depth_m: float) -> float:
    return pixels_per_metre(geometry, depth_m) * max(0.0, float(height_m))


def anchor_scale(layout: dict, image_size: tuple[int, int] = (1024, 576),
                 horizon: float | None = None) -> dict:
    """Estimate the scene's absolute scale from one object of known height.

    A vertical object standing on the ground plane has a computable depth: with
    the horizon and the camera height, Z = f · h_cam / (y_base − y_horizon).
    Its pixel height then gives its real height, and the ratio against the known
    height is how far the whole plan is off.

    Returns {"ok": bool, ...}; never raises, so a bad anchor is just ignored.
    """
    anchor = layout.get("scale_anchor") or {}
    if not isinstance(anchor, dict):
        return {"ok": False, "reason": "没有锚点"}
    bbox = anchor.get("bbox")
    try:
        known = float(anchor.get("height_m"))
        bx, by, bw, bh = [float(v) for v in bbox[:4]]
    except Exception:
        return {"ok": False, "reason": "锚点格式不对"}
    width_px, height_px = image_size
    if not 0.3 <= known <= 6.0:
        return {"ok": False, "reason": "锚点高度超出合理范围"}
    if not (0.0 <= bx <= 1.0 and 0.0 <= by <= 1.0 and 0.0 < bh <= 0.9 and 0.0 < bw <= 0.9):
        return {"ok": False, "reason": "锚点框超出画面"}

    geometry = camera_geometry(layout, image_size)
    # the anchor box and the horizon come from the same observation (the frame),
    # so the vision horizon wins over the one implied by the planned camera
    horizon_norm = float(horizon) if horizon is not None else float(geometry["horizon"])
    horizon_px = max(0.02, min(0.98, horizon_norm)) * height_px
    focal = float(geometry.get("focal_px") or 900.0)
    cam_h = float(geometry.get("camera_height_m") or DEFAULT_CAMERA_HEIGHT)
    y_top = by * height_px
    y_base = (by + bh) * height_px
    denom = y_base - horizon_px
    if denom <= 3.0:
        return {"ok": False, "reason": "锚点在地平线附近，无法解算深度"}
    depth = focal * cam_h / denom
    estimated = (y_base - y_top) * depth / focal
    if estimated <= 0.05:
        return {"ok": False, "reason": "锚点像素高度过小"}
    scale = known / estimated
    return {
        "ok": True,
        "label": str(anchor.get("label") or "")[:40],
        "known_height_m": round(known, 2),
        "estimated_height_m": round(estimated, 2),
        "depth_m": round(depth, 2),
        "scale": round(scale, 3),
        "usable": bool(0.5 <= scale <= 2.2),
    }


def rescale(layout: dict, factor: float) -> int:
    """Multiply every metric number in the plan, keeping it self-consistent."""
    k = float(factor)
    if not (0.3 <= k <= 3.0):
        return 0
    touched = 0
    for obj in layout.get("objects") or []:
        for key in ("pos", "size"):
            if isinstance(obj.get(key), list) and len(obj[key]) >= 3:
                obj[key] = [round(float(v) * k, 3) for v in obj[key]]
        touched += 1
    seen_shells: set[int] = set()
    for shell in list(layout.get("shells") or []) + ([layout["shell"]] if layout.get("shell") else []):
        if id(shell) in seen_shells:
            continue
        seen_shells.add(id(shell))
        for key in ("cx", "cy", "width", "depth", "base_z", "wall", "roof_rise"):
            if shell.get(key) is not None:
                shell[key] = round(float(shell[key]) * k, 3)
        shell["storeys"] = [round(float(v) * k, 3) for v in (shell.get("storeys") or [])]
        for opening in shell.get("openings") or []:
            for key in ("along", "width", "height", "sill"):
                if opening.get(key) is not None:
                    opening[key] = round(float(opening[key]) * k, 3)
    cam = layout.get("camera") or {}
    for key in ("position", "look_at"):
        if isinstance(cam.get(key), list):
            cam[key] = [round(float(v) * k, 3) for v in cam[key]]
    ground = layout.get("ground") or {}
    for key in ("width", "depth"):
        if ground.get(key) is not None:
            ground[key] = round(float(ground[key]) * k, 3)
    if ground.get("center"):
        ground["center"] = [round(float(v) * k, 3) for v in ground["center"]]
    return touched


def calibrate(layout: dict, image_size: tuple[int, int] = (1024, 576)) -> dict:
    """Normalise the plan's scale and record the metrology it was judged against.

    Returns {"metrology": ..., "adjustments": [...]}; the layout is edited in
    place so every later stage (blockout, integration, export) sees the same
    numbers.
    """
    adjustments: list[str] = []
    # absolute scale first: everything downstream (storeys, openings) is relative
    anchor = anchor_scale(layout, image_size, horizon=(layout.get("metrology") or {}).get("horizon"))
    if anchor.get("ok") and anchor.get("usable"):
        factor = float(anchor["scale"])
        if not (0.9 <= factor <= 1.1):
            rescale(layout, factor)
            adjustments.append(
                "按「%s」校正绝对尺度：估高 %.2f m / 实际 %.2f m → 全场景 ×%.2f"
                % (anchor.get("label") or "锚点", anchor["estimated_height_m"],
                   anchor["known_height_m"], factor))
        anchor["applied"] = not (0.9 <= factor <= 1.1)
    elif anchor.get("ok"):
        adjustments.append("锚点校正被跳过（倍率 %.2f 不可信）" % float(anchor.get("scale") or 1.0))

    geometry = camera_geometry(layout, image_size)
    hint = layout.get("metrology") or {}
    horizon = _num(hint.get("horizon"), geometry["horizon"])
    # a level-ish frame is the common case: keep the hint but never outside 0..1
    camera_h = _num(hint.get("camera_height_m"), geometry["camera_height_m"] or DEFAULT_CAMERA_HEIGHT)

    for index, shell in enumerate(layout.get("shells") or []):
        before = [round(float(v), 2) for v in (shell.get("storeys") or [])]
        height = sum(before) or 3.0
        # a plan that already has believable floors is left alone: re-splitting it
        # turns a 2.6 m cabin into "two 2.5 m floors" and shrinks every window
        plausible = before and all(2.4 <= v <= 4.8 for v in before)
        floors = before if plausible else normalise_storeys(height)
        if before != floors:
            label = "楼栋%d" % (index + 1)
            adjustments.append("%s 层高 %s → %s（总高 %.1f m，%d 层）"
                               % (label, before, floors, height, len(floors)))
            old_n = max(1, len(before))
            new_n = max(1, len(floors))
            shell["storeys"] = floors
            if old_n != new_n:
                for opening in shell.get("openings") or []:
                    old_idx = max(0, int(opening.get("storey") or 0))
                    opening["storey"] = min(new_n - 1, int(round(old_idx * (new_n - 1) / max(1, old_n - 1)))) if old_n > 1 else 0
        # openings must live inside their own storey
        for opening in shell.get("openings") or []:
            storey = max(0, min(len(floors) - 1, int(opening.get("storey") or 0)))
            floor = float(floors[storey])
            oh = min(max(0.6, _num(opening.get("height"), 1.4)), floor - 0.5)
            sill = max(0.0, min(_num(opening.get("sill"), 0.9), floor - oh - 0.3))
            opening["storey"] = storey
            opening["height"] = round(oh, 2)
            opening["sill"] = round(sill, 2)
            opening["width"] = round(max(0.5, min(_num(opening.get("width"), 1.2), 3.2)), 2)
        width = float(shell.get("width") or 6.0)
        depth = float(shell.get("depth") or 6.0)
        aspect = max(width, depth) / max(0.1, min(width, depth))
        if aspect > 6.0:
            adjustments.append("楼栋%d 进深过薄（%.1f × %.1f m，长宽比 %.1f），检查是否把围墙当成了建筑"
                               % (index + 1, width, depth, aspect))

    if layout.get("shells") and len(layout["shells"]) == 1 and isinstance(layout.get("shell"), dict):
        layout["shell"] = layout["shells"][0]

    metrology = {
        **geometry,
        "horizon": round(max(0.05, min(0.95, horizon)), 3),
        "camera_height_m": round(max(0.5, min(30.0, camera_h)), 2),
        "horizon_source": hint.get("source") or "camera",
        "anchor": anchor,
        "ppm_at_10m": round(pixels_per_metre(geometry, 10.0), 2),
        "adjustments": adjustments,
    }
    layout["metrology"] = metrology
    return {"metrology": metrology, "adjustments": adjustments}


def summary(layout: dict) -> str:
    m = layout.get("metrology") or {}
    if not m:
        return ""
    return ("相机 %.1f m 高 · %.0f° 视场 · 地平线 %.2f · 10 m 处 %.0f px/m"
            % (_num(m.get("camera_height_m"), 1.6), _num(m.get("fov_deg"), 48),
               _num(m.get("horizon"), DEFAULT_HORIZON), _num(m.get("ppm_at_10m"), 0)))
