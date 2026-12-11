from __future__ import annotations

import argparse
import ast
import hashlib
import json
import math
import os
import re
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runner.field_metadata import load_field_catalog, semantic_field_label


TEMPLATE_PATH = Path(__file__).with_name("template.html")
DEFAULT_OUTPUT_PATH = Path(__file__).with_name("factor_panel.html")
METHOD_DIRECTORIES = {
    "GP": "gp",
    "SR": "sr",
    "QA": "quantaalpha",
}
DATA_MARKER = "__FACTOR_PANEL_DATA__"
PANEL_SCHEMA = "5.0"
PANEL_RUN_MODE = "direct_mining"
PANEL_TASK = "t1_bond_price_direction_proxy_zero_sign_3class"
SUPPORTED_TARGET_HORIZONS = (1, 5)
DISPLAY_TOP_PER_RUN = 10
DISPLAY_TRAIN_QUALITY_GATE = {
    "ic": 0.08,
    "directional_accuracy": 0.55,
    "coverage": 0.80,
    "trade_rate": 0.50,
}
DISPLAY_OOS_QUALITY_GATE = {
    "ic": 0.00,
    "directional_accuracy": 0.50,
    "coverage": 0.80,
    "trade_rate": 0.50,
}
UNEXPLAINABLE = "无法解释"
CURVE_FIELD_DESCRIPTIONS = {
    "CURVE__level": "五个国债期限收益率均值",
    "CURVE__slope_10y_1y": "10年与1年国债收益率期限利差",
    "CURVE__slope_10y_3y": "10年与3年国债收益率期限利差",
    "CURVE__curvature_1_5_10": "1年、5年、10年国债收益率曲率",
    "CURVE__twist_10y_1y_d1": "10年与1年期限利差的1日变化",
    "CURVE__twist_10y_1y_d5": "10年与1年期限利差的5日变化",
    "CURVE__residual_3y_local": "3年收益率相对1年与5年插值的局部残差",
    "CURVE__residual_5y_local": "5年收益率相对3年与7年插值的局部残差",
    "CURVE__residual_7y_local": "7年收益率相对5年与10年插值的局部残差",
    "CURVE__funding_dr007_range": "DR007日内最高价与最低价区间",
    "CURVE__funding_dr007_close_location": "DR007收盘价在日内区间中的标准化位置",
    "CURVE__funding_dr007_open_gap": "DR007开盘价相对上一交易日收盘价缺口",
}
UNARY_OPERATOR_TEXT = {
    "identity": "{value}",
    "raw": "{value}",
    "neg": "{value}的相反数",
    "abs": "{value}的绝对值",
    "sign": "{value}的正负方向",
    "signed_log": "{value}的保留符号对数",
    "signed_sqrt": "{value}的保留符号平方根",
    "signed_square": "{value}的保留符号平方",
    "tanh": "{value}的双曲正切压缩值",
    "positive_part": "{value}的正值部分",
    "negative_part": "{value}的负值部分",
}
WINDOW_OPERATOR_TEXT = {
    "lag": "{value}滞后{window}个交易日的值",
    "diff": "{value}的{window}个交易日差分",
    "pct": "{value}的{window}个交易日百分比变化",
    "acceleration": "{value}的{window}个交易日变化加速度",
    "mean": "{value}的{window}日均值",
    "median": "{value}的{window}日中位数",
    "std": "{value}的{window}日波动率",
    "rolling_var": "{value}的{window}日方差",
    "rolling_sum": "{value}的{window}日合计",
    "linear_decay": "{value}的{window}日线性衰减加权均值",
    "days_since_max": "{value}距{window}日窗口最高值出现的天数",
    "days_since_min": "{value}距{window}日窗口最低值出现的天数",
    "rolling_mad": "{value}的{window}日中位绝对偏差",
    "rolling_iqr": "{value}的{window}日四分位距",
    "rolling_skew": "{value}的{window}日偏度",
    "rolling_kurt": "{value}的{window}日超额峰度",
    "volatility_change": "{value}的{window}日波动率变化",
    "zscore": "{value}的{window}日标准分数",
    "rank": "{value}在{window}日窗口内的百分位排名",
    "ema": "{value}的{window}日指数移动平均",
    "ewm_std": "{value}的{window}日指数加权波动率",
    "ema_deviation": "{value}相对{window}日指数移动平均的偏离",
    "slope": "{value}的{window}日线性趋势斜率",
    "trend_strength": "{value}的{window}日趋势强度",
    "mean_reversion": "{value}相对{window}日均值的偏离",
    "range_position": "{value}在{window}日高低区间中的相对位置",
    "robust_zscore": "{value}的{window}日稳健标准分数",
    "volatility_ratio": "{value}的{window}日短期与长期波动率之比",
    "autocorr": "{value}的{window}日一阶自相关",
    "rolling_min": "{value}的{window}日最低值",
    "rolling_max": "{value}的{window}日最高值",
}
BINARY_OPERATOR_TEXT = {
    "add": "{left}与{right}之和",
    "sub": "{left}减去{right}",
    "mul": "{left}与{right}的乘积",
    "div": "{left}相对{right}的比值",
    "relative_spread": "{left}与{right}的相对价差",
    "minimum": "{left}与{right}中的较小值",
    "maximum": "{left}与{right}中的较大值",
    "signed_compare": "{left}与{right}的方向比较",
    "cross_signal": "{left}与{right}的交叉信号",
    "regime_gate": "由{right}控制是否启用的{left}",
}
ROLLING_BINARY_OPERATOR_TEXT = {
    "normalized_spread": "{left}与{right}之差的{window}滚动波动率标准化值",
    "rolling_corr": "{left}与{right}的{window}滚动相关性",
    "rolling_cov": "{left}与{right}的{window}滚动协方差",
    "rolling_residual": "{left}相对{right}的{window}滚动回归残差",
    "rolling_beta": "{left}相对{right}的{window}滚动回归系数",
    "rolling_alpha": "{left}相对{right}的{window}滚动回归截距",
    "rolling_r2": "{left}与{right}的{window}滚动回归拟合优度",
    "rolling_ols_residual": "{left}相对{right}的{window}滚动最小二乘残差",
}
FACTOR_CONSTRUCTION_NAMES = {
    "raw": "原始",
    "identity": "原始",
    "neg": "反向",
    "abs": "幅度",
    "sign": "方向",
    "positive_part": "方向筛选",
    "negative_part": "方向筛选",
    "add": "综合",
    "mul": "交互",
    "sub": "价差",
    "div": "比值",
    "relative_spread": "价差",
    "normalized_spread": "价差",
    "minimum": "极值",
    "maximum": "极值",
    "rolling_corr": "联动",
    "rolling_cov": "联动",
    "rolling_residual": "联动",
    "rolling_beta": "联动",
    "rolling_alpha": "联动",
    "rolling_r2": "联动",
    "rolling_ols_residual": "联动",
    "std": "波动",
    "rolling_var": "波动",
    "rolling_mad": "波动",
    "volatility_change": "波动",
    "volatility_ratio": "波动",
    "ewm_std": "波动",
    "diff": "趋势",
    "pct": "趋势",
    "acceleration": "趋势",
    "slope": "趋势",
    "trend_strength": "趋势",
    "lag": "时滞",
    "mean": "平滑",
    "median": "平滑",
    "ema": "平滑",
    "zscore": "偏离",
    "robust_zscore": "偏离",
    "rank": "位置",
    "range_position": "位置",
    "mean_reversion": "偏离",
    "ema_deviation": "偏离",
}
FACTOR_THEME_ORDER = (
    "资金面",
    "利率曲线",
    "宏观",
    "商品",
    "权益",
    "技术指标",
    "其他指标",
)


def _preferred_field_name(row: dict[str, Any], field: str) -> str | None:
    return semantic_field_label(row, field)


def _factor_field_names(root: Path) -> dict[str, str]:
    names = dict(CURVE_FIELD_DESCRIPTIONS)
    for field, row in load_field_catalog(root / "data").items():
        name = _preferred_field_name(row, field)
        if name:
            names[field] = name

    config_path = root / "config" / "project.json"
    if config_path.is_file():
        try:
            project = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            project = {}
        targets = project.get("targets") if isinstance(project, dict) else None
        if isinstance(targets, dict):
            target_label = "价格" if project.get("target_kind") == "price" else "收益率"
            for tenor, field in targets.items():
                if field:
                    names[str(field)] = f"{str(tenor).upper()}国债{target_label}收盘值"

    for tenor in ("1y", "3y", "5y", "7y", "10y"):
        for horizon in (1, 5):
            names.setdefault(
                f"CURVE__{tenor}_d{horizon}",
                f"{tenor.upper()}国债收益率{horizon}个交易日变化",
            )
    return names


DISPLAY_ONLY_FIELD_ALIASES = {
    "M__G0122156": "月频指标（G0122156，待补充字段字典）",
}


def _fallback_field_name(field: str) -> str:
    if field.startswith("M__"):
        frequency = "月频"
        code = field[3:]
    elif field.startswith("W__"):
        frequency = "周频"
        code = field[3:]
    else:
        frequency = ""
        code = field
    return f"{frequency}指标（{code}，待补充字段字典）"


def _field_display_name(field: str, field_names: dict[str, str]) -> str:
    return (
        field_names.get(field)
        or DISPLAY_ONLY_FIELD_ALIASES.get(field)
        or _fallback_field_name(field)
    )


def _formula_fields(node: ast.AST) -> set[str]:
    """Return data fields without mistaking function names for fields."""
    fields: set[str] = set()

    class FormulaFieldVisitor(ast.NodeVisitor):
        def visit_Call(self, item: ast.Call) -> None:
            for argument in item.args:
                self.visit(argument)
            for keyword in item.keywords:
                self.visit(keyword.value)

        def visit_Name(self, item: ast.Name) -> None:
            fields.add(item.id)

        def visit_Constant(self, item: ast.Constant) -> None:
            if (
                isinstance(item.value, int)
                and not isinstance(item.value, bool)
                and abs(item.value) >= 10_000_000
            ):
                fields.add(str(item.value))

    FormulaFieldVisitor().visit(node)
    return fields


def display_factor_formula(formula: str, field_names: dict[str, str]) -> str:
    """Replace opaque dataset codes in the presentation layer only."""
    try:
        expression = ast.parse(formula, mode="eval")
    except (SyntaxError, TypeError, ValueError):
        return formula
    aliases = {
        field: _field_display_name(field, field_names)
        for field in _formula_fields(expression.body)
    }
    displayed = formula
    for field in sorted(aliases, key=len, reverse=True):
        displayed = re.sub(
            rf"(?<![A-Za-z0-9_]){re.escape(field)}(?![A-Za-z0-9_])",
            lambda _match, name=aliases[field]: f"[{name}]",
            displayed,
        )
    return displayed


def _describe_formula_node(
    node: ast.AST,
    field_names: dict[str, str],
) -> tuple[str, set[str]] | None:
    if isinstance(node, ast.Name):
        return f"“{_field_display_name(node.id, field_names)}”", {node.id}
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        if isinstance(node.value, bool):
            return None
        if isinstance(node.value, int) and abs(node.value) >= 10_000_000:
            field = str(node.value)
            return f"“{_field_display_name(field, field_names)}”", {field}
        return str(node.value), set()
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
        return None
    if node.keywords:
        return None

    operator = node.func.id
    described = [_describe_formula_node(argument, field_names) for argument in node.args]
    if any(item is None for item in described):
        return None
    arguments = [item for item in described if item is not None]
    texts = [item[0] for item in arguments]
    fields = set().union(*(item[1] for item in arguments))

    if (
        operator in UNARY_OPERATOR_TEXT
        and len(texts) in {1, 2}
        and (len(texts) == 1 or not arguments[1][1])
    ):
        return UNARY_OPERATOR_TEXT[operator].format(value=texts[0]), fields
    if operator in WINDOW_OPERATOR_TEXT and len(texts) == 2 and not arguments[1][1]:
        return WINDOW_OPERATOR_TEXT[operator].format(
            value=texts[0],
            window=texts[1],
        ), fields
    if operator in BINARY_OPERATOR_TEXT and len(texts) == 2:
        return BINARY_OPERATOR_TEXT[operator].format(
            left=texts[0],
            right=texts[1],
        ), fields
    if operator in ROLLING_BINARY_OPERATOR_TEXT and len(texts) in {2, 3}:
        if len(texts) == 3 and arguments[2][1]:
            return None
        window = f"{texts[2]}日" if len(texts) == 3 else "滚动"
        return ROLLING_BINARY_OPERATOR_TEXT[operator].format(
            left=texts[0],
            right=texts[1],
            window=window,
        ), fields
    return None


def _known_formula_fields(node: ast.AST, field_names: dict[str, str]) -> set[str]:
    return _formula_fields(node)


def explain_factor_formula(formula: str, field_names: dict[str, str]) -> str:
    try:
        expression = ast.parse(formula, mode="eval")
    except (SyntaxError, TypeError, ValueError):
        return UNEXPLAINABLE
    described = _describe_formula_node(expression.body, field_names)
    if described is None or not described[1]:
        fields = _known_formula_fields(expression.body, field_names)
        if not fields:
            return UNEXPLAINABLE
        field_text = "、".join(
            f"“{_field_display_name(field, field_names)}”"
            for field in sorted(fields)
        )
        return f"使用{field_text}构造的统计因子；具体算子链见公式，经济因果关系需另行验证。"

    text, fields = described
    has_funding = any(field.startswith("DR007") for field in fields)
    has_bond = any(
        field.startswith("CURVE__")
        or re.fullmatch(r"TB(?:0|1|3|5|7)YWI(?:0C|PC)", field)
        for field in fields
    )
    if has_funding and has_bond:
        scope = "用于同时刻画银行间资金面与国债收益率或活跃券变化"
    elif has_funding:
        scope = "用于刻画银行间资金价格或成交变化"
    elif has_bond:
        scope = "用于刻画国债收益率曲线或活跃券变化"
    else:
        scope = "这是已识别经济指标的统计组合，经济因果关系需另行验证"
    return f"{text}；{scope}。"


def _formula_profile(
    formula: str,
    field_names: dict[str, str],
) -> tuple[str, set[str], bool]:
    try:
        expression = ast.parse(formula, mode="eval")
    except (SyntaxError, TypeError, ValueError):
        return "", set(), False
    root_operator = (
        expression.body.func.id
        if isinstance(expression.body, ast.Call)
        and isinstance(expression.body.func, ast.Name)
        else ""
    )
    described = _describe_formula_node(expression.body, field_names)
    if described is None or not described[1]:
        fields = _known_formula_fields(expression.body, field_names)
        return root_operator, fields, bool(fields)
    return root_operator, described[1], True


def _field_theme(field: str, field_names: dict[str, str]) -> str:
    name = field_names.get(field, "")
    normalized = f"{field} {name}".upper()
    if any(
        token in normalized
        for token in ("DR007", "DR001", "FR007", "FR001", "R001", "公开市场操作", "同业存单")
    ):
        return "资金面"
    if field.startswith("CURVE__") or any(
        token in name for token in ("国债收益率", "活跃券", "期限利差", "收益率曲线")
    ):
        return "利率曲线"
    if any(token in normalized for token in ("ATR", "CCI", "DIF", "MACD")):
        return "技术指标"
    if any(
        token in name
        for token in ("PMI", "CPI", "PPI", "GDP", "社融", "货币供应", "逆回购")
    ):
        return "宏观"
    if any(
        token in name
        for token in ("现货价", "库存量", "产能", "焦炭", "煤炭", "橡胶", "化工")
    ):
        return "商品"
    if any(token in normalized for token in ("申万", "STOXX", "股票", "权益")):
        return "权益"
    return "其他指标"


def _factor_theme(
    fields: set[str],
    field_names: dict[str, str],
    explainable: bool,
) -> str:
    if not explainable:
        return "未解释字段"
    themes = {
        _field_theme(field, field_names)
        for field in fields
    }
    ordered = [theme for theme in FACTOR_THEME_ORDER if theme in themes]
    if len(ordered) == 1:
        return ordered[0]
    if len(ordered) == 2:
        return "与".join(ordered)
    return "跨市场组合"


def _standardize_factor_names(
    factors: list[dict[str, Any]],
    field_names: dict[str, str],
) -> None:
    counters: dict[str, int] = {}
    for factor in factors:
        root_operator, fields, explainable = _formula_profile(
            str(factor.get("formula") or ""),
            field_names,
        )
        theme = _factor_theme(fields, field_names, explainable)
        construction = FACTOR_CONSTRUCTION_NAMES.get(root_operator, "组合")
        tenor = str(factor.get("target_tenor") or "unknown").upper()
        method = str(factor.get("method") or "unknown").upper()
        prefix = f"{tenor}-{method}-{theme}-{construction}"
        counters[prefix] = counters.get(prefix, 0) + 1
        factor["factor_name"] = f"{prefix}-{counters[prefix]:03d}"


def _result_paths(root: Path) -> list[Path]:
    paths: list[Path] = []
    for directory in METHOD_DIRECTORIES.values():
        result_dir = root / "results" / directory
        if result_dir.exists():
            paths.extend(sorted(result_dir.glob("*.json")))
    return paths


def collect_panel_status(root: Path = ROOT) -> dict[str, Any]:
    """Return a cheap file fingerprint for live-panel change detection."""
    root = root.resolve()
    digest = hashlib.sha256()
    paths = _result_paths(root)
    latest_mtime_ns = 0
    for path in paths:
        stat = path.stat()
        latest_mtime_ns = max(latest_mtime_ns, stat.st_mtime_ns)
        digest.update(_relative_source(path, root).encode("utf-8"))
        digest.update(b"\x1f")
        digest.update(str(stat.st_size).encode("ascii"))
        digest.update(b"\x1f")
        digest.update(str(stat.st_mtime_ns).encode("ascii"))
        digest.update(b"\x1e")
    return {
        "source_fingerprint": digest.hexdigest(),
        "result_file_count": len(paths),
        "latest_mtime_ns": latest_mtime_ns,
    }


def _json_for_html(value: Any) -> str:
    """Serialize JSON without allowing values to terminate the data script tag."""
    return (
        json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _relative_source(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.name


def _finite_number(value: Any) -> float | None:
    if not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _pearson(rows: list[dict[str, Any]]) -> float | None:
    pairs = [
        (float(row["signal"]), float(row["target"]))
        for row in rows
        if _finite_number(row.get("signal")) is not None
        and _finite_number(row.get("target")) is not None
    ]
    if len(pairs) < 3:
        return None
    xs, ys = zip(*pairs)
    mean_x = sum(xs) / len(xs)
    mean_y = sum(ys) / len(ys)
    numerator = sum((x - mean_x) * (y - mean_y) for x, y in pairs)
    denominator = math.sqrt(
        sum((x - mean_x) ** 2 for x in xs)
        * sum((y - mean_y) ** 2 for y in ys)
    )
    return numerator / denominator if denominator else None


def _binary_auc(rows: list[dict[str, Any]]) -> float | None:
    usable = [
        row
        for row in rows
        if int(row.get("actual") or 0) != 0
        and _finite_number(row.get("signal")) is not None
    ]
    ranked = sorted(
        (float(row["signal"]), int(row["actual"]) > 0) for row in usable
    )
    positive_count = sum(is_positive for _, is_positive in ranked)
    negative_count = len(ranked) - positive_count
    if not positive_count or not negative_count:
        return None
    positive_rank_sum = 0.0
    position = 0
    while position < len(ranked):
        end = position + 1
        while end < len(ranked) and ranked[end][0] == ranked[position][0]:
            end += 1
        average_rank = ((position + 1) + end) / 2.0
        positive_rank_sum += average_rank * sum(
            is_positive for _, is_positive in ranked[position:end]
        )
        position = end
    mann_whitney = positive_rank_sum - positive_count * (positive_count + 1) / 2.0
    return mann_whitney / (positive_count * negative_count)


def _merged_train_view(
    metrics: dict[str, Any],
    observations: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Merge legacy 2023 train and 2024 validation into one training view."""
    if not isinstance(metrics.get("validation"), dict):
        return metrics, observations

    train_rows = observations.get("train", [])
    validation_rows = observations.get("validation", [])
    train_rows = train_rows if isinstance(train_rows, list) else []
    validation_rows = validation_rows if isinstance(validation_rows, list) else []
    rows_by_date: dict[str, dict[str, Any]] = {}
    for row in [*train_rows, *validation_rows]:
        if isinstance(row, dict) and row.get("date") is not None:
            rows_by_date.setdefault(str(row["date"]), row)
    rows = [rows_by_date[date] for date in sorted(rows_by_date)]

    train_metrics = metrics.get("train", {})
    validation_metrics = metrics.get("validation", {})
    if len(rows) < 3:
        merged_metrics = {
            "train": train_metrics,
            **({"oos": metrics["oos"]} if isinstance(metrics.get("oos"), dict) else {}),
        }
        merged_observations = {
            "train": rows,
            **(
                {"oos": observations["oos"]}
                if isinstance(observations.get("oos"), list)
                else {}
            ),
        }
        return merged_metrics, merged_observations
    acted = [row for row in rows if int(row.get("predicted") or 0) != 0]
    correct = [row for row in acted if bool(row.get("correct"))]
    train_dates = {str(row.get("date")) for row in train_rows if isinstance(row, dict)}
    validation_dates = {
        str(row.get("date")) for row in validation_rows if isinstance(row, dict)
    }
    if train_dates & validation_dates:
        coverage = _finite_number(train_metrics.get("coverage"))
    else:
        paired_total = 0.0
        target_total = 0.0
        for split_metrics in (train_metrics, validation_metrics):
            n_obs = _finite_number(split_metrics.get("n_obs"))
            split_coverage = _finite_number(split_metrics.get("coverage"))
            if n_obs is not None and split_coverage is not None and split_coverage > 0:
                paired_total += n_obs
                target_total += n_obs / split_coverage
        coverage = paired_total / target_total if target_total else None

    merged_train = {
        "ic": _pearson(rows),
        "auc": _binary_auc(rows),
        "directional_accuracy": len(correct) / len(acted) if acted else None,
        "trade_rate": len(acted) / len(rows) if rows else None,
        "coverage": coverage,
        "n_obs": len(rows),
        "directional_n_obs": len(acted),
    }
    merged_metrics = {
        "train": merged_train,
        **({"oos": metrics["oos"]} if isinstance(metrics.get("oos"), dict) else {}),
    }
    merged_observations = {
        "train": rows,
        **(
            {"oos": observations["oos"]}
            if isinstance(observations.get("oos"), list)
            else {}
        ),
    }
    return merged_metrics, merged_observations


def _monthly_direction_metrics(
    rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("date") is None:
            continue
        month = str(row["date"])[:7]
        groups.setdefault(month, []).append(row)
    result: list[dict[str, Any]] = []
    for month in sorted(groups, reverse=True):
        records = groups[month]
        acted = [row for row in records if int(row.get("predicted") or 0) != 0]
        correct = [row for row in acted if bool(row.get("correct"))]
        result.append(
            {
                "month": month,
                "ic": _pearson(records),
                "auc": _binary_auc(records),
                "directional_accuracy": (
                    len(correct) / len(acted) if acted else None
                ),
                "trade_rate": len(acted) / len(records) if records else None,
                "n_obs": len(records),
            }
        )
    return result


def _compact_factor_observations(factor: dict[str, Any]) -> None:
    observations = factor.get("observations", {})
    monthly: dict[str, list[dict[str, Any]]] = {}
    compact: dict[str, list[dict[str, Any]]] = {}
    for split, rows in observations.items():
        if not isinstance(rows, list):
            continue
        monthly[split] = _monthly_direction_metrics(rows)
        compact[split] = [
            {
                "date": row.get("date"),
                "predicted": row.get("predicted"),
                "actual": row.get("actual"),
                "acted": bool(row.get("acted")),
                "correct": bool(row.get("correct")),
            }
            for row in rows
            if isinstance(row, dict)
        ]
    factor["monthly_metrics"] = monthly
    factor["observations"] = compact


def _split_display_score(metrics: dict[str, Any]) -> float:
    ic = _finite_number(metrics.get("ic"))
    accuracy = _finite_number(metrics.get("directional_accuracy"))
    if ic is None or accuracy is None:
        return -math.inf
    return (
        (4.0 / 7.0) * ic
        + (3.0 / 7.0) * (2.0 * accuracy - 1.0)
    )


def _display_score(factor: dict[str, Any]) -> float:
    metrics = factor.get("metrics", {})
    train_score = _split_display_score(metrics.get("train", {}))
    oos_score = _split_display_score(metrics.get("oos", {}))
    if not math.isfinite(train_score):
        train_score = _finite_number(factor.get("selection_score")) or 0.0
    score = min(train_score, oos_score) if math.isfinite(oos_score) else train_score
    return score - 0.001 * float(factor.get("complexity") or 0)


def _passes_split_gate(
    factor: dict[str, Any],
    split: str,
    gate: dict[str, float],
) -> bool:
    metrics = factor.get("metrics", {}).get(split, {})
    return all(
        (value := _finite_number(metrics.get(name))) is not None
        and value >= threshold
        for name, threshold in gate.items()
    )


def _quality_status(factor: dict[str, Any]) -> tuple[str, str]:
    has_oos = isinstance(factor.get("metrics", {}).get("oos"), dict)
    oos_good = _passes_split_gate(factor, "oos", DISPLAY_OOS_QUALITY_GATE)
    curated = factor.get("curation_selected") is True
    if curated and oos_good:
        return "llm_curated_oos_good", "LLM精选 · OOS达标"
    if curated and has_oos:
        return "llm_curated_oos_weak", "LLM精选 · OOS偏弱"
    if curated:
        return "llm_curated_oos_missing", "LLM精选 · 待OOS"
    if oos_good:
        return "train_good_oos_good", "训练优质 · OOS达标"
    if has_oos:
        return "train_good_oos_weak", "训练优质 · OOS偏弱"
    return "train_good_oos_missing", "训练优质 · 待OOS"


def _select_run_factors(factors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if any(factor.get("curation_selected") is True for factor in factors):
        selected = [
            factor
            for factor in factors
            if factor.get("curation_selected") is True
            and (_finite_number(factor.get("selection_score")) or 0.0) > 0
        ]
    else:
        selected = [
            factor
            for factor in factors
            if _passes_split_gate(
                factor,
                "train",
                DISPLAY_TRAIN_QUALITY_GATE,
            )
        ]
    best_by_formula: dict[str, dict[str, Any]] = {}
    for factor in selected:
        score = _display_score(factor)
        factor["display_score"] = score
        incumbent = best_by_formula.get(factor["formula"])
        if incumbent is None or score > float(incumbent["display_score"]):
            best_by_formula[factor["formula"]] = factor
    ranked = sorted(
        best_by_formula.values(),
        key=lambda item: (-float(item["display_score"]), item["formula"]),
    )
    return ranked if any(
        factor.get("curation_selected") is True for factor in factors
    ) else ranked[:DISPLAY_TOP_PER_RUN]


def _deduplicate_display_factors(
    factors: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    best_by_formula: dict[tuple[int, str, str], dict[str, Any]] = {}
    for factor in factors:
        key = (
            factor["target_horizon"],
            factor["target_tenor"],
            factor["formula"],
        )
        incumbent = best_by_formula.get(key)
        preference = (
            isinstance(factor.get("metrics", {}).get("oos"), dict),
            bool(factor.get("oos_reassessed")),
            factor.get("curation_selected") is True,
            float(factor.get("display_score") or -math.inf),
        )
        incumbent_preference = (
            isinstance(incumbent.get("metrics", {}).get("oos"), dict),
            bool(incumbent.get("oos_reassessed")),
            incumbent.get("curation_selected") is True,
            float(incumbent.get("display_score") or -math.inf),
        ) if incumbent is not None else None
        if incumbent is None or preference > incumbent_preference:
            best_by_formula[key] = factor
    return list(best_by_formula.values())


def _normalize_run(
    payload: dict[str, Any],
    source_path: Path,
    root: Path,
) -> dict[str, Any]:
    run = payload.get("run")
    run = run if isinstance(run, dict) else {}
    parameters = payload.get("parameters")
    runtime_scope = payload.get("runtime_scope")
    runtime_scope = runtime_scope if isinstance(runtime_scope, dict) else {}
    project_config = payload.get("project_config")
    project_config = project_config if isinstance(project_config, dict) else {}
    classification = project_config.get("classification")
    classification = classification if isinstance(classification, dict) else {}
    task = str(
        payload.get("task")
        or classification.get("task")
        or "legacy_binary_with_abstention"
    )
    task_match = re.fullmatch(
        r"t(\d+)_bond_price_direction_proxy_zero_sign_3class", task
    )
    target_horizon = int(
        payload.get("target_horizon")
        or run.get("target_horizon")
        or runtime_scope.get("target_horizon")
        or project_config.get("target_horizon")
        or (task_match.group(1) if task_match else 1)
    )
    run_mode = str(run.get("run_mode") or "unknown")
    run_id = str(run.get("run_id") or source_path.stem)
    factor_library_suffix = str(
        runtime_scope.get("factor_library_suffix")
        or run.get("factor_library_suffix")
        or ""
    ).strip()
    curation = payload.get("curation")
    curation = curation if isinstance(curation, dict) else {}
    return {
        "schema_version": str(payload.get("schema_version") or "unknown"),
        "task": task,
        "target_horizon": target_horizon,
        "horizon_tag": str(
            payload.get("horizon_tag")
            or run.get("horizon_tag")
            or runtime_scope.get("horizon_tag")
            or f"T+{target_horizon}"
        ),
        "run_mode": run_mode,
        "run_id": run_id,
        "method": str(run.get("method") or source_path.parent.name).upper(),
        "status": str(run.get("status") or "unknown"),
        "started_at": run.get("started_at"),
        "finished_at": run.get("finished_at"),
        "duration_seconds": run.get("duration_seconds"),
        "git_branch": run.get("git_branch"),
        "git_commit": run.get("git_commit"),
        "parameter_sha256": run.get("parameter_sha256"),
        "evaluate_oos": run.get("evaluate_oos"),
        "factor_library_name": factor_library_suffix or run_id,
        "factor_library_suffix": factor_library_suffix or None,
        "initial_direction": (
            runtime_scope.get("initial_direction")
            or run.get("initial_direction")
        ),
        "target_tenor": (
            runtime_scope.get("target_tenor")
            or run.get("target_tenor")
            or (parameters.get("target_tenor") if isinstance(parameters, dict) else None)
        ),
        "parameters": parameters if isinstance(parameters, dict) else {},
        "project_config": project_config,
        "data_summary": (
            payload["data_summary"]
            if isinstance(payload.get("data_summary"), dict)
            else {}
        ),
        "summary": (
            payload["summary"] if isinstance(payload.get("summary"), dict) else {}
        ),
        "error": payload.get("error"),
        "is_curated_library": curation.get("active_library") is True,
        "curation": curation,
        "source_file": _relative_source(source_path, root),
    }


def _normalize_factor(
    factor: dict[str, Any],
    run: dict[str, Any],
    position: int,
    field_names: dict[str, str],
) -> dict[str, Any]:
    formula = str(factor.get("formula") or "")
    factor_name = str(
        factor.get("factor_name")
        or f"{run['method']}_{factor.get('target_tenor') or 'unknown'}_{position:03d}"
    )
    target_horizon = int(
        factor.get("target_horizon") or run.get("target_horizon") or 1
    )
    horizon_tag = str(
        factor.get("horizon_tag")
        or run.get("horizon_tag")
        or f"T+{target_horizon}"
    )
    identity = "\x1f".join(
        (
            str(run["run_id"]), horizon_tag, factor_name,
            str(position), formula,
        )
    )
    metrics = factor.get("metrics")
    metrics = metrics if isinstance(metrics, dict) else {}
    observations = factor.get("observations")
    observations = observations if isinstance(observations, dict) else {}
    metrics, observations = _merged_train_view(metrics, observations)
    signal_rule = factor.get("signal_rule")
    signal_rule = signal_rule if isinstance(signal_rule, dict) else {}
    task = str(factor.get("task") or run["task"])
    return {
        "record_id": hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16],
        "run_id": run["run_id"],
        "factor_library_name": run["factor_library_name"],
        "method": run["method"],
        "factor_name": factor_name,
        "original_factor_name": factor_name,
        "target_tenor": str(
            factor.get("target_tenor")
            or run["parameters"].get("target_tenor")
            or "unknown"
        ),
        "target_horizon": target_horizon,
        "horizon_tag": horizon_tag,
        "tags": list(dict.fromkeys([
            horizon_tag,
            *(
                str(tag) for tag in factor.get("tags", [])
                if str(tag).strip()
            ),
        ])),
        "rank": factor.get("rank"),
        "formula": formula,
        "formula_display": display_factor_formula(formula, field_names),
        "economic_explanation": explain_factor_formula(formula, field_names),
        "formula_id": hashlib.sha256(formula.encode("utf-8")).hexdigest()[:12],
        "specification": (
            factor["specification"]
            if isinstance(factor.get("specification"), dict)
            else {}
        ),
        "complexity": factor.get("complexity"),
        "postprocess": str(factor.get("postprocess") or "identity"),
        "derived_from": factor.get("derived_from"),
        "task": task,
        "signal_rule": signal_rule,
        "orientation": signal_rule.get("orientation", factor.get("orientation")),
        "threshold": factor.get("threshold"),
        "search_details": (
            factor["search_details"]
            if isinstance(factor.get("search_details"), dict)
            else {}
        ),
        "curation_selected": (
            run.get("is_curated_library") is True
            and factor.get("curation_selected") is True
        ),
        "curation_rank": factor.get("curation_rank"),
        "selection_score": _finite_number(factor.get("selection_score")),
        "oos_reassessed": bool(
            factor.get("oos_reassessment")
            or run.get("curation", {}).get("oos_reassessed")
        ),
        "source_run_id": factor.get("source_run_id"),
        "source_result": factor.get("source_result"),
        "metrics": metrics,
        "observations": observations,
        "started_at": run.get("started_at"),
        "source_file": run["source_file"],
    }


def _panel_rejection_reason(run: dict[str, Any]) -> str | None:
    """Return why a Result cannot enter the active research panel."""
    if run["schema_version"] != PANEL_SCHEMA:
        return f"schema_version must be {PANEL_SCHEMA}, got {run['schema_version']}"
    if run["status"] != "completed":
        return f"run.status must be completed, got {run['status']}"
    if run["run_mode"] != PANEL_RUN_MODE:
        return f"run_mode must be {PANEL_RUN_MODE}, got {run['run_mode']}"
    horizon = int(run.get("target_horizon") or 1)
    if horizon not in SUPPORTED_TARGET_HORIZONS:
        return f"target_horizon must be 1 or 5, got {horizon}"
    expected_task = f"t{horizon}_bond_price_direction_proxy_zero_sign_3class"
    if run["task"] != expected_task:
        return f"task must be {expected_task}, got {run['task']}"
    return None


def collect_panel_data(root: Path = ROOT) -> dict[str, Any]:
    """Collect current three-class Result JSON without modifying experiment outputs."""
    root = root.resolve()
    runs: list[dict[str, Any]] = []
    factors: list[dict[str, Any]] = []
    warnings: list[dict[str, str]] = []
    field_names = _factor_field_names(root)

    for method, directory in METHOD_DIRECTORIES.items():
        result_dir = root / "results" / directory
        if not result_dir.exists():
            continue
        for path in sorted(result_dir.glob("*.json")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("JSON root is not an object")
                run = _normalize_run(payload, path, root)
                raw_factors = payload.get("factors")
                if not isinstance(raw_factors, list):
                    raw_factors = []
                rejection_reason = _panel_rejection_reason(run)
                if rejection_reason:
                    warnings.append(
                        {
                            "source_file": run["source_file"],
                            "message": f"excluded: {rejection_reason}",
                        }
                    )
                    continue
                normalized_factors: list[dict[str, Any]] = []
                for position, factor in enumerate(raw_factors, start=1):
                    if not isinstance(factor, dict):
                        warnings.append(
                            {
                                "source_file": run["source_file"],
                                "message": f"factor #{position} is not an object",
                            }
                        )
                        continue
                    normalized_factors.append(
                        _normalize_factor(factor, run, position, field_names)
                    )
                display_factors = _select_run_factors(normalized_factors)
                if not display_factors:
                    continue
                run.pop("run_mode", None)
                run["generated_factor_count"] = len(normalized_factors)
                runs.append(run)
                factors.extend(display_factors)
            except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
                warnings.append(
                    {
                        "source_file": _relative_source(path, root),
                        "message": f"{type(exc).__name__}: {exc}",
                    }
                )

    formula_counts: dict[tuple[str, int, str, str], int] = {}
    for factor in factors:
        key = (
            factor["task"], factor["target_horizon"],
            factor["target_tenor"], factor["formula"],
        )
        formula_counts[key] = formula_counts.get(key, 0) + 1
    factors = _deduplicate_display_factors(factors)
    for factor in factors:
        factor["formula_occurrences"] = formula_counts[
            (
                factor["task"], factor["target_horizon"],
                factor["target_tenor"], factor["formula"],
            )
        ]
        factor["quality_status"], factor["quality_label"] = _quality_status(
            factor
        )
        _compact_factor_observations(factor)

    factor_counts: dict[str, int] = {}
    for factor in factors:
        factor_counts[factor["run_id"]] = factor_counts.get(factor["run_id"], 0) + 1
    runs = [run for run in runs if run["run_id"] in factor_counts]
    for run in runs:
        run["factor_count"] = factor_counts[run["run_id"]]
        run["suppressed_factor_count"] = (
            int(run["generated_factor_count"]) - run["factor_count"]
        )
    runs.sort(key=lambda item: (str(item.get("started_at") or ""), item["run_id"]))
    factors.sort(
        key=lambda item: (
            0 if item["quality_status"].endswith("oos_good") else 1,
            -float(item["display_score"]),
            item["target_horizon"],
            item["target_tenor"],
            item["formula"],
        )
    )
    _standardize_factor_names(factors, field_names)
    panel_status = collect_panel_status(root)
    return {
        "schema_version": "factor-panel-1.0",
        "generated_at": datetime.now().astimezone().isoformat(),
        "source_fingerprint": panel_status["source_fingerprint"],
        "source_pattern": "results/{gp,sr,quantaalpha}/*.json",
        "display_policy": {
            "split_policy": "train_2023_2024_then_oos_2025",
            "selection_mode": "restored_train_quality_plus_curated_llm",
            "top_per_ordinary_run": DISPLAY_TOP_PER_RUN,
            "train_quality_gate": DISPLAY_TRAIN_QUALITY_GATE,
            "oos_quality_gate": DISPLAY_OOS_QUALITY_GATE,
            "oos_used_for_display_exclusion": False,
            "oos_used_for_quality_label": True,
            "oos_used_for_evolution": False,
            "curated_library_policy": (
                "Restore all positively scored curated LLM factors; prefer their "
                "2025 reassessment records and label OOS quality without hiding "
                "weaker candidates."
            ),
        },
        "runs": runs,
        "factors": factors,
        "warnings": warnings,
    }


def build_factor_panel(
    root: Path = ROOT,
    output_path: Path | None = None,
    template_path: Path = TEMPLATE_PATH,
    _writer_locked: bool = False,
) -> dict[str, Any]:
    """Build one self-contained HTML dashboard from all current Result JSON files."""
    root = root.resolve()
    output_path = (output_path or (root / "dashboard" / "factor_panel.html")).resolve()
    if not _writer_locked:
        from dashboard.export_portable_factor_library import _formal_writer_lock

        with _formal_writer_lock(root):
            return build_factor_panel(
                root=root,
                output_path=output_path,
                template_path=template_path,
                _writer_locked=True,
            )
    template_path = template_path.resolve()
    template = template_path.read_text(encoding="utf-8")
    if template.count(DATA_MARKER) != 1:
        raise ValueError(
            f"Dashboard template must contain exactly one {DATA_MARKER} marker"
        )

    data = collect_panel_data(root)
    html = template.replace(DATA_MARKER, _json_for_html(data))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        dir=output_path.parent,
        delete=False,
        suffix=".tmp",
    ) as handle:
        handle.write(html)
        temporary = Path(handle.name)
    os.replace(temporary, output_path)

    return {
        "path": str(output_path),
        "run_count": len(data["runs"]),
        "factor_record_count": len(data["factors"]),
        "unique_formula_count": len(
            {
                (factor["task"], factor["formula"])
                for factor in data["factors"]
            }
        ),
        "warning_count": len(data["warnings"]),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="扫描所有 GP/SR/QA Result JSON，生成自包含的国债候选因子研究面板。"
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=ROOT,
        help="项目根目录，默认自动使用当前代码所在项目。",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="输出 HTML 路径，默认 dashboard/factor_panel.html。",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    summary = build_factor_panel(root=args.root, output_path=args.output)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
