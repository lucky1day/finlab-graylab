"""Stable class contract for portable bond factors.

Every published factor is represented by one ``BondFactor`` subclass. The
subclass only carries auditable metadata, an expression specification and a
signal rule; the shared implementation stays here so factors behave the same
after a Git clone on Windows, macOS or Linux.
"""

from __future__ import annotations

from typing import Any, ClassVar

import pandas as pd

from .runtime import calculate_factor, signal_from_value


class BondFactor:
    """Base class used by all generated and hand-written bond factors."""

    METADATA: ClassVar[dict[str, Any]] = {}
    SPECIFICATION: ClassVar[dict[str, Any]] = {}
    SIGNAL_RULE: ClassVar[dict[str, Any]] = {}
    POSTPROCESS: ClassVar[str] = "identity"

    @property
    def factor_id(self) -> str:
        return str(self.METADATA["factor_id"])

    def calculate(self, data: pd.DataFrame) -> pd.Series:
        return calculate_factor(
            str(self.METADATA["method"]),
            self.SPECIFICATION,
            data,
            postprocess=self.POSTPROCESS,
        ).rename(self.factor_id)

    def signal(self, data: pd.DataFrame) -> pd.Series:
        return signal_from_value(self.calculate(data), self.SIGNAL_RULE, data=data)

    @classmethod
    def validate_contract(cls) -> None:
        """Fail fast when a factor class is incomplete or inconsistent."""

        required = {
            "factor_id",
            "name",
            "target_tenor",
            "target_horizon",
            "method",
            "formula",
            "required_fields",
        }
        missing = sorted(required.difference(cls.METADATA))
        if missing:
            raise ValueError(f"{cls.__name__} metadata is missing: {', '.join(missing)}")
        if cls.METADATA["factor_id"] != cls.__name__:
            raise ValueError(
                f"{cls.__name__} must match metadata factor_id "
                f"{cls.METADATA['factor_id']!r}"
            )
        if not isinstance(cls.SPECIFICATION, dict) or not cls.SPECIFICATION:
            raise ValueError(f"{cls.__name__} has an empty specification")
        if not isinstance(cls.SIGNAL_RULE, dict) or not cls.SIGNAL_RULE:
            raise ValueError(f"{cls.__name__} has an empty signal rule")
        if cls.POSTPROCESS not in {"identity", "raw", "neg"}:
            raise ValueError(f"{cls.__name__} has unsupported postprocess {cls.POSTPROCESS!r}")
