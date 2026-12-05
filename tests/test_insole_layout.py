"""The insole layout file must agree with itself and with the firmware's channel table."""
from __future__ import annotations

from pathlib import Path

import yaml

LAYOUT = yaml.safe_load((Path(__file__).resolve().parent.parent / "app" / "ingest" / "insole_layout.yaml")
                        .read_text(encoding="utf-8"))
ROWS = [["S1", "S2"], ["S3", "S4", "S5"], ["S6", "S7", "S8"], ["S9", "S10", "S11"], ["S12", "S13", "S14"], ["S15", "S16"]]


def test_every_channel_has_one_region_one_column_and_a_place():
    channels = set(range(16))
    assert sorted(c for group in LAYOUT["regions"].values() for c in group) == sorted(channels)
    assert sorted(c for group in LAYOUT["columns"].values() for c in group) == sorted(channels)
    assert set(LAYOUT["zones"]) == channels
    assert sorted(z["zone"] for z in LAYOUT["zones"].values()) == list(range(1, 17))
    assert all(z["zone"] == channel + 1 for channel, z in LAYOUT["zones"].items())


def test_the_readme_names_describe_two_mirrored_films_with_the_same_zone_places():
    """S1..S16 run left to right in the photo of each foot. With channel = zone - 1 every row
    must then run straight across the film, in opposite directions for the two feet."""
    directions = {}
    for foot, names in LAYOUT["readme_names"].items():
        signs = set()
        previous_along = -1.0
        for row in ROWS:
            zones = [LAYOUT["zones"][names[s]] for s in row]
            across = [z["across"] for z in zones]
            steps = [b - a for a, b in zip(across, across[1:])]
            assert all(s > 0 for s in steps) or all(s < 0 for s in steps), (foot, row, across)
            signs.add(steps[0] > 0)
            along = sum(z["along"] for z in zones) / len(zones)
            assert along > previous_along, (foot, row)        # rows run from toes to heel
            previous_along = along
        assert len(signs) == 1, foot
        directions[foot] = signs.pop()
    assert directions["left"] != directions["right"]


def test_regions_run_from_toes_to_heel():
    mean = lambda key: sum(LAYOUT["zones"][c]["along"] for c in LAYOUT["regions"][key]) / len(LAYOUT["regions"][key])  # noqa: E731
    assert mean("toes") < mean("forefoot") < mean("midfoot") < mean("heel")
    across = lambda key: sum(LAYOUT["zones"][c]["across"] for c in LAYOUT["columns"][key]) / len(LAYOUT["columns"][key])  # noqa: E731
    assert across("outer") < across("middle") < across("inner")
