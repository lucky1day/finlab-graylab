"""Canonical, train-frozen candidate manifests shared by mining runners."""
from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd


def _json_safe(value):
    """Normalize the frozen payload exactly as result writers do before hashing."""
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, np.generic):
        return _json_safe(value.item())
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (pd.Timestamp, datetime, date)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    return value


def _canonical_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def candidate_id(*, formula: str, specification: dict, tenor: str,
                 frequency: str, method: str, target_horizon: int = 1,
                 signal_strategy: dict | None = None) -> str:
    identity = {
        "formula": str(formula),
        "specification": specification,
        "tenor": str(tenor).lower(),
        "frequency": str(frequency).lower(),
        "method": str(method).upper(),
    }
    if target_horizon != 1:
        identity["target_horizon"] = int(target_horizon)
    if signal_strategy is not None:
        identity["signal_strategy"] = signal_strategy
    encoded = json.dumps(identity, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_candidate_lock(candidates: list[dict], *, selection_rule: str) -> dict:
    """Hash the ordered train-only candidate list using the curated-library contract."""
    frozen = [_json_safe(dict(candidate)) for candidate in candidates]
    encoded = _canonical_bytes(frozen)
    ids = [str(candidate["candidate_id"]) for candidate in frozen]
    if len(ids) != len(set(ids)):
        raise ValueError("Candidate lock contains duplicate candidate ids")
    return {
        "selection_period": "train",
        "locked_before_test": True,
        "selection_rule": selection_rule,
        "candidate_ids": ids,
        "candidates": frozen,
        "sha256": hashlib.sha256(encoded).hexdigest(),
    }


def candidate_set_sha256(values) -> str:
    """Fingerprint an ordered initial population without including its seed value."""
    encoded = json.dumps(list(values), ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
