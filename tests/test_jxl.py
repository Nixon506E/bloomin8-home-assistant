"""Tests for pre-decode JPEG XL dimension checks and optional plugin handling."""

from __future__ import annotations

from io import BytesIO
import struct
from unittest.mock import patch

from PIL import Image
import pytest

from custom_components.bloomin8_eink_canvas import jxl, media_input


def _append_bits_lsb(bits: list[int], value: int, count: int) -> None:
    for i in range(count):
        bits.append((value >> i) & 1)


def _pack_bits_lsb(bits: list[int]) -> bytes:
    out = bytearray()
    for idx in range(0, len(bits), 8):
        byte = 0
        for bit_pos, bit in enumerate(bits[idx : idx + 8]):
            byte |= bit << bit_pos
        out.append(byte)
    return bytes(out)


def make_jxl_codestream(width: int, height: int) -> bytes:
    """Build a minimal naked JXL codestream header with 18-bit dimensions."""
    bits: list[int] = []
    _append_bits_lsb(bits, 0, 1)  # div8 = 0
    _append_bits_lsb(bits, 2, 2)  # 18-bit height
    _append_bits_lsb(bits, height - 1, 18)
    _append_bits_lsb(bits, 0, 3)  # explicit width (ratio = 0)
    _append_bits_lsb(bits, 2, 2)  # 18-bit width
    _append_bits_lsb(bits, width - 1, 18)
    return jxl.JXL_CODESTREAM_MAGIC + _pack_bits_lsb(bits)


def wrap_in_isobmff(codestream: bytes, *, split_jxlp: bool = False) -> bytes:
    """Wrap a JXL codestream in an ISOBMFF container using jxlc or split jxlp boxes."""
    ftyp_payload = b"jxl \x00\x00\x00\x00jxl "
    ftyp = struct.pack(">I4s", 8 + len(ftyp_payload), b"ftyp") + ftyp_payload
    if not split_jxlp:
        jxlc = struct.pack(">I4s", 8 + len(codestream), b"jxlc") + codestream
        return jxl.JXL_CONTAINER_MAGIC + ftyp + jxlc

    first = struct.pack(">I", 0) + codestream[:4]
    second = struct.pack(">I", 1) + codestream[4:]
    box1 = struct.pack(">I4s", 8 + len(first), b"jxlp") + first
    box2 = struct.pack(">I4s", 8 + len(second), b"jxlp") + second
    return jxl.JXL_CONTAINER_MAGIC + ftyp + box1 + box2


def make_png_bytes(width: int = 16, height: int = 16) -> bytes:
    """Generate a small valid PNG payload for ordinary upload tests."""
    buf = BytesIO()
    Image.new("RGB", (width, height), color=(255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.parametrize("container_mode", ["raw", "jxlc", "jxlp"])
def test_oversized_jxl_rejected_before_pillow_open(container_mode: str) -> None:
    """Oversized JXL files (64 MP) must fail before Image.open is called."""
    payload = make_jxl_codestream(8000, 8000)
    if container_mode == "jxlc":
        payload = wrap_in_isobmff(payload, split_jxlp=False)
    elif container_mode == "jxlp":
        payload = wrap_in_isobmff(payload, split_jxlp=True)

    with patch("PIL.Image.open") as mock_open:
        with pytest.raises(ValueError, match="Image too large"):
            media_input.open_image(payload)
        mock_open.assert_not_called()


def test_ordinary_upload_with_plugin_installed() -> None:
    """Ordinary PNG uploads work normally when pillow-jxl-plugin is present."""
    png_data = make_png_bytes(24, 12)
    with patch.object(media_input, "pillow_jxl", object()):
        with media_input.open_image(png_data) as img:
            assert img.size == (24, 12)


def test_ordinary_and_jxl_upload_without_plugin() -> None:
    """PNG uploads still succeed and valid JXL uploads raise clearly without plugin."""
    png_data = make_png_bytes(24, 12)
    small_jxl = make_jxl_codestream(1200, 1600)

    with patch.object(media_input, "pillow_jxl", None):
        with media_input.open_image(png_data) as img:
            assert img.size == (24, 12)

        with patch("PIL.Image.open") as mock_open:
            with pytest.raises(ValueError, match="pillow-jxl-plugin"):
                media_input.open_image(small_jxl)
            mock_open.assert_not_called()


def test_real_jxl_roundtrip_when_plugin_installed() -> None:
    """Encode and reopen a real small JXL image when pillow-jxl-plugin is installed."""
    plugin = pytest.importorskip("pillow_jxl")
    buf = BytesIO()
    Image.new("RGB", (32, 24), color=(10, 20, 30)).save(buf, format="JXL")

    with patch.object(media_input, "pillow_jxl", plugin):
        with media_input.open_image(buf.getvalue()) as img:
            assert img.size == (32, 24)
