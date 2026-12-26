"""Identify video containers from their internal structure.

Nothing here decodes video, and files are never read whole: only a few
headers are read, using seeks to skip over the media data.

Two container families are supported, and each needs a closer look than its
opening bytes to tell its two members apart:

ISO base media (MP4 and QuickTime MOV)
    Both are sequences of "boxes" (4-byte size + 4-byte type). The ``ftyp``
    box lists brands: ``qt  `` means QuickTime, ``isom``/``mp42``/... mean
    MP4. Old QuickTime files have no ``ftyp`` and start directly with a
    QuickTime box. In every case the file must contain a ``moov`` box (the
    movie header); without it nothing can be played (for example an
    interrupted download whose ``moov`` was due at the end).

EBML (Matroska MKV and WebM)
    Both start with the same EBML header; its ``DocType`` element says
    ``matroska`` or ``webm``. A Segment element must follow the header.
"""

import struct
from pathlib import Path
from typing import BinaryIO, Literal

type Container = Literal["mp4", "quicktime", "matroska", "webm"]

CONTAINER_NAMES: dict[Container, str] = {
    "mp4": "MP4",
    "quicktime": "QuickTime (MOV)",
    "matroska": "Matroska (MKV)",
    "webm": "WebM",
}

# Which containers each extension may hold. WebM is a restricted profile of
# Matroska, so every WebM file is also a valid .mkv; the reverse is not true
# (Matroska allows codecs that WebM forbids). MP4 and QuickTime are sibling
# formats, so neither is accepted under the other's extension.
EXTENSION_CONTAINERS: dict[str, frozenset[Container]] = {
    ".mp4": frozenset({"mp4"}),
    ".mov": frozenset({"quicktime"}),
    ".mkv": frozenset({"matroska", "webm"}),
    ".webm": frozenset({"webm"}),
}


class ContainerError(ValueError):
    """The file is not a supported video container, or is damaged."""


# --------------------------------------------------
# ISO base media (MP4 / MOV)
# --------------------------------------------------

_QUICKTIME_BRAND = "qt  "

# Brands of ordinary MP4 video files (ISO 14496-12/14 and common variants).
_MP4_BRANDS = frozenset({
    "isom", "iso2", "iso3", "iso4", "iso5", "iso6", "iso7", "iso8", "iso9",
    "mp41", "mp42", "mp71", "avc1", "hvc1", "hev1", "av01", "dash", "cmfc",
    "M4V ", "M4VH", "M4VP", "mmp4", "MSNV", "XAVC", "f4v ", "3gp4", "3gp5",
    "3gp6", "3g2a",
})

# Major brands of ISO files that are not videos.
_NOT_VIDEO_BRANDS = {
    "M4A ": "an audio file (M4A)",
    "M4B ": "an audiobook (M4B)",
    "M4P ": "a protected audio file (M4P)",
    "F4A ": "an audio file (F4A)",
    "F4B ": "an audiobook (F4B)",
    "avif": "an AVIF image",
    "avis": "an AVIF image sequence",
    "heic": "a HEIC image",
    "heix": "a HEIC image",
    "heim": "a HEIF image",
    "heis": "a HEIF image",
    "hevc": "a HEIF image sequence",
    "hevx": "a HEIF image sequence",
    "mif1": "a HEIF image",
    "msf1": "a HEIF image sequence",
}

# Boxes an old QuickTime file (without ftyp) can start with.
_QUICKTIME_LEADING_BOXES = frozenset(
    {b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"}
)

_MAX_FTYP_SIZE = 4096
_MAX_TOP_LEVEL_BOXES = 1024


def _read_box_header(file: BinaryIO, offset: int, file_size: int):
    """Return (type, header_size, box_size) of the box at ``offset``."""

    file.seek(offset)
    header = file.read(8)

    if len(header) < 8:
        raise ContainerError("the file is truncated")

    size, box_type = struct.unpack(">I4s", header)
    header_size = 8

    if size == 1:  # 64-bit size follows the type
        extended = file.read(8)
        if len(extended) < 8:
            raise ContainerError("the file is truncated")
        (size,) = struct.unpack(">Q", extended)
        header_size = 16
    elif size == 0:  # the box runs to the end of the file
        size = file_size - offset

    if size < header_size:
        raise ContainerError("invalid box size")

    return box_type, header_size, size


def _brand_container(major: str, compatible: list[str]) -> Container:
    if major == _QUICKTIME_BRAND:
        return "quicktime"

    if major in _NOT_VIDEO_BRANDS:
        raise ContainerError(f"the file is {_NOT_VIDEO_BRANDS[major]}, not a video")

    if major in _MP4_BRANDS or _MP4_BRANDS.intersection(compatible):
        return "mp4"

    if _QUICKTIME_BRAND in compatible:
        return "quicktime"

    raise ContainerError(f"unknown MP4 brand {major.strip()!r}")


def _identify_iso(file: BinaryIO, file_size: int) -> Container:
    box_type, header_size, size = _read_box_header(file, 0, file_size)

    if box_type == b"ftyp":
        if size < 16 or size > _MAX_FTYP_SIZE or (size - 16) % 4:
            raise ContainerError("invalid ftyp box")

        file.seek(header_size)
        payload = file.read(size - header_size)

        if len(payload) < size - header_size:
            raise ContainerError("the file is truncated")

        brands = [
            payload[i:i + 4].decode("latin-1") for i in range(0, len(payload), 4)
        ]
        # brands[1] is the minor version, not a brand.
        container = _brand_container(brands[0], brands[2:])
    elif box_type in _QUICKTIME_LEADING_BOXES:
        container = "quicktime"
    else:
        raise ContainerError("not an MP4 or QuickTime file")

    # Walk the top-level boxes (headers only) looking for the movie header.
    offset = 0
    for _ in range(_MAX_TOP_LEVEL_BOXES):
        if offset >= file_size:
            break

        box_type, _, size = _read_box_header(file, offset, file_size)

        if offset + size > file_size:
            raise ContainerError("the file is truncated")

        if box_type == b"moov":
            return container

        offset += size

    raise ContainerError("no movie header (moov box); the file may be incomplete")


# --------------------------------------------------
# EBML (Matroska / WebM)
# --------------------------------------------------

_EBML_MAGIC = b"\x1a\x45\xdf\xa3"
_EBML_DOCTYPE = 0x4282
_SEGMENT_ID = 0x18538067
_MAX_EBML_HEADER_SIZE = 4096


def _read_vint(data: bytes, pos: int, *, keep_marker: bool) -> tuple[int, int]:
    """Decode an EBML variable-length integer; return (value, new_pos)."""

    if pos >= len(data):
        raise ContainerError("invalid EBML header")

    first = data[pos]
    length = 8 - first.bit_length() + 1

    if first == 0 or length > 8 or pos + length > len(data):
        raise ContainerError("invalid EBML header")

    value = first if keep_marker else first & (0xFF >> length)
    for byte in data[pos + 1:pos + length]:
        value = (value << 8) | byte

    if not keep_marker and value == (1 << (7 * length)) - 1:
        raise ContainerError("invalid EBML header (unknown size)")

    return value, pos + length


def _identify_ebml(file: BinaryIO) -> Container:
    file.seek(0)
    start = file.read(4 + 8)  # magic + longest possible size field

    if not start.startswith(_EBML_MAGIC):
        raise ContainerError("not a Matroska or WebM file")

    header_size, payload_start = _read_vint(start, 4, keep_marker=False)

    if header_size > _MAX_EBML_HEADER_SIZE:
        raise ContainerError("invalid EBML header")

    file.seek(payload_start)
    header = file.read(header_size)
    following = file.read(4)

    if len(header) < header_size:
        raise ContainerError("the file is truncated")

    doctype = None
    pos = 0
    while pos < len(header):
        element_id, pos = _read_vint(header, pos, keep_marker=True)
        size, pos = _read_vint(header, pos, keep_marker=False)

        if pos + size > len(header):
            raise ContainerError("invalid EBML header")

        if element_id == _EBML_DOCTYPE:
            doctype = header[pos:pos + size].rstrip(b"\x00").decode("ascii", "replace")

        pos += size

    if doctype is None:
        raise ContainerError("the EBML header has no DocType")

    if len(following) < 4 or int.from_bytes(following) != _SEGMENT_ID:
        raise ContainerError("no Segment after the EBML header; the file may be incomplete")

    if doctype == "matroska":
        return "matroska"

    if doctype == "webm":
        return "webm"

    raise ContainerError(f"unsupported EBML document type {doctype!r}")


# --------------------------------------------------
# Public API
# --------------------------------------------------


def identify_container(path: Path) -> Container:
    """Return the container of a video file, or raise ContainerError.

    The result comes from the file's content, never from its extension.
    """

    try:
        with path.open("rb") as file:
            file_size = path.stat().st_size

            if file_size == 0:
                raise ContainerError("the file is empty")

            if file.read(4) == _EBML_MAGIC:
                return _identify_ebml(file)

            return _identify_iso(file, file_size)
    except OSError as error:
        raise ContainerError(f"cannot read the file ({error.strerror})") from error


def check_video_container(path: Path) -> Container:
    """Identify the container and check that it matches the extension."""

    suffix = path.suffix.lower()
    allowed = EXTENSION_CONTAINERS.get(suffix)

    if allowed is None:
        raise ContainerError(f"not a video extension ({suffix})")

    container = identify_container(path)

    if container not in allowed:
        raise ContainerError(
            f"the content is {CONTAINER_NAMES[container]}, "
            f"which does not match the {suffix} extension"
        )

    return container
