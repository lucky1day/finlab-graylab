from __future__ import annotations

import logging
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd

from runner.bond_data import (
    HOLDOUT_SPLIT_CONTRACT,
    OVERLAP_TEST_SPLIT_CONTRACT,
    PERIODIC_RESEARCH_V7,
    period_contract,
)
from runner.candidate_lock import build_candidate_lock, candidate_id, candidate_set_sha256
from runner.periodic_factor_naming import periodic_factor_presentation
from runner.factor_statistics import IC_STATISTICS_VERSION, icir_objective
from runner.comparison_context import ComparisonContext
from runner.factor_templates import (
    build_template_candidates,
    candidate_within_raw_limit,
    family_for_candidate,
    model_fields_for_candidate,
    raw_dependencies_for_candidate,
    validate_conditional_units,
    validate_quarterly_windows,
    stratified_field_cap,
)
from runner.runtime import (
    train_correlation_rejects, train_score_available,
    CURATED_TEST_GATE,
    DAILY_V7_GATE,
    DAILY_T5_CONTRACT,
    DAILY_T5_GATE,
    DAILY_T5_PERIODS,
    daily_t5_candidate_passes,
    daily_t5_gate_failures,
    daily_t5_split_masks,
    UNIFIED_PREDICTIVE_CONTRACT, unified_candidate_passes, unified_gate_failures, unified_split_masks,
    SEARCH_TRAIN_GATE,
    build_daily_observations,
    evaluate_signal_rule,
    fit_signal_rule,
    daily_v7_candidate_passes,
    daily_v7_gate_failures,
    signal_variants,
    test_candidate_passes,
    train_candidate_passes,
)
from gp.bond_gp.nsga2 import rank_population

from .config import SRConfig
from .data import (
    BondDataset,
    date_mask,
    eligible_features,
    load_dataset,
    target_realization_dates,
)
from .expressions import Expression, conditional_factory, evaluate, math_factory, pair_factory, ts_factory
from .metrics import (
    spearman_corr,
)


@dataclass(frozen=True)
class Candidate:
    target: str
    expression: Expression
    signal_rule: dict
    train: dict
    score: float
    raw_dependencies: tuple[str, ...] = ()
    family: str = "other"


class SRMiner:
    def __init__(self, config: SRConfig):
        self.config = config
        self.dataset: BondDataset | None = None
        self.cache: dict[Expression, pd.Series] = {}
        self.candidate_cache: dict[tuple[Expression, str], Candidate] = {}
        self.stage_statistics: list[dict] = []
        self.logger: logging.Logger | None = None
        self.candidate_provenance: dict[tuple[str, Expression], dict] = {}
        self.feature_metadata: dict = {}
        self.max_raw_dependencies = 5
        self.templates_enabled = False
        self.template_candidates = []
        self.raw_dependency_rejections = 0
        self.initial_candidate_fingerprints: dict[str, dict] = {}
        self.comparison_context: ComparisonContext | None = None

    def _comparison(self) -> ComparisonContext | None:
        if self.comparison_context is None and self.dataset is not None:
            self.comparison_context = ComparisonContext.from_config(self.config, self.dataset)
        return self.comparison_context

    def _comparison_kwargs(self, expression: Expression) -> dict:
        context = self._comparison()
        return context.kwargs(expression) if context is not None else {}

    def _unified(self) -> bool:
        return period_contract(self.config) == UNIFIED_PREDICTIVE_CONTRACT

    def _icir_search(self) -> bool:
        return (self._unified()
                and self.config.raw.get("factor_statistics_contract") == IC_STATISTICS_VERSION)

    def _period_passes(self, metrics: dict) -> bool:
        return (unified_candidate_passes(metrics) if self._unified()
                else daily_t5_candidate_passes(metrics))

    def _period_failures(self, metrics: dict) -> list:
        return unified_gate_failures(metrics) if self._unified() else daily_t5_gate_failures(metrics)

    def _daily_t5(self) -> bool:
        return self.config.target_horizon == 5 and (self._unified() or period_contract(self.config) == DAILY_T5_CONTRACT)

    def _train_passes(self, metrics: dict) -> bool:
        return (self._period_passes(self._selection_metrics(metrics)) if self._daily_t5()
                else train_candidate_passes(metrics))

    def _selection_metrics(self, metrics: dict) -> dict:
        # 方向只在 train 拟合；搜索先保留反向有效因子，最终 neg 变体仍须通过正 IC 门槛。
        return metrics if self._unified() else {**metrics, "ic": abs(float(metrics.get("ic", np.nan)))}

    def _train_period(self) -> dict:
        return {"train_start": self.config.periods.train_start,
                "train_end": self.config.periods.train_end,
                "date_basis": "realization_date"}

    def _threshold_policy(self) -> dict | None:
        context = self._comparison()
        if context is not None:
            return dict(context.policy)
        policy = self.config.mining.get("signal_thresholds")
        if not self._daily_t5():
            return policy
        return {"down_quantile": 0.3, "up_quantile": 0.7,
                "history_window": 252, "min_history": 60,
                **(policy or {}), "method": "historical_quantile"}

    def _fit_rule(self, signal: pd.Series, target: pd.Series, expression: Expression | None = None) -> dict:
        context = self._comparison()
        if context is not None and expression is None:
            raise ValueError("Explicit signal comparison requires the candidate expression")
        policy = context.threshold_policy(expression) if context is not None else self._threshold_policy()
        if expression is not None:
            validate_conditional_units(expression, self.feature_metadata)
            validate_quarterly_windows(expression, self.feature_metadata, signal_policy=policy,
                                       reference=context.reference_expression if context is not None else None)
        rule = fit_signal_rule(signal, target, self.config.target_horizon, policy,
                               orientation_metric="spearman" if self._icir_search() else "pearson",
                               **(context.kwargs(expression) if context is not None else {}))
        if context is None and self._daily_t5() and not rule.get("valid", False):
            # 无法拟合的 rank01 也留下失败证据，保留尝试的历史分位策略而非零阈值标签。
            rule.update(threshold_policy=policy, fit_method="historical_quantile_band",
                        fit_period="past_signals_only", cut_down=policy["down_quantile"],
                        cut_up=policy["up_quantile"])
        return rule

    def _raw_dependencies(self, expression: Expression) -> tuple[str, ...]:
        target_columns = getattr(self.dataset, "target_codes", None)
        if target_columns is None:
            target_columns = self.config.targets
        dependencies = raw_dependencies_for_candidate(
            expression, target_columns=target_columns, metadata=self.feature_metadata
        )
        context = self._comparison()
        return tuple(dict.fromkeys((*dependencies, *(context.reference_dependencies if context is not None else ()))))

    def _valid_dependencies(self, expression: Expression) -> bool:
        if self.dataset is not None and any(
            field not in self.dataset.features for field in model_fields_for_candidate(expression)
        ):
            return False
        try:
            validate_conditional_units(expression, self.feature_metadata)
            validate_quarterly_windows(expression, self.feature_metadata,
                signal_policy=self._threshold_policy(),
                reference=(self._comparison().reference_expression if self._comparison() is not None else None))
        except ValueError:
            return False
        context = self._comparison()
        if context is not None and (
            not context.valid_candidate(expression)
            or len(self._raw_dependencies(expression)) > self.max_raw_dependencies
        ):
            return False
        target_columns = getattr(self.dataset, "target_codes", None)
        if target_columns is None:
            target_columns = self.config.targets
        return candidate_within_raw_limit(
            expression, target_columns=target_columns, metadata=self.feature_metadata,
            maximum=self.max_raw_dependencies,
        )

    def _masks(self) -> dict[str, pd.Series]:
        if self._daily_t5():
            return (unified_split_masks if self._unified() else daily_t5_split_masks)(self.dataset.features.index, self.config)
        periods = self.config.periods
        index = self.dataset.features.index
        train = date_mask(
            index, periods.train_start, periods.train_end,
            self.config.target_horizon,
        )
        return {
            "train": train,
            "oos": date_mask(
                index, periods.oos_start, periods.oos_end,
                self.config.target_horizon,
                fit_mask=(None if period_contract(self.config) == PERIODIC_RESEARCH_V7
                          else train),
            ),
        }

    def _raw_feature_screen(self, fields: list[str], masks: dict[str, pd.Series]) -> list[str]:
        max_features = int(self.config.data.get("max_raw_features", 80))
        train_mask = masks["train"].to_numpy()
        scores: dict[str, float] = {}
        for field in fields:
            signal = self.dataset.features[field]
            if self._comparison() is not None:
                expression = Expression.raw(field)
                if not self._comparison().valid_candidate(expression):
                    scores[field] = 0.0
                    continue
                signal = self._comparison().score(signal, expression)
            signal = signal.loc[train_mask]
            best = 0.0
            for target in self.dataset.targets.columns:
                corr = spearman_corr(
                    signal,
                    self.dataset.targets[target].loc[train_mask],
                )
                if pd.notna(corr):
                    best = max(best, abs(float(corr)))
            scores[field] = best
        mandatory = [field for field in fields if field.startswith("CURVE__") or field.startswith("DR007")]
        ordered = sorted(fields, key=lambda field: (-scores[field], field))
        random_seed = self.config.mining.get("random_seed")
        if random_seed is None:
            return list(dict.fromkeys([*mandatory, *ordered[:max_features]]))

        mandatory_set = set(mandatory)
        available = [field for field in ordered if field not in mandatory_set]
        remaining = max(0, max_features - len(mandatory))
        # Keep the randomized pool quality-aware: sample from the best 2x
        # coverage/IC-ranked fields, then let the normal SR stages score every
        # generated expression.  The same seed reproduces the same pool.
        pool = available[: min(len(available), max(remaining * 2, remaining))]
        random.Random(int(random_seed)).shuffle(pool)
        return list(dict.fromkeys([*mandatory, *pool[:remaining]]))

    def _score_expression(self, expression: Expression, target: str, masks: dict[str, pd.Series]) -> Candidate:
        if not self._valid_dependencies(expression):
            raise ValueError("SR candidate exceeds data.max_raw_dependencies or has unknown lineage")
        key = (expression, target)
        if key in self.candidate_cache:
            return self.candidate_cache[key]
        signal = evaluate(expression, self.dataset.features, self.cache)
        y = self.dataset.targets[target]
        train_mask = masks["train"].to_numpy()
        realization_dates = target_realization_dates(
            self.dataset.features.index, self.config.target_horizon
        )
        signal_rule = self._fit_rule(
            signal if self._comparison() is not None else signal.loc[train_mask],
            y.loc[train_mask],
            expression,
        )
        train_metrics = evaluate_signal_rule(
            signal,
            y.loc[train_mask],
            signal_rule,
            realization_dates=realization_dates.loc[train_mask],
            include_stability=True,
            **self._comparison_kwargs(expression),
        )
        required = (
            train_metrics["ic"],
            train_metrics["directional_accuracy"],
            train_metrics["direction_balance"],
        )
        if (
            not signal_rule["valid"]
            or train_metrics["n_obs"] < 30
            or not all(np.isfinite(value) for value in required)
        ):
            score = -np.inf
        else:
            if self._unified():
                stability_objective = (icir_objective(train_metrics) if self._icir_search() else
                                       train_metrics.get("ic_stability") if train_metrics.get("ic_stability") is not None else -1.0)
                score = float(0.5 * train_metrics["aligned_ic"]
                              + 0.375 * (2.0 * train_metrics["directional_accuracy"] - 1.0)
                              + 0.125 * stability_objective
                              - 0.001 * expression.complexity)
            elif period_contract(self.config) == PERIODIC_RESEARCH_V7:
                score = float(
                    1_000_000.0 * float(train_metrics.get("min_year_directional_accuracy") or 0.0)
                    + 1_000.0 * float(train_metrics["directional_accuracy"])
                    + abs(float(train_metrics["ic"]))
                    + 0.01 * float(train_metrics["direction_balance"])
                    - 0.001 * expression.complexity
                )
            else:
                score = float(
                    (4.0 / 8.0) * abs(train_metrics["ic"])
                    + (3.0 / 8.0)
                    * (2.0 * train_metrics["directional_accuracy"] - 1.0)
                    + (1.0 / 8.0) * train_metrics["direction_balance"]
                    - 0.001 * expression.complexity
                )
        candidate = Candidate(
            target=target,
            expression=expression,
            signal_rule=signal_rule,
            train=train_metrics,
            score=float(score),
            raw_dependencies=self._raw_dependencies(expression),
            family=family_for_candidate(expression, self.template_candidates),
        )
        self.candidate_cache[key] = candidate
        return candidate

    def _selection_record(
        self,
        candidate: Candidate,
        *,
        training_rank: int,
        pareto_rank: int | None,
        crowding_distance: float | None = None,
    ) -> dict:
        """生成只含训练期证据的阶段记录，便于复核每轮 SR 搜索结果。"""
        dependencies = candidate.raw_dependencies or self._raw_dependencies(candidate.expression)
        distance = crowding_distance
        if distance is not None and not np.isfinite(distance):
            distance = None
        return {
            "target": candidate.target,
            "formula": str(candidate.expression),
            "specification": candidate.expression.to_dict(),
            "train_metrics": dict(candidate.train),
            "raw_dependencies": list(dependencies),
            "training_rank": int(training_rank),
            "pareto_rank": int(pareto_rank) if pareto_rank is not None else None,
            "pareto_crowding_distance": float(distance) if distance is not None else None,
            "selection_score": float(candidate.score),
            **({"train_period": self._train_period(),
                "train_gate": dict(DAILY_T5_GATE),
                "signal_rule": dict(candidate.signal_rule),
                "selection_metrics": self._selection_metrics(candidate.train),
                "selection_ic_basis": ("aligned_continuous_spearman_ic" if self._unified()
                                           else "absolute_train_ic_after_train_direction_fit"),
                "train_gate_passed": self._train_passes(candidate.train)}
               if self._daily_t5() else {}),
        }

    def _screen(self, expressions: list[Expression], masks: dict[str, pd.Series], stage: str) -> list[Candidate]:
        width = int(self.config.mining["beam_width_per_target"])
        threshold = float(self.config.mining["decorrelation_threshold"])
        selected: list[Candidate] = []
        for target in self.dataset.targets.columns:
            eligible_expressions = []
            for expression in dict.fromkeys(expressions):
                if self._valid_dependencies(expression):
                    eligible_expressions.append(expression)
                else:
                    self.raw_dependency_rejections += 1
            ranked = sorted(
                (self._score_expression(expression, target, masks) for expression in eligible_expressions),
                key=lambda item: (
                    not self._train_passes(item.train),
                    -item.score,
                    str(item.expression),
                ),
            )
            pareto_candidates = (ranked if self._daily_t5() else
                                [item for item in ranked if np.isfinite(item.score)])
            if self._unified():
                objectives = [
                    (float(item.train["aligned_ic"]),
                     2.0 * float(item.train["directional_accuracy"]) - 1.0,
                     (icir_objective(item.train) if self._icir_search() else
                      float(item.train["ic_stability"]) if item.train.get("ic_stability") is not None else -1.0),
                     float(item.train["direction_balance"]), -0.001 * item.expression.complexity)
                    if np.isfinite(item.score) else (-1.0,) * 5 for item in pareto_candidates
                ]
            elif self._daily_t5():
                objectives = [
                    (abs(float(item.train["ic"])),
                     2.0 * float(item.train["directional_accuracy"]) - 1.0,
                     float(item.train["direction_balance"]),
                     float(item.train["trade_rate"]),
                     -0.001 * float(item.expression.complexity))
                    if np.isfinite(item.score) else (-1.0,) * 5
                    for item in pareto_candidates
                ]
            elif period_contract(self.config) == PERIODIC_RESEARCH_V7:
                objectives = [
                    (float(item.train.get("min_year_directional_accuracy") or 0.0),
                     float(item.train["directional_accuracy"]),
                     abs(float(item.train["ic"])),
                     float(item.train["direction_balance"]),
                     -0.001 * float(item.expression.complexity))
                    for item in pareto_candidates
                ]
            else:
                objectives = [
                    (abs(float(item.train["ic"])),
                     2.0 * float(item.train["directional_accuracy"]) - 1.0,
                     float(item.train["direction_balance"]),
                     float(item.train["trade_rate"]),
                     -0.001 * float(item.expression.complexity))
                    for item in pareto_candidates
                ]
            pareto = rank_population(objectives)
            rank_by_expression = {
                pareto_candidates[item.index].expression: item
                for item in pareto
            }
            archive_added = 0
            for candidate, rank in zip(pareto_candidates, pareto):
                passed = self._train_passes(candidate.train)
                if not (passed or rank.rank <= 1):
                    continue
                key = (target, candidate.expression)
                if key not in self.candidate_provenance:
                    self.candidate_provenance[key] = {
                        "train_gate_stages": [],
                        "pareto_rank_0_stages": [],
                        "pareto_rank_1_stages": [],
                        **({"train_period": self._train_period()} if self._daily_t5() else {}),
                    }
                    archive_added += 1
                provenance = self.candidate_provenance[key]
                if passed:
                    provenance["train_gate_stages"].append(stage)
                if rank.rank == 0:
                    provenance["pareto_rank_0_stages"].append(stage)
                elif rank.rank == 1:
                    provenance["pareto_rank_1_stages"].append(stage)
            kept: list[Candidate] = []
            kept_signals: list[pd.Series] = []
            train_mask = masks["train"].to_numpy()
            family_counts: dict[str, int] = {}
            family_quota = max(1, int(self.config.mining.get("factor_templates", {}).get(
                "beam_family_quota", 2
            )))
            selected_expressions = set()
            for enforce_diversity in ((True, False) if self.templates_enabled else (False,)):
                for candidate in ranked:
                    if not np.isfinite(candidate.score):
                        continue
                    if candidate.expression in selected_expressions:
                        continue
                    if enforce_diversity and family_counts.get(candidate.family, 0) >= family_quota:
                        continue
                    signal = evaluate(candidate.expression, self.dataset.features, self.cache)
                    if self._comparison() is not None:
                        signal = self._comparison().score(signal, candidate.expression)
                    signal = signal.loc[train_mask]
                    if self._unified() and (not train_score_available(signal) or any(
                            train_correlation_rejects(signal, other, threshold) for other in kept_signals)):
                        continue
                    correlations = []
                    for other in kept_signals:
                        paired = pd.concat([signal, other], axis=1).dropna()
                        if len(paired) >= 3 and paired.iloc[:, 0].nunique() >= 2 and paired.iloc[:, 1].nunique() >= 2:
                            correlations.append(
                                abs(spearman_corr(paired.iloc[:, 0], paired.iloc[:, 1]))
                            )
                    if correlations and max(correlations) >= threshold:
                        continue
                    kept.append(candidate)
                    kept_signals.append(signal)
                    selected_expressions.add(candidate.expression)
                    family_counts[candidate.family] = family_counts.get(candidate.family, 0) + 1
                    if len(kept) >= width:
                        break
                if len(kept) >= width:
                    break
            selected.extend(kept)
            # 每个阶段单独保存 train 门槛通过者与 Pareto rank 0/1；这里不读测试期指标。
            train_passed_factors = []
            rank01 = []
            for training_rank, candidate in enumerate(ranked, start=1):
                rank_info = rank_by_expression.get(candidate.expression)
                rank_value = rank_info.rank if rank_info is not None else None
                passed = self._train_passes(candidate.train)
                if passed or (rank_value is not None and rank_value <= 1):
                    crowding = rank_info.crowding_distance if rank_info is not None else None
                    record = self._selection_record(
                        candidate,
                        training_rank=training_rank,
                        pareto_rank=rank_value,
                        crowding_distance=crowding,
                    )
                    if passed:
                        train_passed_factors.append(record)
                    if rank_value is not None and rank_value <= 1:
                        rank01.append({**record, "train_gate_passed": passed})
            statistics = {
                "stage": stage,
                "target": target,
                "scored": len(ranked),
                "train_gate_passed": sum(self._train_passes(item.train) for item in ranked),
                "pareto_rank_0": sum(item.rank == 0 for item in pareto),
                "pareto_rank_1": sum(item.rank == 1 for item in pareto),
                "archive_added": archive_added,
                "archive_total": sum(key[0] == target for key in self.candidate_provenance),
                "selected": len(kept),
                "train_passed_factors": train_passed_factors,
                "rank01": rank01,
                **({"train_period": self._train_period(),
                    "selection_ic_basis": ("aligned_continuous_spearman_ic" if self._unified()
                                           else "absolute_train_ic_after_train_direction_fit"),
                    "train_gate": dict(DAILY_T5_GATE)} if self._daily_t5() else {}),
            }
            self.stage_statistics.append(statistics)
            if self.logger is not None:
                self.logger.info(
                    "SR stage=%s target=%s scored=%s train_gate_passed=%s "
                    "pareto_rank_0=%s pareto_rank_1=%s archive_total=%s selected=%s",
                    stage,
                    target,
                    statistics["scored"],
                    statistics["train_gate_passed"],
                    statistics["pareto_rank_0"],
                    statistics["pareto_rank_1"],
                    statistics["archive_total"],
                    statistics["selected"],
                )
        return selected

    def run(
        self,
        evaluate_oos: bool,
        metric_evaluator: Callable,
        logger: logging.Logger,
    ) -> dict:
        self.logger = logger
        self.dataset = load_dataset(self.config, for_mining=True)
        self.feature_metadata = getattr(self.dataset, "feature_metadata", {}) or {}
        self.comparison_context = ComparisonContext.from_config(self.config, self.dataset)
        self.max_raw_dependencies = min(5, int(self.config.data.get("max_raw_dependencies", 5)))
        masks = self._masks()
        fields = eligible_features(
            self.dataset.features,
            masks["train"],
            excluded=(),
            min_coverage=float(self.config.data.get("min_train_coverage", 0.9)),
        )
        fields = self._raw_feature_screen(fields, masks)
        fields = stratified_field_cap(
            fields, int(self.config.data.get("max_raw_features", len(fields))),
            metadata=self.feature_metadata,
        )
        target_columns = getattr(self.dataset, "target_codes", self.config.targets)
        fields = [field for field in fields if candidate_within_raw_limit(
            Expression.raw(field), target_columns=target_columns,
            metadata=self.feature_metadata, maximum=self.max_raw_dependencies,
        )]
        if not fields:
            raise ValueError("No eligible SR field satisfies data.max_raw_dependencies")
        template_settings = self.config.mining.get("factor_templates", {})
        self.templates_enabled = bool(template_settings.get("enabled", False))
        self.template_candidates = []
        if self.templates_enabled:
            self.template_candidates = build_template_candidates(
                fields, method="SR", operators=self.config.operators,
                frequency=str(getattr(self.dataset, "target_frequency", "daily")),
                windows=self.config.mining["windows"],
                budget=int(template_settings.get("candidate_budget", 180)),
                target_columns=target_columns, metadata=self.feature_metadata,
                max_raw_dependencies=self.max_raw_dependencies,
                seed=int(self.config.mining.get("random_seed", 0)),
            )
        logger.info(
            "SR data loaded rows=%s eligible_features=%s target=%s initial_pool_seed=%s",
            len(self.dataset.features),
            len(fields),
            self.config.target_tenor,
            self.config.mining.get("random_seed"),
        )
        raw = [Expression.raw(field) for field in fields]

        operators = self.config.operators
        logger.info("SR stage=math_factory input_features=%s", len(raw))
        initial_candidates = [
            *math_factory(raw, list(operators["unary"]), dict(operators["lagged"])),
            *(item.candidate for item in self.template_candidates),
        ]
        initial_specs = [
            {"formula": str(expression), "specification": expression.to_dict()}
            for expression in initial_candidates
        ]
        unique_specs = {item["formula"]: item for item in initial_specs}
        initial_fingerprint = {
            "ordered_candidates": [item["formula"] for item in initial_specs],
            "sequence_sha256": candidate_set_sha256(initial_specs),
            "set_sha256": candidate_set_sha256([
                unique_specs[key] for key in sorted(unique_specs)
            ]),
        }
        self.initial_candidate_fingerprints = {
            str(target): initial_fingerprint for target in self.dataset.targets.columns
        }
        stage1 = self._screen(initial_candidates, masks, "math_factory")
        stage1_expr = list(dict.fromkeys(candidate.expression for candidate in stage1))
        logger.info("SR stage=math_factory kept=%s", len(stage1_expr))
        stage2 = self._screen(
            ts_factory(
                stage1_expr,
                list(self.config.mining["windows"]),
                list(operators["rolling"]),
            ),
            masks,
            "ts_factory",
        )
        stage2_expr = list(dict.fromkeys(candidate.expression for candidate in stage2))
        logger.info("SR stage=ts_factory kept=%s", len(stage2_expr))
        anchors = stage1_expr[: int(self.config.mining.get("max_pair_anchors", 8))]
        pair_candidates = pair_factory(
                stage2_expr,
                anchors,
                list(operators["binary"]),
                list(self.config.mining["windows"]),
            )
        if operators.get("ternary"):
            pair_candidates = conditional_factory(pair_candidates, anchors, list(operators["ternary"]))
        finalists = self._screen(
            pair_candidates,
            masks,
            "pair_factory",
        )
        logger.info("SR stage=pair_factory beam_selected=%s", len(finalists))

        final_candidates = [
            self.candidate_cache[(expression, target)]
            for target, expression in self.candidate_provenance
        ]
        final_candidates.sort(
            key=lambda item: (
                not self._train_passes(item.train),
                -item.score,
                str(item.expression),
            )
        )
        plans: list[tuple[int, Candidate, dict, dict]] = []
        oos_mask = masks["oos"].to_numpy()
        realization_dates = target_realization_dates(
            self.dataset.features.index, self.config.target_horizon
        )
        train_mask = masks["train"].to_numpy()
        for rank, candidate in enumerate(final_candidates, start=1):
            base_signal = evaluate(candidate.expression, self.dataset.features, self.cache)
            variants = signal_variants(
                base_signal,
                str(candidate.expression),
                candidate.train["ic"],
            )
            for variant in variants:
                postprocess = variant["postprocess"]
                signal = variant["signal"]
                signal_rule = (
                    candidate.signal_rule
                    if postprocess == "identity"
                    else self._fit_rule(
                        signal if self._comparison() is not None else signal.loc[train_mask],
                        self.dataset.targets[candidate.target].loc[train_mask],
                        candidate.expression,
                    )
                )
                plans.append((rank, candidate, variant, signal_rule))
        periodic_v7 = period_contract(self.config) == PERIODIC_RESEARCH_V7
        daily_t5 = self._daily_t5()
        candidate_lock = None
        frozen_train_metrics = {}
        if periodic_v7 or daily_t5:
            scored_plans = []
            for plan in plans:
                _rank, candidate, variant, signal_rule = plan
                target = candidate.target
                train_metrics = metric_evaluator(
                    variant["signal"], self.dataset.targets[target].loc[train_mask],
                    signal_rule, realization_dates.loc[train_mask],
                    **self._comparison_kwargs(candidate.expression),
                )
                train_metrics["expected_n_obs"] = int(
                    self.dataset.targets[target].loc[train_mask].notna().sum()
                )
                sort_key = (
                    not (self._period_passes(train_metrics) if daily_t5
                         else daily_v7_candidate_passes(train_metrics)),
                    -float(train_metrics.get("min_year_directional_accuracy") or 0.0),
                    -float(train_metrics.get("directional_accuracy") or 0.0),
                    -(float(train_metrics.get("aligned_ic") or 0.0) if self._unified()
                      else abs(float(train_metrics.get("ic") or 0.0))),
                    int(candidate.expression.complexity), variant["formula"],
                )
                scored_plans.append((plan, train_metrics, sort_key))
            scored_plans.sort(key=lambda entry: entry[2])
            if self._unified():
                kept_plans, kept_scores = [], {}
                for entry in scored_plans:
                    (_rank, item, variant, rule), _, _ = entry
                    value = variant["signal"]
                    if self._comparison() is not None:
                        value = self._comparison().score(value, item.expression, rule.get("orientation", 1.0))
                    value = value.loc[train_mask]
                    if (not train_score_available(value) or any(train_correlation_rejects(value, other)
                           for other in kept_scores.get(item.target, []))):
                        continue
                    kept_plans.append(entry)
                    kept_scores.setdefault(item.target, []).append(value)
                scored_plans = kept_plans
            if daily_t5:
                deduplicated = []
                seen = set()
                for entry in scored_plans:
                    (_rank, candidate, variant, signal_rule), train_metrics, _sort_key = entry
                    identity = candidate_set_sha256([
                        candidate.target, "".join(variant["formula"].split()),
                        {"threshold_policy": signal_rule.get("threshold_policy", {}),
                         "orientation": signal_rule.get("orientation", 1.0)},
                    ])
                    if identity not in seen:
                        seen.add(identity)
                        deduplicated.append(entry)
                scored_plans = deduplicated
            else:
                budget = max(1, int(self.config.mining.get(
                    "top_k", self.config.mining.get("beam_width_per_target", 15)
                )))
                scored_plans = [entry for entry in scored_plans
                                if daily_v7_candidate_passes(entry[1])][:budget]
            plans = [entry[0] for entry in scored_plans]
            lock_candidates = []
            for lock_rank, (plan, train_metrics, _sort_key) in enumerate(scored_plans, 1):
                _rank, candidate, variant, signal_rule = plan
                target = candidate.target
                specification = candidate.expression.to_dict()
                cid = candidate_id(
                    formula=variant["formula"], specification=specification,
                    tenor=target, frequency="daily", method="SR",
                    **({"target_horizon": 5, "signal_strategy": {
                        "threshold_policy": signal_rule.get("threshold_policy", {}),
                        "orientation": signal_rule.get("orientation", 1.0),
                    }} if daily_t5 else {}),
                )
                frozen_train_metrics[cid] = train_metrics
                lock_candidates.append({
                    "candidate_id": cid, "rank": lock_rank,
                    "formula": variant["formula"], "specification": specification,
                    "target_tenor": target, "target_frequency": "daily",
                    "method": "SR", "signal_rule": signal_rule,
                    "train_metrics": train_metrics,
                    **({"target_horizon": 5,
                        "train_period": self._train_period(),
                        "candidate_sources": self.candidate_provenance[(target, candidate.expression)]}
                       if daily_t5 else {}),
                })
            candidate_lock = build_candidate_lock(
                lock_candidates,
                selection_rule=(
                    "all_train_gate_or_pareto_rank_0_1_candidates_deduplicated_by_tenor_formula_signal_strategy"
                    if daily_t5 else
                    "train_gate_then_min_year_directional_accuracy_then_directional_accuracy_then_train_ic_top_top_k"
                ),
            )
        logger.info("SR final candidate set frozen factors=%s", len(plans))
        rows: list[dict] = []
        for rank, candidate, variant, signal_rule in plans:
            dependencies = self._raw_dependencies(candidate.expression)
            if len(set(dependencies)) > self.max_raw_dependencies:
                raise AssertionError("SR final factor exceeds data.max_raw_dependencies")
            postprocess = variant["postprocess"]
            signal = variant["signal"]
            name = f"SR_{candidate.target}_{rank:03d}"
            if postprocess == "neg":
                name += "_NEG"
            presentation = (periodic_factor_presentation(
                Path(__file__).resolve().parents[2],
                'daily' if daily_t5 else str(self.config.raw.get('target_frequency', 'weekly')),
                candidate.target, 'SR', variant['formula'], rank) if periodic_v7 or daily_t5 else {})
            name = presentation.get('factor_name', name)
            split_masks = {"train": train_mask}
            if evaluate_oos:
                split_masks["oos"] = oos_mask
                if daily_t5:
                    split_masks["monitor_2026"] = masks["monitor_2026"].to_numpy()
                    if self._unified():
                        split_masks["test"] = masks["test"].to_numpy()
            metrics = {}
            observations = {}
            for split, mask in split_masks.items():
                split_dates = realization_dates.loc[mask]
                target = self.dataset.targets[candidate.target].loc[mask]
                metrics[split] = metric_evaluator(
                    signal, target, signal_rule, split_dates,
                    **self._comparison_kwargs(candidate.expression),
                )
                metrics[split]["expected_n_obs"] = int(np.asarray(mask).sum() if self._icir_search() else target.notna().sum())
                metrics[split]["ic_kind"] = "pearson_signal_vs_direction_target"
                if split in ("oos", "monitor_2026"):
                    metrics[split]["split_contract"] = (
                        OVERLAP_TEST_SPLIT_CONTRACT if periodic_v7 else HOLDOUT_SPLIT_CONTRACT
                    )
                observations[split] = build_daily_observations(
                    signal, target, signal_rule, split_dates,
                    include_unavailable=self._unified(),
                    retain_missing_targets=self._icir_search(),
                    **self._comparison_kwargs(candidate.expression),
                )
            factor_id = candidate_id(
                formula=variant["formula"], specification=candidate.expression.to_dict(),
                tenor=candidate.target, frequency="daily", method="SR",
                **({"target_horizon": 5, "signal_strategy": {
                    "threshold_policy": signal_rule.get("threshold_policy", {}),
                    "orientation": signal_rule.get("orientation", 1.0),
                }} if daily_t5 else {}),
            ) if periodic_v7 or daily_t5 else None
            row = {
                "factor_name": name,
                **presentation,
                "candidate_id": factor_id,
                "candidate_lock_sha256": candidate_lock["sha256"] if candidate_lock else None,
                "final_candidate": bool(periodic_v7 or daily_t5),
                "target_tenor": candidate.target,
                "rank": rank,
                "formula": variant["formula"],
                "specification": candidate.expression.to_dict(),
                "raw_dependencies": list(dependencies),
                "postprocess": postprocess,
                "complexity": candidate.expression.complexity + variant["complexity_delta"],
                "task": self.config.classification["task"],
                "target_horizon": self.config.target_horizon,
                "horizon_tag": f"T+{self.config.target_horizon}",
                "tags": [f"T+{self.config.target_horizon}"],
                "signal_rule": signal_rule,
                "search_details": {
                    "selection_score": candidate.score,
                    **({"objective_names": ["aligned_ic", "directional_accuracy",
                                            "bounded_block_icir_nonannualized", "direction_balance", "complexity"]}
                       if self._icir_search() else {}),
                    "train_gate_passed": (
                        daily_v7_candidate_passes(candidate.train) if periodic_v7
                        else train_candidate_passes(candidate.train)
                    ),
                    "final_candidate_train_metrics": frozen_train_metrics.get(factor_id),
                    "candidate_sources": self.candidate_provenance[
                        (candidate.target, candidate.expression)
                    ],
                    "test_gate_passed_55": (
                        (daily_v7_candidate_passes(metrics["oos"]) if periodic_v7
                         else test_candidate_passes(metrics["oos"]))
                        if evaluate_oos else None
                    ),
                },
                "metrics": metrics,
                "train_gate": ({"passed": daily_v7_candidate_passes(frozen_train_metrics[factor_id]),
                                "failed_metrics": daily_v7_gate_failures(frozen_train_metrics[factor_id]),
                                "metrics": frozen_train_metrics[factor_id],
                                "thresholds": dict(DAILY_V7_GATE),
                                "minimum_observation_basis": "directional_n_obs",
                                "selection_period": "train",
                                "policy_version": PERIODIC_RESEARCH_V7} if periodic_v7 else None),
                "test_gate": ({"passed": daily_v7_candidate_passes(metrics["oos"]),
                               "failed_metrics": daily_v7_gate_failures(metrics["oos"]),
                               "metrics": metrics["oos"],
                               "thresholds": dict(DAILY_V7_GATE),
                               "minimum_observation_basis": "directional_n_obs",
                               "scope": "locked_candidates_only",
                               "test_overlaps_train": True,
                               "test_independent": False,
                               "policy_version": PERIODIC_RESEARCH_V7}
                              if periodic_v7 and evaluate_oos else None),
                "observations": observations,
            }
            if daily_t5:
                train_metrics = frozen_train_metrics[factor_id]
                row["train_gate"] = {
                    "passed": self._period_passes(train_metrics),
                    "failed_metrics": self._period_failures(train_metrics),
                    "metrics": train_metrics, "thresholds": dict(DAILY_T5_GATE),
                    "selection_period": "train", "train_period": self._train_period(),
                    "policy_version": UNIFIED_PREDICTIVE_CONTRACT if self._unified() else DAILY_T5_CONTRACT,
                }
                row["search_details"].update({
                    "train_gate_passed": self._train_passes(candidate.train),
                    "selection_metrics": self._selection_metrics(candidate.train),
                    "selection_ic_basis": ("aligned_continuous_spearman_ic" if self._unified()
                                           else "absolute_train_ic_after_train_direction_fit"),
                    "final_candidate_train_gate_passed": row["train_gate"]["passed"],
                    "test_gate_passed_55": None,
                })
                if evaluate_oos:
                    period_gates = {
                        split: {"passed": self._period_passes(metrics[split]),
                                "failed_metrics": self._period_failures(metrics[split]),
                                "metrics": metrics[split]}
                        for split in (("oos", "monitor_2026") if self._unified() else DAILY_T5_PERIODS)
                    }
                    row["test_gate"] = {
                        "passed": all(gate["passed"] for gate in period_gates.values()),
                        "periods": period_gates, "thresholds": dict(DAILY_T5_GATE),
                        "scope": "annual_test_only" if self._unified() else "all_locked_candidates_all_curated_periods",
                        "test_overlaps_train": False, "test_independent": True,
                        "policy_version": UNIFIED_PREDICTIVE_CONTRACT if self._unified() else DAILY_T5_CONTRACT,
                    }
                    row["search_details"]["test_gate_passed_55"] = row["test_gate"]["passed"]
            if postprocess == "neg":
                row["derived_from"] = f"SR_{candidate.target}_{rank:03d}"
            rows.append(row)

        index = self.dataset.features.index
        result = {
            "period_contract": PERIODIC_RESEARCH_V7 if periodic_v7 else None,
            "split_contract": OVERLAP_TEST_SPLIT_CONTRACT if periodic_v7 else None,
            "test_overlaps_train": True if periodic_v7 else None,
            "test_independent": False if periodic_v7 else None,
            "candidate_lock": candidate_lock,
            "factors": rows,
            "data_summary": {
                "rows": len(self.dataset.features),
                "columns": len(self.dataset.features.columns),
                "eligible_raw_features": len(fields),
                "initial_pool_seed": self.config.mining.get("random_seed"),
                "initial_candidate_fingerprints": self.initial_candidate_fingerprints,
                "date_start": index.min(),
                "date_end": index.max(),
                "target_tenor": self.config.target_tenor,
                "target_field": self.config.targets[self.config.target_tenor],
                "target_horizon": self.config.target_horizon,
                "horizon_tag": f"T+{self.config.target_horizon}",
                "target_semantics": "bond_price_direction_proxy_from_inverse_yield_close_change",
                "selection": self.stage_statistics,
                "train_gate": dict(DAILY_T5_GATE) if daily_t5 else SEARCH_TRAIN_GATE,
                "test_gate": dict(DAILY_T5_GATE) if daily_t5 else CURATED_TEST_GATE,
                **({"selection_rule": candidate_lock["selection_rule"],
                    "candidate_archive_count": len(self.candidate_provenance)} if daily_t5 else {}),
                "final_candidate_count": len(final_candidates),
                "max_raw_dependencies": self.max_raw_dependencies,
                "mining_input_audit": self.dataset.mining_input_audit,
                "raw_dependency_rejections": self.raw_dependency_rejections,
                "final_factor_variant_count": len(plans),
                "test_started_after_final_candidate_freeze": bool(evaluate_oos and plans),
                **({
                    "split": {
                        "train_start": self.config.periods.train_start,
                        "train_end": self.config.periods.train_end,
                        "test_start": self.config.periods.oos_start,
                        "test_end": self.config.periods.oos_end,
                        "test_overlaps_train": True,
                        "test_independent": False,
                    },
                    "train_expected_observations": int(sum(
                        self.dataset.targets[target].loc[masks["train"]].notna().sum()
                        for target in self.dataset.targets.columns
                    )),
                    "oos_expected_observations": int(sum(
                        self.dataset.targets[target].loc[masks["oos"]].notna().sum()
                        for target in self.dataset.targets.columns
                    )),
                } if periodic_v7 else {}),
            },
        }
        if daily_t5:
            review_periods = ({"oos": (self.config.periods.oos_start, self.config.periods.oos_end),
                               "monitor_2026": (self.config.periods.monitor_start, self.config.periods.monitor_end)}
                              if self._unified() else DAILY_T5_PERIODS)
            result.update({
                "period_contract": UNIFIED_PREDICTIVE_CONTRACT if self._unified() else DAILY_T5_CONTRACT,
                "split_contract": HOLDOUT_SPLIT_CONTRACT,
                "test_overlaps_train": (self._unified() and pd.Timestamp(self.config.periods.test_start) <= pd.Timestamp(self.config.periods.train_end)),
                "test_independent": (not self._unified() or pd.Timestamp(self.config.periods.test_start) > pd.Timestamp(self.config.periods.train_end)),
                "curated_test_periods": dict(review_periods),
            })
            result["data_summary"].update({
                "train_period": self._train_period(),
                "test_periods": {
                    name: {"start": start, "end": end,
                           "resolved_end": (realization_dates.loc[masks[name]].max()
                                            if masks[name].any() else None)}
                    for name, (start, end) in review_periods.items()
                },
                "split": {**self._train_period(),
                          "test_start": self.config.periods.oos_start,
                          "test_end": self.config.periods.oos_end,
                          "monitor_start": DAILY_T5_PERIODS["monitor_2026"][0],
                          "monitor_end": realization_dates.loc[masks["monitor_2026"]].max(),
                          "test_overlaps_train": (self._unified() and pd.Timestamp(self.config.periods.test_start) <= pd.Timestamp(self.config.periods.train_end)),
                          "test_independent": (not self._unified() or pd.Timestamp(self.config.periods.test_start) > pd.Timestamp(self.config.periods.train_end))},
                "final_candidate_count": len(plans),
                "expected_observations": {
                    name: int(sum(self.dataset.targets[target].loc[mask].notna().sum()
                                  for target in self.dataset.targets.columns))
                    for name, mask in masks.items()
                },
            })
        return result
