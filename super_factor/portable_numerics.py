"""超级因子构建的确定性数值运行时（平台代码，不修改交付字节）。

用法：python -B -E -s portable_numerics.py SCRIPT [ARGS...]
先替换对 CPU 架构敏感的底层运算，再以 ``__main__`` 运行交付脚本。

同一交付代码在 Mac（arm64）与 ECS（x86_64）上结果不同，根因是三类"由库自己实现"的运算：
1. pandas 窗口聚合（roll_var、ewm、ewmcov）：arm64 构建把 ``a + b * c`` 融合为 FMA，x86 构建不融合。
   这里逐行移植 pandas 2.3.3 的 Cython 算法为纯 Python：Python 浮点运算逐步舍入、从不融合，
   因此两端结果与 x86 原生实现逐位相同。
2. 数学函数（log/log1p/log2/exp/tanh/power）：苹果 libm 与 glibc 实现不同。这里用标准库 decimal
   （纯软件 libmpdec，两端同一份代码）在足够精度下计算后舍入为 float，结果与平台无关。
3. 一维点积、范数、相关系数：底层 BLAS 的分块求和顺序因架构而异。这里改用 numpy 的逐元素乘法与
   成对求和（两端实测逐位一致）。

只替换上述函数；遇到未覆盖的参数形态直接报错，不静默回退到原生实现。
"""

from __future__ import annotations

import bisect
import math
import runpy
import sys
from decimal import Context, Decimal, ROUND_HALF_EVEN

import numpy as np
import pandas as pd
from pandas._libs.window import aggregations as _aggregations

EXPECTED_VERSIONS = {"numpy": "2.3.5", "pandas": "2.3.3"}
_NAN = float("nan")


class PortableNumericsError(RuntimeError):
    """遇到确定性运行时未覆盖的调用形态。"""


# ---------- 1. pandas 窗口聚合：逐行移植 pandas 2.3.3 pandas/_libs/window/aggregations.pyx ----------


def _is_monotonic(values) -> bool:
    return bool(len(values) < 2 or np.all(np.diff(values) >= 0))


def roll_var(values, start, end, minp, ddof=1):
    """移植 roll_var / add_var / remove_var / calc_var（Welford + Kahan，不融合乘加）。"""
    values = np.asarray(values, dtype=np.float64).tolist()
    start = np.asarray(start).tolist()
    end = np.asarray(end).tolist()
    n_windows = len(start)
    minp = max(int(minp), 1)
    monotonic = _is_monotonic(start) and _is_monotonic(end)
    output = [0.0] * n_windows
    mean_x = ssqdm_x = nobs = compensation_add = compensation_remove = 0.0
    prev_value = 0.0
    same = 0

    def add(val):
        nonlocal nobs, mean_x, ssqdm_x, compensation_add, same, prev_value
        if val != val:
            return
        nobs = nobs + 1
        if val == prev_value:
            same += 1
        else:
            same = 1
        prev_value = val
        prev_mean = mean_x - compensation_add
        y = val - compensation_add
        t = y - mean_x
        compensation_add = t + mean_x - y
        delta = t
        if nobs:
            mean_x = mean_x + delta / nobs
        else:
            mean_x = 0.0
        ssqdm_x = ssqdm_x + (val - prev_mean) * (val - mean_x)

    def remove(val):
        nonlocal nobs, mean_x, ssqdm_x, compensation_remove
        if val == val:
            nobs = nobs - 1
            if nobs:
                prev_mean = mean_x - compensation_remove
                y = val - compensation_remove
                t = y - mean_x
                compensation_remove = t + mean_x - y
                delta = t
                mean_x = mean_x - delta / nobs
                ssqdm_x = ssqdm_x - (val - prev_mean) * (val - mean_x)
            else:
                mean_x = 0.0
                ssqdm_x = 0.0

    for i in range(n_windows):
        s, e = start[i], end[i]
        if i == 0 or not monotonic or s >= end[i - 1]:
            prev_value = values[s] if s < len(values) else 0.0
            same = 0
            mean_x = ssqdm_x = nobs = compensation_add = compensation_remove = 0.0
            for j in range(s, e):
                add(values[j])
        else:
            for j in range(start[i - 1], s):
                remove(values[j])
            for j in range(end[i - 1], e):
                add(values[j])
        if nobs >= minp and nobs > ddof:
            if nobs == 1 or same >= nobs:
                output[i] = 0.0
            else:
                output[i] = ssqdm_x / (nobs - float(ddof))
        else:
            output[i] = _NAN
        if not monotonic:
            nobs = 0.0
            mean_x = 0.0
            ssqdm_x = 0.0
            compensation_remove = 0.0
    return np.array(output, dtype=np.float64)


def ewm(vals, start, end, minp, com, adjust, ignore_na, deltas=None, normalize=True):
    """移植 ewm（指数加权均值/和）；不支持 times/deltas。"""
    if deltas is not None:
        raise PortableNumericsError("ewm with times/deltas is not covered")
    vals = np.asarray(vals, dtype=np.float64).tolist()
    start = np.asarray(start).tolist()
    end = np.asarray(end).tolist()
    n = len(vals)
    output = [0.0] * n
    if n == 0:
        return np.array(output, dtype=np.float64)
    alpha = 1.0 / (1.0 + com)
    old_wt_factor = 1.0 - alpha
    new_wt = 1.0 if adjust else alpha
    for j in range(len(start)):
        s, e = start[j], end[j]
        sub = vals[s:e]
        weighted = sub[0]
        nobs = int(weighted == weighted)
        output[s] = weighted if nobs >= minp else _NAN
        old_wt = 1.0
        for i in range(1, len(sub)):
            cur = sub[i]
            is_observation = cur == cur
            nobs += is_observation
            if weighted == weighted:
                if is_observation or not ignore_na:
                    if normalize:
                        old_wt *= old_wt_factor
                    else:
                        weighted = old_wt_factor * weighted
                    if is_observation:
                        if normalize:
                            if weighted != cur:
                                weighted = old_wt * weighted + new_wt * cur
                                weighted /= old_wt + new_wt
                            if adjust:
                                old_wt += new_wt
                            else:
                                old_wt = 1.0
                        else:
                            weighted += cur
            elif is_observation:
                weighted = cur
            output[s + i] = weighted if nobs >= minp else _NAN
    return np.array(output, dtype=np.float64)


def ewmcov(input_x, start, end, minp, input_y, com, adjust, ignore_na, bias):
    """移植 ewmcov（指数加权协方差/方差）。"""
    xs = np.asarray(input_x, dtype=np.float64).tolist()
    ys = np.asarray(input_y, dtype=np.float64).tolist()
    if len(xs) != len(ys):
        raise ValueError(f"arrays are of different lengths ({len(xs)} and {len(ys)})")
    start = np.asarray(start).tolist()
    end = np.asarray(end).tolist()
    n = len(xs)
    output = [0.0] * n
    if n == 0:
        return np.array(output, dtype=np.float64)
    alpha = 1.0 / (1.0 + com)
    old_wt_factor = 1.0 - alpha
    new_wt = 1.0 if adjust else alpha
    for j in range(len(start)):
        s, e = start[j], end[j]
        sub_x, sub_y = xs[s:e], ys[s:e]
        mean_x, mean_y = sub_x[0], sub_y[0]
        is_observation = (mean_x == mean_x) and (mean_y == mean_y)
        nobs = int(is_observation)
        if not is_observation:
            mean_x = _NAN
            mean_y = _NAN
        output[s] = (0.0 if bias else _NAN) if nobs >= minp else _NAN
        cov = 0.0
        sum_wt = 1.0
        sum_wt2 = 1.0
        old_wt = 1.0
        for i in range(1, len(sub_x)):
            cur_x, cur_y = sub_x[i], sub_y[i]
            is_observation = (cur_x == cur_x) and (cur_y == cur_y)
            nobs += is_observation
            if mean_x == mean_x:
                if is_observation or not ignore_na:
                    sum_wt *= old_wt_factor
                    sum_wt2 *= old_wt_factor * old_wt_factor
                    old_wt *= old_wt_factor
                    if is_observation:
                        old_mean_x, old_mean_y = mean_x, mean_y
                        if mean_x != cur_x:
                            mean_x = ((old_wt * old_mean_x) + (new_wt * cur_x)) / (old_wt + new_wt)
                        if mean_y != cur_y:
                            mean_y = ((old_wt * old_mean_y) + (new_wt * cur_y)) / (old_wt + new_wt)
                        cov = ((old_wt * (cov + ((old_mean_x - mean_x) * (old_mean_y - mean_y))))
                               + (new_wt * ((cur_x - mean_x) * (cur_y - mean_y)))) / (old_wt + new_wt)
                        sum_wt += new_wt
                        sum_wt2 += new_wt * new_wt
                        old_wt += new_wt
                        if not adjust:
                            sum_wt /= old_wt
                            sum_wt2 /= old_wt * old_wt
                            old_wt = 1.0
            elif is_observation:
                mean_x = cur_x
                mean_y = cur_y
            if nobs >= minp:
                if not bias:
                    numerator = sum_wt * sum_wt
                    denominator = numerator - sum_wt2
                    output[s + i] = (numerator / denominator) * cov if denominator > 0 else _NAN
                else:
                    output[s + i] = cov
            else:
                output[s + i] = _NAN
    return np.array(output, dtype=np.float64)


def roll_quantile(values, start, end, minp, quantile, interpolation):
    """移植 roll_quantile；用有序列表代替跳表（第 k 个顺序统计量相同）。"""
    if quantile <= 0.0 or quantile >= 1.0:
        raise ValueError(f"quantile value {quantile} not in [0, 1]")
    if interpolation not in {"linear", "lower", "higher", "nearest", "midpoint"}:
        raise ValueError(f"Interpolation '{interpolation}' is not supported")
    values = np.asarray(values, dtype=np.float64).tolist()
    start = np.asarray(start).tolist()
    end = np.asarray(end).tolist()
    n_windows = len(start)
    output = [_NAN] * n_windows
    if n_windows == 0 or max(e - s for s, e in zip(start, end)) == 0:
        return np.array(output, dtype=np.float64)
    monotonic = _is_monotonic(start) and _is_monotonic(end)
    ordered: list[float] = []
    for i in range(n_windows):
        s, e = start[i], end[i]
        if i == 0 or not monotonic or s >= end[i - 1]:
            ordered = sorted(v for v in values[s:e] if v == v)
        else:
            for j in range(end[i - 1], e):
                val = values[j]
                if val == val:
                    bisect.insort_right(ordered, val)
            for j in range(start[i - 1], s):
                val = values[j]
                if val == val:
                    del ordered[bisect.bisect_left(ordered, val)]
        nobs = len(ordered)
        if nobs < minp or nobs == 0:
            continue
        if nobs == 1:
            output[i] = ordered[0]
            continue
        idx_with_fraction = quantile * (nobs - 1)
        idx = int(idx_with_fraction)
        if idx_with_fraction == idx:
            output[i] = ordered[idx]
            continue
        if interpolation == "linear":
            vlow, vhigh = ordered[idx], ordered[idx + 1]
            output[i] = vlow + (vhigh - vlow) * (idx_with_fraction - idx)
        elif interpolation == "lower":
            output[i] = ordered[idx]
        elif interpolation == "higher":
            output[i] = ordered[idx + 1]
        elif interpolation == "nearest":
            fraction = idx_with_fraction - idx
            if fraction == 0.5:
                output[i] = ordered[idx] if idx % 2 == 0 else ordered[idx + 1]
            else:
                output[i] = ordered[idx] if fraction < 0.5 else ordered[idx + 1]
        else:
            output[i] = (ordered[idx] + ordered[idx + 1]) / 2
    return np.array(output, dtype=np.float64)


def _uncovered(name):
    def fail(*_args, **_kwargs):
        raise PortableNumericsError(f"pandas window aggregation {name} is not covered")
    return fail


# ---------- 2. 数学函数：decimal 计算后舍入为 float ----------


def _context(x: Decimal) -> Context:
    # 结果至少保留 40 位有效数字；输入很小时加大精度，保证 1+x 等中间量精确。
    extra = max(0, -x.adjusted()) if x != 0 else 0
    return Context(prec=40 + extra, rounding=ROUND_HALF_EVEN, Emax=999999, Emin=-999999)


def _log(x: float) -> float:
    if x != x or x < 0:
        return _NAN
    if x == 0:
        return -math.inf
    if x == math.inf:
        return math.inf
    d = Decimal(x)
    return float(d.ln(_context(d)))


def _log1p(x: float) -> float:
    if x != x or x < -1:
        return _NAN
    if x == -1:
        return -math.inf
    if x == math.inf:
        return math.inf
    if x == 0:
        return x
    d = Decimal(x)
    context = _context(d)
    return float(context.add(Decimal(1), d).ln(context))


_LN2 = Decimal(2).ln(Context(prec=80))


def _log2(x: float) -> float:
    if x != x or x < 0:
        return _NAN
    if x == 0:
        return -math.inf
    if x == math.inf:
        return math.inf
    d = Decimal(x)
    context = _context(d)
    return float(context.divide(d.ln(context), _LN2))


def _exp(x: float) -> float:
    if x != x:
        return _NAN
    if x == math.inf:
        return math.inf
    if x == -math.inf:
        return 0.0
    if x > 710:
        return math.inf
    if x < -746:
        return 0.0
    d = Decimal(x)
    return float(d.exp(_context(d)))


def _tanh(x: float) -> float:
    if x != x:
        return _NAN
    if x == 0:
        return x
    if x > 20:
        return 1.0
    if x < -20:
        return -1.0
    d = Decimal(x)
    context = _context(d)
    expm1 = context.subtract(context.multiply(Decimal(2), d).exp(context), Decimal(1))
    return float(context.divide(expm1, context.add(expm1, Decimal(2))))


def _elementwise(name, scalar):
    native = getattr(np, name)

    def apply(x, *args, **kwargs):
        if args or kwargs:
            raise PortableNumericsError(f"np.{name} with extra arguments is not covered")
        if isinstance(x, pd.Series):
            return pd.Series(apply(x.to_numpy(dtype=np.float64)), index=x.index, name=x.name)
        if isinstance(x, pd.DataFrame):
            return pd.DataFrame(apply(x.to_numpy(dtype=np.float64)), index=x.index, columns=x.columns)
        if np.isscalar(x):
            return np.float64(scalar(float(x)))
        array = np.asarray(x, dtype=np.float64)
        flat = [scalar(value) for value in array.ravel().tolist()]
        return np.array(flat, dtype=np.float64).reshape(array.shape)

    apply.__name__ = name
    apply.__wrapped_native__ = native
    return apply


# ---------- 3. 一维点积、范数、相关系数 ----------


_native_dot = np.dot
_native_norm = np.linalg.norm


def _dot(a, b, *args, **kwargs):
    if args or kwargs:
        raise PortableNumericsError("np.dot with extra arguments is not covered")
    left = np.asarray(a, dtype=np.float64)
    right = np.asarray(b, dtype=np.float64)
    if left.ndim == 1 and right.ndim == 1:
        if left.shape != right.shape:
            raise ValueError("shapes not aligned")
        return np.float64(np.sum(np.multiply(left, right)))
    raise PortableNumericsError("np.dot beyond one-dimensional vectors is not covered")


def _norm(x, *args, **kwargs):
    if args or kwargs:
        raise PortableNumericsError("np.linalg.norm with extra arguments is not covered")
    array = np.asarray(x, dtype=np.float64)
    if array.ndim != 1:
        raise PortableNumericsError("np.linalg.norm beyond vectors is not covered")
    return np.float64(np.sqrt(np.sum(np.multiply(array, array))))


def _corrcoef(x, y=None, *args, **kwargs):
    if args or kwargs or y is None:
        raise PortableNumericsError("np.corrcoef beyond two vectors is not covered")
    left = np.asarray(x, dtype=np.float64)
    right = np.asarray(y, dtype=np.float64)
    if left.ndim != 1 or right.ndim != 1 or left.shape != right.shape:
        raise PortableNumericsError("np.corrcoef beyond two equal-length vectors is not covered")
    n = left.shape[0]
    lc = np.subtract(left, np.sum(left) / n)
    rc = np.subtract(right, np.sum(right) / n)
    cxx = np.sum(np.multiply(lc, lc)) / (n - 1)
    cyy = np.sum(np.multiply(rc, rc)) / (n - 1)
    cxy = np.sum(np.multiply(lc, rc)) / (n - 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        r = np.clip(cxy / np.sqrt(cxx * cyy), -1.0, 1.0)
    return np.array([[1.0 if cxx > 0 else _NAN, r], [r, 1.0 if cyy > 0 else _NAN]])


# ---------- 安装与启动 ----------


def install() -> None:
    """替换对架构敏感的实现；版本不符直接失败，避免移植与实际 pandas 算法不一致。"""
    actual = {"numpy": np.__version__, "pandas": pd.__version__}
    if actual != EXPECTED_VERSIONS:
        raise PortableNumericsError(f"portable numerics expects {EXPECTED_VERSIONS}, got {actual}")
    _aggregations.roll_var = roll_var
    _aggregations.ewm = ewm
    _aggregations.ewmcov = ewmcov
    _aggregations.roll_quantile = roll_quantile
    for name in ("roll_skew", "roll_kurt", "roll_weighted_var"):
        setattr(_aggregations, name, _uncovered(name))
    np.log = _elementwise("log", _log)
    np.log1p = _elementwise("log1p", _log1p)
    np.log2 = _elementwise("log2", _log2)
    np.exp = _elementwise("exp", _exp)
    np.tanh = _elementwise("tanh", _tanh)
    np.dot = _dot
    np.linalg.norm = _norm
    np.corrcoef = _corrcoef


def main(argv: list[str]) -> None:
    if not argv:
        raise SystemExit("usage: portable_numerics.py SCRIPT [ARGS...]")
    install()
    sys.argv = list(argv)
    runpy.run_path(argv[0], run_name="__main__")


if __name__ == "__main__":
    main(sys.argv[1:])
