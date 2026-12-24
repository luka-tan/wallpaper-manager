"""Video wallpapers with mpvpaper (Phase 5b), and their Matugen theme.

No real program runs. subprocess.run is replaced by a fake that, when asked
to start mpvpaper, starts a FakeMpv instead: a thread answering mpv's JSON
IPC protocol on a real Unix socket (in conftest's throwaway directory).
"""

import io
import json
import shutil
import socket
import subprocess
import threading
from pathlib import Path

import pytest
from PIL import Image

from src import matugen as matugen_module
from src import video_wallpaper
from src import wallpaper as wallpaper_module
from src.matugen import generate_theme
from src.video_wallpaper import capture_frame, socket_path, stop_videos
from src.wallpaper import MissingProgramError, apply_wallpaper

FIXTURES = Path(__file__).parent / "fixtures" / "media"


class FakeMpv:
    """Answers like mpv's IPC server, one connection at a time."""

    def __init__(self, path: Path, video: str, unplayable: set[str]) -> None:
        self.path = path
        self.current = video
        self.unplayable = unplayable
        self.commands: list[list] = []
        self.running = True
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(path))
        self.server.listen()
        self.server.settimeout(0.05)
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self) -> None:
        while self.running:
            try:
                connection, _ = self.server.accept()
            except TimeoutError:
                continue
            with connection:
                self.handle(connection)
        self.server.close()
        self.path.unlink(missing_ok=True)

    def handle(self, connection: socket.socket) -> None:
        connection.settimeout(1)
        data = b""
        while b"\n" not in data:
            chunk = connection.recv(4096)
            if not chunk:
                return
            data += chunk

        request = json.loads(data.split(b"\n")[0])
        command = request["command"]
        self.commands.append(command)

        # mpv sends events on the same socket, before or after replies.
        connection.sendall(b'{"event":"playback-restart"}\n')
        reply = {**self.answer(command), "request_id": request["request_id"]}
        connection.sendall(json.dumps(reply).encode() + b"\n")

        if command == ["quit"]:
            self.running = False

    def answer(self, command: list) -> dict:
        ok = {"error": "success", "data": None}

        match command:
            case ["get_property", "pid"]:
                return {**ok, "data": 4242}
            case ["get_property", "path"]:
                return {**ok, "data": self.current}
            case ["get_property", "video-params"]:
                if Path(self.current).name in self.unplayable:
                    return {"error": "property unavailable"}
                return {**ok, "data": {"w": 64, "h": 40}}
            case ["loadfile", video, "replace"]:
                self.current = video
                return ok
            case ["screenshot-to-file", destination, "video"]:
                Image.new("RGB", (64, 40), (200, 0, 0)).save(destination)
                return ok
            case ["quit"]:
                return ok

        return {"error": "invalid parameter"}

    def stop(self) -> None:
        self.running = False
        self.thread.join(timeout=2)


class FakeSession:
    """subprocess.run for mpvpaper, awww, hyprctl and matugen."""

    def __init__(self) -> None:
        self.installed = {"mpvpaper"}
        self.unplayable: set[str] = set()
        self.start_error = ""
        self.players: list[FakeMpv] = []
        self.calls: list[list[str]] = []
        self.launch_options: list[dict] = []

    def run(self, command, **kwargs):
        self.calls.append(command)

        match command:
            case ["mpvpaper", *_]:
                self.launch_options.append(kwargs)
                return self.launch(command, kwargs["stdout"])
            case ["awww", "kill"] | ["hyprctl", *_] | ["matugen", *_]:
                return subprocess.CompletedProcess(command, 0, "", "")

        raise AssertionError(f"unexpected command: {command}")

    def launch(self, command: list[str], log: io.TextIOBase):
        if self.start_error:
            log.write(f"{self.start_error}\n")
            return subprocess.CompletedProcess(command, 1)

        options = command[command.index("-o") + 1].split()
        server = next(o.split("=", 1)[1] for o in options if o.startswith("input-ipc-server="))
        video = command[-1]
        if Path(video).name in self.unplayable:
            log.write("[ffmpeg/demuxer] Failed to recognize file format.\n")
        self.players.append(FakeMpv(Path(server), video, self.unplayable))
        return subprocess.CompletedProcess(command, 0)

    @property
    def launches(self) -> list[list[str]]:
        return [c for c in self.calls if c[0] == "mpvpaper"]

    def stop(self) -> None:
        for player in self.players:
            player.stop()


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> FakeSession:
    fake = FakeSession()
    monkeypatch.setattr(wallpaper_module.subprocess, "run", fake.run)
    monkeypatch.setattr(
        wallpaper_module, "program_installed", lambda name: name in fake.installed
    )
    monkeypatch.setattr(video_wallpaper, "VIDEO_START_TIMEOUT", 0.5)
    yield fake
    fake.stop()


def copy_video(tmp_path: Path, name: str = "h264.mp4", as_name: str | None = None) -> Path:
    return Path(shutil.copy(FIXTURES / name, tmp_path / (as_name or name))).resolve()


MUTED = "loop-file=inf hwdec=auto-safe input-ipc-server={} no-audio"
WITH_SOUND = "loop-file=inf hwdec=auto-safe input-ipc-server={}"


# --------------------------------------------------
# Starting mpvpaper
# --------------------------------------------------


@pytest.mark.parametrize("name", ["h264.mp4", "vp9.webm", "vp9.mkv", "h264.mov"])
def test_video_starts_mpvpaper_without_sound(
    tmp_path: Path, session: FakeSession, name: str
) -> None:
    video = copy_video(tmp_path, name)

    assert apply_wallpaper(video) is True

    assert session.launches == [[
        "mpvpaper", "-f", "-p",
        "-o", MUTED.format(socket_path(False)),
        "eDP-1", str(video),
    ]]


def test_video_with_sound_pauses_whenever_a_window_is_active(
    tmp_path: Path, session: FakeSession
) -> None:
    video = copy_video(tmp_path)

    apply_wallpaper(video, sound=True)

    assert session.launches == [[
        "mpvpaper", "-f", "-p", "-a", "ACTIVE",
        "-o", WITH_SOUND.format(socket_path(True)),
        "eDP-1", str(video),
    ]]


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


def test_mpvpaper_that_fails_to_start_is_reported_with_its_log(
    tmp_path: Path, session: FakeSession
) -> None:
    session.start_error = "Error: output eDP-1 not found"

    with pytest.raises(RuntimeError, match="(?s)did not start.*output eDP-1 not found"):
        apply_wallpaper(copy_video(tmp_path))


def test_unplayable_video_is_reported_and_its_player_stopped(
    tmp_path: Path, session: FakeSession
) -> None:
    session.unplayable.add("broken.mp4")
    video = copy_video(tmp_path, as_name="broken.mp4")

    with pytest.raises(RuntimeError, match="(?s)could not play this video.*file format"):
        apply_wallpaper(video)

    player = session.players[0]
    assert player.commands[-1] == ["quit"]  # no idle player left on screen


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


def test_failed_switch_stops_the_player(tmp_path: Path, session: FakeSession) -> None:
    session.unplayable.add("broken.mp4")
    apply_wallpaper(copy_video(tmp_path))

    with pytest.raises(RuntimeError, match="could not play this video"):
        apply_wallpaper(copy_video(tmp_path, as_name="broken.mp4"))

    assert not session.players[0].running


# --------------------------------------------------
# One wallpaper program at a time
# --------------------------------------------------


def test_video_stops_awww_once_it_plays(tmp_path: Path, session: FakeSession) -> None:
    session.installed.add("awww")

    apply_wallpaper(copy_video(tmp_path))

    assert session.calls[-1] == ["awww", "kill"]
    assert session.calls[0][0] == "mpvpaper"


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
    monkeypatch.setattr(
        wallpaper_module, "start_awww_daemon", lambda: None
    )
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


def test_stopping_videos_when_none_plays_is_harmless() -> None:
    stop_videos()  # no socket in conftest's directory: nothing to reach


def test_tests_never_reach_the_session_socket(mpv_runtime_dir: Path) -> None:
    assert socket_path(False).parent == mpv_runtime_dir
    assert socket_path(True).parent == mpv_runtime_dir


# --------------------------------------------------
# Matugen reads a frame captured by mpv
# --------------------------------------------------


@pytest.fixture
def frame_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "data" / "animated-wallpaper-frame.png"
    monkeypatch.setattr(matugen_module, "ANIMATION_FRAME_PATH", path)
    return path


def test_matugen_receives_a_frame_of_the_playing_video(
    tmp_path: Path, session: FakeSession, frame_path: Path
) -> None:
    video = copy_video(tmp_path)
    apply_wallpaper(video)

    assert generate_theme(video) is True

    assert ["screenshot-to-file", str(frame_path), "video"] in session.players[0].commands
    assert session.calls[-1] == [
        "matugen", "image", str(frame_path),
        "--mode", "dark", "--source-color-index", "0", "--quiet",
    ]
    with Image.open(frame_path) as frame:
        assert frame.size == (64, 40)


def test_capture_replaces_an_older_frame(
    tmp_path: Path, session: FakeSession, frame_path: Path
) -> None:
    frame_path.parent.mkdir(parents=True)
    frame_path.write_bytes(b"frame of an earlier wallpaper")
    apply_wallpaper(copy_video(tmp_path, as_name="sound.mp4"), sound=True)

    assert capture_frame(frame_path) == frame_path

    with Image.open(frame_path) as frame:
        assert frame.format == "PNG"


def test_capture_without_a_playing_video_fails(frame_path: Path) -> None:
    with pytest.raises(RuntimeError, match="it is not playing"):
        capture_frame(frame_path)
