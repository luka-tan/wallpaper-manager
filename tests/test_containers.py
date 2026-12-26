"""Video container identification from file content (wallpaper_manager/containers.py)."""

import re
import shutil
import struct
from pathlib import Path

import pytest

from wallpaper_manager import containers
from wallpaper_manager.containers import ContainerError, check_video_container, identify_container

FIXTURES = Path(__file__).parent / "fixtures" / "media"


# --------------------------------------------------
# Helpers that build minimal files byte by byte
# --------------------------------------------------


def box(box_type: bytes, payload: bytes = b"") -> bytes:
    return struct.pack(">I4s", 8 + len(payload), box_type) + payload


def ftyp(major: bytes, *compatible: bytes) -> bytes:
    return box(b"ftyp", major + b"\x00\x00\x02\x00" + b"".join(compatible))


def ebml_element(element_id: bytes, payload: bytes) -> bytes:
    assert len(payload) < 127
    return element_id + bytes([0x80 | len(payload)]) + payload


def ebml_file(doctype: bytes | None, *, segment: bool = True) -> bytes:
    children = ebml_element(b"\x42\x86", b"\x01")  # EBMLVersion
    if doctype is not None:
        children += ebml_element(b"\x42\x82", doctype)
    header = b"\x1a\x45\xdf\xa3" + bytes([0x80 | len(children)]) + children
    if segment:
        header += b"\x18\x53\x80\x67" + b"\x01" + b"\x00" * 7  # empty Segment
    return header


def write(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


MOOV = box(b"moov", box(b"mvhd", b"\x00" * 100))


# --------------------------------------------------
# Real files produced by ffmpeg
# --------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("h264.mp4", "mp4"),
        ("h264.mov", "quicktime"),
        ("vp9.mkv", "matroska"),
        ("vp9.webm", "webm"),
    ],
)
def test_real_files_are_identified(name: str, expected: str) -> None:
    assert identify_container(FIXTURES / name) == expected
    assert check_video_container(FIXTURES / name) == expected


@pytest.mark.parametrize(
    ("source", "renamed", "message"),
    [
        ("h264.mov", "clip.mp4", "QuickTime (MOV), which does not match the .mp4"),
        ("h264.mp4", "clip.mov", "MP4, which does not match the .mov"),
        ("vp9.mkv", "clip.webm", "Matroska (MKV), which does not match the .webm"),
    ],
)
def test_content_must_match_extension(
    tmp_path: Path, source: str, renamed: str, message: str
) -> None:
    path = tmp_path / renamed
    shutil.copy(FIXTURES / source, path)

    with pytest.raises(ContainerError, match=re.escape(message)):
        check_video_container(path)


def test_webm_is_accepted_as_mkv(tmp_path: Path) -> None:
    # WebM is a subset of Matroska, so a WebM file is a valid .mkv.
    path = tmp_path / "clip.mkv"
    shutil.copy(FIXTURES / "vp9.webm", path)

    assert check_video_container(path) == "webm"


def test_extension_is_case_insensitive(tmp_path: Path) -> None:
    path = tmp_path / "CLIP.MP4"
    shutil.copy(FIXTURES / "h264.mp4", path)

    assert check_video_container(path) == "mp4"


def test_truncated_real_file(tmp_path: Path) -> None:
    # This file stores its movie header after the media data, like most
    # recordings; an interrupted copy loses it.
    data = (FIXTURES / "h264.mp4").read_bytes()
    path = write(tmp_path, "cut.mp4", data[: len(data) // 2])

    with pytest.raises(ContainerError, match="truncated"):
        identify_container(path)


# --------------------------------------------------
# ISO base media (MP4 / MOV)
# --------------------------------------------------


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (ftyp(b"mp42", b"isom") + MOOV, "mp4"),
        (ftyp(b"qt  ", b"qt  ") + MOOV, "quicktime"),
        # Unknown major brand, but a known compatible brand.
        (ftyp(b"abcd", b"isom") + MOOV, "mp4"),
        (ftyp(b"abcd", b"qt  ") + MOOV, "quicktime"),
        # Old QuickTime files have no ftyp box.
        (box(b"wide") + MOOV, "quicktime"),
        (MOOV, "quicktime"),
    ],
)
def test_iso_brands(tmp_path: Path, data: bytes, expected: str) -> None:
    assert identify_container(write(tmp_path, "clip", data)) == expected


@pytest.mark.parametrize(
    ("major", "message"),
    [
        (b"M4A ", "audio file"),
        (b"avif", "AVIF image"),
        (b"heic", "HEIC image"),
        (b"abcd", "unknown MP4 brand 'abcd'"),
    ],
)
def test_iso_files_that_are_not_videos(
    tmp_path: Path, major: bytes, message: str
) -> None:
    path = write(tmp_path, "clip.mp4", ftyp(major) + MOOV)

    with pytest.raises(ContainerError, match=message):
        identify_container(path)


def test_iso_file_without_movie_header(tmp_path: Path) -> None:
    path = write(tmp_path, "clip.mp4", ftyp(b"isom") + box(b"mdat", b"\x00" * 64))

    with pytest.raises(ContainerError, match="no movie header"):
        identify_container(path)


def test_iso_box_running_past_end_of_file(tmp_path: Path) -> None:
    oversized = struct.pack(">I4s", 10_000, b"mdat") + b"\x00" * 10
    path = write(tmp_path, "clip.mp4", ftyp(b"isom") + oversized)

    with pytest.raises(ContainerError, match="truncated"):
        identify_container(path)


@pytest.mark.parametrize(
    "data",
    [
        struct.pack(">I4s", 4, b"ftyp"),  # size smaller than the header
        struct.pack(">I4s", 12, b"ftyp") + b"isom",  # ftyp too short
        ftyp(b"isom") + struct.pack(">I4s", 3, b"moov"),
    ],
)
def test_iso_invalid_sizes(tmp_path: Path, data: bytes) -> None:
    with pytest.raises(ContainerError):
        identify_container(write(tmp_path, "clip.mp4", data))


def test_iso_64_bit_and_open_ended_boxes(tmp_path: Path) -> None:
    large_mdat = struct.pack(">I4sQ", 1, b"mdat", 16 + 4) + b"\x00" * 4
    to_end = struct.pack(">I4s", 0, b"moov") + b"\x00" * 8
    path = write(tmp_path, "clip.mp4", ftyp(b"isom") + large_mdat + to_end)

    assert identify_container(path) == "mp4"


def test_large_file_is_never_read_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 1 GiB file (sparse, so it takes no disk space) needs a few reads."""

    media_size = 1 << 30
    path = tmp_path / "big.mp4"
    with path.open("wb") as file:
        file.write(ftyp(b"isom"))
        file.write(struct.pack(">I4sQ", 1, b"mdat", 16 + media_size))
        file.seek(media_size, 1)  # leave a hole instead of writing data
        file.write(MOOV)

    bytes_read = 0
    real_open = Path.open

    class CountingFile:
        def __init__(self, file):
            self.file = file

        def read(self, size=-1):
            nonlocal bytes_read
            assert size >= 0, "unbounded read"
            data = self.file.read(size)
            bytes_read += len(data)
            return data

        def seek(self, *args):
            return self.file.seek(*args)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.file.close()

    monkeypatch.setattr(
        Path, "open", lambda self, *a, **k: CountingFile(real_open(self, *a, **k))
    )

    assert identify_container(path) == "mp4"
    assert bytes_read < 1024


def test_box_walk_is_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(containers, "_MAX_TOP_LEVEL_BOXES", 3)
    data = ftyp(b"isom") + box(b"free") * 5 + MOOV

    with pytest.raises(ContainerError, match="no movie header"):
        identify_container(write(tmp_path, "clip.mp4", data))


# --------------------------------------------------
# EBML (Matroska / WebM)
# --------------------------------------------------


def test_ebml_doctypes(tmp_path: Path) -> None:
    assert identify_container(write(tmp_path, "a", ebml_file(b"matroska"))) == "matroska"
    assert identify_container(write(tmp_path, "b", ebml_file(b"webm"))) == "webm"
    # Some muxers pad the string with zero bytes.
    assert identify_container(write(tmp_path, "c", ebml_file(b"webm\x00\x00"))) == "webm"


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (ebml_file(None), "no DocType"),
        (ebml_file(b"other"), "unsupported EBML document type 'other'"),
        (ebml_file(b"webm", segment=False), "no Segment"),
        (ebml_file(b"webm")[:12], "truncated"),
        # Header whose size field claims more than the bytes that follow.
        (b"\x1a\x45\xdf\xa3\x8a\x42\x82", "truncated"),
        # Child element whose size overruns the header.
        (b"\x1a\x45\xdf\xa3\x83\x42\x82\x85", "invalid EBML header"),
        # "Unknown size" is not allowed in the header.
        (b"\x1a\x45\xdf\xa3\xff", "unknown size"),
        # A zero byte is not a valid size field.
        (b"\x1a\x45\xdf\xa3\x00", "invalid EBML header"),
    ],
)
def test_ebml_invalid_files(tmp_path: Path, data: bytes, message: str) -> None:
    with pytest.raises(ContainerError, match=message):
        identify_container(write(tmp_path, "clip.mkv", data))


def test_ebml_header_size_is_limited(tmp_path: Path) -> None:
    # 2-byte size field announcing a 5000-byte header.
    data = b"\x1a\x45\xdf\xa3" + bytes([0x40 | (5000 >> 8), 5000 & 0xFF])

    with pytest.raises(ContainerError, match="invalid EBML header"):
        identify_container(write(tmp_path, "clip.mkv", data))


# --------------------------------------------------
# Not containers at all
# --------------------------------------------------


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"", "empty"),
        (b"abc", "truncated"),
        (b"Hello, this is a text file pretending to be a video.\n", "not an MP4"),
        (bytes(range(256)) * 4, "not an MP4"),
    ],
)
def test_non_container_files(tmp_path: Path, data: bytes, message: str) -> None:
    with pytest.raises(ContainerError, match=message):
        identify_container(write(tmp_path, "clip.webm", data))


def test_unreadable_file(tmp_path: Path) -> None:
    missing = tmp_path / "missing.mp4"

    with pytest.raises(ContainerError, match="cannot read the file"):
        identify_container(missing)


def test_non_video_extension_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "clip.avi"
    shutil.copy(FIXTURES / "h264.mp4", path)

    with pytest.raises(ContainerError, match="not a video extension"):
        check_video_container(path)
