"""Point test imports at a throwaway config dir before src.web.main loads."""
import os
from pathlib import Path

_test_root = Path(__file__).resolve().parent / "_tmp"
os.environ.setdefault("EXIFTOOL_CONFIG_DIR", str(_test_root / "config"))
os.environ.setdefault("PHOTOS_DIR", str(_test_root / "photos"))

# Tests ersetzen das Modell; nur test_real_model_loads_and_answers braucht es.
os.environ["ORIENTATION_MODEL"] = str(_test_root / "kein-modell.onnx")

import pytest  # noqa: E402

from src.core.exiftool import ExifToolWrapper  # noqa: E402


@pytest.fixture
def real_exiftool():
    """The real ExifTool; CI sets REQUIRE_EXIFTOOL so it can never be skipped."""
    tool = ExifToolWrapper()
    if not tool.is_available():
        if os.environ.get("REQUIRE_EXIFTOOL"):
            pytest.fail("ExifTool fehlt, ist hier aber vorgeschrieben")
        pytest.skip("exiftool not installed on this system")
    yield tool
    tool.close()


class FakeExifTool:
    """Keeps "Group:Tag" values in memory; can fail on chosen file names."""

    def __init__(self):
        self.data: dict[str, dict] = {}
        self.fail_on: set[str] = set()
        self.writes = 0

    def is_available(self):
        return True

    def close(self):
        pass

    def read_groups(self, paths, tags):
        return {
            p: {k: v for k, v in self.data.get(p, {}).items() if k.split(":")[1] in tags}
            for p in paths
        }

    def write_values(self, path, values):
        self.writes += 1
        store = self.data.setdefault(path, {})
        for key, value in values.items():
            if value is None:
                store.pop(key, None)
            else:
                store[key] = value

    def write_metadata(self, files, date=None, lat=None, lon=None):
        for path in files:
            if Path(path).name in self.fail_on:
                raise RuntimeError("kaputte Datei")
            values = {}
            if date:
                values["ExifIFD:DateTimeOriginal"] = date
                values["ExifIFD:CreateDate"] = date
                values["IFD0:ModifyDate"] = date
            if lat:
                values["GPS:GPSLatitude"] = float(lat)
            if lon:
                values["GPS:GPSLongitude"] = float(lon)
            self.write_values(path, values)

    def read_metadata_batch(self, paths, tags=None):
        rows = []
        for path in paths:
            row = {"SourceFile": path}
            row.update((k.split(":")[1], v) for k, v in self.data.get(path, {}).items())
            rows.append(row)
        return rows

    def read_metadata_extended(self, path):
        return self.read_metadata_batch([path])[0]


@pytest.fixture
def fake_exiftool():
    return FakeExifTool()
