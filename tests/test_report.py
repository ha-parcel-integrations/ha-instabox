"""Tests for the one-shot report helpers."""

from custom_components.instabox.report import describe_structure


def test_describe_structure_reports_types_only():
    lines = describe_structure({"a": {"b": [1]}, "c": [], "d": {}, "e": "secret"})
    assert lines == ["a.b[]: int", "c[]: empty list", "d: empty object", "e: str"]


def test_describe_structure_stops_at_the_depth_cap():
    deep: dict = {}
    node = deep
    for _ in range(10):
        node["x"] = {}
        node = node["x"]
    assert describe_structure(deep)[-1].endswith("(nested deeper than 6)")
