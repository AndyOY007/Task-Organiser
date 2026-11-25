"""Image preprocessing: orientation, metadata removal, downscale, JPEG, hash."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from io import BytesIO

from PIL import Image, ImageOps

MAX_LONG_EDGE = 1568
JPEG_QUALITY = 88


class ImagePreprocessError(ValueError):
    pass


def normalise_image(raw: bytes) -> tuple[bytes, str]:
    """Return clean JPEG bytes and their media type. All metadata is discarded."""
    try:
        with Image.open(BytesIO(raw)) as opened:
            image = ImageOps.exif_transpose(opened).convert("RGB")
            image.thumbnail((MAX_LONG_EDGE, MAX_LONG_EDGE), Image.Resampling.LANCZOS)
            output = BytesIO()
            image.save(output, format="JPEG", quality=JPEG_QUALITY, optimize=True)
            return output.getvalue(), "image/jpeg"
    except Exception as exc:  # Pillow raises several unrelated exception types
        raise ImagePreprocessError(f"could not process image: {exc}") from exc


def image_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def album_sha256(images: Sequence[bytes]) -> str:
    """One hash per album upload, independent of image order."""
    digest = hashlib.sha256()
    for image in sorted(images):
        digest.update(len(image).to_bytes(8, "big"))
        digest.update(image)
    return digest.hexdigest()
