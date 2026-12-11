"""Rolling week-close and mid-month models on the authorized gray clocks."""
from dataclasses import dataclass
from pathlib import Path

from factor_lab import (CONTINUOUS_TARGET_MODELS, SCORE_MODELS, Window, Panel, ic_matrix,
                        pd, np, load_panel, locate, fit_model)

TASKS = ("weekly_point", "monthly")


@dataclass
class PeriodicPanel:
    task: str
    panel: Panel
    labels: pd.DataFrame
    schedule: pd.DataFrame

    @property
    def tenor(self):
        return self.panel.tenor


def bucket_source(axis, task, as_of):
    if task == "monthly":
        x = axis[axis.day <= 15]
        buckets = x.to_period("M")
        limit = pd.Timestamp(as_of)
        closed = buckets.start_time + pd.Timedelta(days=14) <= limit
    else:
        x = axis
        buckets = x.to_period("W-SUN")
        limit = pd.Timestamp(as_of)
        # A Saturday week-close decision cannot include an incomplete trading week.
        closed = buckets.end_time.normalize() - pd.Timedelta(days=1) <= limit
    return pd.Series(x[closed]).groupby(buckets[closed]).max()


def model_ready_target(date_series, task):
    freq = "M" if task == "monthly" else "W-SUN"
    periods = date_series.dt.to_period(freq)
    if task == "monthly":
        return periods.dt.start_time + pd.Timedelta(days=14)
    return periods.dt.end_time.dt.normalize()


def decision_clock(index, task):
    series = pd.Series(index, index=index)
    observed_close = model_ready_target(series, task)
    # A platform week can end on Saturday. Use that day when this is a trading date.
    if task == "weekly_point":
        observed_close -= pd.Timedelta(days=1)
    return observed_close


def load_periodic(task, tenor, data_dir, as_of=None):
    p = load_panel(task, tenor, data_dir, as_of=as_of)
    grain = "M" if task == "monthly" else "W-SUN"
    labels = p.labels.copy()
    labels["available_at"] = model_ready_target(labels.target_date, task)
    labels["availability_source"] = "conservative_period_end"
    kind = "monthly" if task == "monthly" else "weekly"
    native_hits = list(Path(data_dir).glob(f"factors_graysign_asof*/native/{kind}/samples.csv.gz"))
    if native_hits:
        reference = pd.read_csv(locate(data_dir, "factors_graysign_asof*", f"native/{kind}/samples.csv.gz"),
                                parse_dates=["signal_close_date", "target_date", "label_available_at"])
        visible = reference[reference.target_date <= p.factors.index[-1]]
        native_lookup = visible.set_index(["signal_close_date", "target_date"], verify_integrity=True)["label_available_at"]
        pairs = pd.MultiIndex.from_arrays([labels.index, labels.target_date])
        exact = native_lookup.reindex(pairs).to_numpy()
        has_sample = ~pd.isna(exact)
        labels.loc[has_sample, "available_at"] = exact[has_sample]
        labels.loc[has_sample, "availability_source"] = "exact_native_pair"
    if (labels.available_at < labels.target_date).any():
        raise ValueError("Label availability precedes target close")
    final_axis = p.factors.index[-1]
    cutoff = pd.Timestamp(as_of) if as_of is not None else final_axis
    base = bucket_source(p.factors.index, task, cutoff)
    authority = pd.DatetimeIndex(labels.index.union(pd.DatetimeIndex(labels.target_date)))
    # The official historical date prevails over a close inferred from the factor date axis.
    official_period = authority.to_period(grain)
    duplicated = official_period.duplicated(keep=False)
    override = pd.Series(authority[~duplicated], index=official_period[~duplicated])
    base.loc[base.index.intersection(override.index)] = override.reindex(base.index.intersection(override.index))
    alive = pd.DatetimeIndex(base.to_list()).union(authority).sort_values()
    alive = alive[alive >= labels.index[0]]
    alive = alive[alive <= final_axis]
    dates = pd.DataFrame(index=alive)
    dates.index.name = "feature_date"
    dates["decision_date"] = decision_clock(alive, task)
    dates["target_date"] = pd.Series(alive, index=alive).shift(-1)
    dates.loc[labels.index, "target_date"] = labels.target_date
    return PeriodicPanel(task, p, labels, dates)


class PeriodicWindow(Window):
    def __init__(self, *args, task):
        super().__init__(*args)
        self.task = task

    def stats(self):
        min_rows, min_pairs = (5, 4) if self.task == "monthly" else (18, 13)
        self.selections = {}
        self.coverage = np.isfinite(self.x).mean(axis=0)
        self.orientation = self.inventory.orientation_graylab.to_numpy()
        self.ic = self.orientation * ic_matrix(self.x, self.change, min_pairs=min_pairs)
        blocks = (self.dates.year * 2 + (self.dates.month > 6)).to_numpy()
        self.half_ids = [int(b) for b in np.unique(blocks) if np.sum(blocks == b) >= min_rows]
        self.half = np.array([self.orientation * ic_matrix(
            self.x[blocks == b], self.change[blocks == b], min_pairs=min_pairs)
            for b in self.half_ids]).reshape(-1, self.x.shape[1])
        self.half_good = (self.half > 0).sum(axis=0) / max(1, len(self.half))
        self.spread = np.std(np.nan_to_num(self.half, nan=0.), axis=0) if len(self.half) else np.zeros_like(self.ic)
        self.phase_ics = self.half


def walk_periodic(periodic, config, start=None, end=None, cache=None):
    p, lab = periodic.panel, periodic.labels
    task = periodic.task
    axis = p.factors.index
    warm_date = lab.index[0] + pd.DateOffset(months=config.months)
    schedule = periodic.schedule.loc[warm_date:end]
    if schedule.empty:
        raise ValueError("No completed decision buckets after window warmup")
    reuse_windows = cache is not None
    cache = {} if cache is None else cache
    minimum = 30 if task == "monthly" else 70
    needed = config.months

    def at(feature, next_dates):
        if feature not in axis:
            raise ValueError(f"Decision is not on the trading axis: {feature}")
        state_key = (feature, needed)
        if state_key not in cache:
            mask = (lab.index >= feature - pd.DateOffset(months=needed)) & (lab.target_date < feature) & (lab.available_at < feature)
            visible = lab.loc[mask]
            window = None
            if len(visible) >= minimum:
                window = PeriodicWindow(p.label_x[mask], visible.actual_direction.to_numpy(), visible.index,
                                        visible.target_date, visible.change.to_numpy(),
                                        np.full(len(visible), -1), p.inventory, p.tenor, task=task)
                window.stats()
            cache[state_key] = (window, visible.target_date.max(), visible.available_at.max())
        w, last_target, last_available = cache[state_key]
        if not reuse_windows:
            del cache[state_key]
        if pd.notna(last_target) and (last_target >= feature or last_available >= feature):
            raise AssertionError("Unavailable training label")
        selected, explanation, n_eligible, active = np.array([], dtype=int), [], 0, None
        score = prob = confidence = climate = np.nan
        n, direction, fallback = 0, None, "unavailable_model"
        if w is not None:
            selected, explanation, n_eligible = w.select(config)
            estimate, climate, active = fit_model(w, config, selected)
            if estimate is not None:
                score_arr, prob_arr, conf_arr, _ = estimate(p.x[[axis.get_loc(feature)]])
                score, prob, confidence = score_arr[0], prob_arr[0], conf_arr[0]
                n = len(w.y) if config.model in CONTINUOUS_TARGET_MODELS else int(np.sum(w.y != 0))
                if np.isfinite(score):
                    threshold = 0. if config.model in SCORE_MODELS else .5
                    direction = 1 if score > threshold else -1
                    fallback = ""
                else:
                    fallback = "all_missing"
        row = (feature, next_dates.target_date, direction, score, prob, confidence, climate,
               feature, last_target, n, "|".join(p.factors.columns[selected]),
               next_dates.decision_date, last_available, fallback)
        selected_for_audit = []
        for factor in explanation:
            factor = dict(factor)
            factor["stability_block_ics"] = factor.pop("phase_ics")
            selected_for_audit.append(factor)
        audit = {"fit_date": str(feature.date()),
                 "train_last_target": None if pd.isna(last_target) else str(last_target.date()),
                 "n_eligible": n_eligible, "n_fit": n, "selected": selected_for_audit,
                 "no_signal_fallback": fallback,
                 "train_last_available": None if pd.isna(last_available) else str(last_available.date()),
                 "nonzero_coefficient_factors": None if active is None else p.factors.columns[active].tolist()}
        return row, audit

    lower = 0 if start is None else schedule.index.searchsorted(pd.Timestamp(start))
    carry = None
    rows, log = [], []
    for feature, dates in schedule.iloc[lower:].iterrows():
        row, audit = at(feature, dates)
        direction = row[2]
        if direction is None and carry is None:
            # A sliced replay only needs the last available decision before its start.
            for d, prior_dates in schedule.iloc[:lower].iloc[::-1].iterrows():
                prior, _ = at(d, prior_dates)
                if prior[2] is not None:
                    carry = prior[2]
                    break
            carry = -1 if carry is None else carry
        elif direction is not None:
            carry = direction
        rows.append((*row[:2], carry, *row[3:]))
        log.append(audit)
    columns = ["feature_date", "target_date", "predicted_direction", "score", "prob_up", "confidence",
               "climatology_up", "fit_date", "train_last_target", "train_n", "factor_ids",
               "decision_date", "train_last_available", "fallback"]
    return pd.DataFrame(rows, columns=columns), log
