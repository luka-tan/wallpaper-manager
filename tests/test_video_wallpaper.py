"""Video wallpapers with mpvpaper (Phase 5b), and their Matugen theme.

No real program runs. subprocess.run is replaced by a fake that, when asked
to start mpvpaper, starts a FakeMpv instead (tests/fake_mpv.py): a thread
answering mpv's JSON IPC protocol on a real Unix socket, listed in a fake
/proc directory (all in conftest's throwaway directory). Signals go to the
fakes, never to real processes.
"""

import io
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from wallpaper_manager import matugen as matugen_module
from wallpaper_manager import video_wallpaper
from wallpaper_manager import wallpaper as wallpaper_module
from wallpaper_manager.matugen import generate_theme, theme_source
from wallpaper_manager.video_wallpaper import SOUND_WATCHER, player_pids, socket_path, stop_videos
from wallpaper_manager.wallpaper import MissingProgramError, apply_wallpaper
from tests.fake_mpv import FakeMpv

FIXTURES = Path(__file__).parent / "fixtures" / "media"

# What the real mpvpaper prints on every start (not the reason of a failure).
STARTUP_NOISE = (
    "Cannot load libcuda.so.1\n"
    "\x1b[0;33m[!] hyprpaper is running. This may block mpvpaper from being seen.\x1b[0m\n"
)


class FakeSession:
    """subprocess.run for setsid (mpvpaper, the sound watcher), awww, hyprctl;
    send_signal for the fake players."""

    def __init__(self, proc_dir: Path) -> None:
        self.proc_dir = proc_dir
        self.installed = {"mpvpaper"}
        self.unplayable: set[str] = set()
        self.start_error = ""
        self.players: list[FakeMpv] = []
        self.calls: list[list[str]] = []
        self.launch_options: list[dict] = []
        self.signals: list[tuple[int, int]] = []

    def run(self, command, **kwargs):
        self.calls.append(command)

        match command:
            case ["setsid", "-f", "mpvpaper", *_]:
                self.launch_options.append(kwargs)
                return self.launch(command, kwargs["stdout"])
            case ["setsid", "-f", _, "-I", _, _]:  # the sound watcher
                return subprocess.CompletedProcess(command, 0)
            case ["awww", "kill"] | ["hyprctl", *_]:
                return subprocess.CompletedProcess(command, 0, "", "")

        raise AssertionError(f"unexpected command: {command}")

    def launch(self, command: list[str], log: io.TextIOBase):
        log.write(STARTUP_NOISE)
        if self.start_error:
            # setsid has already forked: its own exit status says nothing.
            log.write(f"\x1b[1;31m[-] {self.start_error}\n\x1b[0m\n")
            return subprocess.CompletedProcess(command, 0)

        options = command[command.index("-o") + 1].split()
        server = next(o.split("=", 1)[1] for o in options if o.startswith("input-ipc-server="))
        video = command[-1]
        if Path(video).name in self.unplayable:
            log.write("Failed to recognize file format.\n")
        self.players.append(
            FakeMpv(Path(server), video, self.unplayable, self.proc_dir, command[2:])
        )
        return subprocess.CompletedProcess(command, 0)

    def kill(self, pid: int, sig: int) -> None:
        self.signals.append((pid, sig))
        for player in self.players:
            if player.pid == pid:
                player.signal(sig)
                return
        raise ProcessLookupError(pid)

    @property
    def launches(self) -> list[list[str]]:
        return [c for c in self.calls if c[:3] == ["setsid", "-f", "mpvpaper"]]

    @property
    def watcher_starts(self) -> list[list[str]]:
        return [c for c in self.calls if c[:2] == ["setsid", "-f"] and c[2] != "mpvpaper"]

    def stop(self) -> None:
        for player in self.players:
            player.stop()


@pytest.fixture
def hyprland_events(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "socket2.sock"
    path.touch()
    monkeypatch.setattr(video_wallpaper, "hyprland_events_socket", lambda: path)
    return path


@pytest.fixture
def session(
    monkeypatch: pytest.MonkeyPatch, mpv_runtime_dir: Path, hyprland_events: Path
) -> FakeSession:
    fake = FakeSession(mpv_runtime_dir / "proc")
    monkeypatch.setattr(wallpaper_module.subprocess, "run", fake.run)
    monkeypatch.setattr(video_wallpaper, "send_signal", fake.kill)
    monkeypatch.setattr(
        wallpaper_module, "program_installed", lambda name: name in fake.installed
    )
    monkeypatch.setattr(video_wallpaper, "VIDEO_START_TIMEOUT", 0.5)
    monkeypatch.setattr(video_wallpaper, "STOP_TIMEOUT", 0.2)
    yield fake
    fake.stop()


def copy_video(tmp_path: Path, name: str = "h264.mp4", as_name: str | None = None) -> Path:
    return Path(shutil.copy(FIXTURES / name, tmp_path / (as_name or name))).resolve()


def options(sound: bool) -> str:
    base = (
        f"loop-file=inf hwdec=auto-safe input-ipc-server={socket_path(sound)} "
        "quiet msg-level=all=warn"
    )
    return base if sound else base + " no-audio"


def mpvpaper(video: Path, sound: bool) -> list[str]:
    return ["setsid", "-f", "mpvpaper", "-p", "-o", options(sound), "eDP-1", str(video)]


def watcher(sound_socket: Path) -> list[str]:
    return ["setsid", "-f", sys.executable, "-I", str(SOUND_WATCHER), str(sound_socket)]


# --------------------------------------------------
# Starting mpvpaper
# --------------------------------------------------


@pytest.mark.parametrize("name", ["h264.mp4", "vp9.webm", "vp9.mkv", "h264.mov"])
def test_video_starts_mpvpaper_without_sound(
    tmp_path: Path, session: FakeSession, name: str
) -> None:
    video = copy_video(tmp_path, name)

    assert apply_wallpaper(video) is True

    assert session.launches == [mpvpaper(video, sound=False)]
    assert session.watcher_starts == []  # nothing to pause for


def test_video_with_sound_starts_the_window_watcher(
    tmp_path: Path, session: FakeSession
) -> None:
    video = copy_video(tmp_path)

    apply_wallpaper(video, sound=True)

    # mpvpaper 1.9 has no "-a ACTIVE": the watcher pauses for windows.
    assert session.launches == [mpvpaper(video, sound=True)]
    assert session.watcher_starts == [watcher(socket_path(True))]
    assert session.calls.index(session.launches[0]) < session.calls.index(
        session.watcher_starts[0]
    )


def test_sound_without_hyprland_events_is_refused(
    tmp_path: Path, session: FakeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(video_wallpaper, "hyprland_events_socket", lambda: None)

    with pytest.raises(RuntimeError, match="Uncheck Sound"):
        apply_wallpaper(copy_video(tmp_path), sound=True)

    assert session.calls == []  # never plays sound it could not pause


def test_mpvpaper_is_detached_with_its_output_in_a_log_file(
    tmp_path: Path, session: FakeSession
) -> None:
    apply_wallpaper(copy_video(tmp_path))

    options = session.launch_options[0]
    assert options["stdin"] is subprocess.DEVNULL
    assert isinstance(options["stdout"], io.TextIOBase)  # a file, not a pipe
    assert options["stderr"] is subprocess.STDOUT
    assert "capture_output" not in options


def test_missing_mpvpaper_is_reported_without_running_anything(
    tmp_path: Path, session: FakeSession
) -> None:
    session.installed.clear()

    with pytest.raises(MissingProgramError, match="Install the mpvpaper package"):
        apply_wallpaper(copy_video(tmp_path))

    assert session.calls == []


def test_mpvpaper_error_reaches_the_message_without_noise(
    tmp_path: Path, session: FakeSession
) -> None:
    # What happened on this machine with "-a ACTIVE": mpvpaper refused it,
    # and only "setsid -f" (not mpvpaper's own -f) kept that message.
    session.start_error = "Neither FULL or MAX was selected for the auto-mode"

    with pytest.raises(RuntimeError) as error:
        apply_wallpaper(copy_video(tmp_path))

    message = str(error.value)
    assert message == (
        "mpvpaper could not play this video.\n\n"
        "[-] Neither FULL or MAX was selected for the auto-mode"
    )


def test_unplayable_video_is_reported_and_its_stuck_player_killed(
    tmp_path: Path, session: FakeSession
) -> None:
    session.unplayable.add("broken.mp4")

    with pytest.raises(RuntimeError) as error:
        apply_wallpaper(copy_video(tmp_path, as_name="broken.mp4"))

    assert str(error.value).endswith("Failed to recognize file format.")
    player = session.players[0]
    # It answered neither "quit" nor SIGTERM: SIGKILL ended it.
    assert session.signals == [(player.pid, signal.SIGTERM), (player.pid, signal.SIGKILL)]
    assert player_pids(socket_path(False)) == []


# --------------------------------------------------
# Switching videos and modes
# --------------------------------------------------


def test_next_video_is_loaded_into_the_running_player(
    tmp_path: Path, session: FakeSession
) -> None:
    first = copy_video(tmp_path, "h264.mp4")
    second = copy_video(tmp_path, "vp9.webm")

    apply_wallpaper(first)
    apply_wallpaper(second)

    assert len(session.launches) == 1  # no restart, so no flash
    player = session.players[0]
    assert ["loadfile", str(second), "replace"] in player.commands
    assert player.current == str(second) and player.running


def test_next_video_with_sound_keeps_a_watcher(
    tmp_path: Path, session: FakeSession
) -> None:
    apply_wallpaper(copy_video(tmp_path, "h264.mp4"), sound=True)
    apply_wallpaper(copy_video(tmp_path, "vp9.webm"), sound=True)

    # Started again each time: a watcher already running exits at once.
    assert session.watcher_starts == [watcher(socket_path(True))] * 2
    assert len(session.launches) == 1


def test_switching_sound_on_restarts_in_the_other_mode(
    tmp_path: Path, session: FakeSession
) -> None:
    video = copy_video(tmp_path)

    apply_wallpaper(video, sound=False)
    apply_wallpaper(video, sound=True)

    muted, with_sound = session.players
    assert len(session.launches) == 2
    assert with_sound.running
    assert not muted.running and muted.commands[-1] == ["quit"]
    assert session.signals == []  # "quit" was enough


def test_failed_switch_kills_the_stuck_player(tmp_path: Path, session: FakeSession) -> None:
    session.unplayable.add("broken.mp4")
    apply_wallpaper(copy_video(tmp_path))

    with pytest.raises(RuntimeError, match="could not play this video"):
        apply_wallpaper(copy_video(tmp_path, as_name="broken.mp4"))

    assert not session.players[0].running
    assert player_pids(socket_path(False)) == []


# --------------------------------------------------
# Stopping: only the app's own players
# --------------------------------------------------


def fake_process(proc_dir: Path, pid: int, argv: list[str]) -> None:
    (proc_dir / str(pid)).mkdir()
    (proc_dir / str(pid) / "cmdline").write_bytes("\0".join(argv).encode() + b"\0")


def test_only_the_apps_players_are_found(mpv_runtime_dir: Path) -> None:
    proc = mpv_runtime_dir / "proc"
    ours = socket_path(False)
    fake_process(proc, 101, ["mpvpaper", "-p", "-o", f"loop-file=inf input-ipc-server={ours}", "eDP-1", "a.mp4"])
    fake_process(proc, 102, ["/usr/bin/mpvpaper", "-o", f"input-ipc-server={ours} no-audio", "eDP-1", "b.mp4"])
    # The user's own mpvpaper, the sound watcher (it names the socket too)
    # and an editor opening the socket path are none of the app's players.
    fake_process(proc, 201, ["mpvpaper", "-o", "input-ipc-server=/tmp/mine.sock", "eDP-1", "c.mp4"])
    fake_process(proc, 202, [sys.executable, "-I", str(SOUND_WATCHER), str(ours)])
    fake_process(proc, 203, ["nano", f"input-ipc-server={ours}"])
    (proc / "self").mkdir()

    assert sorted(player_pids(ours)) == [101, 102]


def test_player_left_by_an_earlier_session_is_stopped(
    session: FakeSession, mpv_runtime_dir: Path
) -> None:
    # Its socket is gone (no "quit" possible), its process is still there.
    leftover = FakeMpv(
        mpv_runtime_dir / "old.sock", "/videos/old.mp4", set(), mpv_runtime_dir / "proc",
        ["mpvpaper", "-p", "-o", f"input-ipc-server={socket_path(False)}", "eDP-1", "old.mp4"],
    )
    session.players.append(leftover)

    stop_videos()

    assert session.signals == [(leftover.pid, signal.SIGTERM)]
    assert player_pids(socket_path(False)) == []


def test_stopping_videos_when_none_plays_is_harmless(session: FakeSession) -> None:
    stop_videos()

    assert session.signals == []


def test_tests_never_reach_the_session(mpv_runtime_dir: Path) -> None:
    assert socket_path(False).parent == mpv_runtime_dir
    assert socket_path(True).parent == mpv_runtime_dir
    assert video_wallpaper.PROC_DIR == mpv_runtime_dir / "proc"


# --------------------------------------------------
# One wallpaper program at a time
# --------------------------------------------------


def test_video_stops_awww_once_it_plays(tmp_path: Path, session: FakeSession) -> None:
    session.installed.add("awww")

    apply_wallpaper(copy_video(tmp_path))

    assert session.calls[-1] == ["awww", "kill"]
    assert session.calls[0][:3] == ["setsid", "-f", "mpvpaper"]


def test_still_image_stops_the_video_after_hyprpaper(
    tmp_path: Path, session: FakeSession, make_image
) -> None:
    apply_wallpaper(copy_video(tmp_path))
    player = session.players[0]

    apply_wallpaper(make_image(tmp_path / "moon.png"))

    assert session.calls[-1][0] == "hyprctl"
    assert player.commands[-1] == ["quit"]
    assert not player.running


def test_animation_stops_the_video_after_awww(
    tmp_path: Path, session: FakeSession, make_image, monkeypatch: pytest.MonkeyPatch
) -> None:
    apply_wallpaper(copy_video(tmp_path))
    player = session.players[0]

    shown = []
    monkeypatch.setattr(wallpaper_module, "start_awww_daemon", lambda: None)
    session.installed.update({"awww", "awww-daemon"})
    real_run = session.run

    def run(command, **kwargs):
        if command[:2] == ["awww", "img"]:
            shown.append(player.running)  # the video still covers the screen
            return subprocess.CompletedProcess(command, 0, "", "")
        return real_run(command, **kwargs)

    monkeypatch.setattr(wallpaper_module.subprocess, "run", run)

    apply_wallpaper(make_image(tmp_path / "loop.gif", frames=3))

    assert shown == [True]
    assert not player.running


# --------------------------------------------------
# Matugen reads a frame that ffmpeg extracts from the file
# --------------------------------------------------
# Not a capture from mpvpaper: mpv cannot capture a frame decoded by the GPU
# (VA-API) in mpvpaper's surface ("error running command"), the usual case.


@pytest.fixture
def frame_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "data" / "animated-wallpaper-frame.png"
    monkeypatch.setattr(matugen_module, "ANIMATION_FRAME_PATH", path)
    return path


class FakeFfmpeg:
    """subprocess.run for ffmpeg and matugen, as seen from matugen.py."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.video_seconds = 10.0
        self.error = ""

    def run(self, command, **kwargs):
        self.calls.append(command)

        if command[0] == "matugen":
            return subprocess.CompletedProcess(command, 0, "", "")

        assert command[0] == "ffmpeg", command
        if self.error:
            return subprocess.CompletedProcess(command, 1, "", self.error + "\n")

        # Seeking past the end gives no frame, and still exits with 0.
        seconds = float(command[command.index("-ss") + 1])
        if seconds < self.video_seconds:
            Image.new("RGB", (64, 40), (200, 0, 0)).save(command[-1])
        return subprocess.CompletedProcess(command, 0, "", "")


@pytest.fixture
def ffmpeg(monkeypatch: pytest.MonkeyPatch, frame_path: Path) -> FakeFfmpeg:
    fake = FakeFfmpeg()
    monkeypatch.setattr(matugen_module.subprocess, "run", fake.run)
    monkeypatch.setattr(matugen_module, "ffmpeg_installed", lambda: True)
    monkeypatch.setattr(matugen_module, "matugen_installed", lambda: True)
    return fake


def ffmpeg_command(video: Path, seconds: int, destination: Path) -> list[str]:
    return [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-ss", str(seconds), "-i", str(video),
        "-frames:v", "1", "-update", "1", str(destination),
    ]


def test_matugen_reads_a_frame_extracted_by_ffmpeg(
    tmp_path: Path, ffmpeg: FakeFfmpeg, frame_path: Path
) -> None:
    video = copy_video(tmp_path)

    assert generate_theme(video) is not None  # no player needed

    assert ffmpeg.calls == [
        ffmpeg_command(video, 1, frame_path),  # past a fade-in from black
        ["matugen", "image", str(frame_path),
         "--mode", "dark", "--source-color-index", "0", "--json", "hex", "--quiet"],
    ]


def test_video_shorter_than_a_second_uses_its_first_frame(
    tmp_path: Path, ffmpeg: FakeFfmpeg, frame_path: Path
) -> None:
    ffmpeg.video_seconds = 0.5
    video = copy_video(tmp_path)

    assert theme_source(video) == frame_path

    assert ffmpeg.calls == [
        ffmpeg_command(video, 1, frame_path),
        ffmpeg_command(video, 0, frame_path),
    ]


def test_ffmpeg_error_is_reported_and_no_old_frame_passes_for_new(
    tmp_path: Path, ffmpeg: FakeFfmpeg, frame_path: Path
) -> None:
    frame_path.parent.mkdir(parents=True)
    frame_path.write_bytes(b"frame of an earlier wallpaper")
    ffmpeg.error = "Invalid data found when processing input"

    with pytest.raises(RuntimeError, match="Invalid data found"):
        theme_source(copy_video(tmp_path))

    assert not frame_path.exists()


def test_missing_ffmpeg_is_reported(
    tmp_path: Path, ffmpeg: FakeFfmpeg, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(matugen_module, "ffmpeg_installed", lambda: False)

    with pytest.raises(RuntimeError, match="needs ffmpeg"):
        theme_source(copy_video(tmp_path))

    assert ffmpeg.calls == []


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")
@pytest.mark.parametrize("name", ["h264.mp4", "vp9.webm", "av1.mkv"])
def test_real_ffmpeg_extracts_a_full_size_frame(
    tmp_path: Path, frame_path: Path, name: str
) -> None:
    # Reads a test fixture and writes in tmp_path: nothing else is touched.
    video = copy_video(tmp_path, name)

    assert theme_source(video) == frame_path

    with Image.open(frame_path) as frame:
        assert frame.format == "PNG"
        assert frame.size == (128, 72)
