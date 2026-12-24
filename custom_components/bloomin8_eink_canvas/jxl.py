"""Safe JPEG XL pre-decode dimension check and image loader."""

from __future__ import annotations

from io import BytesIO
import struct
from typing import BinaryIO

from PIL import Image, UnidentifiedImageError

try:
    import pillow_jxl  # noqa: F401 - registers JXL plugin with Pillow when installed
except ImportError:
    pillow_jxl = None

MAX_IMAGE_PIXELS = 50_000_000
JXL_CODESTREAM_MAGIC = b"\xff\x0a"
JXL_CONTAINER_MAGIC = b"\x00\x00\x00\x0cJXL \x0d\x0a\x87\x0a"

_NON_DIV8_BITS = (9, 13, 18, 30)
_ASPECT_RATIOS: dict[int, tuple[int, int]] = {
    1: (1, 1),
    2: (12, 10),
    3: (4, 3),
    4: (3, 2),
    5: (16, 9),
    6: (5, 4),
    7: (2, 1),
}


def is_jxl(data: bytes) -> bool:
    """Return True if bytes begin with a JPEG XL codestream or container signature."""
    return data.startswith(JXL_CODESTREAM_MAGIC) or data.startswith(
        JXL_CONTAINER_MAGIC
    )


def _read_bits_lsb(data: bytes, bit_offset: int, count: int) -> tuple[int, int]:
    """Read `count` LSB-first bits from `data` starting at `bit_offset`."""
    value = 0
    for i in range(count):
        byte_idx = (bit_offset + i) // 8
        bit_idx = (bit_offset + i) % 8
        if byte_idx >= len(data):
            raise ValueError("Truncated JPEG XL header")
        if (data[byte_idx] >> bit_idx) & 1:
            value |= 1 << i
    return value, bit_offset + count


def _extract_codestream_prefix(stream: BinaryIO, max_bytes: int = 32) -> bytes | None:
    """Read the leading codestream bytes from a raw or ISOBMFF-wrapped JXL stream."""
    head = stream.read(12)
    if head.startswith(JXL_CODESTREAM_MAGIC):
        return head + stream.read(max(0, max_bytes - len(head)))
    if head != JXL_CONTAINER_MAGIC:
        return None

    chunks = bytearray()
    while len(chunks) < max_bytes:
        box_hdr = stream.read(8)
        if len(box_hdr) < 8:
            break
        box_size, box_type = struct.unpack(">I4s", box_hdr)
        hdr_len = 8

        if box_size == 1:
            ext = stream.read(8)
            if len(ext) < 8:
                break
            box_size = struct.unpack(">Q", ext)[0]
            hdr_len = 16
        elif box_size == 0:
            box_size = -1  # Box extends to EOF

        payload_len = -1 if box_size == -1 else box_size - hdr_len
        if payload_len == 0:
            continue
        if payload_len < -1:
            raise ValueError("Invalid JPEG XL container box size")

        if box_type == b"jxlc":
            want = max_bytes - len(chunks)
            if payload_len != -1:
                want = min(want, payload_len)
            chunks.extend(stream.read(want))
            break

        if box_type == b"jxlp":
            if payload_len != -1 and payload_len <= 4:
                break
            if len(stream.read(4)) < 4:
                break
            remaining = -1 if payload_len == -1 else payload_len - 4
            want = max_bytes - len(chunks)
            if remaining != -1:
                want = min(want, remaining)
            chunks.extend(stream.read(want))
            if remaining != -1 and remaining > want:
                stream.seek(remaining - want, 1)
            continue

        if payload_len == -1:
            break
        stream.seek(payload_len, 1)

    return bytes(chunks) if chunks.startswith(JXL_CODESTREAM_MAGIC) else None


def get_jxl_dimensions(stream: BinaryIO) -> tuple[int, int]:
    """Parse (width, height) from a JPEG XL SizeHeader without decoding pixels."""
    start = stream.tell()
    try:
        prefix = _extract_codestream_prefix(stream)
    finally:
        stream.seek(start)

    if not prefix or not prefix.startswith(JXL_CODESTREAM_MAGIC):
        raise ValueError("Invalid JPEG XL codestream")

    body = prefix[2:]
    div8, pos = _read_bits_lsb(body, 0, 1)
    if div8:
        raw_h, pos = _read_bits_lsb(body, pos, 5)
        height = (raw_h + 1) * 8
    else:
        selector, pos = _read_bits_lsb(body, pos, 2)
        raw_h, pos = _read_bits_lsb(body, pos, _NON_DIV8_BITS[selector])
        height = raw_h + 1

    ratio, pos = _read_bits_lsb(body, pos, 3)
    if ratio == 0:
        if div8:
            raw_w, pos = _read_bits_lsb(body, pos, 5)
            width = (raw_w + 1) * 8
        else:
            selector, pos = _read_bits_lsb(body, pos, 2)
            raw_w, pos = _read_bits_lsb(body, pos, _NON_DIV8_BITS[selector])
            width = raw_w + 1
    else:
        num, den = _ASPECT_RATIOS[ratio]
        width = (height * num) // den

    return width, height


def open_image_safely(data: bytes, max_pixels: int = MAX_IMAGE_PIXELS) -> Image.Image:
    """Open uploaded image bytes after enforcing `max_pixels` before JXL decoding."""
    stream = BytesIO(data)
    if is_jxl(data):
        width, height = get_jxl_dimensions(stream)
        if width * height > max_pixels:
            raise ValueError(
                f"Image dimensions {width}x{height} exceed the {max_pixels} pixel limit"
            )
        if pillow_jxl is None:
            raise ValueError("JPEG XL support requires pillow-jxl-plugin")

    try:
        img = Image.open(stream)
    except UnidentifiedImageError as err:
        raise ValueError("Unsupported or corrupted image format") from err

    if img.width * img.height > max_pixels:
        img.close()
        raise ValueError(
            f"Image dimensions {img.width}x{img.height} exceed the {max_pixels} pixel limit"
        )
    return img
