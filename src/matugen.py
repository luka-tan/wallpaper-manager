import subprocess
from pathlib import Path


def generate_theme(wallpaper: Path) -> bool:
    wallpaper = wallpaper.expanduser().resolve()

    if not wallpaper.is_file():
        raise FileNotFoundError(f"Wallpaper not found: {wallpaper}")

    command = [
        "matugen",
        "image",
        str(wallpaper),
        "--mode", "dark",
        "--source-color-index", "0",
        "--quiet",
    ]

    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=30,
    )

    if result.returncode != 0:
        error = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"Matugen failed: {error}")

    return True
