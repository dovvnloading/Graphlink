"""Exact Kaplan–Meier median crossings for both scientific operations."""

from fractions import Fraction

import pytest

from graphlink_plugins.scientific.catalog import operations
from graphlink_plugins.scientific.core import run_operation


def _run(pack, operation_id, **inputs):
    operation = next(op for op in operations(pack) if op.id == operation_id)
    return run_operation(pack, operation, inputs)["values"]


def _exact_median(times, events):
    # Independent oracle: recompute each risk set from the original observations
    # rather than following the production loops' decremented counters.
    survival = Fraction(1)
    for time in sorted({t for t, event in zip(times, events) if event}):
        risk = sum(t >= time for t in times)
        deaths = sum(t == time and event == 1 for t, event in zip(times, events))
        survival *= Fraction(risk - deaths, risk)
        if 2 * survival.numerator <= survival.denominator:
            return time
    return "not reached"


@pytest.mark.parametrize("times,events,expected", [
    pytest.param(list(range(1, 12)) + [14] * 13, [1] * 11 + [0] * 13,
                 "not reached", id="above-half"),
    pytest.param(list(range(1, 13)) + [14] * 12, [1] * 12 + [0] * 12,
                 12, id="exact-half"),
    pytest.param(list(range(1, 14)) + [14] * 11, [1] * 13 + [0] * 11,
                 12, id="later-event"),
    pytest.param([12] * 12 + [14] * 12, [1] * 12 + [0] * 12,
                 12, id="tied-deaths"),
    pytest.param([1, 1, 2, 2, 2, 3, 3, 4], [1, 1, 0, 0, 0, 1, 0, 0],
                 3, id="prior-and-tied-censoring"),
    pytest.param([0, 0, 1, 2], [1, 1, 0, 0], 0, id="zero-time"),
    pytest.param([1, 2, 3], [0, 0, 0], "not reached", id="all-censored"),
    pytest.param([1, 2, 2], [1, 1, 1], 2, id="all-events"),
])
@pytest.mark.parametrize("swap", [False, True], ids=["first-group", "second-group"])
@pytest.mark.parametrize("operation", ["two-group", "multi-two", "multi-three"])
def test_exact_median_in_both_operations(times, events, expected, swap, operation):
    assert _exact_median(times, events) == expected
    control_times, control_events = [13, 14], [1, 0]
    first, second = (control_times, control_events), (times, events)
    if not swap:
        first, second = second, first
    if operation == "two-group":
        values = _run("biology", "kaplan_meier_logrank", time_a=first[0], event_a=first[1],
                      time_b=second[0], event_b=second[1], time_unit="days")
        assert values["median_survival_a"] == (13 if swap else expected)
        assert values["median_survival_b"] == (expected if swap else 13)
    else:
        # Nonconsecutive group codes and an optional entirely censored group
        # exercise group indexing and the multivariate log-rank path.
        extra_times = [15, 16] if operation == "multi-three" else []
        values = _run("epidemiology", "multi_group_kaplan_meier",
                      follow_up_time=first[0] + second[0] + extra_times,
                      event_observed=first[1] + second[1] + [0] * len(extra_times),
                      group=[2] * len(first[0]) + [9] * len(second[0]) + [12] * len(extra_times),
                      time_unit="days")
        assert values["group_2_median_survival"] == (13 if swap else expected)
        assert values["group_9_median_survival"] == (expected if swap else 13)
        if extra_times:
            assert values["group_12_median_survival"] == "not reached"
