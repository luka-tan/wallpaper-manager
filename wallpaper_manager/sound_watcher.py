"""Pause the video wallpaper while a window is active (videos with sound).

mpvpaper 1.9 can only pause for fullscreen or maximized windows ("-a FULL",
"-a MAX"); under Hyprland, ordinary tiled windows are neither. So when a
video plays with sound, this small program runs beside it, detached from the
app (it keeps working once the app is closed). It follows Hyprland's events
and pauses the video, and so its sound, whenever a window has the focus; it
resumes on an empty workspace. It exits when the video player is gone.

Standalone on purpose (standard library only, no import from the app): the
app starts it by path, "python -I sound_watcher.py <mpv socket>". One watcher
per player: a second one exits at once (a lock file next to the socket).
"""

import fcntl
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

# With no Hyprland event for this long, check the player is still there.
CHECK_INTERVAL = 2.0


def hyprland_events_socket() -> Path | None:
    """Hyprland's event socket (".socket2.sock"), or None outside Hyprland."""

    signature = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    runtime = os.environ.get("XDG_RUNTIME_DIR")

    if not signature or not runtime:
        return None

    return Path(runtime) / "hypr" / signature / ".socket2.sock"


def window_is_active() -> bool:
    """Whether a window has the focus now; when unsure, yes (so no sound)."""

    try:
        result = subprocess.run(
            ["hyprctl", "activewindow", "-j"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return bool(json.loads(result.stdout).get("address"))
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        return True


def active_from_event(line: str) -> bool | None:
    """Read "activewindowv2>>ADDRESS" (an empty address: no focused window).

    None for every other event.
    """

    name, _, data = line.partition(">>")

    if name != "activewindowv2":
        return None

    return data.strip() not in ("", ",")


def mpv_request(mpv_socket: Path, *command) -> bool:
    """Send one command to mpv; False when the player is gone or refuses."""

    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(2)
            connection.connect(str(mpv_socket))
            request = {"command": list(command), "request_id": 1}
            connection.sendall(json.dumps(request).encode() + b"\n")

            buffer = b""
            while True:
                chunk = connection.recv(4096)
                if not chunk:
                    return False
                buffer += chunk
                *lines, buffer = buffer.split(b"\n")
                for line in lines:
                    try:
                        message = json.loads(line)
                    except ValueError:
                        continue
                    if message.get("request_id") == 1:
                        return message.get("error") == "success"
    except OSError:
        return False


def watch(
    mpv_socket: Path,
    events_socket: Path,
    active: bool,
    check_interval: float = CHECK_INTERVAL,
) -> None:
    """Pause the player while a window is active, until the player is gone."""

    if not mpv_request(mpv_socket, "set_property", "pause", active):
        return

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as events:
        events.connect(str(events_socket))
        events.settimeout(check_interval)
        buffer = b""

        while True:
            try:
                chunk = events.recv(4096)
            except TimeoutError:
                if not mpv_request(mpv_socket, "get_property", "pid"):
                    return  # the video was stopped or replaced
                continue

            if not chunk:
                return  # Hyprland is gone

            buffer += chunk
            *lines, buffer = buffer.split(b"\n")

            for line in lines:
                state = active_from_event(line.decode(errors="replace"))
                if state is None or state == active:
                    continue
                active = state
                if not mpv_request(mpv_socket, "set_property", "pause", active):
                    return


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: sound_watcher.py <mpv socket>", file=sys.stderr)
        return 2

    mpv_socket = Path(argv[1])
    events_socket = hyprland_events_socket()

    if events_socket is None:
        print("sound_watcher: not running under Hyprland", file=sys.stderr)
        return 1

    lock_path = mpv_socket.with_name(mpv_socket.name + ".watcher.lock")
    with open(lock_path, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0  # this player already has its watcher

        try:
            watch(mpv_socket, events_socket, window_is_active())
        except OSError as error:
            print(f"sound_watcher: {error}", file=sys.stderr)
            return 1

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
