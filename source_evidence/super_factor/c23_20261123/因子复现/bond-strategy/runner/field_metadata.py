"""Shared, source-preserving definitions for model fields and their public labels."""
from __future__ import annotations

import csv
import re
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any


_MISSING_VALUES = {"", "-", "metadata_missing", "unknown", "nan", "none", "null", "n/a", "未知", "释义缺失"}


def read_csv_header(path: Path) -> list[str]:
    """Read original column names before dataframe readers can mangle duplicates."""
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        header = next(csv.reader(handle), [])
    duplicates = sorted(name for name, count in Counter(header).items() if count > 1)
    if duplicates:
        raise ValueError(f"duplicate CSV header in {path}: {', '.join(duplicates)}")
    return header


def read_field_dictionary(path: Path) -> dict[str, dict[str, str]]:
    """Index exact dataset_field keys; supplier codes never alias model fields."""
    header = read_csv_header(path)
    if "dataset_field" not in header:
        raise ValueError(f"field dictionary lacks dataset_field header: {path}")
    rows: dict[str, dict[str, str]] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            field = str(row.get("dataset_field") or "").strip()
            if not field:
                continue
            if field in rows:
                raise ValueError(f"duplicate dataset_field in {path}: {field}")
            rows[field] = {name: row.get(name) or "" for name in header}
    return rows


def unit_status(row: Mapping[str, Any]) -> str:
    """Source presence is not independent validation of a unit or PIT contract."""
    return "unknown" if str(row.get("unit") or "").strip().lower() in _MISSING_VALUES else "source_reported"


def periodic_source_fields(catalog: Mapping[str, Mapping[str, Any]]) -> set[str]:
    """Identify declared low-frequency inputs without inferring from Wind codes."""
    frequencies = {"周", "周频", "weekly", "w", "月", "月频", "monthly", "m",
                   "季", "季频", "季度", "季度频", "quarterly", "q", "年", "annual", "yearly"}
    return {field for field, row in catalog.items()
            if field.startswith(("W__", "M__"))
            or any(str(row.get(key) or "").strip().lower() in frequencies
                   for key in ("frequency", "current_data_frequency"))}


def load_field_catalog(data_dir: Path) -> dict[str, dict[str, str]]:
    """Main rows override supplement aliases/flags, while definitions must agree.

    Nonempty source definitions cannot conflict across files. The complete main
    row remains authoritative, including a blank unit; missing source values are
    not inferred or filled from a lower-priority row.

    Explicit current_data_frequency describes the model's current sampling;
    source frequency is checked only when no current frequency is provided.
    """
    definition_fields = (
        "indicator_code", "indicator_name", "wind_code", "wind_name", "frequency",
        "source", "unit", "has_calculation_definition", "current_data_frequency",
    )
    catalog: dict[str, dict[str, str]] = {}
    for filename in ("indicator_dictionary_supplement.csv", "indicator_dictionary.csv"):
        path = data_dir / filename
        if not path.is_file():
            continue
        for field, row in read_field_dictionary(path).items():
            expected_frequency = {"W__": "周", "M__": "月"}.get(field[:3])
            frequency_key = "current_data_frequency"
            frequency = str(row.get(frequency_key) or "").strip().lower()
            if frequency in _MISSING_VALUES:
                frequency_key = "frequency"
                frequency = str(row.get(frequency_key) or "").strip().lower()
            normalized_frequency = {"w": "周", "weekly": "周", "m": "月", "monthly": "月"}.get(frequency, frequency)
            if expected_frequency and frequency not in _MISSING_VALUES and normalized_frequency != expected_frequency:
                raise ValueError(f"conflicting model frequency for {field} ({frequency_key}) in {filename}: {frequency!r}")
            previous = catalog.get(field)
            if previous is not None:
                for name in definition_fields:
                    old, new = (str(item.get(name) or "").strip() for item in (previous, row))
                    if name == "unit" and (unit_status(previous) == "unknown" or unit_status(row) == "unknown"):
                        continue
                    if old.lower() not in _MISSING_VALUES and new.lower() not in _MISSING_VALUES and old != new:
                        raise ValueError(
                            f"conflicting definition for {field} ({name}) in "
                            f"{previous['mapping_source']} and {filename}: {old!r} != {new!r}"
                        )
            catalog[field] = {**row, "mapping_source": filename, "unit_status": unit_status(row)}
    return catalog


def _valid_label(value: Any, field: str, row: Mapping[str, Any]) -> str | None:
    name = str(value or "").strip()
    codes = {field, field.split("__", 1)[-1], str(row.get("indicator_code") or ""), str(row.get("wind_code") or "")}
    if (
        name in codes or name.lower() in _MISSING_VALUES
        or any(marker in name for marker in ("待释义", "待补充", "元数据待补"))
        or re.fullmatch(r"(?=.*\d)[A-Za-z0-9_.-]+", name)
    ):
        return None
    return name


def _semantic_markers(name: str) -> set[str]:
    lowered = name.lower()
    markers: set[str] = set()
    if any(marker in lowered for marker in ("预测", "forecast")):
        markers.add("forecast")
    if "倒数" in lowered or re.search(r"(?:^|[^a-z])(?:inverse|reciprocal)(?:$|[^a-z])", lowered):
        markers.add("inverse")
    if "对数" in lowered or re.search(r"(?:^|[^a-z])(?:log|ln)(?:$|[^a-z])", lowered):
        markers.add("log")
    if re.search(r"(?:^|[^a-z])mean_weekly(?:$|[^a-z])", lowered):
        markers.add("mean_weekly")
    if any(marker in lowered for marker in ("衍生", "派生")) or re.search(r"(?:^|[^a-z])(?:derived|calculated)(?:$|[^a-z])", lowered):
        markers.add("derived")
    return markers


def semantic_field_label(row: Mapping[str, Any], field: str) -> str | None:
    """Prefer source labels retaining concrete semantics, never combine names.

    A chosen label must retain all marker types found in the source names. Ties
    use indicator_name, then wind_name, then display_name; incompatible names
    raise instead of erasing or synthesizing semantics. Without markers, derived
    fields prefer indicator_name and ordinary fields keep display_name.
    """
    display_name = _valid_label(row.get("display_name"), field, row)
    indicator_name = _valid_label(row.get("indicator_name"), field, row)
    wind_name = _valid_label(row.get("wind_name"), field, row)
    source = str(row.get("source") or "").lower()
    calculated = str(row.get("has_calculation_definition") or "").strip().lower() in {"是", "yes", "true", "1"}
    derived = calculated or any(marker in source for marker in ("衍生", "派生", "derived", "calculated"))
    if derived and indicator_name is None:
        # A supplier's raw/forecast description cannot define a model transform.
        if display_name is None or not (_semantic_markers(display_name) - {"forecast"}):
            return None
    names = [name for name in (indicator_name, wind_name, display_name) if name]
    marker_sets = [_semantic_markers(name) for name in names]
    required_markers = set().union(*marker_sets)
    if required_markers:
        for name, markers in zip(names, marker_sets):
            if required_markers <= markers:
                return name
        raise ValueError(f"conflicting semantic labels for {field}: {names!r}")
    if derived:
        return indicator_name
    return display_name or indicator_name or wind_name
