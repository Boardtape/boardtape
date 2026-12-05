# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

import io

import pytest
from PIL import Image

from boardtape.renditions.artwork import (
    MAX_PIXELS,
    ArtworkError,
    ArtworkPolicy,
    normalize_artwork,
)


def _jpeg(width: int, height: int, *, exif: bool = False) -> bytes:
    image = Image.new("RGB", (width, height), (200, 30, 30))
    for x in range(width // 2):
        image.putpixel((x, height // 2), (0, 0, 255))
    out = io.BytesIO()
    kwargs = {}
    if exif:
        ex = Image.Exif()
        ex[0x010F] = "SyntheticCam"  # Make
        kwargs["exif"] = ex.tobytes()
    image.save(out, format="JPEG", **kwargs)
    return out.getvalue()


def test_crops_16x9_to_square_and_caps_size():
    art = normalize_artwork(_jpeg(3200, 1800))
    assert (art.width, art.height) == (1500, 1500)
    assert art.content_hash.startswith("sha256:")


def test_no_crop_keeps_aspect():
    art = normalize_artwork(_jpeg(1600, 900), ArtworkPolicy(square_crop=False))
    assert (art.width, art.height) == (1500, 844)


def test_small_square_untouched_in_size():
    art = normalize_artwork(_jpeg(400, 400))
    assert (art.width, art.height) == (400, 400)


def test_metadata_stripped_and_deterministic():
    source = _jpeg(640, 360, exif=True)
    first = normalize_artwork(source)
    assert first == normalize_artwork(source)
    with Image.open(io.BytesIO(first.data)) as out:
        assert not out.getexif()
        assert "icc_profile" not in out.info


def _png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def test_icc_profile_from_the_source_is_not_carried_over():
    from PIL import ImageCms

    srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    out = io.BytesIO()
    Image.new("RGB", (64, 64), (10, 20, 30)).save(out, format="JPEG", icc_profile=srgb)
    with Image.open(io.BytesIO(out.getvalue())) as source:
        assert source.info.get("icc_profile")  # the fixture really has one
    art = normalize_artwork(out.getvalue())
    with Image.open(io.BytesIO(art.data)) as result:
        assert "icc_profile" not in result.info


def test_exif_orientation_is_applied():
    ex = Image.Exif()
    ex[0x0112] = 6  # rotate 90° CW on display
    out = io.BytesIO()
    Image.new("RGB", (200, 100), (0, 0, 0)).save(out, format="JPEG", exif=ex.tobytes())
    art = normalize_artwork(out.getvalue(), ArtworkPolicy(square_crop=False))
    assert (art.width, art.height) == (100, 200)


@pytest.mark.parametrize("mode", ["RGBA", "LA"])
def test_transparency_is_flattened_onto_white_not_black(mode):
    image = Image.new("RGBA", (32, 32), (0, 0, 0, 0)).convert(mode)
    art = normalize_artwork(_png(image))
    with Image.open(io.BytesIO(art.data)) as result:
        r, g, b = result.convert("RGB").getpixel((16, 16))  # type: ignore[misc]
        assert min(r, g, b) > 240


def test_palette_transparency_is_flattened_onto_white():
    image = Image.new("P", (32, 32), 0)
    image.putpalette([0, 0, 0] * 256)
    image.info["transparency"] = 0
    art = normalize_artwork(_png(image))
    with Image.open(io.BytesIO(art.data)) as result:
        assert min(result.convert("RGB").getpixel((0, 0))) > 240  # type: ignore[arg-type]


def test_sixteen_bit_grey_keeps_its_tone():
    image = Image.new("I;16", (16, 16), 32768)
    art = normalize_artwork(_png(image))
    with Image.open(io.BytesIO(art.data)) as result:
        value = result.convert("L").getpixel((8, 8))
        assert 100 < value < 160  # type: ignore[operator]


def test_oversized_and_undecodable_images_are_refused():
    huge = Image.new("1", (10_000, 10_000))
    with pytest.raises(ArtworkError, match="too large"):
        normalize_artwork(_png(huge))
    with pytest.raises(ArtworkError, match="cannot decode"):
        normalize_artwork(b"not an image")


@pytest.mark.parametrize("kwargs", [{"focus_x": float("nan")}, {"focus_x": 1.5}, {"max_edge": 0}])
def test_policy_is_validated(kwargs):
    with pytest.raises(ArtworkError):
        ArtworkPolicy(**kwargs)


#: The reviewer's fuzz find: a 40x30 PNG with a corrupt IDAT length (36) and a
#: flipped byte in the compressed data (85). Pillow raised "SyntaxError: broken
#: PNG file", which escaped as a non-ArtworkError.
BROKEN_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00(\x00\x00\x00\x1e\x08\x02\x00\x00\x00"
    b"\xd1\xbf\xcb\x8a\x00\x00\x00\x16IDATx\x9c\xed\xd01\x11\x00 \x14\xc3\xd0OGD\xe0_\n\xb2X"
    b'\xa9\x81ti\x0c\xbc\xbb\xac}\xcf$RD\x9d\xc2`"\xb1\xbf\xc2X\xe2(\xaf0t8\xca+\x8c%\x8e\xf2'
    b"\nc\x89\xa3\xbc\xc2X\xe2(\xaf0Vl\xf5\x03\x01\x9f\x01,9\xa00\x92\x00\x00\x00\x00IEND"
    b"\xaeB`\x82"
)


def test_corrupt_png_raising_syntax_error_is_an_artwork_error():
    assert len(BROKEN_PNG) == 128
    with pytest.raises(ArtworkError, match="cannot decode"):
        normalize_artwork(BROKEN_PNG)


@pytest.mark.parametrize("error", [SyntaxError, EOFError, IndexError, TypeError, KeyError])
def test_other_pillow_decode_errors_are_artwork_errors(monkeypatch, error):
    def broken_open(*_args, **_kwargs):
        raise error("synthetic decoder failure")

    monkeypatch.setattr(Image, "open", broken_open)
    with pytest.raises(ArtworkError, match="cannot decode"):
        normalize_artwork(_jpeg(8, 8))


def test_eps_is_never_handed_to_ghostscript(monkeypatch):
    from PIL import EpsImagePlugin

    def no_ghostscript(*_args, **_kwargs):
        raise AssertionError("EPS decoder ran")

    monkeypatch.setattr(EpsImagePlugin, "Ghostscript", no_ghostscript)
    monkeypatch.setattr(EpsImagePlugin.EpsImageFile, "_open", no_ghostscript)
    eps = b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\nshowpage\n%%EOF\n"
    with pytest.raises(ArtworkError, match="cannot decode"):
        normalize_artwork(eps)


@pytest.mark.parametrize("fmt", ["BMP", "TIFF", "ICO", "PPM"])
def test_only_web_image_formats_are_decoded(fmt):
    out = io.BytesIO()
    Image.new("RGB", (16, 16), (1, 2, 3)).save(out, format=fmt)
    with pytest.raises(ArtworkError, match="cannot decode"):
        normalize_artwork(out.getvalue())


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP", "GIF"])
def test_web_image_formats_are_decoded(fmt):
    out = io.BytesIO()
    Image.new("RGB", (16, 16), (1, 2, 3)).save(out, format=fmt)
    assert normalize_artwork(out.getvalue()).width == 16


# ---- the pixel limit ------------------------------------------------------------------


def _bilevel_png(width: int, height: int) -> bytes:
    """A solid 1-bit PNG: a few KB on disk whatever its pixel count."""
    return _png(Image.new("1", (width, height), 1))


def test_the_pixel_limit_is_16_megapixels():
    assert MAX_PIXELS == 16_000_000


@pytest.mark.parametrize("size", [(16_000_000, 1), (4000, 4000)])
def test_an_image_exactly_at_the_pixel_limit_is_accepted(size):
    art = normalize_artwork(_bilevel_png(*size))
    assert max(art.width, art.height) <= 1500


@pytest.mark.parametrize("size", [(16_000_001, 1), (4001, 4000), (7071, 7071)])
def test_an_image_over_the_pixel_limit_is_refused(size):
    with pytest.raises(ArtworkError, match=f"too large: {size[0]}x{size[1]} pixels"):
        normalize_artwork(_bilevel_png(*size))


def test_a_huge_lossless_webp_is_refused_before_decoding(monkeypatch):
    """A few KB of WebP declaring 4001x4000 pixels never reaches the decoder."""
    out = io.BytesIO()
    Image.new("RGBA", (4001, 4000), (1, 2, 3, 4)).save(out, format="WEBP", lossless=True)
    assert len(out.getvalue()) < 10_000
    from PIL import WebPImagePlugin

    monkeypatch.setattr(WebPImagePlugin.WebPImageFile, "load", _never_loaded)
    with pytest.raises(ArtworkError, match="too large"):
        normalize_artwork(out.getvalue())


def _never_loaded(*_args, **_kwargs):
    raise AssertionError("an oversized image was decoded")


# ---- order of operations --------------------------------------------------------------


def test_the_crop_is_taken_after_the_exif_rotation():
    """A 200x100 image shown rotated (100x200): the crop is taken from what is shown."""
    image = Image.new("RGB", (200, 100), (0, 0, 255))
    image.paste((255, 0, 0), (150, 0, 200, 100))  # the right quarter is red
    ex = Image.Exif()
    ex[0x0112] = 6  # rotate 90° CW on display: the red quarter ends up at the bottom
    out = io.BytesIO()
    image.save(out, format="PNG", exif=ex.tobytes())
    art = normalize_artwork(out.getvalue(), ArtworkPolicy(focus_x=1.0))
    assert (art.width, art.height) == (100, 100)
    with Image.open(io.BytesIO(art.data)) as result:
        rgb = result.convert("RGB")
        for xy in [(2, 2), (97, 2), (2, 97), (97, 97), (50, 50)]:
            r, _g, b = rgb.getpixel(xy)  # type: ignore[misc]
            assert b > 200 and r < 60, (xy, rgb.getpixel(xy))


def test_large_transparent_images_are_flattened_after_downscaling():
    image = Image.new("RGBA", (3000, 3000), (0, 0, 0, 0))
    image.paste((0, 0, 0, 255), (0, 0, 1500, 3000))  # the left half is opaque black
    art = normalize_artwork(_png(image))
    assert (art.width, art.height) == (1500, 1500)
    with Image.open(io.BytesIO(art.data)) as result:
        rgb = result.convert("RGB")
        assert max(rgb.getpixel((100, 750))) < 20  # type: ignore[arg-type]
        assert min(rgb.getpixel((1400, 750))) > 235  # type: ignore[arg-type]


@pytest.mark.parametrize("mode", ["P", "1", "L", "LA", "I;16", "CMYK", "RGBA"])
def test_every_mode_comes_out_as_a_cropped_rgb_jpeg(mode):
    image = Image.new("RGB", (2000, 1000), (90, 120, 150)).convert(mode)
    out = io.BytesIO()
    image.save(out, format="JPEG" if mode == "CMYK" else "PNG")
    art = normalize_artwork(out.getvalue())
    assert (art.width, art.height) == (1000, 1000)
    with Image.open(io.BytesIO(art.data)) as result:
        assert result.format == "JPEG" and result.mode == "RGB"
