"""超级因子确定性数值运行时：语义与 pandas/numpy 原生一致，结果与 CPU 架构无关。

不调用 install()，避免在测试进程里全局替换 numpy/pandas。
"""

from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from pandas._libs.window import aggregations as native

_PATH = Path(__file__).resolve().parents[1] / "super_factor" / "portable_numerics.py"
_spec = importlib.util.spec_from_file_location("portable_numerics", _PATH)
portable = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(portable)


def _series() -> np.ndarray:
    rng = np.random.default_rng(7)
    values = rng.normal(0.0, 1.0, 400).cumsum() / 10 + 2.0
    values[[5, 6, 50, 51, 52, 300]] = np.nan
    values[100:130] = 1.25  # 常数段：方差必须精确为 0
    return values


def _bounds(n: int, window: int) -> tuple[np.ndarray, np.ndarray]:
    end = np.arange(1, n + 1, dtype=np.int64)
    return np.maximum(end - window, 0).astype(np.int64), end


def _same(left: np.ndarray, right: np.ndarray, *, rtol: float = 1e-12) -> None:
    np.testing.assert_array_equal(np.isnan(left), np.isnan(right))
    np.testing.assert_allclose(left[~np.isnan(left)], right[~np.isnan(right)], rtol=rtol, atol=1e-14)


@pytest.mark.parametrize(("window", "minp", "ddof"), [(20, 10, 0), (20, 20, 1), (5, 1, 0)])
def test_roll_var_matches_pandas_semantics(window, minp, ddof) -> None:
    values = _series()
    start, end = _bounds(len(values), window)
    result = portable.roll_var(values, start, end, minp, ddof=ddof)
    _same(result, native.roll_var(values, start, end, minp, ddof=ddof))
    assert np.all(result[129:130] == 0.0)


@pytest.mark.parametrize("q", [0.1, 0.3, 0.5, 0.75])
@pytest.mark.parametrize("interpolation", ["linear", "lower", "higher", "nearest", "midpoint"])
def test_roll_quantile_matches_pandas(q, interpolation) -> None:
    values = _series()
    start, end = _bounds(len(values), 37)
    _same(
        portable.roll_quantile(values, start, end, 12, q, interpolation),
        native.roll_quantile(values, start, end, 12, q, interpolation),
    )


@pytest.mark.parametrize(("adjust", "ignore_na"), [(True, False), (False, False), (False, True)])
def test_ewm_and_ewmcov_match_pandas(adjust, ignore_na) -> None:
    values = _series()
    other = np.roll(values, 3)
    start, end = np.array([0], dtype=np.int64), np.array([len(values)], dtype=np.int64)
    _same(
        portable.ewm(values, start, end, 5, 5.5, adjust, ignore_na),
        native.ewm(values, start, end, 5, 5.5, adjust, ignore_na),
    )
    for bias in (True, False):
        _same(
            portable.ewmcov(values, start, end, 5, other, 5.5, adjust, ignore_na, bias),
            native.ewmcov(values, start, end, 5, other, 5.5, adjust, ignore_na, bias),
        )


@pytest.mark.parametrize(
    ("name", "scalar", "domain"),
    [
        ("log", portable._log, [1e-300, 0.3, 1.0, 2.5, 1e300]),
        ("log1p", portable._log1p, [-0.999, -1e-20, 1e-300, 0.3, 1e10]),
        ("log2", portable._log2, [1e-300, 0.3, 1.0, 1024.0, 1e300]),
        ("exp", portable._exp, [-745.0, -1e-20, 0.0, 1.5, 709.0]),
        ("tanh", portable._tanh, [-30.0, -1e-20, 0.0, 0.7, 30.0]),
    ],
)
def test_math_functions_are_within_one_ulp_and_keep_special_values(name, scalar, domain) -> None:
    reference = getattr(np, name)
    for value in domain:
        expected = float(reference(value))
        actual = scalar(value)
        assert actual == expected or abs(actual - expected) <= np.spacing(abs(expected)), (name, value)
    for special in (np.nan, np.inf, -np.inf, 0.0, -1.0, -2.0):
        with np.errstate(all="ignore"):
            expected = float(reference(special))
        actual = scalar(special)
        assert (np.isnan(actual) and np.isnan(expected)) or actual == expected, (name, special)


def test_vector_ops_and_unsupported_forms_fail_closed() -> None:
    rng = np.random.default_rng(11)
    left, right = rng.normal(size=257), rng.normal(size=257)
    assert portable._dot(left, right) == pytest.approx(np.dot(left, right), rel=1e-13)
    assert portable._norm(left) == pytest.approx(np.linalg.norm(left), rel=1e-13)
    assert portable._corrcoef(left, right)[0, 1] == pytest.approx(np.corrcoef(left, right)[0, 1], rel=1e-12)
    with pytest.raises(portable.PortableNumericsError):
        portable._dot(np.ones((2, 2)), np.ones((2, 2)))
    with pytest.raises(portable.PortableNumericsError):
        portable._elementwise("log", portable._log)(np.ones(3), out=np.ones(3))


def golden_digest() -> str:
    """固定输入下各移植函数输出的摘要。"""
    values = _series()
    start, end = _bounds(len(values), 20)
    full = (np.array([0], dtype=np.int64), np.array([len(values)], dtype=np.int64))
    parts = [
        portable.roll_var(values, start, end, 10, ddof=0),
        portable.roll_quantile(values, start, end, 10, 0.3, "linear"),
        portable.ewm(values, *full, 5, 5.5, False, False),
        portable.ewmcov(values, *full, 5, np.roll(values, 3), 5.5, True, False, False),
        np.array([portable._log(v) for v in np.abs(values[~np.isnan(values)])]),
        np.array([portable._log1p(v) for v in values[~np.isnan(values)] / 10]),
        np.array([portable._exp(v) for v in values[~np.isnan(values)]]),
        np.array([portable._tanh(v) for v in values[~np.isnan(values)]]),
    ]
    return hashlib.sha256(b"".join(np.nan_to_num(p, nan=1e308).tobytes() for p in parts)).hexdigest()


def test_results_are_architecture_independent_golden_digest() -> None:
    """固定输入的输出摘要在 arm64 与 x86_64 上必须相同（2026-12-11 两端核验）。"""
    assert golden_digest() == GOLDEN_DIGEST


GOLDEN_DIGEST = "c55c1f0aa13ffb051bdb1d1e5d6911decfe1d833bdffd71d8d9f5a48f2247f66"
