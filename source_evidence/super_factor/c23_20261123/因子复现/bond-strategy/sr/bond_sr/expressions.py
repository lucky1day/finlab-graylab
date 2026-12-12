from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
import math
from typing import Iterator

import pandas as pd

from operators import OPERATOR_REGISTRY, apply_operator


@dataclass(frozen=True)
class Expression:
    op: str
    left: "Expression | None" = None
    right: "Expression | None" = None
    field: str | None = None
    window: int | None = None
    third: "Expression | None" = None
    value: float | None = None

    @staticmethod
    def raw(field: str) -> "Expression":
        return Expression(op="raw", field=field)

    @staticmethod
    def constant(value: float) -> "Expression":
        result = Expression(op="constant", value=value)
        result.validate()
        return result

    @staticmethod
    def from_dict(value: dict) -> "Expression":
        """Restore one persisted expression without evaluating formula text."""
        if not isinstance(value, dict):
            raise TypeError("Expression specification must be a mapping")
        allowed = {"op", "field", "window", "left", "right", "third", "value"}
        extra = set(value).difference(allowed)
        if extra:
            raise ValueError(f"Expression specification has extra keys: {sorted(extra)}")
        op = value.get("op")
        if not isinstance(op, str) or not op:
            raise ValueError("Expression op must be a non-empty string")
        result = Expression(
            op=op,
            left=Expression.from_dict(value["left"]) if value.get("left") is not None else None,
            right=Expression.from_dict(value["right"]) if value.get("right") is not None else None,
            field=value.get("field"),
            window=int(value["window"]) if value.get("window") is not None else None,
            third=Expression.from_dict(value["third"]) if value.get("third") is not None else None,
            value=value.get("value"),
        )
        result.validate()
        return result

    def to_dict(self) -> dict:
        if self.op == "constant":
            return {"op": "constant", "value": self.value}
        result = {
            "op": self.op,
            "field": self.field,
            "window": self.window,
            "left": self.left.to_dict() if self.left is not None else None,
            "right": self.right.to_dict() if self.right is not None else None,
        }
        if self.third is not None:
            result["third"] = self.third.to_dict()
        return result

    def validate(self, fields: set[str] | None = None) -> None:
        children = (self.left, self.right, self.third)
        if self.op == "raw":
            if not isinstance(self.field, str) or not self.field or (fields is not None and self.field not in fields):
                raise ValueError(f"Unknown raw field: {self.field!r}")
            if any(child is not None for child in children) or self.window is not None or self.value is not None:
                raise ValueError("Raw expression cannot contain children, window or value")
            return
        if self.op == "constant":
            if isinstance(self.value, bool) or not isinstance(self.value, (int, float)) or not math.isfinite(self.value):
                raise ValueError("Constant requires a finite numeric value")
            if any(child is not None for child in children) or self.field is not None or self.window is not None:
                raise ValueError("Constant expression cannot contain children, field or window")
            return
        spec = OPERATOR_REGISTRY.get(self.op)
        if spec is None:
            raise ValueError(f"Unknown operator: {self.op}")
        if self.field is not None or self.value is not None:
            raise ValueError(f"Operator {self.op} cannot contain field or value")
        if any(child is None for child in children[:spec.arity]) or any(child is not None for child in children[spec.arity:]):
            raise ValueError(f"Operator {self.op} requires exactly {spec.arity} children")
        if spec.uses_window and (self.window is None or self.window < 1):
            raise ValueError(f"Operator {self.op} requires a positive window")
        if not spec.uses_window and self.window is not None:
            raise ValueError(f"Operator {self.op} does not use a window")
        for child in children[:spec.arity]:
            child.validate(fields)

    @property
    def complexity(self) -> int:
        return 1 + sum(child.complexity for child in (self.left, self.right, self.third) if child is not None)

    @property
    def depth(self) -> int:
        return 1 + max((child.depth for child in (self.left, self.right, self.third) if child is not None), default=0)

    @property
    def required_fields(self) -> set[str]:
        return {node.field for _, node in self.walk() if node.op == "raw" and node.field is not None}

    def walk(self, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], "Expression"]]:
        yield path, self
        for name in ("left", "right", "third"):
            child = getattr(self, name)
            if child is not None:
                yield from child.walk((*path, name))

    def replace(self, path: tuple[str, ...], replacement: "Expression") -> "Expression":
        if not path:
            return replacement
        head, *tail = path
        if head in {"left", "right", "third"} and getattr(self, head) is not None:
            return replace(self, **{head: getattr(self, head).replace(tuple(tail), replacement)})
        raise KeyError(path)

    @property
    def formula(self) -> str:
        return str(self)

    @property
    def digest(self) -> str:
        payload = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def __str__(self) -> str:
        if self.op == "raw":
            return str(self.field)
        if self.op == "constant":
            return format(float(self.value), ".15g")
        if self.third is not None:
            return f"{self.op}({self.left},{self.right},{self.third})"
        if self.right is not None:
            suffix = f",{self.window}" if self.window is not None else ""
            return f"{self.op}({self.left},{self.right}{suffix})"
        suffix = f",{self.window}" if self.window is not None else ""
        return f"{self.op}({self.left}{suffix})"


def evaluate(expression: Expression, frame: pd.DataFrame, cache: dict[Expression, pd.Series] | None = None) -> pd.Series:
    values = cache if cache is not None else {}
    if expression in values:
        return values[expression]
    if expression.op == "raw":
        result = frame[expression.field].astype(float)
    elif expression.op == "constant":
        expression.validate()
        result = pd.Series(float(expression.value), index=frame.index, dtype=float)
    else:
        left = evaluate(expression.left, frame, values)
        right = evaluate(expression.right, frame, values) if expression.right is not None else None
        third = evaluate(expression.third, frame, values) if expression.third is not None else None
        result = apply_operator(expression.op, left, right, expression.window, third=third)
    values[expression] = result
    return result


def math_factory(
    expressions: list[Expression],
    unary_operators: list[str],
    lagged_operators: dict[str, list[int]],
) -> list[Expression]:
    result: list[Expression] = list(expressions)
    for expression in expressions:
        result.extend(Expression(op, left=expression) for op in unary_operators)
        for op, windows in lagged_operators.items():
            result.extend(Expression(op, left=expression, window=int(window)) for window in windows)
    return list(dict.fromkeys(result))


def ts_factory(expressions: list[Expression], windows: list[int], operators: list[str]) -> list[Expression]:
    result = list(expressions)
    for expression in expressions:
        for window in windows:
            for op in operators:
                result.append(Expression(op, left=expression, window=window))
    return list(dict.fromkeys(result))


def pair_factory(
    expressions: list[Expression],
    anchors: list[Expression],
    operators: list[str],
    windows: list[int],
) -> list[Expression]:
    result = list(expressions)
    for expression in expressions:
        for anchor in anchors:
            if expression == anchor:
                continue
            for op in operators:
                spec = OPERATOR_REGISTRY[op]
                if spec.uses_window:
                    result.extend(
                        Expression(op, left=expression, right=anchor, window=window)
                        for window in windows
                    )
                else:
                    result.append(Expression(op, left=expression, right=anchor))
    return list(dict.fromkeys(result))


def conditional_factory(
    expressions: list[Expression],
    conditions: list[Expression],
    operators: list[str],
) -> list[Expression]:
    result = list(expressions)
    for op in operators:
        if OPERATOR_REGISTRY[op].arity != 3:
            raise ValueError(f"Conditional factory requires ternary operator: {op}")
        for condition in conditions:
            for index, expression in enumerate(expressions):
                result.append(Expression(op, left=condition, right=expression, third=Expression.constant(0.0)))
                if len(expressions) > 1:
                    result.append(Expression(op, left=condition, right=expression, third=expressions[(index + 1) % len(expressions)]))
    return list(dict.fromkeys(result))
