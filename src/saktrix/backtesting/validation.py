from __future__ import annotations

from dataclasses import dataclass
from typing import Generic, TypeVar

T = TypeVar("T")


@dataclass(frozen=True)
class ChronologicalSplit(Generic[T]):
    train: list[T]
    test: list[T]
    boundary_index: int


def chronological_split(items: list[T], train_fraction: float = 0.7) -> ChronologicalSplit:
    if not 0 < train_fraction < 1:
        raise ValueError("train_fraction must be between zero and one")
    boundary = int(len(items) * train_fraction)
    return ChronologicalSplit(items[:boundary], items[boundary:], boundary)


def walk_forward(items: list[T], folds: int) -> list[tuple[list[T], list[T]]]:
    if folds < 2 or len(items) < folds + 1:
        return []
    output: list[tuple[list[T], list[T]]] = []
    step = len(items) // (folds + 1)
    for fold in range(1, folds + 1):
        boundary = step * fold
        output.append((items[:boundary], items[boundary:boundary + step]))
    return output
