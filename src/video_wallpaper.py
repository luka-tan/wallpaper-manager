"""Video wallpapers with mpvpaper (Phase 5b).

mpvpaper plays the video with mpv on the desktop's background layer. It is
started detached ("-f"), so the video keeps playing after the app is closed,
and the app then talks to it through mpv's JSON IPC socket:

- to check that the video really plays (mpvpaper does not report errors);
- to switch videos without restarting it ("loadfile"), so without a flash;
- to stop *its own* mpvpaper ("quit"), never another one the user started;
- to capture the frame Matugen reads ("screenshot-to-file").

Sound is off unless asked for. With sound, mpvpaper pauses the video, and so
its sound, whenever a window is active ("-a ACTIVE"); without sound, it only
pauses when the wallpaper is hidden (a fullscreen window). The two modes use
two sockets, so the app knows which mode the running player was started in:
mpv cannot change those options without a restart.
"""

import json
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

from .config import MONITOR, MPVPAPER_LOG_PATH, RUNTIME_DIR


class MpvIpcError(OSError):
    """mpv refused a command, or the connection broke."""


# How long to wait for a video to show its first frame.
VIDEO_START_TIMEOUT = 5.0

# How much of mpvpaper's log an error message shows.
LOG_TAIL_LINES = 8


def socket_path(sound: bool) -> Path:
    mode = "sound" if sound else "muted"
    return RUNTIME_DIR / f"wallpaper-manager-mpvpaper-{mode}.sock"


def mpv_command(path: Path, *command: Any, timeout: float = 2.0) -> Any:
    """Send one command to mpv; return its "data" (OSError if unreachable)."""

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(timeout)
        connection.connect(str(path))
        request = {"command": list(command), "request_id": 1}
        connection.sendall(json.dumps(request).encode() + b"\n")

        buffer = b""
        while True:
            chunk = connection.recv(4096)
            if not chunk:
                raise MpvIpcError("mpv closed the connection")
            buffer += chunk

            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                try:
                    message = json.loads(line)
                except ValueError:
                    continue

                # Events (playback started, paused...) arrive on the same
                # socket; only the reply to this request matters.
                if message.get("request_id") != 1:
                    continue
                if message.get("error") != "success":
                    raise MpvIpcError(f"mpv: {message.get('error')}")
                return message.get("data")


def player_running(path: Path) -> bool:
    try:
        mpv_command(path, "get_property", "pid")
    except OSError:
        return False
    return True


def stop_player(path: Path) -> None:
    """Quit the mpvpaper listening on this socket, if any."""

    try:
        mpv_command(path, "quit")
    except OSError:
        pass  # not running, or it quit before answering


def stop_videos() -> None:
    """Quit the app's mpvpaper, whichever sound mode it runs in."""

    for sound in (False, True):
        stop_player(socket_path(sound))


def mpvpaper_command(path: Path, sound: bool) -> list[str]:
    options = [
        "loop-file=inf",
        "hwdec=auto-safe",
        f"input-ipc-server={socket_path(sound)}",
    ]
    if not sound:
        options.append("no-audio")

    # -p: pause when the wallpaper is hidden; -a ACTIVE: also whenever a
    # window is active (only with sound, so it never plays over your work).
    pause = ["-p", "-a", "ACTIVE"] if sound else ["-p"]

    return ["mpvpaper", "-f", *pause, "-o", " ".join(options), MONITOR, str(path)]


def log_tail() -> str:
    try:
        lines = MPVPAPER_LOG_PATH.read_text(errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(lines[-LOG_TAIL_LINES:])


def start_mpvpaper(path: Path, sound: bool) -> None:
    MPVPAPER_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

    # The log is a file, not a pipe: mpvpaper keeps writing to it after
    # "-f" detaches it, and run() returns as soon as it has forked.
    with MPVPAPER_LOG_PATH.open("w") as log:
        result = subprocess.run(
            mpvpaper_command(path, sound),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=10,
        )

    if result.returncode != 0:
        raise RuntimeError(f"mpvpaper did not start.\n\n{log_tail()}".strip())


def showing(path: Path, video: Path) -> bool:
    """Whether the player on this socket has decoded a frame of this video."""

    try:
        current = mpv_command(path, "get_property", "path")
        params = mpv_command(path, "get_property", "video-params")
    except OSError:
        return False  # not ready yet ("property unavailable")

    return (
        isinstance(current, str)
        and Path(current).expanduser().resolve() == video
        and bool(params)
    )


def apply_video(video: Path, sound: bool) -> None:
    """Play this video as the wallpaper, with or without sound."""

    target = socket_path(sound)

    if player_running(target):
        mpv_command(target, "loadfile", str(video), "replace")
    else:
        start_mpvpaper(video, sound)

    deadline = time.monotonic() + VIDEO_START_TIMEOUT
    while not showing(target, video):
        if time.monotonic() >= deadline:
            # Do not leave an idle player covering the wallpaper below it.
            stop_player(target)
            message = "mpvpaper could not play this video."
            details = log_tail()
            raise RuntimeError(f"{message}\n\n{details}" if details else message)
        time.sleep(0.1)

    # Switching sound mode: the new player shows first, then the old one goes.
    stop_player(socket_path(not sound))


def capture_frame(destination: Path) -> Path:
    """Save the frame the app's mpvpaper is showing (for Matugen)."""

    destination.parent.mkdir(parents=True, exist_ok=True)

    for sound in (False, True):
        path = socket_path(sound)
        if not player_running(path):
            continue
        # A frame left by an earlier wallpaper must not pass for this one.
        destination.unlink(missing_ok=True)
        try:
            mpv_command(path, "screenshot-to-file", str(destination), "video")
        except OSError as error:
            raise RuntimeError(
                f"Could not capture a frame of the video: {error}"
            ) from error
        if not destination.is_file():
            raise RuntimeError("Could not capture a frame of the video.")
        return destination

    raise RuntimeError("Could not capture a frame of the video: it is not playing.")
