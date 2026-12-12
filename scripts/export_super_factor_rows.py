"""只读导出本机超级因子预测（两端比对用）。

在 release 绑定环境中运行：``python -B scripts/release_ops.py script export_super_factor_rows.py``。
向标准输出写一个 JSON：每行业务键、日期、方向、写入时的 input_digest 与 run_date。不写库、不读凭据以外的配置。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import text  # noqa: E402

from scheduler.repository import create_engine_from_env  # noqa: E402

QUERY = """
SELECT scheme_id, target_tenor, horizon, target_date, predict_date, feature_date, predicted_direction,
       JSON_UNQUOTE(JSON_EXTRACT(extra, '$.input_digest')) AS input_digest,
       JSON_UNQUOTE(JSON_EXTRACT(extra, '$.run_date')) AS run_date
FROM t_super_factor_predictions
ORDER BY scheme_id, target_tenor, horizon, target_date
"""


def main() -> int:
    with create_engine_from_env().connect() as connection:
        rows = [
            [str(r.scheme_id), str(r.target_tenor), int(r.horizon), str(r.target_date), str(r.predict_date),
             str(r.feature_date), int(r.predicted_direction), r.input_digest, r.run_date]
            for r in connection.execute(text(QUERY))
        ]
    json.dump({"rows": rows}, sys.stdout, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
