# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Artwork normalization: optional 1:1 crop, at most 1500 px, JPEG q90, metadata stripped."""

from __future__ import annotations

import hashlib
import io
import math
import struct
import warnings
from dataclasses import dataclass

from PIL import Image, ImageOps

MAX_EDGE = 1500
JPEG_QUALITY = 90
#: Refuse to decode anything bigger: a few KB of PNG or lossless WebP can declare
#: 10000x10000 pixels, and decoding needs several bytes per pixel, more than once.
#: 16 MP is 4000x4000 or 5333x3000, well above any real cover or thumbnail.
MAX_PIXELS = 16_000_000
#: Transparent areas are flattened onto this colour, not onto black.
BACKGROUND = (255, 255, 255)
#: The only decoders Pillow may run: what thumbnails (``--convert-thumbnails jpg``,
#: else YouTube's own JPEG/WebP) and uploaded covers come as. Nothing exotic, and
#: never EPS, which hands the data to Ghostscript.
FORMATS = ("JPEG", "PNG", "WEBP", "GIF")
#: What Pillow raises on corrupt input besides OSError/ValueError (e.g.
#: ``SyntaxError: broken PNG file``, truncated headers, bad tables).
_DECODE_ERRORS = (
    OSError,
    ValueError,
    SyntaxError,
    EOFError,
    struct.error,
    IndexError,
    KeyError,
    TypeError,
    ZeroDivisionError,
    Image.DecompressionBombError,
)


class ArtworkError(ValueError):
    """The image can't be used as artwork."""


@dataclass(frozen=True)
class ArtworkPolicy:
    square_crop: bool = True
    #: Horizontal focus for the crop, 0.0 (left) .. 1.0 (right).
    focus_x: float = 0.5
    max_edge: int = MAX_EDGE

    def __post_init__(self) -> None:
        if not (math.isfinite(self.focus_x) and 0.0 <= self.focus_x <= 1.0):
            raise ArtworkError(f"focus_x must be between 0 and 1, got {self.focus_x!r}")
        if self.max_edge < 1:
            raise ArtworkError(f"max_edge must be positive, got {self.max_edge!r}")


@dataclass(frozen=True)
class NormalizedArtwork:
    data: bytes
    width: int
    height: int
    content_hash: str


def _release(old: Image.Image, new: Image.Image) -> Image.Image:
    """Return ``new``; free ``old``'s pixels now rather than when it is collected."""
    if new is not old:
        old.close()
    return new


def _working_copy(image: Image.Image) -> Image.Image:
    """A new L, RGB or RGBA image that resamples well (never NEAREST, as P and 1 would)."""
    if image.mode in ("I;16", "I;16B", "I;16L", "I;16N"):
        return image.point(lambda v: v / 256).convert("L")  # pyright: ignore[reportOperatorIssue]
    if image.mode in ("I", "F"):
        return ImageOps.autocontrast(image.convert("F").convert("L"))
    if image.mode == "P":
        return image.convert("RGBA" if "transparency" in image.info else "RGB")
    if image.mode in ("LA", "La", "PA", "RGBa", "RGBA"):
        return image.convert("RGBA")
    if image.mode in ("1", "L"):
        return image.convert("L")
    return image.convert("RGB")


def _flatten(image: Image.Image) -> Image.Image:
    """RGB, with transparent areas flattened onto :data:`BACKGROUND`, never black."""
    if image.mode == "RGBA":
        flat = Image.new("RGB", image.size, BACKGROUND)
        flat.paste(image, mask=image)  # an RGBA mask uses its alpha band, without a copy
        return flat
    return image.convert("RGB")


def _decode_and_fit(source: bytes, policy: ArtworkPolicy) -> Image.Image:
    """Decode ``source`` and orient, crop, downscale and flatten it to RGB.

    Memory matters here (a few KB of WebP or PNG can decode to tens of MB), so
    every step frees the previous image as soon as it has made the next one, the
    expensive steps (resampling, flattening) run on the cropped image, and the
    decoded file object is dropped after the first copy, together with any
    buffers its decoder holds.
    """
    with warnings.catch_warnings():
        # Pillow's own bomb warning fires at ~89 MP; MAX_PIXELS below is stricter.
        warnings.simplefilter("ignore", Image.DecompressionBombWarning)
        opened = Image.open(io.BytesIO(source), formats=FORMATS)
    image: Image.Image = opened
    try:
        width, height = opened.size
        if width * height > MAX_PIXELS:
            raise ArtworkError(f"image too large: {width}x{height} pixels")
        # JPEG can decode at a reduced scale directly: far less memory for huge covers.
        opened.draft("RGB", (policy.max_edge, policy.max_edge))
        ImageOps.exif_transpose(opened, in_place=True)  # loads; transposes only if tagged
        if policy.square_crop and image.width != image.height:
            side = min(image.width, image.height)
            left = round((image.width - side) * policy.focus_x)
            top = (image.height - side) // 2
            image = _release(image, image.crop((left, top, left + side, top + side)))
        image = _release(image, _working_copy(image))
        del opened  # the decoder's own buffers go with the file object
        if max(image.size) > policy.max_edge:
            image.thumbnail((policy.max_edge, policy.max_edge), Image.Resampling.LANCZOS)
        return _release(image, _flatten(image))
    except BaseException:
        image.close()
        raise


def normalize_artwork(source: bytes, policy: ArtworkPolicy | None = None) -> NormalizedArtwork:
    """Decode, orient, crop, downscale, flatten and re-encode ``source``.

    Colour is taken as-is (an embedded ICC profile is dropped, not converted).
    Only :data:`FORMATS` are decoded, and nothing over :data:`MAX_PIXELS`.
    Raises :class:`ArtworkError` for other formats and for undecodable or
    oversized images.
    """
    policy = policy or ArtworkPolicy()
    try:
        image = _decode_and_fit(source, policy)
    except ArtworkError:
        raise
    except _DECODE_ERRORS as exc:
        raise ArtworkError(f"cannot decode image: {exc}") from exc
    with image:
        out = io.BytesIO()
        image.info.clear()  # never carry EXIF/ICC/XMP from the source into the output
        image.save(out, format="JPEG", quality=JPEG_QUALITY, optimize=True)
        width, height = image.size
    data = out.getvalue()
    return NormalizedArtwork(
        data=data,
        width=width,
        height=height,
        content_hash="sha256:" + hashlib.sha256(data).hexdigest(),
    )
