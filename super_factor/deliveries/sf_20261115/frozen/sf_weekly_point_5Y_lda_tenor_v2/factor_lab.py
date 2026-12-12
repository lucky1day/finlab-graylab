"""Deterministic rolling T+5 engine. No platform, database, or network access."""
import os

for _name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
              "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[_name] = "1"

from dataclasses import dataclass
from pathlib import Path
import json

import numpy as np
import pandas as pd
from scipy.stats import rankdata

SEED = 20261115
HORIZON = 5
MIN_PAIRS = 35
SCORE_MODELS = ("vote", "ridge", "huber", "margin")
CONTINUOUS_TARGET_MODELS = ("vote", "ridge", "huber")
TASKS = {"T+5": "labels_Tp5.csv", "weekly_point": "labels_weekly_point.csv",
         "monthly": "labels_monthly.csv"}


def locate(root, pattern, name):
    hits = sorted(Path(root).glob(f"{pattern}/{name}"))
    if len(hits) != 1:
        raise ValueError(f"Expected one {pattern}/{name} under {root}; found {len(hits)}")
    root = Path(root).resolve()
    if not hits[0].resolve().is_relative_to(root):
        raise ValueError("Data path escapes the input directory")
    return hits[0]


@dataclass
class Panel:
    factors: pd.DataFrame
    inventory: pd.DataFrame
    labels: pd.DataFrame
    x: np.ndarray
    label_x: np.ndarray
    label_positions: np.ndarray
    tenor: str


def load_panel(task, tenor, data_dir, as_of=None):
    csv_path = locate(data_dir, "factors_graysign_asof*", "daily_resolution_values.csv.gz")
    inventory = pd.DataFrame(json.loads(locate(
        data_dir, "factors_graysign_asof*", "inventory.json").read_text()))
    inventory = inventory.set_index("factor_id", verify_integrity=True)
    inventory["target_tenor"] = inventory.target_tenor.str.upper()
    factors = pd.read_csv(csv_path, index_col="date", parse_dates=True, float_precision="round_trip")
    if not factors.index.is_unique or not factors.index.is_monotonic_increasing or factors.index.hasnans:
        raise ValueError("Factor dates must be unique, strictly increasing, and nonmissing")
    if factors.shape[1] != 265 or set(factors.columns) != set(inventory.index):
        raise ValueError("Expected the 265 inventoried factor IDs")
    inventory = inventory.loc[factors.columns]
    if not inventory.orientation_graylab.isin([-1, 1]).all():
        raise ValueError("Invalid gray-lab orientation")
    factors = factors.replace([np.inf, -np.inf], np.nan)
    labels = pd.read_csv(locate(data_dir, "labels_asof*", TASKS[task]),
                         parse_dates=["feature_date", "target_date"], float_precision="round_trip")
    labels = labels[labels.tenor == tenor].set_index("feature_date", verify_integrity=True).sort_index()
    if as_of is not None:
        cutoff = pd.Timestamp(as_of)
        factors = factors.loc[:cutoff]
        labels = labels.loc[(labels.index <= cutoff) & (labels.target_date <= cutoff)]
    if not len(labels) or labels.index.hasnans or not (labels.target_date > labels.index).all():
        raise ValueError("Need valid label dates and target_date after feature_date")
    labels["change"] = labels.target_yield - labels.feature_yield
    if not np.array_equal(np.sign(labels.change.to_numpy()), labels.actual_direction.to_numpy()):
        raise ValueError("Label directions do not match gray-lab yield changes")
    locations = factors.index.get_indexer(labels.index, method="pad")
    if np.any(locations < 0):
        raise ValueError("Label predates available factors")
    features = factors.to_numpy(dtype=float)
    return Panel(factors, inventory, labels, features, features[locations], locations, tenor)


def build_panel(task, tenor, data_dir):
    """Label-indexed X, y and target_date; features align backwards when needed."""
    p = load_panel(task, tenor, data_dir)
    x = pd.DataFrame(p.label_x, index=p.labels.index, columns=p.factors.columns)
    return x, p.labels.actual_direction, p.labels.target_date


@dataclass(frozen=True)
class Config:
    model: str
    months: int = 24
    pool: str = "tenor"
    selector: str = "half_ic"
    k: int | None = 10
    ic_floor: float = 0.06
    cadence: str = "weekly"
    q: float = 0.35
    delta: float = 0.04
    strength: float = 0.08  # Logistic C
    rounds: int = 60
    shrink: float = 0.0
    l1_ratio: float = 0.25
    vote_aggregation: str = "mean"
    transform: str = "robust_z"
    half_life_months: int | None = None
    balance_classes: bool = False


def ic_matrix(x, y, min_pairs=MIN_PAIRS):
    n = np.isfinite(x).sum(axis=0)
    rx = rankdata(x, axis=0, nan_policy="omit")
    ry = rankdata(np.where(np.isfinite(x), y[:, None], np.nan), axis=0, nan_policy="omit")
    with np.errstate(invalid="ignore", divide="ignore"):
        rx -= np.nansum(rx, axis=0) / n
        ry -= np.nansum(ry, axis=0) / n
        denom = np.sqrt(np.nansum(rx * rx, axis=0) * np.nansum(ry * ry, axis=0))
        z = np.nansum(rx * ry, axis=0) / denom
    return np.where((n >= min_pairs) & (denom > 0), z, np.nan)


def components(x, ordered):
    if not len(ordered):
        return []
    correlation = pd.DataFrame(x[:, ordered]).corr(method="spearman", min_periods=MIN_PAIRS)
    edges = np.argwhere(np.triu(np.abs(correlation.to_numpy()) > 0.8, k=1))
    parent = list(range(len(ordered)))

    def root(i):
        while i != parent[i]:
            i = parent[i]
        return i

    for i, j in edges:
        a, b = sorted((root(int(i)), root(int(j))))
        parent[b] = a
    return [(int(ordered[i]), [int(ordered[j]) for j in range(len(ordered)) if root(j) == i])
            for i in range(len(ordered)) if parent[i] == i]


@dataclass
class Window:
    x: np.ndarray
    y: np.ndarray
    dates: pd.DatetimeIndex
    targets: pd.Series
    change: np.ndarray
    phase: np.ndarray
    inventory: pd.DataFrame
    tenor: str

    def stats(self):
        self.selections = {}
        self.coverage = np.isfinite(self.x).mean(axis=0)
        self.orientation = self.inventory.orientation_graylab.to_numpy()
        self.ic = self.orientation * ic_matrix(self.x, self.change)
        blocks = (self.dates.year * 2 + (self.dates.month > 6)).to_numpy()
        self.half_ids = [int(b) for b in np.unique(blocks) if np.sum(blocks == b) >= 45]
        self.half = np.array([self.orientation * ic_matrix(self.x[blocks == b], self.change[blocks == b])
                              for b in self.half_ids]).reshape(-1, self.x.shape[1])
        self.half_good = np.sum(self.half > 0, axis=0) / max(len(self.half), 1)
        self.spread = np.std(np.where(np.isfinite(self.half), self.half, 0.), axis=0) if len(self.half) else self.coverage * 0
        self.phase_ics = np.vstack([self.orientation * ic_matrix(
            self.x[self.phase == i], self.change[self.phase == i], min_pairs=30) for i in range(HORIZON)])

    def select(self, c):
        key = (c.pool, c.selector, c.k, c.ic_floor)
        if key in self.selections:
            return self.selections[key]
        inv = self.inventory
        if c.pool == "all":
            pool = np.ones(len(inv), dtype=bool)
        elif c.pool == "other_tenors":
            pool = (inv.target_tenor != self.tenor).to_numpy()
        elif c.pool in ("gp_only", "sr_only"):
            method = "GP" if c.pool == "gp_only" else "SR"
            pool = (inv.method.str.upper() == method).to_numpy()
        elif c.pool in ("daily", "native", "native_all"):
            native_frequency = {"weekly_point": "weekly", "monthly": "monthly"}
            frequency = "daily" if c.pool == "daily" else native_frequency.get(getattr(self, "task", None), "daily")
            same_frequency = inv.frequency == frequency
            if c.pool != "native_all":
                same_frequency &= inv.target_tenor == self.tenor
            pool = same_frequency.to_numpy()
        elif c.pool == "periodic_tenor":
            pool = ((inv.target_tenor == self.tenor) & inv.frequency.isin(["weekly", "monthly"])).to_numpy()
        elif c.pool == "tenor":
            pool = (inv.target_tenor == self.tenor).to_numpy()
        else:
            raise ValueError(c.pool)
        ids = inv.index.to_numpy()
        allowed = np.flatnonzero(pool & (self.coverage >= 0.8) & (self.ic >= c.ic_floor)
                                 & (self.half_good >= 0.7) & (np.sum(np.isfinite(self.half), axis=0) >= 2))

        def robust(j):
            # Missing stability evidence gets zero, never a favorable score.
            h = np.nan_to_num(self.half[:, j], nan=0.)
            ph = np.nan_to_num(self.phase_ics[:, j], nan=0.)
            return float(0.5 * self.ic[j] + 0.30 * np.min(h) + 0.2 * np.quantile(ph, 0.25))

        stable = lambda j: (-self.half_good[j], self.spread[j], -self.ic[j], ids[j])
        ordered = sorted(allowed, key=stable)
        clusters = components(self.x, ordered)
        if c.selector == "guarded_ic":
            clusters.sort(key=lambda item: (-robust(item[0]), *stable(item[0])))
        elif c.selector == "rank_floor":
            def score(j):
                h = np.nan_to_num(self.half[:, j], nan=0.)
                return .55 * np.quantile(h, .25) + .30 * np.median(h) + .15 * self.ic[j]

            clusters.sort(key=lambda item: (-score(item[0]), *stable(item[0])))
        elif c.selector == "recent_ic":
            def score(j):
                h = np.nan_to_num(self.half[:, j], nan=0.)
                return .50 * np.mean(h[-2:]) + .30 * np.median(h) + .20 * self.ic[j]

            clusters.sort(key=lambda item: (-score(item[0]), *stable(item[0])))
        elif c.selector != "half_ic":
            raise ValueError(c.selector)
        clusters = clusters[:c.k]
        audit = [{"id": str(ids[j]), "coverage": float(self.coverage[j]),
                  "orientation": int(self.orientation[j]), "aligned_ic": float(self.ic[j]),
                  "half_sign_share": float(self.half_good[j]), "half_ids": self.half_ids,
                  "half_ics": nullable(self.half[:, j]), "phase_ics": nullable(self.phase_ics[:, j]),
                  "guarded_score": robust(j), "cluster_members": ids[members].tolist()}
                 for j, members in clusters]
        out = np.array([j for j, _ in clusters], dtype=int), audit, len(allowed)
        self.selections[key] = out
        return out


def nullable(values):
    return [float(v) if np.isfinite(v) else None for v in values]


def fit_model(w, c, chosen):
    """Estimate preprocessing and model from this window only."""
    base = w.y[w.y != 0]
    climatology = (float(np.sum(base == 1)) + 1) / (len(base) + 2)
    if not len(chosen) or len(set(base)) < 2:
        return None, climatology, None
    raw = w.x[:, chosen] * w.orientation[chosen]
    if c.transform == "empirical_rank":
        samples = [np.sort(x[np.isfinite(x)]) for x in raw.T]

        def transform(values):
            scaled = np.full_like(values, np.nan)
            for col, observed in enumerate(samples):
                finite = np.isfinite(values[:, col])
                present = values[finite, col]
                below = np.searchsorted(observed, present, "left")
                at_or_below = np.searchsorted(observed, present, "right")
                scaled[finite, col] = (below + at_or_below) / len(observed) - 1.
            return scaled
    elif c.transform == "robust_z":
        center = np.nanmedian(raw, axis=0)
        spread = np.diff(np.nanquantile(raw, [.25, .75], axis=0), axis=0)[0]
        mad = np.nanmedian(np.abs(raw - center), axis=0)
        spread = np.where(spread > 0, spread, np.where(mad > 0, mad * 2, 1.))

        def transform(values):
            with np.errstate(over="ignore", invalid="ignore"):
                return np.clip((values - center) / spread, -5, 5)
    else:
        raise ValueError(c.transform)

    def scale(new):
        return transform(new[:, chosen] * w.orientation[chosen])

    z = transform(raw)
    sample_weight = None
    if c.half_life_months is not None:
        days = (w.dates.max() - w.dates).days.to_numpy()
        sample_weight = np.exp2(-days / (30.4375 * c.half_life_months))
        sample_weight /= sample_weight.mean()

    if c.model in SCORE_MODELS:
        if c.model != "vote":
            matrix = np.nan_to_num(z, nan=0.)
            if c.model == "ridge":
                from sklearn.linear_model import Ridge

                estimator = Ridge(alpha=c.strength)
                lo, hi = np.quantile(w.change, [.05, .95])
                estimator.fit(matrix, np.clip(w.change, lo, hi), sample_weight=sample_weight)
            elif c.model == "huber":
                from sklearn.linear_model import HuberRegressor

                estimator = HuberRegressor(alpha=c.strength, max_iter=500, epsilon=1.35)
                yield_scale = max(float(np.median(np.abs(w.change - np.median(w.change)))), 1e-6)
                estimator.fit(matrix, w.change / yield_scale, sample_weight=sample_weight)
            else:
                from sklearn.svm import LinearSVC

                estimator = LinearSVC(C=c.strength, dual=False, max_iter=2000, random_state=SEED)
                active = w.y != 0
                estimator.fit(matrix[active], w.y[active])

        def scores(matrix):
            if c.model != "vote":
                predict_score = estimator.decision_function if c.model == "margin" else estimator.predict
                score = predict_score(np.nan_to_num(matrix, nan=0.))
                score[np.isnan(matrix).all(axis=1)] = np.nan
                return score
            if c.vote_aggregation == "median":
                available = np.isfinite(matrix).any(axis=1)
                score = np.full(len(matrix), np.nan)
                score[available] = np.nanmedian(matrix[available], axis=1)
                return score
            if c.vote_aggregation == "ic_weighted":
                weights = w.ic[chosen]
                available_weight = np.isfinite(matrix) @ weights
                return np.divide(np.nansum(matrix * weights, axis=1), available_weight,
                                 out=np.full(len(matrix), np.nan), where=available_weight > 0)
            if c.vote_aggregation == "sign":
                matrix = np.sign(matrix)
            count = np.sum(np.isfinite(matrix), axis=1)
            return np.divide(np.nansum(matrix, axis=1), count, out=np.full(len(matrix), np.nan), where=count > 0)

        fit_scores = np.sort(scores(z))
        fit_scores = fit_scores[np.isfinite(fit_scores)]
        # q is the fraction in each tail, expressed in [0, .5].
        if not 0 <= c.q <= .5:
            raise ValueError("Invalid tail fraction")
        lo, hi = np.quantile(fit_scores, [c.q, 1 - c.q])

        def predict(new):
            s = scores(scale(new))
            direction = np.where(s > hi, 1, np.where(s < lo, -1, 0))
            pos = (np.searchsorted(fit_scores, s, side="left") + np.searchsorted(fit_scores, s, side="right"))
            confidence = np.where(np.isfinite(s), np.abs(pos / len(fit_scores) - 1), np.nan)
            return s, np.full(len(s), np.nan), confidence, direction

        active_factors = chosen[estimator.coef_.ravel() != 0] if c.model != "vote" else None
        return predict, climatology, active_factors

    if c.model in ("logit", "elastic"):
        from sklearn.linear_model import LogisticRegression
        if c.model == "elastic":
            estimator = LogisticRegression(C=c.strength, penalty="elasticnet", l1_ratio=c.l1_ratio,
                                           max_iter=2000, tol=1e-5, random_state=SEED, solver="saga")
        else:
            estimator = LogisticRegression(C=c.strength, max_iter=1000, random_state=SEED, solver="lbfgs",
                                           class_weight="balanced" if c.balance_classes else None)
    elif c.model == "lgbm":
        from lightgbm import LGBMClassifier
        estimator = LGBMClassifier(n_estimators=c.rounds, learning_rate=.05, max_depth=1,
                                   num_leaves=2, min_child_samples=20, reg_lambda=5.,
                                   verbosity=-1, n_jobs=1, random_state=SEED, deterministic=True,
                                   force_col_wise=True)
    elif c.model == "xgb":
        from xgboost import XGBClassifier
        estimator = XGBClassifier(n_estimators=c.rounds, learning_rate=.05, max_depth=1,
                                  min_child_weight=8., reg_lambda=5., n_jobs=1,
                                  random_state=SEED, tree_method="hist", verbosity=0)
    elif c.model == "cat":
        from catboost import CatBoostClassifier
        estimator = CatBoostClassifier(iterations=c.rounds, learning_rate=.05, depth=1,
                                       l2_leaf_reg=8., thread_count=1, random_seed=SEED,
                                       verbose=False, allow_writing_files=False)
    elif c.model == "nb":
        from sklearn.naive_bayes import GaussianNB
        estimator = GaussianNB(var_smoothing=c.strength)
    elif c.model == "lda":
        from sklearn.discriminant_analysis import LinearDiscriminantAnalysis

        estimator = LinearDiscriminantAnalysis(solver="lsqr", shrinkage=c.strength)
    elif c.model == "stumps":
        from sklearn.ensemble import GradientBoostingClassifier

        estimator = GradientBoostingClassifier(n_estimators=c.rounds, learning_rate=.05, max_depth=1,
                                                min_samples_leaf=12, random_state=SEED)
    else:
        raise ValueError(c.model)
    active = w.y != 0
    matrix = np.nan_to_num(z, nan=0.)
    if sample_weight is None:
        estimator.fit(matrix[active], (w.y[active] > 0).astype(int))
    else:
        estimator.fit(matrix[active], (w.y[active] > 0).astype(int), sample_weight=sample_weight[active])

    def predict(new):
        zs = scale(new)
        matrix = np.nan_to_num(zs, nan=0.)
        # Direct booster avoids column-name warnings introduced by the LightGBM sklearn wrapper.
        raw_p = estimator.booster_.predict(matrix, num_threads=1) if c.model == "lgbm" else estimator.predict_proba(matrix)[:, 1]
        p = (1 - c.shrink) * raw_p + c.shrink * climatology
        p[np.isnan(zs).all(axis=1)] = np.nan
        direction = np.where(p > .5 + c.delta, 1, np.where(p < .5 - c.delta, -1, 0))
        return p, p, 2 * np.abs(p - .5), direction

    active_factors = chosen[estimator.coef_[0] != 0] if c.model in ("logit", "elastic") else None
    return predict, climatology, active_factors


def week_key(ts, cadence):
    if cadence == "weekly":
        iso = ts.isocalendar()
        return iso.year, iso.week
    if cadence == "monthly":
        return ts.year, ts.month
    raise ValueError(cadence)


def walk(p, config, start=None, end=None, cache=None):
    idx = p.factors.index
    warm = p.labels.index[0] + pd.DateOffset(months=config.months)
    since = max(warm, pd.Timestamp(start)) if start is not None else warm
    lower = idx.searchsorted(since)
    upper = len(idx) if end is None else idx.searchsorted(pd.Timestamp(end), side="right")
    if lower >= upper:
        raise ValueError("No prediction dates after training warmup")
    first = lower
    while first > 0 and idx[first - 1] >= warm and week_key(idx[first - 1], config.cadence) == week_key(idx[lower], config.cadence):
        first -= 1
    boundary = [first]
    boundary.extend(i for i in range(first + 1, upper) if week_key(idx[i], config.cadence) != week_key(idx[i-1], config.cadence))
    rows, trace = [], []
    reuse_windows = cache is not None
    cache = {} if cache is None else cache
    # Phase samples are nonoverlapping only when the actual calendar span is five rows.
    target_positions = idx.get_indexer(p.labels.target_date)
    phase = np.where(target_positions - p.label_positions == HORIZON,
                     p.label_positions % HORIZON, -1)
    for lo, hi in zip(boundary, boundary[1:] + [upper]):
        date = idx[lo]
        key = (date, config.months)
        if key not in cache:
            lab = p.labels
            mask = (lab.index >= date - pd.DateOffset(months=config.months)) & (lab.target_date < date)
            subset = lab.loc[mask]
            if len(subset) < 100:
                raise ValueError(f"Insufficient realized training history for {date.date()}")
            w = Window(p.label_x[mask], subset.actual_direction.to_numpy(), subset.index,
                       subset.target_date, subset.change.to_numpy(), phase[mask],
                       p.inventory, p.tenor)
            w.stats()
            cache[key] = w
        w = cache[key]
        if not reuse_windows:
            del cache[key]
        if not (w.targets < date).all():
            raise AssertionError("Target date leakage")
        chosen, audit, n_eligible = w.select(config)
        predict, climate, active_factors = fit_model(w, config, chosen)
        target_max = w.targets.max()
        fit_count = len(w.y) if config.model in CONTINUOUS_TARGET_MODELS else int(np.sum(w.y != 0))
        name_ids = p.factors.columns[chosen].tolist()
        trace.append({"fit_date": date.date().isoformat(), "train_first_feature": str(w.dates.min().date()),
                      "train_last_feature": str(w.dates.max().date()), "train_last_target": str(target_max.date()),
                      "n_screen": len(w.y), "n_fit": fit_count if predict else 0,
                      "n_eligible": n_eligible, "model_available": predict is not None, "selected": audit,
                      "nonzero_coefficient_factors": None if active_factors is None
                      else p.factors.columns[active_factors].tolist()})
        begin = max(lo, lower)
        if begin >= hi:
            continue
        if predict is None:
            n = hi - begin
            scores = probs = confidence = np.full(n, np.nan)
            signs = np.zeros(n, dtype=int)
        else:
            # Keep the same prediction batch when a replay starts mid-week.
            scores, probs, confidence, signs = (a[begin-lo:] for a in predict(p.x[lo:hi]))
        for i, (s, prob, conf, sign) in enumerate(zip(scores, probs, confidence, signs), begin):
            d = idx[i]
            if target_max >= d:
                raise AssertionError("Target date leakage on prediction")
            if d in p.labels.index:
                t = p.labels.at[d, "target_date"]
            else:
                j = i + HORIZON
                t = idx[j] if j < len(idx) else pd.NaT
            rows.append((d, t, int(sign), s, prob, conf, climate, date, target_max,
                         fit_count if predict else 0, "|".join(name_ids)))
    columns = ["feature_date", "target_date", "predicted_direction", "score", "prob_up", "confidence",
               "climatology_up", "fit_date", "train_last_target", "train_n", "factor_ids"]
    return pd.DataFrame(rows, columns=columns), trace
