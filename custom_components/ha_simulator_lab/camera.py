"""Camera platform for HA Simulator Lab procedural virtual cameras."""

from __future__ import annotations

import io
import os
import time
from functools import partial
from typing import Any

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import SimulatorVirtualEntity
from .virtual_devices import VirtualHomeManager

_FALLBACK_JPEG_BYTES = (
    b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    b"\xff\xdb\x00C\x00\x08\x06\x06\x07\x06\x05\x08\x07\x07\x07\t\t\x08\n\x0c"
    b"\x14\r\x0c\x0b\x0b\x0c\x19\x12\x13\x0f\x14\x1d\x1a\x1f\x1e\x1d\x1a\x1c"
    b"\x1c $.' \",#\x1c\x1c(7),01444\x1f'9=82<.342\xff\xc0\x00\x0b\x08\x00\x01"
    b"\x00\x01\x01\x01\x11\x00\xff\xc4\x00\x1f\x00\x00\x01\x05\x01\x01\x01\x01"
    b"\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x01\x02\x03\x04\x05\x06\x07\x08"
    b"\t\n\x0b\xff\xda\x00\x08\x01\x01\x00\x00?\x00\xfb\xd3\xff\xd9"
)

_SCENE_OVERLAYS: dict[str, tuple[str, tuple[int, int, int]]] = {
    "motion": ("MOTION DETECTED", (245, 158, 11)),
    "person": ("PERSON DETECTED • 96%", (239, 68, 68)),
    "pet": ("PET DETECTED • 92%", (56, 189, 248)),
    "package": ("PACKAGE AT DOOR • 94%", (168, 85, 247)),
    "vehicle": ("VEHICLE DETECTED • 95%", (34, 197, 94)),
}


def _resolve_safe_image_path(images_dir: str, image_file: str) -> str | None:
    """Resolve a basename-sanitized optional JPEG filename inside images_dir."""
    safe_name = os.path.basename(str(image_file or "").strip())
    if not safe_name or safe_name in (".", ".."):
        return None
    base_real = os.path.realpath(images_dir)
    candidate_real = os.path.realpath(os.path.join(base_real, safe_name))
    if not candidate_real.startswith(base_real + os.sep):
        return None
    return candidate_real if os.path.isfile(candidate_real) else None


def _draw_procedural_room(draw: Any, w: int, h: int, night: bool) -> None:
    """Render a clean stylized room interior with zero external image assets."""
    wall = (28, 36, 48) if night else (51, 65, 85)
    floor = (18, 24, 34) if night else (71, 85, 105)
    trim = (45, 58, 76) if night else (100, 116, 139)
    sky = (12, 20, 42) if night else (125, 211, 252)

    horizon = int(h * 0.66)
    draw.rectangle([(0, 0), (w, horizon)], fill=wall)
    draw.rectangle([(0, horizon), (w, h)], fill=floor)
    draw.line([(0, horizon), (w, horizon)], fill=trim, width=max(2, h // 180))

    # Perspective floor lines
    for frac in (0.15, 0.35, 0.65, 0.85):
        draw.line([(int(w * frac), horizon), (int(w * (frac - 0.5) * 1.8 + w * 0.5), h)], fill=trim, width=1)

    # Stylized window
    wx1, wy1, wx2, wy2 = int(w * 0.62), int(h * 0.16), int(w * 0.88), int(h * 0.50)
    draw.rectangle([(wx1, wy1), (wx2, wy2)], fill=sky, outline=trim, width=max(3, w // 220))
    draw.line([((wx1 + wx2) // 2, wy1), ((wx1 + wx2) // 2, wy2)], fill=trim, width=2)
    draw.line([(wx1, (wy1 + wy2) // 2), (wx2, (wy1 + wy2) // 2)], fill=trim, width=2)

    # Subtle moonlight/stars at night or sun glow during day
    if night:
        for sx, sy in ((0.68, 0.24), (0.76, 0.21), (0.83, 0.29), (0.71, 0.36)):
            draw.ellipse([w * sx - 2, h * sy - 2, w * sx + 2, h * sy + 2], fill=(226, 232, 240))
    else:
        draw.ellipse([int(w * 0.78), int(h * 0.20), int(w * 0.83), int(h * 0.29)], fill=(254, 240, 138))

    # Stylized doorway on left wall
    dx1, dy1, dx2, dy2 = int(w * 0.08), int(h * 0.24), int(w * 0.24), horizon
    draw.rectangle([(dx1, dy1), (dx2, dy2)], fill=(22, 30, 42) if night else (40, 52, 68), outline=trim, width=2)
    draw.ellipse([dx2 - 14, (dy1 + dy2) // 2 - 4, dx2 - 6, (dy1 + dy2) // 2 + 4], fill=(148, 163, 184))


def _render_camera_frame_jpeg(
    images_dir: str,
    camera_name: str,
    image_file: str,
    *,
    is_on: bool = True,
    is_recording: bool = False,
    scene: str = "normal",
    overlay_timestamp: bool = True,
    width: int | None = None,
    height: int | None = None,
) -> bytes:
    """Render a procedural or custom JPEG frame (blocking; run in executor)."""
    scene_norm = str(scene or "normal").lower()
    safe_path = _resolve_safe_image_path(images_dir, image_file) if (is_on and image_file) else None

    try:
        from PIL import Image, ImageDraw, ImageOps
    except ImportError:
        if safe_path:
            try:
                with open(safe_path, "rb") as fh:
                    return fh.read()
            except OSError:
                pass
        return _FALLBACK_JPEG_BYTES

    default_w, default_h = 960, 540
    ts_str = time.strftime("%Y-%m-%d %H:%M:%S")

    if not is_on:
        img = Image.new("RGB", (default_w, default_h), (15, 23, 42))
        draw = ImageDraw.Draw(img)
        draw.rectangle([(16, 16), (default_w - 16, default_h - 16)], outline=(51, 65, 85), width=2)
        draw.text((36, default_h // 2 - 22), camera_name, fill=(226, 232, 240))
        draw.text((36, default_h // 2 + 4), "CAMERA OFFLINE / POWERED OFF", fill=(248, 113, 113))
        draw.text((36, default_h - 40), ts_str, fill=(148, 163, 184))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=82)
        return buf.getvalue()

    if safe_path:
        try:
            with Image.open(safe_path) as opened:
                img = opened.convert("RGB")
        except Exception:
            img = Image.new("RGB", (default_w, default_h), (30, 41, 59))
            _draw_procedural_room(ImageDraw.Draw(img), default_w, default_h, night=scene_norm == "night")
    else:
        img = Image.new("RGB", (default_w, default_h), (30, 41, 59))
        _draw_procedural_room(ImageDraw.Draw(img), default_w, default_h, night=scene_norm == "night")

    if width or height:
        tw = max(64, min(1920, int(width))) if width else 1920
        th = max(64, min(1920, int(height))) if height else 1920
        img.thumbnail((tw, th), Image.Resampling.LANCZOS)

    if scene_norm == "night" and safe_path:
        gray = ImageOps.grayscale(img)
        img = ImageOps.colorize(gray, black=(8, 18, 16), white=(190, 230, 205)).convert("RGB")

    w, h = img.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)

    scene_info = _SCENE_OVERLAYS.get(scene_norm)
    if scene_info is not None:
        label, color = scene_info
        bx1, by1, bx2, by2 = int(w * 0.30), int(h * 0.28), int(w * 0.68), int(h * 0.86)
        # Subtle silhouette inside box for procedural frames
        if not safe_path and scene_norm in ("person", "motion"):
            cx = (bx1 + bx2) // 2
            head_r = max(12, (by2 - by1) // 9)
            odraw.ellipse(
                [(cx - head_r, by1 + 24), (cx + head_r, by1 + 24 + head_r * 2)],
                fill=(*color, 110),
            )
            odraw.rounded_rectangle(
                [(cx - head_r * 2, by1 + 30 + head_r * 2), (cx + head_r * 2, by2 - 12)],
                radius=max(8, head_r),
                fill=(*color, 90),
            )
        odraw.rectangle([(bx1, by1), (bx2, by2)], outline=(*color, 235), width=max(2, w // 240))
        badge_w = min(w - bx1 - 8, max(160, len(label) * 7 + 18))
        badge_y1 = max(34, by1 - 24)
        odraw.rectangle([(bx1, badge_y1), (bx1 + badge_w, badge_y1 + 22)], fill=(*color, 225))
        odraw.text((bx1 + 8, badge_y1 + 5), label, fill=(255, 255, 255, 255))

    if overlay_timestamp:
        bar_h = max(28, min(40, h // 16))
        odraw.rectangle([(0, 0), (w, bar_h)], fill=(15, 23, 42, 195))
        dot_r = max(4, bar_h // 6)
        dot_cx, dot_cy = 16, bar_h // 2
        dot_color = (239, 68, 68, 255) if is_recording else (34, 197, 94, 255)
        odraw.ellipse([(dot_cx - dot_r, dot_cy - dot_r), (dot_cx + dot_r, dot_cy + dot_r)], fill=dot_color)
        status_text = "REC" if is_recording else "LIVE"
        mode_tag = " [NIGHT]" if scene_norm == "night" else ""
        left_text = f"{status_text}  |  {camera_name}{mode_tag}"
        text_y = max(6, (bar_h - 12) // 2)
        odraw.text((dot_cx + dot_r + 10, text_y), left_text, fill=(248, 250, 252, 255))
        ts_x = max(w // 2, w - (len(ts_str) * 7 + 16))
        if ts_x > len(left_text) * 6 + 40:
            odraw.text((ts_x, text_y), ts_str, fill=(203, 213, 225, 255))

    composed = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    buf = io.BytesIO()
    composed.save(buf, format="JPEG", quality=82)
    return buf.getvalue()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up procedural virtual camera entities."""
    vmgr: VirtualHomeManager = hass.data[DOMAIN][entry.entry_id]["virtual_manager"]
    async_add_entities(
        [SimulatorVirtualCamera(vmgr, rec["id"]) for rec in vmgr.get_devices_for_platform("camera")]
    )

    @callback
    def _add(rec: dict[str, Any]) -> None:
        async_add_entities([SimulatorVirtualCamera(vmgr, rec["id"])])

    vmgr.register_platform_adder("camera", _add)


class SimulatorVirtualCamera(SimulatorVirtualEntity, Camera):
    """Procedural virtual security camera with optional custom JPEG override."""

    _attr_supported_features = CameraEntityFeature.ON_OFF
    _attr_brand = "HA Simulator Lab"
    _attr_model = "Procedural Virtual Camera"

    def __init__(self, manager: VirtualHomeManager, device_id: str) -> None:
        SimulatorVirtualEntity.__init__(self, manager, device_id)
        Camera.__init__(self)

    @property
    def is_on(self) -> bool:
        return bool(self._state_dict.get("is_on", True))

    @property
    def is_recording(self) -> bool:
        return bool(self._state_dict.get("is_recording", False))

    @property
    def motion_detection_enabled(self) -> bool:
        return bool(self._state_dict.get("motion_detection_enabled", True))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "image_file": str(self._state_dict.get("image_file", "")),
            "scene": str(self._state_dict.get("scene", "normal")),
            "overlay_timestamp": bool(self._state_dict.get("overlay_timestamp", True)),
            "simulated_camera": True,
        }

    async def async_turn_on(self) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"is_on": True}})

    async def async_turn_off(self) -> None:
        await self._manager.async_update_device(
            self._device_id, {"state": {"is_on": False, "is_recording": False}}
        )

    async def async_enable_motion_detection(self) -> None:
        await self._manager.async_update_device(
            self._device_id, {"state": {"motion_detection_enabled": True}}
        )

    async def async_disable_motion_detection(self) -> None:
        await self._manager.async_update_device(
            self._device_id, {"state": {"motion_detection_enabled": False}}
        )

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return JPEG bytes using positional-only async_add_executor_job."""
        images_dir = self.hass.config.path(".storage", DOMAIN, "media")
        state = self._state_dict
        return await self.hass.async_add_executor_job(
            partial(
                _render_camera_frame_jpeg,
                images_dir,
                self.name,
                str(state.get("image_file", "")),
                is_on=bool(state.get("is_on", True)),
                is_recording=bool(state.get("is_recording", False)),
                scene=str(state.get("scene", "normal")),
                overlay_timestamp=bool(state.get("overlay_timestamp", True)),
                width=width,
                height=height,
            )
        )
