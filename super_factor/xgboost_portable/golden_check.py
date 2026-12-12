"""确定性 XGBoost 自检：固定数据（numpy 随机数与平台无关）上训练两组参数，输出概率与树结构的摘要。

用法: python -B -E -s golden_check.py OVERLAY_DIR → 打印摘要；构建脚本与 runner 都与 GOLDEN 比较。
arm64 与 x86_64 上用同一补丁构建的覆盖包，摘要必须相同（2026-12-12 两端核验）。
"""
import hashlib
import sys

sys.path.insert(0, sys.argv[1])

import numpy as np  # noqa: E402
import xgboost  # noqa: E402

BASE = {"n_estimators": 64, "max_depth": 2, "learning_rate": .05, "max_bin": 64, "tree_method": "hist",
        "objective": "binary:logistic", "random_state": 20261122, "n_jobs": 1, "verbosity": 0}


def digest() -> str:
    if not xgboost.__file__.startswith(sys.argv[1]):
        raise SystemExit(f"xgboost not loaded from overlay: {xgboost.__file__}")
    rng = np.random.default_rng(5)
    x = rng.normal(size=(800, 40))
    x[rng.random(x.shape) < .05] = np.nan
    y = (x[:, 0] + .5 * np.nan_to_num(x[:, 3]) + rng.normal(scale=1.5, size=800) > 0).astype(int)
    h = hashlib.sha256()
    for sampling in (1.0, .8):  # 不抽样：检验 exp/log；抽样：检验行/列抽样
        model = xgboost.XGBClassifier(**BASE, subsample=sampling, colsample_bytree=sampling).fit(x[:600], y[:600])
        h.update(model.predict_proba(x[600:])[:, 1].tobytes())
        h.update("".join(model.get_booster().get_dump(dump_format="json", with_stats=True)).encode())
    return h.hexdigest()


if __name__ == "__main__":
    print(digest())
