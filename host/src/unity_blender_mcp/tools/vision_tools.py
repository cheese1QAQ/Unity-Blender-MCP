"""Module B: Multimodal visual inspection tool (resize / high-res crop -> MCP ImageContent)."""

from __future__ import annotations

import base64
import io
from dataclasses import dataclass
from typing import Any, Sequence

from PIL import Image, ImageOps

from ..security import PathSandbox
from ..state import RuntimeState


@dataclass
class InspectedImage:
    metadata: dict[str, Any]
    base64_data: str
    mime_type: str
    byte_length: int


def image_inspect(
    sandbox: PathSandbox,
    state: RuntimeState,
    path: str,
    max_dim: int = 1600,
    crop_rect: Sequence[int] | None = None,
    format: str = "jpeg",
    quality: int = 85,
) -> InspectedImage:
    """Load an image inside allowed_roots, optionally crop full-res region, resize, and encode."""
    resolved = sandbox.resolve(path, must_exist=True)
    target = resolved.path_real
    if not target.is_file():
        raise FileNotFoundError(f"Image file not found: {resolved.virtual_path}")

    max_dim = max(64, min(int(max_dim), 4096))
    quality = max(10, min(int(quality), 98))
    fmt = format.lower().strip()
    if fmt == "jpg":
        fmt = "jpeg"
    if fmt not in ("jpeg", "png", "webp"):
        raise ValueError(f"Unsupported image format '{format}'. Use 'jpeg', 'png', or 'webp'.")

    with Image.open(target) as raw_img:
        img = ImageOps.exif_transpose(raw_img)
        orig_w, orig_h = img.size

        applied_crop: list[int] | None = None
        if crop_rect is not None:
            if len(crop_rect) != 4:
                raise ValueError("crop_rect must be a 4-element list [x, y, w, h].")
            cx, cy, cw, ch = (int(v) for v in crop_rect)
            if cw <= 0 or ch <= 0:
                raise ValueError("crop_rect width and height must be positive.")
            x1 = max(0, min(cx, orig_w - 1))
            y1 = max(0, min(cy, orig_h - 1))
            x2 = max(x1 + 1, min(cx + cw, orig_w))
            y2 = max(y1 + 1, min(cy + ch, orig_h))
            img = img.crop((x1, y1, x2, y2))
            applied_crop = [x1, y1, x2 - x1, y2 - y1]

        cur_w, cur_h = img.size
        if max(cur_w, cur_h) > max_dim:
            scale = max_dim / float(max(cur_w, cur_h))
            new_w = max(1, int(round(cur_w * scale)))
            new_h = max(1, int(round(cur_h * scale)))
            img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)

        out_w, out_h = img.size
        buf = io.BytesIO()
        if fmt == "jpeg":
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            img.save(buf, format="JPEG", quality=quality, optimize=True)
            mime_type = "image/jpeg"
        elif fmt == "png":
            img.save(buf, format="PNG", optimize=True)
            mime_type = "image/png"
        else:
            img.save(buf, format="WEBP", quality=quality)
            mime_type = "image/webp"

        raw_bytes = buf.getvalue()

    state.add_image_bytes(len(raw_bytes))
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    meta = {
        "path": resolved.virtual_path,
        "original_size": [orig_w, orig_h],
        "crop_rect": applied_crop,
        "returned_size": [out_w, out_h],
        "format": fmt,
        "mime_type": mime_type,
        "bytes": len(raw_bytes),
    }
    return InspectedImage(
        metadata=meta,
        base64_data=b64,
        mime_type=mime_type,
        byte_length=len(raw_bytes),
    )
