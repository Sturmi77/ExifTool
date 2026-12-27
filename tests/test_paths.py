"""Folder rules: photo root, blocked trees, duplicate mounts."""
import pytest

from src.core import paths
from src.core.paths import PathBlocked, PathOutsideBase


@pytest.fixture
def base(tmp_path):
    root = tmp_path / "photos"
    for name in ("dir1/import", "dir1/library/2024", "dir1/@eaDir", "dir1/Fotos"):
        (root / name).mkdir(parents=True)
    (root / "dir1" / "library" / ".immich").touch()
    for name in ("import/a.jpg", "library/2024/b.jpg", "@eaDir/c.jpg", "Fotos/d.jpg"):
        (root / "dir1" / name).touch()
    return root.resolve()


def test_resolve_allows_normal_folder(base):
    assert paths.resolve_folder(base, "dir1/import") == base / "dir1" / "import"


@pytest.mark.parametrize("sub", ["../", "../photos_geheim", "dir1/../../photos_geheim"])
def test_resolve_rejects_outside_and_sibling_with_same_prefix(base, sub):
    (base.parent / "photos_geheim").mkdir()
    with pytest.raises(PathOutsideBase):
        paths.resolve_folder(base, sub)


@pytest.mark.parametrize("sub", ["dir1/library", "dir1/library/2024", "dir1/@eaDir"])
def test_resolve_rejects_blocked_trees(base, sub):
    with pytest.raises(PathBlocked):
        paths.resolve_folder(base, sub)


def test_immich_folder_mounted_directly_is_blocked(base):
    (base / "dir2").mkdir()
    (base / "dir2" / ".immich").touch()
    with pytest.raises(PathBlocked):
        paths.resolve_folder(base, "dir2")


def test_exclude_dirs_is_configurable(base, monkeypatch):
    monkeypatch.setenv("EXCLUDE_DIRS", "Fotos, @eaDir")
    names = [p.name for p in paths.visible_subdirs(base / "dir1", base)]
    assert names == ["import"]


def test_resolve_file_stays_in_folder(base):
    folder = base / "dir1" / "import"
    assert paths.resolve_file(folder, "a.jpg") == folder / "a.jpg"
    assert paths.resolve_file(folder, "../Fotos/d.jpg") is None
    assert paths.resolve_file(folder, "fehlt.jpg") is None


def test_walk_skips_blocked_trees(base):
    files, folders = paths.walk_photos(base, {".jpg"})
    assert sorted(f.name for f in files) == ["a.jpg", "d.jpg"]
    assert base / "dir1" / "library" not in folders


def test_same_folder_mounted_twice_appears_once(base):
    try:
        (base / "dir3").symlink_to(base / "dir1", target_is_directory=True)
    except OSError:
        pytest.skip("Symlinks nicht erlaubt")
    assert [p.name for p in paths.visible_subdirs(base, base)] == ["dir1"]
