"""Compatibility imports; the operator implementation lives in operators/core.py."""
from operators.core import (
    OPERATOR_FAMILIES,
    OPERATOR_REGISTRY,
    OperatorFunction,
    OperatorSpec,
    apply_operator,
    configured_unary,
    operator_capabilities,
    register_operator,
    registry_metadata,
    validate_operator_config,
)
