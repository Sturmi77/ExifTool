"""Dates in file names, with patterns from real photo folders."""
from datetime import datetime

import pytest

from src.core.filename_date import NOON, UTC, date_from_filename


@pytest.mark.parametrize("name, expected, note", [
    ("2016-07-17 17.48.28.jpg", datetime(2016, 7, 17, 17, 48, 28), ""),
    ("2016-07-17 17.48.28-1.jpg", datetime(2016, 7, 17, 17, 48, 28), ""),
    ("20240815_123001.jpg", datetime(2024, 8, 15, 12, 30, 1), ""),
    ("IMG_20240815_123001_HDR.jpg", datetime(2024, 8, 15, 12, 30, 1), ""),
    ("20240815123001.jpg", datetime(2024, 8, 15, 12, 30, 1), ""),
    ("20240815_123001123.jpg", datetime(2024, 8, 15, 12, 30, 1), ""),
    ("WhatsApp Image 2024-08-15 at 12.30.01.jpeg", datetime(2024, 8, 15, 12, 30, 1), ""),
    ("signal-2024-08-15-12-30-01-123.jpg", datetime(2024, 8, 15, 12, 30, 1), ""),
    ("Screenshot_20261130_210040_Reddit.jpg", datetime(2026, 11, 30, 21, 0, 40), ""),
    ("PXL_20240815_123001123.jpg", datetime(2024, 8, 15, 12, 30, 1), UTC),
    ("IMG-20240815-WA0001.jpg", datetime(2024, 8, 15, 12), NOON),
    ("2009_01_17 Grundrissänderungen (12).JPG", datetime(2009, 1, 17, 12), NOON),
    ("20240815-1234.jpg", datetime(2024, 8, 15, 12), NOON),
])
def test_recognised(name, expected, note):
    assert date_from_filename(name) == (expected, note)


@pytest.mark.parametrize("name", [
    "2009_05 2 (25).JPG", "2014_01 (60).JPG", "DSC_0042.jpg", "2023-02-30.jpg",
    "IMG_99991231_000000.jpg", "120240815.jpg", "202408151.jpg", "2099-01-01 10.00.00.jpg",
    "1723716600123.jpg", "2024-0815.jpg",
])
def test_not_recognised(name):
    assert date_from_filename(name) is None
