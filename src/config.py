from pathlib import Path

WALLPAPER_DIR = Path.home() / "Pictures" / "Wallpapers"

THUMBNAIL_DIR = Path.home() / ".cache" / "wallpaper-manager" / "thumbnails"

THUMBNAIL_SIZE = (320, 200)

MONITOR = "eDP-1"

WALLPAPER_MODE = "cover"

SUPPORTED_FORMATS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".bmp",
}