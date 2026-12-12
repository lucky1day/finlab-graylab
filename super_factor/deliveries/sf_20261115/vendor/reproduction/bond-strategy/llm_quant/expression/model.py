from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, replace
from typing import Any, Iterator

import pandas as pd

from operators import OPERATOR_REGISTRY, apply_operator


@dataclass(frozen=True)
class ExpressionLimits:
    operators: frozenset[str]
    windows: frozenset[int]
    max_depth: int = 4
    max_nodes: int = 15


@dataclass(frozen=True)
class Expression:
    op: str = "raw"
    field: str | None = None
    left: "Expression | None" = None
    right: "Expression | None" = None
    window: int | None = None
    third: "Expression | None" = None
    value: float | None = None

    @classmethod
    def raw(cls, field: str) -> "Expression":
        return cls(field=field)

    @classmethod
    def constant(cls, value: float) -> "Expression":
        return cls(op="constant", value=value)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "Expression":
        if not isinstance(value, dict):
            raise TypeError("expression must be an object")
        unknown = set(value) - {"op", "field", "left", "right", "window", "third", "value"}
        if unknown:
            raise ValueError(f"unknown expression keys: {sorted(unknown)}")
        return cls(
            op=str(value.get("op", "raw")),
            field=None if value.get("field") is None else str(value["field"]),
            left=cls.from_dict(value["left"]) if value.get("left") is not None else None,
            right=cls.from_dict(value["right"]) if value.get("right") is not None else None,
            window=None if value.get("window") is None else int(value["window"]),
            third=cls.from_dict(value["third"]) if value.get("third") is not None else None,
            value=value.get("value"),
        )

    def to_dict(self) -> dict[str, Any]:
        if self.op == "raw":
            return {"op": "raw", "field": self.field}
        if self.op == "constant":
            return {"op": "constant", "value": self.value}
        result: dict[str, Any] = {"op": self.op, "left": self.left.to_dict()}
        if self.right is not None:
            result["right"] = self.right.to_dict()
        if self.third is not None:
            result["third"] = self.third.to_dict()
        if self.window is not None:
            result["window"] = self.window
        return result

    def validate(self, fields: set[str], limits: ExpressionLimits) -> None:
        errors: list[str] = []

        def visit(
            node: Expression,
            ancestors: tuple[str, ...] = (),
            depth: int = 1,
        ) -> None:
            if node.op == "raw":
                if not node.field or node.field not in fields:
                    errors.append(f"unknown raw field: {node.field!r}")
                if node.left is not None or node.right is not None or node.third is not None or node.window is not None or node.value is not None:
                    errors.append("raw node cannot have children/window/value")
                return
            if node.op == "constant":
                if isinstance(node.value, bool) or not isinstance(node.value, (int, float)) or not math.isfinite(node.value):
                    errors.append("constant requires a finite numeric value")
                if node.left is not None or node.right is not None or node.third is not None or node.window is not None or node.field is not None:
                    errors.append("constant node cannot have children/window/field")
                return
            spec = OPERATOR_REGISTRY.get(node.op)
            if spec is None or node.op not in limits.operators:
                errors.append(f"operator is not allowed: {node.op}")
                return
            if node.op in ancestors:
                errors.append(f"operator cannot be nested within itself: {node.op}")
            if spec.root_only and depth != 1:
                errors.append(f"operator must be the expression root: {node.op}")
            if node.field is not None or node.value is not None:
                errors.append(f"operator node {node.op} cannot contain field/value")
            if node.left is None:
                errors.append(f"operator {node.op} requires left child")
            if spec.arity >= 2 and node.right is None:
                errors.append(f"operator {node.op} requires right child")
            if spec.arity == 1 and node.right is not None:
                errors.append(f"operator {node.op} is unary")
            if spec.arity == 3 and node.third is None:
                errors.append(f"operator {node.op} requires third child")
            if spec.arity < 3 and node.third is not None:
                errors.append(f"operator {node.op} does not accept third child")
            if spec.uses_window and node.window not in limits.windows:
                errors.append(f"invalid window for {node.op}: {node.window}")
            if not spec.uses_window and node.window is not None:
                errors.append(f"operator {node.op} does not use a window")
            next_ancestors = (*ancestors, node.op)
            if node.left is not None:
                visit(node.left, next_ancestors, depth + 1)
            if node.right is not None:
                visit(node.right, next_ancestors, depth + 1)
            if node.third is not None:
                visit(node.third, next_ancestors, depth + 1)

        visit(self)
        if self.depth > limits.max_depth:
            errors.append(f"depth {self.depth} exceeds {limits.max_depth}")
        if self.node_count > limits.max_nodes:
            errors.append(f"nodes {self.node_count} exceeds {limits.max_nodes}")
        if errors:
            raise ValueError("; ".join(errors))

    def evaluate(self, frame: pd.DataFrame) -> pd.Series:
        if self.op == "raw":
            if self.field not in frame:
                raise KeyError(self.field)
            return frame[self.field].astype(float)
        if self.op == "constant":
            if isinstance(self.value, bool) or not isinstance(self.value, (int, float)) or not math.isfinite(self.value):
                raise ValueError("constant requires a finite numeric value")
            return pd.Series(float(self.value), index=frame.index, dtype=float)
        left = self.left.evaluate(frame)
        right = self.right.evaluate(frame) if self.right is not None else None
        third = self.third.evaluate(frame) if self.third is not None else None
        return apply_operator(self.op, left, right, self.window, third=third).astype(float)

    @property
    def node_count(self) -> int:
        return 1 + sum(child.node_count for child in (self.left, self.right, self.third) if child is not None)

    @property
    def depth(self) -> int:
        return 1 + max((child.depth for child in (self.left, self.right, self.third) if child is not None), default=0)

    @property
    def required_fields(self) -> set[str]:
        return {node.field for _, node in self.walk() if node.op == "raw" and node.field is not None}

    def walk(self, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], "Expression"]]:
        yield path, self
        if self.left is not None:
            yield from self.left.walk((*path, "left"))
        if self.right is not None:
            yield from self.right.walk((*path, "right"))
        if self.third is not None:
            yield from self.third.walk((*path, "third"))

    def replace(self, path: tuple[str, ...], replacement: "Expression") -> "Expression":
        if not path:
            return replacement
        head, *tail = path
        if head in {"left", "right", "third"} and getattr(self, head) is not None:
            return replace(self, **{head: getattr(self, head).replace(tuple(tail), replacement)})
        raise KeyError(path)

    @property
    def formula(self) -> str:
        if self.op == "raw":
            return str(self.field)
        if self.op == "constant":
            return format(float(self.value), ".15g")
        args = [self.left.formula]
        if self.right is not None:
            args.append(self.right.formula)
        if self.third is not None:
            args.append(self.third.formula)
        if self.window is not None:
            args.append(str(self.window))
        return f"{self.op}({', '.join(args)})"

    @property
    def skeleton(self) -> str:
        if self.op == "raw":
            prefix = "W" if str(self.field).startswith("W__") else "M" if str(self.field).startswith("M__") else "D"
            return f"raw:{prefix}"
        if self.op == "constant":
            return "constant"
        children = [self.left.skeleton]
        if self.right is not None:
            children.append(self.right.skeleton)
        if self.third is not None:
            children.append(self.third.skeleton)
        window = "[w]" if self.window is not None else ""
        return f"{self.op}{window}({','.join(children)})"

    @property
    def digest(self) -> str:
        payload = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()
