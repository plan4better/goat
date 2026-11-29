"""An attached image, checked and normalized once when it is attached, in the
sandbox (``documents.sandbox_worker``); what is stored is the normalized
image, never the upload.

The rules follow the DeepSeek Harness (dsh-attachment-local), which follows
what the model providers take: an upload of at most 64 million pixels and
65,535 pixels a side is decoded in full (a broken file is refused, not
half-read); its camera orientation applied; its metadata dropped, EXIF with a
phone's GPS position among it, and its colour profile; and it is scaled to at
most 2048 x 2048 pixels in all (8192 on the long side) and encoded as JPEG
under 4 MiB, the quality stepping down from 85 to 60 until it fits. A
transparent background becomes white: the image is read for its text and
content, and JPEG has no transparency. Animations keep their first frame, as
the providers do.

Memory is what limits the child (``sandbox.MEMORY_MB``), and Pillow holds
four bytes a pixel, 256 MB for the largest image taken. So the image is made
small first and everything else is done to the small one: a JPEG is decoded
at a half, quarter or eighth of its size where that is still enough, and any
image is scaled before it is turned, converted to sRGB and put on white.
"""

import io
import math
import warnings
from dataclasses import dataclass

from PIL import Image, ImageCms, UnidentifiedImageError

from assistant.documents.errors import ImageTooLarge, ImageUnreadable

MAX_PIXELS = 64_000_000
MAX_SIDE = 65_535
NORMALIZED_PIXELS = 2048 * 2048
NORMALIZED_SIDE = 8192
NORMALIZED_BYTES = 4 * 1024 * 1024
QUALITIES = (85, 75, 60)
FORMATS = ("PNG", "JPEG", "WEBP", "GIF")
#: EXIF's orientation tag, and what brings each of its values upright.
_ORIENTATION = 0x0112
_UPRIGHT = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}
#: Modes Pillow scales with a proper filter; the others (a palette, 1 bit)
#: it would scale by dropping pixels, so they are converted first.
_SCALED = ("L", "LA", "RGB", "RGBA", "CMYK")

Image.MAX_IMAGE_PIXELS = MAX_PIXELS
# Every decoder loaded now, while the sandbox still lets it read its files.
Image.init()


@dataclass(frozen=True)
class NormalizedImage:
    data: bytes
    width: int
    height: int


def _srgb(image: Image.Image, profile: bytes | None) -> Image.Image:
    """Colours converted from the upload's embedded profile to sRGB."""
    if not profile or image.mode not in ("RGB", "RGBA", "CMYK", "L"):
        return image
    try:
        source = ImageCms.ImageCmsProfile(io.BytesIO(profile))
        mode = "RGBA" if image.mode == "RGBA" else "RGB"
        converted = ImageCms.profileToProfile(
            image, source, ImageCms.createProfile("sRGB"), outputMode=mode
        )
        return converted if converted is not None else image
    except (ImageCms.PyCMSError, OSError, ValueError):
        return image


def _opaque(image: Image.Image) -> Image.Image:
    """RGB or greyscale, a transparent background white."""
    if image.mode in ("RGBA", "LA"):
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, "white")
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    if image.mode in ("L", "RGB"):
        return image
    return image.convert("RGB")


def _normalized_size(width: int, height: int) -> tuple[int, int]:
    scale = min(
        1.0,
        math.sqrt(NORMALIZED_PIXELS / (width * height)),
        NORMALIZED_SIDE / max(width, height),
    )
    if scale >= 1.0:
        return width, height
    return max(1, round(width * scale)), max(1, round(height * scale))


def _too_large(width: int, height: int) -> str:
    return (
        f"The image is too large ({width} x {height} pixels): at most "
        f"{MAX_PIXELS // 1_000_000} million pixels and {MAX_SIDE} a side."
    )


def _small(opened: Image.Image) -> tuple[Image.Image, int, bytes | None]:
    """The upload decoded and scaled to its normalized size, a copy of its
    own, with its EXIF orientation and its colour profile. Raises
    ``ImageTooLarge`` for one over the limits, before it is decoded."""
    width, height = opened.size
    if max(width, height) > MAX_SIDE or width * height > MAX_PIXELS:
        raise ImageTooLarge(_too_large(width, height))
    size = _normalized_size(width, height)
    if opened.format == "JPEG":
        # Decoded at the smallest of 1/2, 1/4, 1/8 that is still this large.
        opened.draft(None, size)
    opened.seek(0)
    opened.load()
    # Read after the pixels: a PNG's EXIF may follow them in the file.
    orientation = opened.getexif().get(_ORIENTATION, 1)
    profile = opened.info.get("icc_profile")
    image = opened
    if image.mode not in _SCALED:
        transparent = image.mode == "PA" or "transparency" in image.info
        image = image.convert("RGBA" if transparent else "RGB")
    if image.size != size:
        image = image.resize(size, Image.Resampling.LANCZOS, reducing_gap=2.0)
    elif image is opened:
        image = image.copy()
    return image, orientation, profile if isinstance(profile, bytes) else None


def normalize(data: bytes) -> NormalizedImage:
    """The image as stored. Raises ``ImageUnreadable``, as ``ImageTooLarge``
    for one over the limits."""
    with warnings.catch_warnings():
        # Pillow warns over MAX_PIXELS and refuses over twice that: both are
        # refused here, at opening, when only the image's header was read.
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            with Image.open(io.BytesIO(data), formats=FORMATS) as opened:
                image, orientation, profile = _small(opened)
        except ImageUnreadable:
            raise
        except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise ImageTooLarge(
                f"The image is too large: at most {MAX_PIXELS // 1_000_000} million pixels."
            ) from exc
        except (
            UnidentifiedImageError,
            OSError,
            SyntaxError,
            ValueError,
        ) as exc:
            raise ImageUnreadable(f"The image cannot be read: {exc}") from exc
    upright = _UPRIGHT.get(orientation)
    if upright is not None:
        image = image.transpose(upright)
    image = _opaque(_srgb(image, profile))
    encoded = b""
    for quality in QUALITIES:
        buffer = io.BytesIO()
        # Saved without exif, icc_profile or comments: no metadata is kept.
        image.save(buffer, "JPEG", quality=quality, optimize=True)
        encoded = buffer.getvalue()
        if len(encoded) <= NORMALIZED_BYTES:
            break
    return NormalizedImage(encoded, image.width, image.height)
