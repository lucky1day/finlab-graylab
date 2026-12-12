"""超级因子方案的登记与预测持久化；调用方只经 ``scheduler.repository``。

合同见 docs/architecture/SUPER_FACTOR_LAB.md：
- 登记表是身份权威，已登记方案的身份字段不可被改写；展示字段（name/owner/description）
  首次登记后只能在 Registry 上直接修正，接入清单的后续变化不回写。
- 预测业务键 ``(scheme_id, target_tenor, horizon, target_date)`` 永久 insert-only：
  与已存行完全相同的重复会被跳过；同键不同内容视为冲突，整批不写。
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any, Mapping, Sequence

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

SUPER_FACTOR_RUNTIME_TYPES = frozenset(
    {"super_factor_frozen", "super_factor_c23", "super_factor_curated"}
)
_REGISTRY_IDENTITY_FIELDS = (
    "base_scheme_id",
    "horizon",
    "task_type",
    "runtime_type",
    "frequency",
    "target_tenor",
)
_REGISTRY_FIELDS = (
    "scheme_id",
    "base_scheme_id",
    "name",
    "owner",
    "description",
    "horizon",
    "task_type",
    "runtime_type",
    "frequency",
    "target_tenor",
    "deployed_at",
    "research_round",
)
_PREDICTION_COMPARED_FIELDS = ("predict_date", "feature_date", "predicted_direction")

SuperFactorKey = tuple[str, str, int, str]


def _json_expression(connection: Connection, parameter: str) -> str:
    return f"CAST(:{parameter} AS JSON)" if connection.dialect.name == "mysql" else f":{parameter}"


def _iso_date(value: Any, field: str) -> str:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10]).isoformat()
        except ValueError:
            pass
    raise ValueError(f"super factor {field} is not an ISO date: {value!r}")


def _direction(value: Any) -> int:
    if isinstance(value, bool) or int(value) != value or int(value) not in (-1, 0, 1):
        raise ValueError(f"super factor predicted_direction is invalid: {value!r}")
    return int(value)


def _json_text(value: Any) -> str:
    if value is None:
        return json.dumps({})
    if isinstance(value, str):
        parsed = json.loads(value)
    else:
        parsed = value
    if not isinstance(parsed, Mapping):
        raise ValueError(f"super factor extra must be a JSON object: {value!r}")
    return json.dumps(parsed, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _normalize_registry_row(row: Mapping[str, Any]) -> dict[str, Any]:
    missing = [
        field
        for field in _REGISTRY_FIELDS
        if field not in ("description", "research_round") and row.get(field) in (None, "")
    ]
    if missing:
        raise ValueError(f"super factor registry row {row.get('scheme_id')!r} misses {missing}")
    if row["runtime_type"] not in SUPER_FACTOR_RUNTIME_TYPES:
        raise ValueError(f"super factor runtime_type is invalid: {row['runtime_type']!r}")
    result = {field: row.get(field) for field in _REGISTRY_FIELDS}
    result["horizon"] = int(row["horizon"])
    result["deployed_at"] = _iso_date(row["deployed_at"], "deployed_at")
    result["description"] = str(row.get("description") or "")
    result["extra"] = _json_text(row.get("extra"))
    return result


def sync_super_factor_registry(
    engine: Engine, rows: Sequence[Mapping[str, Any]]
) -> dict[str, int]:
    """把接入清单中的方案登记为 active；已登记方案只核对身份，不改写。"""
    normalized = [_normalize_registry_row(row) for row in rows]
    scheme_ids = [row["scheme_id"] for row in normalized]
    if len(set(scheme_ids)) != len(scheme_ids):
        raise ValueError("super factor registry rows contain duplicate scheme_id")
    scopes = [(row["base_scheme_id"], row["target_tenor"], row["horizon"]) for row in normalized]
    if len(set(scopes)) != len(scopes):
        raise ValueError("super factor registry rows contain duplicate prediction scopes")

    inserted = unchanged = 0
    with engine.begin() as connection:
        existing = {
            str(item["scheme_id"]): item
            for item in connection.execute(
                text(
                    "SELECT scheme_id, base_scheme_id, horizon, task_type, runtime_type, "
                    "frequency, target_tenor, status FROM t_super_factor_registry"
                )
            ).mappings()
        }
        to_insert = []
        for row in normalized:
            stored = existing.get(row["scheme_id"])
            if stored is None:
                to_insert.append(row)
                continue
            drift = [
                field
                for field in _REGISTRY_IDENTITY_FIELDS
                if str(stored[field]) != str(row[field])
            ]
            if drift:
                raise ValueError(
                    f"super factor registry identity drift for {row['scheme_id']}: {drift}"
                )
            if stored["status"] != "active":
                raise ValueError(
                    f"super factor scheme {row['scheme_id']} is {stored['status']}; "
                    "reactivation requires an explicit Registry change"
                )
            unchanged += 1
        if to_insert:
            connection.execute(
                text(
                    f"""
                    INSERT INTO t_super_factor_registry
                        (scheme_id, base_scheme_id, name, owner, description, horizon,
                         task_type, runtime_type, frequency, target_tenor, status,
                         deployed_at, research_round, extra)
                    VALUES
                        (:scheme_id, :base_scheme_id, :name, :owner, :description, :horizon,
                         :task_type, :runtime_type, :frequency, :target_tenor, 'active',
                         :deployed_at, :research_round, {_json_expression(connection, 'extra')})
                    """
                ),
                to_insert,
            )
            inserted = len(to_insert)
    return {"inserted": inserted, "unchanged": unchanged}


def read_super_factor_registry(engine: Engine) -> list[dict[str, Any]]:
    """读取 active 超级因子方案登记。"""
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT scheme_id, base_scheme_id, name, owner, horizon, task_type, runtime_type, "
                "frequency, target_tenor, deployed_at, extra FROM t_super_factor_registry "
                "WHERE status = 'active' ORDER BY scheme_id"
            )
        ).mappings()
        result = []
        for row in rows:
            item = dict(row)
            extra = item.get("extra")
            item["extra"] = json.loads(extra) if isinstance(extra, str) else dict(extra or {})
            result.append(item)
        return result


def read_super_factor_latest_feature_dates(engine: Engine) -> dict[tuple[str, str, int], str]:
    """每个 (scheme_id, target_tenor, horizon) 已发布的最新 feature_date，供 sf 补漏起点使用。"""
    return _read_latest_dates(engine, "feature_date")


def read_super_factor_latest_predict_dates(engine: Engine) -> dict[tuple[str, str, int], str]:
    """每个 (scheme_id, target_tenor, horizon) 已发布的最新 predict_date，供按触发日运行的批次补漏起点使用。"""
    return _read_latest_dates(engine, "predict_date")


def _read_latest_dates(engine: Engine, column: str) -> dict[tuple[str, str, int], str]:
    if column not in ("feature_date", "predict_date"):
        raise ValueError(f"unsupported date column: {column}")
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                f"SELECT scheme_id, target_tenor, horizon, MAX({column}) AS last_date "
                "FROM t_super_factor_predictions GROUP BY scheme_id, target_tenor, horizon"
            )
        ).mappings()
        return {
            (str(row["scheme_id"]), str(row["target_tenor"]), int(row["horizon"])): _iso_date(
                row["last_date"], column
            )
            for row in rows
        }


def _normalize_prediction_row(row: Mapping[str, Any]) -> dict[str, Any]:
    result = {
        "scheme_id": str(row["scheme_id"]),
        "target_tenor": str(row["target_tenor"]),
        "horizon": int(row["horizon"]),
        "predict_date": _iso_date(row["predict_date"], "predict_date"),
        "feature_date": _iso_date(row["feature_date"], "feature_date"),
        "target_date": _iso_date(row["target_date"], "target_date"),
        "predicted_direction": _direction(row["predicted_direction"]),
        "model_version": str(row.get("model_version") or "") or None,
        "extra": _json_text(row.get("extra")),
    }
    if not result["feature_date"] < result["target_date"]:
        raise ValueError(f"super factor target_date must follow feature_date: {result}")
    if result["predict_date"] < result["feature_date"]:
        raise ValueError(f"super factor predict_date precedes feature_date: {result}")
    return result


def _key(row: Mapping[str, Any]) -> SuperFactorKey:
    return (
        str(row["scheme_id"]),
        str(row["target_tenor"]),
        int(row["horizon"]),
        _iso_date(row["target_date"], "target_date"),
    )


def insert_super_factor_predictions(
    engine: Engine, rows: Sequence[Mapping[str, Any]], *, chunk_size: int = 500
) -> dict[str, int]:
    """单事务 insert-only 写入超级因子预测。

    每行必须落在 active 登记的 (base_scheme_id, target_tenor, horizon) 范围内；
    已存在且内容一致的键跳过，同键不同内容整批失败。
    """
    normalized = [_normalize_prediction_row(row) for row in rows]
    keys = [_key(row) for row in normalized]
    if len(set(keys)) != len(keys):
        raise ValueError("super factor predictions contain duplicate business keys")
    if not normalized:
        return {"inserted": 0, "duplicates": 0}

    with engine.begin() as connection:
        scopes = {
            (str(item["base_scheme_id"]), str(item["target_tenor"]), int(item["horizon"]))
            for item in connection.execute(
                text(
                    "SELECT base_scheme_id, target_tenor, horizon FROM t_super_factor_registry "
                    "WHERE status = 'active'"
                )
            ).mappings()
        }
        outside = sorted({key[:3] for key in keys if key[:3] not in scopes})
        if outside:
            raise ValueError(f"super factor predictions outside active registry scopes: {outside[:5]}")

        existing = _lock_existing_rows(connection, keys, chunk_size=chunk_size)
        to_insert = []
        duplicates = 0
        conflicts = []
        for row, key in zip(normalized, keys):
            stored = existing.get(key)
            if stored is None:
                to_insert.append(row)
            elif all(stored[field] == row[field] for field in _PREDICTION_COMPARED_FIELDS):
                duplicates += 1
            else:
                conflicts.append(key)
        if conflicts:
            raise ValueError(
                f"super factor prediction keys already published with different content: {conflicts[:5]}"
            )
        statement = text(
            f"""
            INSERT INTO t_super_factor_predictions
                (scheme_id, target_tenor, horizon, predict_date, feature_date, target_date,
                 predicted_direction, model_version, extra)
            VALUES
                (:scheme_id, :target_tenor, :horizon, :predict_date, :feature_date, :target_date,
                 :predicted_direction, :model_version, {_json_expression(connection, 'extra')})
            """
        )
        for start in range(0, len(to_insert), chunk_size):
            connection.execute(statement, to_insert[start:start + chunk_size])
    return {"inserted": len(to_insert), "duplicates": duplicates}


def _lock_existing_rows(
    connection: Connection, keys: Sequence[SuperFactorKey], *, chunk_size: int
) -> dict[SuperFactorKey, dict[str, Any]]:
    lock = "" if connection.dialect.name == "sqlite" else " FOR UPDATE"
    found: dict[SuperFactorKey, dict[str, Any]] = {}
    for start in range(0, len(keys), chunk_size):
        chunk = keys[start:start + chunk_size]
        placeholders = []
        params: dict[str, Any] = {}
        for index, key in enumerate(chunk):
            placeholders.append(f"(:s{index}, :t{index}, :h{index}, :d{index})")
            params.update({f"s{index}": key[0], f"t{index}": key[1], f"h{index}": key[2], f"d{index}": key[3]})
        rows = connection.execute(
            text(
                "SELECT scheme_id, target_tenor, horizon, target_date, predict_date, feature_date, "
                "predicted_direction FROM t_super_factor_predictions "
                "WHERE (scheme_id, target_tenor, horizon, target_date) IN ("
                + ", ".join(placeholders)
                + ")"
                + lock
            ),
            params,
        ).mappings()
        for row in rows:
            found[_key(row)] = {
                "predict_date": _iso_date(row["predict_date"], "predict_date"),
                "feature_date": _iso_date(row["feature_date"], "feature_date"),
                "predicted_direction": int(row["predicted_direction"]),
            }
    return found
