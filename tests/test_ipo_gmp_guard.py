"""GMP sanity guards (21 Dec 2026: ipowatch dropped its GMP column and the price was read as GMP)."""

from datetime import date

import pytest
from ipo_factory import BRLM_STATS, GOOD_CTX, cfg, healthy

from ipo import collect, ipo_alert, rules, scoring, state as st
from ipo.sources import ipowatch

C = cfg()
TODAY = date(2026, 12, 14)
NOW = "14-Dec 13:00"


@pytest.mark.parametrize("value,updated,previous,bad", [
    (70, NOW, None, False),
    (200, NOW, None, True),             # equals the upper price
    (190, NOW, None, True),             # equals the lower band
    (250, NOW, None, True),             # >= 100% of issue
    (150, NOW, 40, True),               # +55 pp
    (10, NOW, 120, True),               # -55 pp
    (140, NOW, 40, False),              # exactly 50 pp
    (-10, NOW, None, False),
    (70, "13 Dec 2026", None, False),   # date only, 1 day old
    (70, "12 Dec 2026", None, True),    # date only, 2 days old
    (70, None, None, True),
    (70, "12-Dec 18:00", None, False),  # has a time: the age rule is for date-only
])
def test_reject_reason(value, updated, previous, bad):
    assert bool(rules.gmp_reject_reason(value, updated, previous, healthy(), C, TODAY)) is bad


def test_date_only_across_new_year():
    assert rules.gmp_reject_reason(70, "31 Dec", None, healthy(), C, date(2027, 1, 1)) is None


def test_ipowatch_without_gmp_column_gives_no_gmp():
    page = ("<table><tr><td>IPO NAME</td><td>PRICE BAND</td><td>LAST UPDATED</td></tr>"
            "<tr><td>Appl Containers</td><td>₹819</td><td>17 Dec 2026</td></tr></table>")
    assert ipowatch.parse_live(page)["appl containers"]["gmp"] is None


def test_guard_drops_bad_reading_and_uses_last_good_one_for_jumps(monkeypatch):
    stored = [{"source": "ipowatch", "gmp": 20}, {"source": "ipowatch", "gmp": 200}]  # the 200 was a parse error
    monkeypatch.setattr(st, "gmp_history", lambda key: stored)
    ipo = healthy(gmp={"ipowatch": {"value": 150, "updated": NOW}, "investorgain": {"value": 200, "updated": NOW}})
    collect._guard_gmp(ipo, C, TODAY)
    assert ipo.gmp == {}
    assert "jumped" in ipo.ids["gmp_rejected"]["ipowatch"]
    assert "issue price" in ipo.ids["gmp_rejected"]["investorgain"]


@pytest.mark.parametrize("qib", [11.0, 28.0, 120.0])
def test_no_gmp_never_sends_an_apply_alert(qib):
    ipo = healthy(gmp={}, subscription={"qib": qib, "nii": 60.0, "bnii": 70.0, "snii": 45.0, "retail": 15.0,
                                        "total": 70.0})
    a = scoring.analyze(ipo, GOOD_CTX, C, BRLM_STATS, TODAY, final=True)
    assert a["verdict"] not in ipo_alert.SEND_VERDICTS
