"""Image preprocessing: orientation, metadata removal, downscale, JPEG, hash."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from io import BytesIO
from logging import getLogger

from PIL import Image, ImageOps

logger = getLogger(__name__)

MAX_LONG_EDGE = 1568
JPEG_QUALITY = 88


class ImagePreprocessError(ValueError):
    pass


def normalise_image(raw: bytes, max_edge: int = MAX_LONG_EDGE) -> tuple[bytes, str]:
    """Return clean JPEG bytes and their media type. All metadata is discarded.

    ``max_edge`` (IMAGE_MAX_EDGE) trades cost and speed against legibility; downscaling hurts
    handwriting, so a large reduction is logged at DEBUG rather than hidden.
    """
    try:
        with Image.open(BytesIO(raw)) as opened:
            image = ImageOps.exif_transpose(opened).convert("RGB")
            original_edge = max(image.size)
            image.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
            if original_edge > 2 * max(image.size):
                logger.debug(
                    "image downscaled from %dpx to %dpx long edge", original_edge, max(image.size)
                )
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
