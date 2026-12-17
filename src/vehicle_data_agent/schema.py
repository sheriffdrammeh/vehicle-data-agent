"""Schema of the raw Craigslist used-vehicles CSV, shared by every module that reads it.

This is the single contract for which source columns may be read and with which
dtypes. profile_data (analysis) and transform (load pipeline) both import it, and
neither defines its own column list.

A column added to DTYPES is read by both modules. Decide that here deliberately.
"""

from __future__ import annotations

# Never read (data minimisation): free text, vehicle identifiers,
# precise location and URLs.
EXCLUDED_COLUMNS = ("description", "VIN", "lat", "long", "url", "region_url", "image_url")

# Explicit dtypes for every readable column. Numeric measures are float64 because
# the source contains nulls and values such as "2014.0". Consumers check
# integrality themselves rather than assuming it.
DTYPES: dict[str, str] = {
    "id": "Int64",
    "region": "category",
    "price": "float64",
    "year": "float64",
    "manufacturer": "category",
    "model": "str",
    "condition": "category",
    "cylinders": "category",
    "fuel": "category",
    "odometer": "float64",
    "title_status": "category",
    "transmission": "category",
    "drive": "category",
    "size": "category",
    "type": "category",
    "paint_color": "category",
    "county": "category",
    "state": "category",
    "posting_date": "str",
}

_overlap = set(EXCLUDED_COLUMNS) & set(DTYPES)
if _overlap:
    raise ImportError(f"Excluded columns must never be in DTYPES: {sorted(_overlap)}")
