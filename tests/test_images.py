from __future__ import annotations

from io import BytesIO

import pytest
from PIL import Image

from taskscribe.adapters.llm.images import (
    ImagePreprocessError,
    album_sha256,
    image_sha256,
    normalise_image,
)


def _jpeg(size: tuple[int, int], colour: str, orientation: int = 1) -> bytes:
    exif = Image.Exif()
    exif[274] = orientation
    buffer = BytesIO()
    Image.new("RGB", size, colour).save(buffer, format="JPEG", exif=exif)
    return buffer.getvalue()


def test_normalise_applies_exif_orientation_and_strips_metadata():
    data, media_type = normalise_image(_jpeg((40, 20), "red", orientation=6))
    assert media_type == "image/jpeg"
    with Image.open(BytesIO(data)) as image:
        assert image.size == (20, 40)
        assert image.format == "JPEG"
        assert not image.getexif()
        assert "gps" not in image.info


def test_normalise_downscales_long_edge():
    data, _ = normalise_image(_jpeg((2000, 800), "white"))
    with Image.open(BytesIO(data)) as image:
        assert max(image.size) == 1568
        assert image.size[0] > image.size[1]


def test_invalid_bytes_are_rejected():
    with pytest.raises(ImagePreprocessError, match="could not process image"):
        normalise_image(b"not an image")


def test_hashes_are_stable_and_order_independent():
    assert image_sha256(b"same") == image_sha256(b"same")
    assert image_sha256(b"same") != image_sha256(b"other")
    assert album_sha256([b"a", b"b"]) == album_sha256([b"b", b"a"])
    assert album_sha256([b"a", b"b"]) != album_sha256([b"a", b"c"])
