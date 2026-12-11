from __future__ import annotations

from dataclasses import dataclass
import math


@dataclass(frozen=True)
class Ranked:
    index: int
    rank: int
    crowding_distance: float


def dominates(left: tuple[float, ...], right: tuple[float, ...]) -> bool:
    return all(a >= b for a, b in zip(left, right)) and any(a > b for a, b in zip(left, right))


def rank_population(objectives: list[tuple[float, ...]]) -> list[Ranked]:
    dominates_set = [set() for _ in objectives]
    dominated_count = [0] * len(objectives)
    fronts: list[list[int]] = [[]]
    for i, left in enumerate(objectives):
        for j, right in enumerate(objectives):
            if i == j:
                continue
            if dominates(left, right):
                dominates_set[i].add(j)
            elif dominates(right, left):
                dominated_count[i] += 1
        if dominated_count[i] == 0:
            fronts[0].append(i)
    rank = [0] * len(objectives)
    cursor = 0
    while cursor < len(fronts) and fronts[cursor]:
        next_front: list[int] = []
        for i in fronts[cursor]:
            rank[i] = cursor
            for j in dominates_set[i]:
                dominated_count[j] -= 1
                if dominated_count[j] == 0:
                    next_front.append(j)
        fronts.append(next_front)
        cursor += 1

    crowding = [0.0] * len(objectives)
    for front in fronts:
        if not front:
            continue
        for dimension in range(len(objectives[0])):
            ordered = sorted(front, key=lambda i: objectives[i][dimension])
            crowding[ordered[0]] = crowding[ordered[-1]] = math.inf
            low = objectives[ordered[0]][dimension]
            high = objectives[ordered[-1]][dimension]
            if high == low:
                continue
            for position in range(1, len(ordered) - 1):
                crowding[ordered[position]] += (
                    objectives[ordered[position + 1]][dimension]
                    - objectives[ordered[position - 1]][dimension]
                ) / (high - low)
    return [Ranked(i, rank[i], crowding[i]) for i in range(len(objectives))]
