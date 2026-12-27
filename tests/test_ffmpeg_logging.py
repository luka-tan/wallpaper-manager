"""FFmpeg log level (wallpaper_manager/ffmpeg_logging.py).

The level is process-wide: every test restores it.
"""

import logging
from pathlib import Path

import pytest
from PySide6.QtMultimedia import QMediaPlayer

from wallpaper_manager import ffmpeg_logging
from wallpaper_manager.ffmpeg_logging import LEVELS, configure_ffmpeg_logging, current_level


@pytest.fixture
def fresh(qapp, monkeypatch: pytest.MonkeyPatch):
    """FFmpeg loaded, configuration not applied yet; level restored after."""

    player = QMediaPlayer()  # loads Qt's FFmpeg
    library = ffmpeg_logging.loaded_libavutil()
    assert library is not None
    before = library.av_log_get_level()
    monkeypatch.setattr(ffmpeg_logging, "_configured", False)
    monkeypatch.delenv(ffmpeg_logging.ENVIRONMENT_VARIABLE, raising=False)
    monkeypatch.delenv("QT_FFMPEG_DEBUG", raising=False)
    yield
    library.av_log_set_level(before)
    player.deleteLater()


def test_default_keeps_errors_only(fresh, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="wallpaper_manager.ffmpeg_logging"):
        assert configure_ffmpeg_logging() == "error"

    assert current_level() == LEVELS["error"] == 16
    assert "FFmpeg log level set to 'error'" in caplog.text


def test_applied_once(fresh) -> None:
    configure_ffmpeg_logging()
    ffmpeg_logging.loaded_libavutil().av_log_set_level(LEVELS["debug"])

    assert configure_ffmpeg_logging() is None
    assert current_level() == LEVELS["debug"]


def test_environment_variable_selects_the_level(
    fresh, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ffmpeg_logging.ENVIRONMENT_VARIABLE, " Info ")

    assert configure_ffmpeg_logging() == "info"
    assert current_level() == 32


def test_invalid_value_falls_back_with_a_warning(
    fresh, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(ffmpeg_logging.ENVIRONMENT_VARIABLE, "loud")

    with caplog.at_level(logging.WARNING, logger="wallpaper_manager.ffmpeg_logging"):
        assert configure_ffmpeg_logging() == "error"

    assert "Ignoring WALLPAPER_MANAGER_FFMPEG_LOG='loud'" in caplog.text


def test_qt_debug_switch_disables_the_change(
    fresh, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = current_level()
    monkeypatch.setenv("QT_FFMPEG_DEBUG", "1")

    assert configure_ffmpeg_logging() is None
    assert current_level() == before


def test_missing_library_changes_nothing_and_retries_later(
    fresh, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "libavutil.so.99").write_bytes(b"not a library")
    monkeypatch.setattr(ffmpeg_logging, "_qt_library_dir", lambda: tmp_path)

    assert ffmpeg_logging.loaded_libavutil() is None
    assert configure_ffmpeg_logging() is None
    assert ffmpeg_logging._configured is False


def test_players_apply_the_configuration(fresh) -> None:
    from wallpaper_manager.media import VideoThumbnailer

    thumbnailer = VideoThumbnailer(save=lambda image, video: video)

    assert current_level() == LEVELS["error"]
    thumbnailer.deleteLater()
