from __future__ import annotations

import importlib.util
import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import ModuleType
from typing import Any

import pandas as pd


ROOT = Path(__file__).resolve().parent
REGISTRY_PATH = ROOT / "registry.json"


def _registry() -> dict[str, Any]:
    return json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))


def list_factors(
    tenor: str | None = None,
    horizon: int | None = None,
    category: str | None = None,
    status: str | None = "active",
) -> list[dict[str, Any]]:
    factors = _registry()["factors"]
    return [
        factor
        for factor in factors
        if (tenor is None or factor["target_tenor"]==tenor.lower())
        and (horizon is None or int(factor.get("target_horizon", 1))==int(horizon))
        and (category is None or factor["category"]==category)
        and (status is None or factor["library_status"]==status)
    ]


@lru_cache(maxsize=None)
def _load_module_path(relative_path: str) -> ModuleType:
    path = ROOT / relative_path
    module_name = (
        "bond_factor_library._generated_"
        + relative_path.replace("/", "_").replace("\\", "_").removesuffix(".py")
    )
    spec = importlib.util.spec_from_file_location(module_name,path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load factor module: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_module(metadata: dict[str, Any]) -> ModuleType:
    return _load_module_path(str(metadata["factor_file"]))


@dataclass(frozen=True)
class Factor:
    metadata: dict[str, Any]
    module: ModuleType

    @property
    def factor_id(self) -> str:
        return str(self.metadata["factor_id"])

    def calculate(self, data: pd.DataFrame) -> pd.Series:
        factor_class = self.metadata.get("factor_class")
        if factor_class:
            implementation = getattr(self.module, str(factor_class))()
            return implementation.calculate(data)
        return self.module.calculate(data)

    def signal(self, data: pd.DataFrame) -> pd.Series:
        factor_class = self.metadata.get("factor_class")
        if factor_class:
            implementation = getattr(self.module, str(factor_class))()
            return implementation.signal(data)
        return self.module.signal(data)


def load_factor(factor_id: str) -> Factor:
    normalized = factor_id.upper()
    metadata = next(
        (
            factor
            for factor in _registry()["factors"]
            if factor["factor_id"].upper()==normalized
        ),
        None,
    )
    if metadata is None:
        raise KeyError(f"factor is not registered: {factor_id}")
    return Factor(metadata,_load_module(metadata))
