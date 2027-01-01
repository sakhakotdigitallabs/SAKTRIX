from __future__ import annotations

from ..models import EvidenceEvent


def find_conflicts(
    events: list[EvidenceEvent],
    directions: dict[str, float],
) -> list[tuple[str, str]]:
    conflicts: list[tuple[str, str]] = []
    for index, first in enumerate(events):
        first_direction = directions.get(first.event_id, 0)
        if first_direction == 0:
            continue
        for second in events[index + 1:]:
            second_direction = directions.get(second.event_id, 0)
            if (
                first.classification != second.classification
                or not first.assets
                or set(first.assets) != set(second.assets)
            ):
                continue
            if first_direction * second_direction < 0:
                conflicts.append((first.event_id, second.event_id))
    return conflicts
