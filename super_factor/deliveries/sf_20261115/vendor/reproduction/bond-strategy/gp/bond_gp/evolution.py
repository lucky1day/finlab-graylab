from __future__ import annotations

import logging
import random
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd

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
from runner.stability import realized_ic_decay
from runner.factor_statistics import IC_STATISTICS_VERSION, icir_objective
from runner.comparison_context import ComparisonContext, configured_comparison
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

from .config import GPConfig
from .data import BondDataset, eligible_fields, load_dataset, split_masks, target_realization_dates
from runner.bond_data import HOLDOUT_SPLIT_CONTRACT
from runner.bond_data import OVERLAP_TEST_SPLIT_CONTRACT, PERIODIC_RESEARCH_V7, period_contract
from runner.candidate_lock import build_candidate_lock, candidate_id, candidate_set_sha256
from runner.periodic_factor_naming import periodic_factor_presentation
from .genome import FactorGenome, allowed_windows, crossover, evaluate_genome, mutate, random_genome
from .lamarck import candidate_indices, inner_temporal_masks, local_neighbors, pareto_improves
from .nsga2 import rank_population


def _snapshot_train_metrics(metrics: dict) -> dict:
    """将逐代训练统计转成可写入严格 JSON 的标量。"""
    result = {}
    for name, value in metrics.items():
        if isinstance(value, np.generic):
            value = value.item()
        if isinstance(value, float) and not np.isfinite(value):
            value = None
        result[name] = value
    return result


@dataclass(frozen=True)
class Evaluation:
    genome: FactorGenome
    signal_rule: dict
    train: dict
    objectives: tuple[float, ...]


class BondGPMiner:
    def __init__(self, config: GPConfig):
        self.config = config
        self.dataset: BondDataset | None = None
        self.masks: dict[str, np.ndarray] = {}
        self.cache: dict[FactorGenome, pd.Series] = {}
        self.transform_cache: dict[tuple[str, str, int], pd.Series] = {}
        self.evaluation_cache: dict[tuple[FactorGenome, str], Evaluation] = {}
        self.realization_dates: pd.Series | None = None
        self.logger: logging.Logger | None = None
        self.lamarck_metadata: dict[FactorGenome, dict] = {}
        self.lamarck_statistics: list[dict] = []
        self.selection_statistics: list[dict] = []
        self.candidate_provenance: dict[tuple[str, FactorGenome], dict] = {}
        self.feature_metadata: dict = {}
        self.template_candidates = []
        self.templates_enabled = False
        self.max_raw_dependencies = 5
        self.initial_population_fingerprints: dict[str, str] = {}
        self.comparison_context: ComparisonContext | None = None

    def _comparison(self) -> ComparisonContext | None:
        if self.comparison_context is None and self.dataset is not None:
            self.comparison_context = ComparisonContext.from_config(self.config, self.dataset)
        return self.comparison_context

    def _comparison_kwargs(self, genome: FactorGenome) -> dict:
        context = self._comparison()
        return context.kwargs(genome) if context is not None else {}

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

    def _historical_genome(self, genome: FactorGenome) -> FactorGenome:
        if not self._daily_t5() or configured_comparison(self.config) is not None:
            return genome
        if (genome.threshold_mode == "historical_quantile"
                and 0.0 < genome.down_quantile < genome.up_quantile < 1.0):
            return genome
        settings = self.config.evolution.get("signal_thresholds", {})
        pairs = [
            (float(down), float(up))
            for down in settings.get("down_quantiles", [0.3]) or [0.3]
            for up in settings.get("up_quantiles", [0.7]) or [0.7]
            if 0.0 < float(down) < float(up) < 1.0
        ]
        if not pairs:
            raise ValueError("Daily T+5 requires a valid historical quantile pair")
        down, up = pairs[0]
        return replace(genome, threshold_mode="historical_quantile",
                       down_quantile=down, up_quantile=up)

    def _raw_dependencies(self, candidate: FactorGenome) -> tuple[str, ...]:
        dependencies = raw_dependencies_for_candidate(
            candidate,
            target_columns=getattr(self.dataset, "target_codes", None),
            metadata=self.feature_metadata,
        )
        context = self._comparison()
        return tuple(dict.fromkeys((*dependencies, *(context.reference_dependencies if context is not None else ()))))

    def _valid_dependencies(self, candidate: FactorGenome) -> bool:
        if self.dataset is not None and any(
            field not in self.dataset.features for field in model_fields_for_candidate(candidate)
        ):
            return False
        try:
            validate_conditional_units(candidate, self.feature_metadata)
            validate_quarterly_windows(candidate, self.feature_metadata,
                signal_policy=self._threshold_policy(candidate),
                reference=(self._comparison().reference_expression if self._comparison() is not None else None))
        except ValueError:
            return False
        context = self._comparison()
        if context is not None and (
            not context.valid_candidate(candidate)
            or len(self._raw_dependencies(candidate)) > self.max_raw_dependencies
        ):
            return False
        return candidate_within_raw_limit(
            candidate,
            target_columns=getattr(self.dataset, "target_codes", None),
            metadata=self.feature_metadata,
            maximum=self.max_raw_dependencies,
        )

    def _threshold_policy(self, genome: FactorGenome) -> dict:
        context = self._comparison()
        if context is not None:
            return context.threshold_policy(genome)
        genome = self._historical_genome(genome)
        policy = genome.threshold_policy()
        if genome.threshold_mode == "historical_quantile":
            settings = self.config.evolution.get("signal_thresholds", {})
            policy.update(
                history_window=int(settings.get("history_window", 252)),
                min_history=int(settings.get("min_history", 60)),
            )
        return policy

    def _population_key(self, genome: FactorGenome) -> tuple:
        if self._comparison() is not None:
            return genome.formula(), candidate_set_sha256(self._threshold_policy(genome))
        return genome.formula(), tuple(sorted(self._threshold_policy(genome).items()))

    def _fit_rule(self, signal: pd.Series, target: pd.Series, genome: FactorGenome) -> dict:
        policy = self._threshold_policy(genome)
        validate_conditional_units(genome, self.feature_metadata)
        validate_quarterly_windows(genome, self.feature_metadata, signal_policy=policy,
                                  reference=(self._comparison().reference_expression if self._comparison() is not None else None))
        rule = fit_signal_rule(signal, target, self.config.target_horizon, policy,
                               orientation_metric="spearman" if self._icir_search() else "pearson",
                               **self._comparison_kwargs(genome))
        if self._comparison() is None and self._daily_t5() and not rule.get("valid", False):
            # 无法拟合的 rank01 也留下失败证据，保留尝试的历史分位策略而非零阈值标签。
            rule.update(threshold_policy=policy, fit_method="historical_quantile_band",
                        fit_period="past_signals_only", cut_down=policy["down_quantile"],
                        cut_up=policy["up_quantile"])
        return rule

    def _signal(self, genome: FactorGenome) -> pd.Series:
        if not self._valid_dependencies(genome):
            raise ValueError("GP candidate has unavailable inputs or invalid raw dependencies")
        if genome not in self.cache:
            self.cache[genome] = evaluate_genome(genome, self.dataset.features, self.transform_cache)
        return self.cache[genome]

    def _evaluate(self, genome: FactorGenome, target: str) -> Evaluation:
        if not self._valid_dependencies(genome):
            raise ValueError("GP candidate has unavailable inputs or exceeds data.max_raw_dependencies")
        key = (genome, target)
        if key in self.evaluation_cache:
            return self.evaluation_cache[key]
        signal = self._signal(genome)
        y = self.dataset.targets[target]
        train_mask = self.masks["train"]
        if self.realization_dates is None:
            self.realization_dates = target_realization_dates(
                self.dataset.features.index, self.config.target_horizon
            )
        signal_rule = self._fit_rule(
            signal if self._comparison() is not None else signal.loc[train_mask],
            y.loc[train_mask],
            genome,
        )
        train, objectives = self._evaluate_mask(
            genome,
            target,
            train_mask,
            signal_rule,
        )
        result = Evaluation(genome, signal_rule, train, objectives)
        self.evaluation_cache[key] = result
        return result

    def _evaluate_mask(
        self,
        genome: FactorGenome,
        target: str,
        mask: np.ndarray,
        signal_rule: dict,
    ) -> tuple[dict, tuple[float, ...]]:
        signal = self._signal(genome)
        y = self.dataset.targets[target]
        realization_dates = self.realization_dates
        metrics = evaluate_signal_rule(
            signal,
            y.loc[mask],
            signal_rule,
            realization_dates=realization_dates.loc[mask],
            include_stability=True,
            **self._comparison_kwargs(genome),
        )
        metrics.update(
            realized_ic_decay(
                (self._comparison().score(signal, genome, signal_rule.get("orientation", 1.0))
                 if self._comparison() is not None else signal * float(signal_rule.get("orientation", 1.0))),
                y,
                mask,
                realization_dates,
                window=60,
            )
        )
        if self._unified():
            stability_objective = (icir_objective(metrics) if self._icir_search() else
                                   float(metrics["ic_stability"]) if metrics.get("ic_stability") is not None else -1.0)
            objectives = (
                float(metrics["aligned_ic"]) if np.isfinite(metrics["aligned_ic"]) else -1.0,
                2.0 * float(metrics["directional_accuracy"]) - 1.0,
                stability_objective,
                float(metrics["direction_balance"]), -0.001 * float(genome.complexity),
            )
        elif period_contract(self.config) == PERIODIC_RESEARCH_V7:
            objectives = (
                float(metrics.get("min_year_directional_accuracy") or 0.0),
                float(metrics["directional_accuracy"])
                if np.isfinite(metrics["directional_accuracy"]) else -1.0,
                abs(float(metrics["ic"])) if np.isfinite(metrics["ic"]) else -1.0,
                float(metrics["direction_balance"])
                if np.isfinite(metrics["direction_balance"]) else -1.0,
                -0.001 * float(genome.complexity),
            )
        else:
            objectives = (
                abs(float(metrics["ic"])) if np.isfinite(metrics["ic"]) else -1.0,
                float(2.0 * metrics["directional_accuracy"] - 1.0)
                if np.isfinite(metrics["directional_accuracy"])
                else -1.0,
                float(metrics["direction_balance"])
                if np.isfinite(metrics["direction_balance"])
                else -1.0,
                float(metrics["ic_decay"])
                if metrics["ic_decay"] is not None and np.isfinite(metrics["ic_decay"])
                else -1.0,
                -0.001 * float(genome.complexity),
            )
        if (
            not signal_rule["valid"]
            or not all(
                np.isfinite(metrics[name])
                for name in ("ic", "directional_accuracy")
            )
        ):
            objectives = (-1.0,) * len(objectives)
        return metrics, objectives

    def _segment_objectives(
        self,
        genome: FactorGenome,
        target: str,
        fit_mask: np.ndarray,
        evaluation_mask: np.ndarray,
    ) -> tuple[float, ...]:
        if not self._valid_dependencies(genome):
            raise ValueError("GP local-search candidate exceeds data.max_raw_dependencies")
        signal = self._signal(genome)
        y = self.dataset.targets[target]
        signal_rule = self._fit_rule(
            signal if self._comparison() is not None else signal.loc[fit_mask],
            y.loc[fit_mask],
            genome,
        )
        return self._evaluate_mask(
            genome,
            target,
            evaluation_mask,
            signal_rule,
        )[1]

    def _select(self, population: list[FactorGenome], target: str, count: int) -> list[FactorGenome]:
        daily_t5 = self._daily_t5()
        unique = (list({self._population_key(genome): genome for genome in population}.values())
                  if daily_t5 else list(dict.fromkeys(population)))
        evaluations = [self._evaluate(genome, target) for genome in unique]
        train_passed = [self._train_passes(item.train) for item in evaluations]
        ranked = rank_population([item.objectives for item in evaluations])
        order = sorted(
            ranked,
            key=lambda item: (
                not train_passed[item.index],
                item.rank > 1,
                item.rank,
                -item.crowding_distance,
                evaluations[item.index].genome.formula(),
            ),
        )
        selected: list[FactorGenome] = []
        selected_indices: list[int] = []
        threshold = float(self.config.evolution.get("selection_decorrelation_threshold", .90 if self._unified() else .95))
        correlations = pd.DataFrame(
            {
                index: (self._comparison().score(self._signal(evaluation.genome), evaluation.genome)
                        if self._comparison() is not None else self._signal(evaluation.genome)).loc[self.masks["train"]]
                for index, evaluation in enumerate(evaluations)
            }
        ).corr(method="spearman").abs()
        families = [family_for_candidate(item.genome, self.template_candidates)
                    for item in evaluations] if self.templates_enabled else []
        family_counts: dict[str, int] = {}
        quota = max(1, int(self.config.evolution.get("factor_templates", {}).get(
            "beam_family_quota", 2
        )))
        # T+5 逐层填充；本层的相关候选不能被下一层候选抢占名额。
        groups = ([[item for item in order if (
            0 if train_passed[item.index] else 1 if item.rank <= 1 else 2
        ) == priority] for priority in (0, 1, 2)] if daily_t5 else [order])
        for group in groups:
            for enforce_diversity in (True, False):
                for item in group:
                    genome = evaluations[item.index].genome
                    if genome in selected:
                        continue
                    if (self.templates_enabled and enforce_diversity
                            and family_counts.get(families[item.index], 0) >= quota):
                        continue
                    if self._unified() and (not np.isfinite(correlations.at[item.index, item.index])
                            or not train_score_available(self._signal(genome).loc[self.masks["train"]])):
                        continue
                    if (enforce_diversity or self._unified()) and any(
                        (not np.isfinite(correlations.at[item.index, index]) if self._unified() else False)
                        or correlations.at[item.index, index] >= threshold
                        for index in selected_indices
                    ):
                        continue
                    selected.append(genome)
                    selected_indices.append(item.index)
                    if self.templates_enabled:
                        family = families[item.index]
                        family_counts[family] = family_counts.get(family, 0) + 1
                    if len(selected) >= count:
                        return selected
        return selected

    def _apply_lamarck(
        self,
        population: list[FactorGenome],
        target: str,
        generation: int,
        rng: random.Random,
        windows: list[int],
        threshold_modes: list[str],
        down_quantiles: list[float],
        up_quantiles: list[float],
        lag_windows: dict[str, list[int]],
    ) -> list[FactorGenome]:
        settings = self.config.evolution.get("lamarck", {})
        statistics = {
            "generation": generation,
            "enabled": bool(settings.get("enabled", False)),
            "selected": 0,
            "attempted_neighbors": 0,
            "accepted": 0,
            "skipped_reason": None,
        }
        if not statistics["enabled"] or not population:
            statistics["skipped_reason"] = "disabled_or_empty_population"
            self.lamarck_statistics.append(statistics)
            return population
        masks = inner_temporal_masks(
            self.masks["train"],
            float(settings["validation_fraction"]),
            int(settings["minimum_segment_observations"]),
            self.config.target_horizon,
        )
        if masks is None:
            statistics["skipped_reason"] = "insufficient_inner_split_observations"
            self.lamarck_statistics.append(statistics)
            return population
        development_mask, validation_mask = masks
        evaluations = [self._evaluate(genome, target) for genome in population]
        candidate_count = min(
            int(settings["max_candidates"]),
            max(0, int(round(len(population) * float(settings["candidate_fraction"])))),
        )
        selected = candidate_indices(
            [item.objectives for item in evaluations], candidate_count, rng
        )
        statistics["selected"] = len(selected)
        output = list(population)
        minimum_improvement = float(settings["minimum_objective_improvement"])
        for selected_index in selected:
            baseline = output[selected_index]
            baseline_development = self._segment_objectives(
                baseline, target, development_mask, development_mask
            )
            baseline_validation = self._segment_objectives(
                baseline, target, development_mask, validation_mask
            )
            accepted: tuple[Evaluation, FactorGenome, str, tuple, tuple] | None = None
            neighbors = local_neighbors(
                baseline,
                int(settings["neighbors_per_candidate"]),
                rng,
                windows,
                threshold_modes,
                down_quantiles,
                up_quantiles,
                lag_windows,
            )
            for neighbor, operation in neighbors:
                statistics["attempted_neighbors"] += 1
                if not self._valid_dependencies(neighbor):
                    continue
                development = self._segment_objectives(
                    neighbor, target, development_mask, development_mask
                )
                if not pareto_improves(
                    development, baseline_development, minimum_improvement
                ):
                    continue
                validation = self._segment_objectives(
                    neighbor, target, development_mask, validation_mask
                )
                if not pareto_improves(
                    validation, baseline_validation, minimum_improvement
                ):
                    continue
                full = self._evaluate(neighbor, target)
                if accepted is None or sum(full.objectives) > sum(accepted[0].objectives):
                    accepted = (full, neighbor, operation, development, validation)
            if accepted is None:
                continue
            full, inherited, operation, development, validation = accepted
            output[selected_index] = inherited
            self.lamarck_metadata[inherited] = {
                "inherited_from": baseline.__dict__,
                "operation": operation,
                "generation": generation,
                "development_objectives": list(development),
                "validation_objectives": list(validation),
                "baseline_development_objectives": list(baseline_development),
                "baseline_validation_objectives": list(baseline_validation),
                "full_train_objectives": list(full.objectives),
            }
            statistics["accepted"] += 1
        self.lamarck_statistics.append(statistics)
        return output

    def _evolve_target(self, target: str, fields: list[str]) -> list[Evaluation]:
        settings = self.config.evolution
        rng = random.Random(int(settings.get("random_seed", 42)) + list(self.dataset.targets).index(target))
        population_size = int(settings["population_size"])
        operators = self.config.operators
        transforms = list(
            dict.fromkeys(
                [
                    *operators["unary"],
                    *operators["lagged"].keys(),
                    *operators["rolling"],
                ]
            )
        )
        windows = list(settings["windows"])
        lag_windows = dict(operators["lagged"])
        modes = ["identity", *operators["binary"], *operators.get("ternary", [])]
        threshold_settings = settings.get("signal_thresholds", {})
        threshold_modes = list(threshold_settings.get("modes", ["fixed_zero"]))
        down_quantiles = [
            float(value) for value in threshold_settings.get("down_quantiles", [])
        ]
        up_quantiles = [
            float(value) for value in threshold_settings.get("up_quantiles", [])
        ]
        if self._daily_t5():
            threshold_modes = ["historical_quantile"]
            down_quantiles = down_quantiles or [0.3]
            up_quantiles = up_quantiles or [0.7]
        daily_t5 = self._daily_t5()
        population = []
        template_settings = settings.get("factor_templates", {})
        self.templates_enabled = bool(template_settings.get("enabled", False))
        self.template_candidates = []
        if self.templates_enabled:
            self.template_candidates = build_template_candidates(
                fields,
                method="GP",
                operators=operators,
                frequency=str(getattr(self.dataset, "target_frequency", "daily")),
                windows=windows,
                budget=int(template_settings.get("candidate_budget", population_size)),
                target_columns=self.dataset.target_codes,
                metadata=self.feature_metadata,
                max_raw_dependencies=self.max_raw_dependencies,
                seed=int(settings.get("random_seed", 42)) + list(self.dataset.targets).index(target),
            )
            if self._daily_t5():
                self.template_candidates = [
                    replace(item, candidate=self._historical_genome(item.candidate))
                    for item in self.template_candidates
                ]
            raw_seed_limit = min(len(fields), max(1, population_size // 3))
            raw_seeds = [
                self._historical_genome(FactorGenome(
                    field, None, "identity", "identity", 1, 1, "identity"
                ))
                for field in fields[:raw_seed_limit]
            ]
            valid_raw_seeds = [candidate for candidate in raw_seeds
                               if self._valid_dependencies(candidate)]
            population.extend(valid_raw_seeds)
            seed_count = min(
                len(self.template_candidates),
                int(template_settings.get("seed_count", max(1, population_size // 2))),
                max(0, population_size - len(valid_raw_seeds)),
            )
            template_seeds = [item.candidate for item in self.template_candidates[:seed_count]]
            population.extend(candidate for candidate in template_seeds if self._valid_dependencies(candidate))
            if len(population) > population_size:
                raise AssertionError("GP template seeds exceed configured population_size")
        if daily_t5:
            population = list({self._population_key(genome): genome for genome in population}.values())
        population_keys = {self._population_key(genome) for genome in population} if daily_t5 else set()
        attempts = 0
        while len(population) < population_size and attempts < population_size * 100:
            attempts += 1
            candidate = random_genome(
                rng, fields, transforms, windows, modes, threshold_modes,
                down_quantiles, up_quantiles, lag_windows,
            )
            candidate = self._historical_genome(candidate)
            if (self._valid_dependencies(candidate)
                    and (not daily_t5 or self._population_key(candidate) not in population_keys)):
                population.append(candidate)
                if daily_t5:
                    population_keys.add(self._population_key(candidate))
        if len(population) < population_size:
            valid_single_fields = [field for field in fields if self._valid_dependencies(
                FactorGenome(field, None, "identity", "identity", 1, 1, "identity")
            )]
            if not valid_single_fields:
                raise ValueError("No GP field satisfies data.max_raw_dependencies")
            if daily_t5:
                replacements = (
                    self._historical_genome(FactorGenome(
                        field, None, transform, "identity", window, 1, "identity"
                    ))
                    for field in valid_single_fields
                    for transform in dict.fromkeys(["identity", *transforms])
                    for window in allowed_windows(transform, windows, lag_windows)
                )
                for candidate in replacements:
                    key = self._population_key(candidate)
                    if key not in population_keys and self._valid_dependencies(candidate):
                        population.append(candidate)
                        population_keys.add(key)
                    if len(population) == population_size:
                        break
                if len(population) < population_size:
                    raise ValueError(
                        f"Unable to fill GP population with {population_size} distinct candidates "
                        f"under configured operators and thresholds: found {len(population)}"
                    )
            else:
                while len(population) < population_size:
                    field = rng.choice(valid_single_fields)
                    population.append(self._historical_genome(FactorGenome(
                        field, None, "identity", "identity", 1, 1, "identity"
                    )))
        initial_population = [
            {"formula": genome.formula(), "specification": genome.__dict__}
            for genome in population
        ]
        unique_population = {
            self._population_key(genome) if daily_t5 else genome.formula(): item
            for genome, item in zip(population, initial_population)
        }
        self.initial_population_fingerprints[target] = {
            "ordered_candidates": [item["formula"] for item in initial_population],
            "sequence_sha256": candidate_set_sha256(initial_population),
            "set_sha256": candidate_set_sha256([
                unique_population[key] for key in sorted(unique_population)
            ]),
            **({"candidate_count": len(population), "unique_candidate_count": len(unique_population)}
               if daily_t5 else {}),
        }
        generations = int(settings["generations"])
        for generation in range(1, generations + 1):
            parents = self._select(population, target, population_size)
            if daily_t5 and not self._unified() and len(parents) != population_size:
                raise AssertionError("Daily T+5 GP parent population shrank after selection")
            children: list[FactorGenome] = []
            while len(children) < population_size:
                left, right = rng.choice(parents), rng.choice(parents)
                child = crossover(rng, left, right, windows, lag_windows) if rng.random() < float(settings["crossover_probability"]) else left
                if rng.random() < float(settings["mutation_probability"]):
                    child = mutate(
                        rng,
                        child,
                        fields,
                        transforms,
                        windows,
                        modes,
                        threshold_modes,
                        down_quantiles,
                        up_quantiles,
                        lag_windows,
                    )
                if not self._valid_dependencies(child):
                    child = left
                child = self._historical_genome(child)
                children.append(child)
            children = self._apply_lamarck(
                children,
                target,
                generation,
                rng,
                windows,
                threshold_modes,
                down_quantiles,
                up_quantiles,
                lag_windows,
            )
            pool = (list({self._population_key(genome): genome
                          for genome in [*parents, *children]}.values())
                    if daily_t5 else list(dict.fromkeys([*parents, *children])))
            pool_evaluations = [self._evaluate(genome, target) for genome in pool]
            # rank_population 的输入是每个候选的 train objectives；测试集尚未参与本代搜索。
            pool_ranks = rank_population([item.objectives for item in pool_evaluations])
            archive_added = 0
            train_gate_factors = []
            rank01_factors = []
            for evaluation, rank in zip(pool_evaluations, pool_ranks):
                passed = self._train_passes(evaluation.train)
                dependencies = list(self._raw_dependencies(evaluation.genome))
                if len(dependencies) > self.max_raw_dependencies:
                    raise AssertionError("GP generation factor exceeds data.max_raw_dependencies")
                # 每代只快照 train 指标、train 门槛和 Pareto 秩，便于复盘而不回流 test。
                snapshot = {
                    "formula": evaluation.genome.formula(),
                    "train_metrics": _snapshot_train_metrics(evaluation.train),
                    "raw_dependencies": dependencies,
                    "pareto_rank": int(rank.rank),
                    "rank_basis": "train_only",
                    "train_gate_passed": bool(passed),
                    **({"train_period": self._train_period(),
                        "specification": dict(evaluation.genome.__dict__),
                        "signal_rule": _snapshot_train_metrics(evaluation.signal_rule),
                        "selection_metrics": _snapshot_train_metrics(self._selection_metrics(evaluation.train)),
                        "selection_ic_basis": ("aligned_continuous_spearman_ic" if self._unified()
                                           else "absolute_train_ic_after_train_direction_fit"),
                        "train_gate": dict(DAILY_T5_GATE)} if self._daily_t5() else {}),
                }
                if passed:
                    train_gate_factors.append(snapshot)
                if rank.rank <= 1:
                    rank01_factors.append(snapshot)
                if not (passed or rank.rank <= 1):
                    continue
                if not self._daily_t5() and (
                    not evaluation.signal_rule.get("valid", False)
                    or not np.isfinite(evaluation.train["ic"])
                    or not np.isfinite(evaluation.train["directional_accuracy"])
                ):
                    continue
                key = (target, evaluation.genome)
                if key not in self.candidate_provenance:
                    self.candidate_provenance[key] = {
                        "train_gate_generations": [],
                        "pareto_rank_0_generations": [],
                        "pareto_rank_1_generations": [],
                        **({"train_period": self._train_period()} if self._daily_t5() else {}),
                    }
                    archive_added += 1
                provenance = self.candidate_provenance[key]
                if passed:
                    provenance["train_gate_generations"].append(generation)
                if rank.rank == 0:
                    provenance["pareto_rank_0_generations"].append(generation)
                elif rank.rank == 1:
                    provenance["pareto_rank_1_generations"].append(generation)
            statistics = {
                "target": target,
                "generation": generation,
                "candidates": len(pool),
                "train_gate_passed": sum(
                    self._train_passes(item.train) for item in pool_evaluations
                ),
                "train_gate_factors": train_gate_factors,
                "rank01_factors": rank01_factors,
                "pareto_rank_0": sum(item.rank == 0 for item in pool_ranks),
                "pareto_rank_1": sum(item.rank == 1 for item in pool_ranks),
                "archive_added": archive_added,
                "archive_total": sum(key[0] == target for key in self.candidate_provenance),
                **({"train_period": self._train_period(),
                    "selection_ic_basis": ("aligned_continuous_spearman_ic" if self._unified()
                                           else "absolute_train_ic_after_train_direction_fit"),
                    "train_gate": dict(DAILY_T5_GATE)} if self._daily_t5() else {}),
            }
            population = self._select(pool, target, population_size)
            if daily_t5:
                if len(population) != population_size and not self._unified():
                    raise AssertionError("Daily T+5 GP survivor population shrank after selection")
                survivors = {self._population_key(genome) for genome in population}
                surviving_train = sum(
                    self._train_passes(item.train) for item in pool_evaluations
                    if self._population_key(item.genome) in survivors
                )
                surviving_rank01 = sum(
                    rank.rank <= 1 and not self._train_passes(item.train)
                    for item, rank in zip(pool_evaluations, pool_ranks)
                    if self._population_key(item.genome) in survivors
                )
                statistics.update(
                    initial_population_count=len(initial_population), parent_count=len(parents),
                    offspring_count=len(children), survivor_count=len(population),
                    survivor_train_gate_passed=surviving_train,
                    survivor_rank01=surviving_rank01,
                    survivor_remaining=len(population) - surviving_train - surviving_rank01,
                )
            self.selection_statistics.append(statistics)
            if self.logger is not None:
                lamarck = self.lamarck_statistics[-1]
                self.logger.info(
                    "GP generation completed target=%s generation=%s/%s population=%s "
                    "lamarck_selected=%s lamarck_attempted=%s lamarck_accepted=%s "
                    "train_gate_passed=%s pareto_rank_0=%s pareto_rank_1=%s",
                    target,
                    generation,
                    generations,
                    len(population),
                    lamarck["selected"],
                    lamarck["attempted_neighbors"],
                    lamarck["accepted"],
                    statistics["train_gate_passed"],
                    statistics["pareto_rank_0"],
                    statistics["pareto_rank_1"],
                )
        evaluations = [
            self._evaluate(genome, target)
            for archived_target, genome in self.candidate_provenance
            if archived_target == target
        ]
        return sorted(
            evaluations,
            key=(lambda item: (
                not self._train_passes(item.train),
                -float(item.train.get("min_year_directional_accuracy") or 0.0),
                -float(item.train.get("directional_accuracy") or 0.0),
                -abs(float(item.train["ic"])),
                item.genome.formula(),
            )) if period_contract(self.config) == PERIODIC_RESEARCH_V7 else
            (lambda item: (
                not self._train_passes(item.train),
                -abs(float(item.train["ic"])),
                item.genome.formula(),
            )),
        )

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
        self.max_raw_dependencies = min(
            5, int(self.config.data.get("max_raw_dependencies", 5))
        )
        self.masks = (
            {name: mask.to_numpy() for name, mask in (unified_split_masks if self._unified() else daily_t5_split_masks)(
                self.dataset.features.index, self.config
            ).items()} if self._daily_t5() else
            split_masks(self.dataset.features.index, self.config)
        )
        self.realization_dates = target_realization_dates(
            self.dataset.features.index, self.config.target_horizon
        )
        fields = eligible_fields(self.dataset, self.masks["train"], self.config)
        fields = stratified_field_cap(
            fields, int(self.config.data.get("max_raw_features", len(fields))),
            metadata=self.feature_metadata,
        )
        usable_fields = []
        for field in fields:
            try:
                dependencies = self._raw_dependencies(FactorGenome(
                    field, None, "identity", "identity", 1, 1, "identity"
                ))
            except (ValueError, RuntimeError):
                continue
            if 0 < len(dependencies) <= self.max_raw_dependencies:
                usable_fields.append(field)
        fields = usable_fields
        if not fields:
            raise ValueError("No eligible GP field satisfies data.max_raw_dependencies")
        logger.info(
            "GP data loaded rows=%s eligible_features=%s target=%s",
            len(self.dataset.features),
            len(fields),
            self.config.target_tenor,
        )
        realization_dates = self.realization_dates
        plans: list[tuple[str, int, Evaluation, dict, dict]] = []
        for target in self.dataset.targets:
            logger.info("GP evolution started target=%s", target)
            for rank, item in enumerate(self._evolve_target(target, fields), start=1):
                raw_dependencies = self._raw_dependencies(item.genome)
                if len(raw_dependencies) > self.max_raw_dependencies:
                    raise AssertionError("GP final factor exceeds data.max_raw_dependencies")
                base_signal = self._signal(item.genome)
                y = self.dataset.targets[target]
                variants = signal_variants(
                    base_signal,
                    item.genome.formula(),
                    item.train["ic"],
                )
                for variant in variants:
                    postprocess = variant["postprocess"]
                    signal = variant["signal"]
                    signal_rule = item.signal_rule
                    if postprocess == "neg":
                        signal_rule = self._fit_rule(
                            signal if self._comparison() is not None else signal.loc[self.masks["train"]],
                            y.loc[self.masks["train"]],
                            item.genome,
                        )
                    plans.append((target, rank, item, variant, signal_rule))
        periodic_v7 = period_contract(self.config) == PERIODIC_RESEARCH_V7
        daily_t5 = self._daily_t5()
        candidate_lock = None
        frozen_train_metrics = {}
        if periodic_v7 or daily_t5:
            train_mask = self.masks["train"]
            scored_plans = []
            for plan in plans:
                target, rank, item, variant, signal_rule = plan
                train_metrics = metric_evaluator(
                    variant["signal"], self.dataset.targets[target].loc[train_mask],
                    signal_rule, realization_dates.loc[train_mask],
                    **self._comparison_kwargs(item.genome),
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
                    int(item.genome.complexity), variant["formula"],
                )
                scored_plans.append((plan, train_metrics, sort_key))
            scored_plans.sort(key=lambda entry: entry[2])
            if self._unified():
                kept_plans, kept_scores = [], {}
                for entry in scored_plans:
                    (target, _rank, item, variant, rule), _, _ = entry
                    value = variant["signal"]
                    if self._comparison() is not None:
                        value = self._comparison().score(value, item.genome, rule.get("orientation", 1.0))
                    value = value.loc[train_mask]
                    if (not train_score_available(value) or any(train_correlation_rejects(value, other)
                           for other in kept_scores.get(target, []))):
                        continue
                    kept_plans.append(entry)
                    kept_scores.setdefault(target, []).append(value)
                scored_plans = kept_plans
            if daily_t5:
                deduplicated = []
                seen = set()
                for entry in scored_plans:
                    (target, _rank, _item, variant, signal_rule), train_metrics, _sort_key = entry
                    identity = candidate_set_sha256([
                        target, "".join(variant["formula"].split()),
                        {"threshold_policy": signal_rule.get("threshold_policy", {}),
                         "orientation": signal_rule.get("orientation", 1.0)},
                    ])
                    if identity not in seen:
                        seen.add(identity)
                        deduplicated.append(entry)
                scored_plans = deduplicated
            else:
                budget = max(1, int(self.config.evolution.get("elite_count", 8)))
                scored_plans = [entry for entry in scored_plans
                                if daily_v7_candidate_passes(entry[1])][:budget]
            plans = [entry[0] for entry in scored_plans]
            lock_candidates = []
            for lock_rank, (plan, train_metrics, _sort_key) in enumerate(scored_plans, 1):
                target, _rank, item, variant, signal_rule = plan
                specification = dict(item.genome.__dict__)
                cid = candidate_id(
                    formula=variant["formula"], specification=specification,
                    tenor=target, frequency="daily", method="GP",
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
                    "method": "GP", "signal_rule": signal_rule,
                    "train_metrics": train_metrics,
                    **({"target_horizon": 5,
                        "train_period": self._train_period(),
                        "candidate_sources": self.candidate_provenance[(target, item.genome)]}
                       if daily_t5 else {}),
                })
            candidate_lock = build_candidate_lock(
                lock_candidates,
                selection_rule=(
                    "all_train_gate_or_pareto_rank_0_1_candidates_deduplicated_by_tenor_formula_signal_strategy"
                    if daily_t5 else
                    "train_gate_then_min_year_directional_accuracy_then_directional_accuracy_then_train_ic_top_elite_count"
                ),
            )
        logger.info("GP final candidate set frozen factors=%s", len(plans))
        rows: list[dict] = []
        for target, rank, item, variant, signal_rule in plans:
            raw_dependencies = self._raw_dependencies(item.genome)
            postprocess = variant["postprocess"]
            signal = variant["signal"]
            y = self.dataset.targets[target]
            name = f"GP_{target}_{rank:03d}"
            if postprocess == "neg":
                name += "_NEG"
            presentation = (periodic_factor_presentation(
                Path(__file__).resolve().parents[2],
                'daily' if daily_t5 else str(self.config.raw.get('target_frequency', 'weekly')),
                target, 'GP', variant['formula'], rank) if periodic_v7 or daily_t5 else {})
            name = presentation.get('factor_name', name)
            split_names = ["train"]
            if evaluate_oos:
                split_names.append("oos")
                if daily_t5:
                    split_names.append("monitor_2026")
                    if self._unified():
                        split_names.append("test")
            metrics = {}
            observations = {}
            for split in split_names:
                mask = self.masks[split]
                split_dates = realization_dates.loc[mask]
                metrics[split] = metric_evaluator(
                    signal, y.loc[mask], signal_rule, split_dates,
                    **self._comparison_kwargs(item.genome),
                )
                metrics[split]["expected_n_obs"] = int(np.asarray(mask).sum() if self._icir_search() else y.loc[mask].notna().sum())
                metrics[split]["ic_kind"] = "pearson_signal_vs_direction_target"
                if split in ("oos", "monitor_2026"):
                    metrics[split]["split_contract"] = (
                        OVERLAP_TEST_SPLIT_CONTRACT if periodic_v7 else HOLDOUT_SPLIT_CONTRACT
                    )
                observations[split] = build_daily_observations(
                    signal, y.loc[mask], signal_rule, split_dates,
                    include_unavailable=self._unified(),
                    retain_missing_targets=self._icir_search(),
                    **self._comparison_kwargs(item.genome),
                )
            factor_id = candidate_id(
                formula=variant["formula"], specification=dict(item.genome.__dict__),
                tenor=target, frequency="daily", method="GP",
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
                "target_tenor": target,
                "rank": rank,
                "formula": variant["formula"],
                "specification": item.genome.__dict__,
                "raw_dependencies": list(raw_dependencies),
                "postprocess": postprocess,
                "complexity": item.genome.complexity + variant["complexity_delta"],
                "task": self.config.classification["task"],
                "target_horizon": self.config.target_horizon,
                "horizon_tag": f"T+{self.config.target_horizon}",
                "tags": [f"T+{self.config.target_horizon}"],
                "signal_rule": signal_rule,
                "search_details": {
                    "objective_names": (
                        ["min_year_directional_accuracy", "directional_accuracy",
                         "abs_ic", "direction_balance", "complexity"] if periodic_v7 else
                        (["aligned_ic", "directional_accuracy",
                          "bounded_block_icir_nonannualized" if self._icir_search() else "ic_stability",
                          "direction_balance", "complexity"]
                         if self._unified() else ["abs_ic", "directional_accuracy", "direction_balance",
                         "ic_decay", "complexity"])
                    ),
                    "objectives": list(item.objectives),
                    "train_gate_passed": (
                        daily_v7_candidate_passes(item.train) if periodic_v7
                        else train_candidate_passes(item.train)
                    ),
                    "final_candidate_train_gate_passed": (
                        daily_v7_candidate_passes(frozen_train_metrics[factor_id])
                        if periodic_v7 else None
                    ),
                    "final_candidate_train_metrics": frozen_train_metrics.get(factor_id),
                    "candidate_sources": self.candidate_provenance[(target, item.genome)],
                    "test_gate_passed_55": (
                        (daily_v7_candidate_passes(metrics["oos"]) if periodic_v7
                         else test_candidate_passes(metrics["oos"]))
                        if evaluate_oos else None
                    ),
                    "lamarck": self.lamarck_metadata.get(item.genome),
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
                    "train_gate_passed": self._train_passes(item.train),
                    "selection_metrics": self._selection_metrics(item.train),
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
                row["derived_from"] = f"GP_{target}_{rank:03d}"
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
                "date_start": index.min(),
                "date_end": index.max(),
                "initial_population_fingerprints": self.initial_population_fingerprints,
                "target_tenor": self.config.target_tenor,
                "target_field": self.config.targets[self.config.target_tenor],
                "target_horizon": self.config.target_horizon,
                "horizon_tag": f"T+{self.config.target_horizon}",
                "target_semantics": "bond_price_direction_proxy_from_inverse_yield_close_change",
                "weekly_alignment": "vendor_week_id_to_last_observed_trading_day_then_forward_fill",
                "lamarck": self.lamarck_statistics,
                "selection": self.selection_statistics,
                "train_gate": dict(DAILY_T5_GATE) if daily_t5 else SEARCH_TRAIN_GATE,
                "test_gate": dict(DAILY_T5_GATE) if daily_t5 else CURATED_TEST_GATE,
                **({"selection_rule": candidate_lock["selection_rule"],
                    "candidate_archive_count": len(self.candidate_provenance)} if daily_t5 else {}),
                "final_candidate_count": len(self.candidate_provenance),
                "max_raw_dependencies": self.max_raw_dependencies,
                "mining_input_audit": self.dataset.mining_input_audit,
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
                        self.dataset.targets[target].loc[self.masks["train"]].notna().sum()
                        for target in self.dataset.targets
                    )),
                    "oos_expected_observations": int(sum(
                        self.dataset.targets[target].loc[self.masks["oos"]].notna().sum()
                        for target in self.dataset.targets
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
                           "resolved_end": (realization_dates.loc[self.masks[name]].max()
                                            if self.masks[name].any() else None)}
                    for name, (start, end) in review_periods.items()
                },
                "split": {**self._train_period(),
                          "test_start": self.config.periods.oos_start,
                          "test_end": self.config.periods.oos_end,
                          "monitor_start": DAILY_T5_PERIODS["monitor_2026"][0],
                          "monitor_end": realization_dates.loc[self.masks["monitor_2026"]].max(),
                          "test_overlaps_train": (self._unified() and pd.Timestamp(self.config.periods.test_start) <= pd.Timestamp(self.config.periods.train_end)),
                          "test_independent": (not self._unified() or pd.Timestamp(self.config.periods.test_start) > pd.Timestamp(self.config.periods.train_end))},
                "final_candidate_count": len(plans),
                "expected_observations": {
                    name: int(sum(self.dataset.targets[target].loc[mask].notna().sum()
                                  for target in self.dataset.targets))
                    for name, mask in self.masks.items()
                },
            })
        return result
