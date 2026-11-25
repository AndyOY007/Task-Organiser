"""Generate the synthetic PNGs used by the shipped evaluation cases."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from PIL import Image, ImageDraw

SYNTHETIC_CASES: dict[str, tuple[str, ...]] = {
    "create-and-complete": (
        "Today",
        "x Review draft",
        "Send summary -> 2099-01-06",
    ),
    "reschedule-and-ambiguous": (
        "Tomorrow",
        "Prepare notes -> 2099-01-07",
        "x task 999",
    ),
}


def generate_case_image(path: Path, lines: Sequence[str]) -> Path:
    """Write a small, deterministic page image with no metadata."""
    image = Image.new("RGB", (640, 240), "white")
    draw = ImageDraw.Draw(image)
    for index, line in enumerate(lines):
        draw.text((40, 30 + index * 48), line, fill="black")
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format="PNG")
    return path


def generate_images(root: Path) -> list[Path]:
    """Create missing images for known shipped cases; never overwrite local notes."""
    created: list[Path] = []
    for case_dir in sorted(
        path for path in root.iterdir() if path.is_dir() and (path / "expected_ops.json").is_file()
    ):
        lines = SYNTHETIC_CASES.get(case_dir.name)
        if lines is None:
            continue
        path = case_dir / "image.png"
        if not path.exists():
            created.append(generate_case_image(path, lines))
    return created
