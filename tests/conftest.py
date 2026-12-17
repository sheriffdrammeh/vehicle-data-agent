"""Shared test fixtures. Small in-memory frames only, never the real CSV."""

from __future__ import annotations

from collections.abc import Callable

import pandas as pd
import pytest

from vehicle_data_agent.schema import DTYPES

# One valid listing; every transform rule leaves it untouched.
BASE_ROW = {
    "id": 1,
    "region": "boston",
    "price": 15_000.0,
    "year": 2015.0,
    "manufacturer": "ford",
    "model": "f-150",
    "condition": "good",
    "cylinders": "6 cylinders",
    "fuel": "gas",
    "odometer": 80_000.0,
    "title_status": "clean",
    "transmission": "automatic",
    "drive": "4wd",
    "size": "full-size",
    "type": "pickup",
    "paint_color": "white",
    "county": None,
    "state": "ma",
    "posting_date": "2021-04-15T10:00:00-0400",
}


@pytest.fixture
def make_raw() -> Callable[..., pd.DataFrame]:
    """Factory for a raw frame with source dtypes.

    Each keyword sets one column (a list, one value per row); the other
    columns repeat BASE_ROW. With no keywords, one BASE_ROW row.
    """

    def _make_raw(**columns: list) -> pd.DataFrame:
        n = len(next(iter(columns.values()))) if columns else 1
        data = {c: columns.get(c, [BASE_ROW[c]] * n) for c in DTYPES}
        return pd.DataFrame(data).astype(DTYPES)

    return _make_raw
