"""PE buy-zone rules (src/zones.py): alerts only on enter / deeper step / new month / 7-day reminder / exit."""

import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import zones  # noqa: E402


def walk(days):
    """days: [(date, discount %)] -> list of events, run day by day from an empty state."""
    st, out = {}, []
    for d, disc in days:
        ev, st = zones.decide(st, d, disc)
        out.append(ev)
    return out, st


D = date(2026, 12, 1)


def day(n):
    return D + timedelta(days=n)


@pytest.mark.parametrize("disc,step", [(6.99, None), (7.0, 7.0), (8.9, 7.0), (9.0, 9.0), (12.5, 11.0),
                                       (14.99, 13.0), (15.0, 15.0), (30.0, 15.0), (-3.0, None)])
def test_ladder_step(disc, step):
    assert zones.ladder_step(disc) == step


def test_enter_stay_quiet_each_deeper_step_then_exit():
    ev, st = walk([(day(0), 5.0), (day(1), 7.2), (day(2), 7.5), (day(3), 9.1), (day(4), 8.0),
                   (day(5), 9.5), (day(6), 11.0), (day(7), 15.3), (day(8), 6.0), (day(9), 4.9), (day(10), 4.0)])
    assert ev == [None, "enter", None, "stronger", None, None, "stronger", "stronger", None, "exit", None]  # exit: silent
    assert "zone_step" not in st and "zone_alert_step" not in st


def test_no_1_5_pct_rule_any_more():
    # PE 2% lower but still on the same ladder step: no alert
    ev, _ = walk([(day(0), 7.1), (day(1), 8.9)])
    assert ev == ["enter", None]


def test_no_reminders_or_new_month_messages():
    ev, _ = walk([(date(2026, 11, 20), 9.5)] + [(date(2026, 11, 20) + timedelta(days=i), 8.0) for i in range(1, 30)])
    assert ev == ["enter"] + [None] * 29


def test_same_nse_date_evaluated_once():
    ev, st = walk([(day(0), 7.5)])
    ev2, st2 = zones.decide(st, day(0), 9.5)              # re-run / holiday with the same close
    assert ev2 is None and st2 == st


def test_stronger_records_previous_step():
    _, st = walk([(day(0), 7.5), (day(1), 11.2)])
    assert st["zone_alert_prev_step"] == 7.0 and st["zone_alert_step"] == 11.0


def test_step_already_alerted_never_repeats_until_pe_leaves():
    ev, st = walk([(date(2026, 9, 24), 7.4), (date(2026, 9, 29), 9.2), (date(2026, 10, 1), 8.6),
                   (date(2026, 10, 8), 9.6), (date(2026, 10, 23), 11.5), (date(2026, 11, 5), 6.8),
                   (date(2026, 11, 6), 7.2)])
    # 6.8% is above the 5% exit level: still in the zone, so 7.2% the next day is NOT a new entry alert
    assert ev == ["enter", "stronger", None, None, "stronger", None, None]
    assert st["zone_alert_step"] == 11.0


# ---- hysteresis: leave the zone only below exit_below_pct (5%) -------------------------------------------------
def test_hysteresis_7_1_then_6_9_then_7_1_sends_once():
    ev, st = walk([(day(0), 7.1), (day(1), 6.9), (day(2), 7.1)])
    assert ev == ["enter", None, None]
    assert st["zone_alert_step"] == 7.0


def test_reentry_alert_only_after_leaving_below_5():
    ev, _ = walk([(day(0), 7.1), (day(1), 5.0), (day(2), 7.3), (day(3), 4.99), (day(4), 6.5), (day(5), 7.0)])
    assert ev == ["enter", None, None, "exit", None, "enter"]


def test_deeper_step_still_alerts_inside_the_band():
    ev, _ = walk([(day(0), 7.1), (day(1), 6.0), (day(2), 9.2), (day(3), 6.5), (day(4), 9.5)])
    assert ev == ["enter", None, "stronger", None, None]


def test_exit_below_is_configurable_and_never_above_entry():
    st = {}
    for d, disc in ((day(0), 7.2), (day(1), 6.0)):
        ev, st = zones.decide(st, d, disc, exit_below_pct=6.5)
    assert ev == "exit"
    st = {}
    for d, disc in ((day(0), 7.2), (day(1), 6.9)):
        ev, st = zones.decide(st, d, disc, exit_below_pct=9.0)     # misconfigured: capped at the 7% entry level
    assert ev == "exit"
