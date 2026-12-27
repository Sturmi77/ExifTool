"""Which folders below the photo root may be shown, scanned and changed."""
from __future__ import annotations

import os
from pathlib import Path

# Immich legt diese Datei in jedem Ordner ab, den es selbst verwaltet
# (library, upload, thumbs, encoded-video, profile, backups).
IMMICH_MARKER = ".immich"
DEFAULT_EXCLUDED = "@eaDir,#recycle"


class PathOutsideBase(ValueError):
    """The requested path leaves the photo root."""


class PathBlocked(ValueError):
    """The requested path belongs to another application."""


def excluded_names() -> set[str]:
    raw = os.environ.get("EXCLUDE_DIRS", DEFAULT_EXCLUDED)
    return {name.strip() for name in raw.split(",") if name.strip()}


def _blocks(folder: Path, excluded: set[str]) -> bool:
    return folder.name in excluded or (folder / IMMICH_MARKER).is_file()


def is_blocked(path: Path, base: Path) -> bool:
    """True if *path* or any folder between it and *base* is off limits."""
    if (base / IMMICH_MARKER).is_file():
        return True
    excluded = excluded_names()
    current = base
    for part in path.relative_to(base).parts:
        current = current / part
        if _blocks(current, excluded):
            return True
    return False


def resolve_folder(base: Path, sub: str) -> Path:
    """Resolve *sub* below *base*; symlinks are followed before checking."""
    base = base.resolve()
    target = (base / sub).resolve() if sub else base
    if not target.is_relative_to(base):
        raise PathOutsideBase("Pfad liegt außerhalb des Foto-Verzeichnisses.")
    if is_blocked(target, base):
        raise PathBlocked(
            "Dieser Ordner ist gesperrt, weil ihn eine andere Anwendung "
            "(z. B. Immich) verwaltet."
        )
    return target


def resolve_file(folder: Path, name: str) -> Path | None:
    """Return the file *name* directly inside *folder*, otherwise None."""
    path = (folder / name).resolve()
    if path.parent != folder.resolve() or not path.is_file():
        return None
    return path


def visible_subdirs(folder: Path, base: Path) -> list[Path]:
    """Subfolders to offer; the same mount bound twice appears only once."""
    if not folder.is_dir():
        return []
    excluded = excluded_names()
    result: list[Path] = []
    seen: set[tuple[int, int]] = set()
    is_root = folder.resolve() == base.resolve()
    # Echte Ordner vor Symlinks: os.walk folgt Symlinks nicht.
    for entry in sorted(folder.iterdir(), key=lambda p: (p.is_symlink(), p)):
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        if _blocks(entry, excluded):
            continue
        if is_root:
            stat = entry.stat()
            key = (stat.st_dev, stat.st_ino)
            if stat.st_ino and key in seen:
                continue
            seen.add(key)
        result.append(entry)
    return sorted(result)


def _link_allowed(path: Path, root: Path) -> bool:
    """Symlinks must lead to a file that is itself inside the allowed folders."""
    if not path.is_symlink():
        return True
    target = path.resolve()
    return (
        target.is_file()
        and target.is_relative_to(root)
        and not is_blocked(target.parent, root)
    )


def walk_photos(
    base: Path, extensions: set[str], root: Path | None = None
) -> tuple[list[Path], list[Path]]:
    """Return (image files, visited folders), skipping blocked trees.

    *root* is the photo root if *base* is only a part of it.
    """
    root = (root or base).resolve()
    files: list[Path] = []
    folders: list[Path] = []
    if not base.is_dir() or (base / IMMICH_MARKER).is_file():
        return files, folders
    excluded = excluded_names()
    roots = {path.name for path in visible_subdirs(base, base)}
    for dirpath, dirnames, filenames in os.walk(base):
        current = Path(dirpath)
        if IMMICH_MARKER in filenames:
            dirnames[:] = []
            continue
        if current == base:
            dirnames[:] = [d for d in dirnames if d in roots]
        else:
            dirnames[:] = [
                d for d in dirnames if not d.startswith(".") and d not in excluded
            ]
        folders.append(current)
        files.extend(
            current / name
            for name in filenames
            if not name.startswith(".")
            and Path(name).suffix.lower() in extensions
            and _link_allowed(current / name, root)
        )
    return files, folders
