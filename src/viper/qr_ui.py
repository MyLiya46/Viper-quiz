"""Shared Tk rendering helpers for QR images."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image


def build_qr_label(
    parent: Any,
    image_path: Path,
    *,
    tk_module: Any,
    image_tk_module: Any,
    background: str,
) -> Any:
    """Build a Label whose image is displayed instead of its Tk image name."""
    with Image.open(image_path.expanduser().resolve()) as image:
        qr_image = image.copy()
    qr_image.thumbnail((440, 440))
    photo = image_tk_module.PhotoImage(qr_image)
    label = tk_module.Label(parent, image=photo, bg=background)
    label.image = photo
    return label
