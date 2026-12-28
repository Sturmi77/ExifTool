"""Utility helpers."""
from datetime import datetime

IMAGE_EXTS = {
    ".jpg", ".jpeg", ".png", ".tiff", ".tif", ".heic", ".raw",
    ".cr2", ".nef", ".arw", ".dng", ".orf", ".rw2",
    ".heif", ".avif", ".webp", ".gif",
}


def parse_exif_date(date_str: str) -> datetime | None:
    """Parse EXIF date string 'YYYY:MM:DD HH:MM:SS' into a datetime object."""
    try:
        return datetime.strptime(date_str, "%Y:%m:%d %H:%M:%S")
    except (ValueError, TypeError):
        return None


def taken_at(values: dict) -> datetime | None:
    """Capture time; an empty one ("0000:00:00 00:00:00") counts as missing."""
    for tag in ("DateTimeOriginal", "CreateDate"):
        # Ohne Millisekunden und Zeitzone
        if date := parse_exif_date(str(values.get(tag, ""))[:19]):
            return date
    return None


def position(values: dict) -> tuple[float, float] | None:
    """Latitude and longitude; 0/0 is what cameras write without a GPS fix."""
    try:
        gps = (float(values["GPSLatitude"]), float(values["GPSLongitude"]))
    except (KeyError, TypeError, ValueError):
        return None
    return gps if any(gps) else None


def format_exif_date(dt: datetime) -> str:
    """Format a datetime object as EXIF date string."""
    return dt.strftime("%Y:%m:%d %H:%M:%S")


def decimal_to_dms(decimal: float) -> tuple[int, int, float]:
    """Convert decimal degrees to (degrees, minutes, seconds)."""
    decimal = abs(decimal)
    degrees = int(decimal)
    minutes_float = (decimal - degrees) * 60
    minutes = int(minutes_float)
    seconds = (minutes_float - minutes) * 60
    return degrees, minutes, seconds
