"""Telegram message formatter: format, escaping, length, splitting."""

import re
from datetime import date, datetime

from ipo.config import IST

from ipo_factory import BRLM_STATS, GOOD_CTX, cfg, healthy

from ipo import messages, scoring

C = cfg()


NOW = datetime(2026, 12, 14, 14, 35, tzinfo=IST)


def _a(today=None, **kw):
    return scoring.analyze(healthy(**kw), GOOD_CTX, C, BRLM_STATS, today or healthy().close_date, final=True, now=NOW)


def test_inr_grouping():
    assert messages.inr(1234567) == "₹12,34,567"
    assert messages.inr(999) == "₹999"
    assert messages.inr(-1500) == "−₹1,500"
    assert messages.inr(None) == "N/A"


def test_final_verdict_matches_the_agreed_layout():
    text = messages.final_verdict(_a())
    lines = text.split("\n")
    assert lines[0] == "<b>🟢 STRONG APPLY — Good Industries Limited (Mainboard)</b>"
    assert lines[1] == "Price: ₹190–200 | Lot: 75 shares = ₹15,000 | Closes: Mon 14 Dec 5 PM"
    assert lines[2].startswith("📊 Subscription: QIB 120x | NII 60x (bHNI 70x, sHNI 45x) | Retail 15x | Total 70x")
    # ipowatch gives only a date, but the same day as investorgain: both count, the lower is used
    assert lines[3] == "💹 GMP used: ₹68 (34.0%) — lower of 2 ↑ rising | After haircut: ~26%"
    assert lines[4] == "   [investorgain ₹70 @ 14-Dec 18:00 / ipowatch ₹68 @ 14 Dec 2026, time unknown]"
    for prefix in ("🎯 Expected listing:", "✅ P(list above issue):", "🎟 1-lot allotment chance:",
                   "💰 Expected profit/lot if allotted:", "🏢 Long-term: Yes", "⚠️ Red flags: None", "Confidence: "):
        assert any(l.startswith(prefix) for l in lines), prefix
    assert "1 in 15" in text
    assert "separate lottery ticket" in text
    assert text.endswith(messages.DISCLAIMER)
    assert "guarantee" not in text.lower()
    assert len(text) < messages.TG_LIMIT


def test_names_are_html_escaped():
    text = messages.final_verdict(_a(name="A&B <Tools> Ltd"))
    assert "A&amp;B &lt;Tools&gt; Ltd" in text
    assert "<Tools>" not in text
    # only our own tags remain
    assert set(re.findall(r"</?([a-z]+)", text)) <= {"b", "i"}


def test_manual_gmp_is_marked():
    a = _a(gmp={"manual": {"value": 40, "pct": 20.0, "history": [], "manual": True}})
    assert "<b>(manual, " in messages.final_verdict(a)


def test_no_gmp_says_how_to_enter_it():
    assert "/ipo gmp &lt;name&gt; &lt;value&gt;" in messages.final_verdict(_a(gmp={}, subscription={"qib": 20.0}))


def test_avoid_and_red_flags_listed():
    a = _a(pledged=True)
    text = messages.final_verdict(a)
    assert text.startswith("<b>🔴 AVOID")
    assert "promoter shares are pledged" in text


def test_split_keeps_every_part_under_limit():
    big = "\n".join(f"line {i} " + "x" * 90 for i in range(200))
    parts = messages.split(big)
    assert len(parts) > 1
    assert all(len(p) < messages.TG_LIMIT for p in parts)
    assert parts[0].endswith(f"(1/{len(parts)})</i>")
    assert messages.split("short") == ["short"]


def test_full_report_lists_all_rules_and_splits():
    parts = messages.split(messages.full_report(_a()))
    joined = "\n".join(parts)
    for i in range(1, 30):
        assert f" R{i} " in joined
    assert all(len(p) < messages.TG_LIMIT for p in parts)


def test_other_message_kinds():
    a = _a()
    assert messages.new_ipo(a).startswith("<b>🆕 New IPO — Good Industries Limited")
    early = _a(today=date(2026, 12, 9), subscription={})   # day before the open: quality-only early verdict
    assert "Early verdict" in messages.new_ipo(early) and "Listing verdict now" not in messages.new_ipo(early)
    assert messages.bidding_update(a, 2).startswith("<b>📊 Day 2 update")
    assert "LAST CALL" in messages.last_call(a)
    allot = messages.allotment_day(a)
    assert "https://ipostatus.kfintech.com/" in allot
    pre = messages.listing_preopen(a, C["exit_plan"])
    assert "Exit plan" in pre and "sell all at the open" in pre and "exit by the close the same day" in pre
    assert "stop-loss" not in pre and "half" not in pre
    res = messages.listing_result("Good Industries", 200, {"open": 240.0, "close": 251.5},
                                  {"base": 245, "low": 224, "high": 270, "verdict": "STRONG APPLY"})
    assert "+20.0%" in res and "inside range" in res


def test_new_ipo_found_while_open_includes_demand_and_listing_verdict():
    text = messages.new_ipo(_a(today=date(2026, 12, 11)))
    assert "📊 Subscription: QIB 120x" in text
    assert "Listing verdict now: 🟢 STRONG APPLY" in text
    assert "Early verdict" not in text


def test_every_message_has_data_as_of():
    a = _a()
    for text in (messages.final_verdict(a), messages.last_call(a), messages.new_ipo(a), messages.bidding_update(a, 2),
                 messages.allotment_day(a), messages.listing_preopen(a, C["exit_plan"]), messages.closed_summary(a)):
        assert "🕒 Data as of 14 Dec 14:35 IST" in text
    assert "🕒 Data as of 17 Dec 18:45" in messages.listing_result("X", 100, {"open": 110.0, "close": 112.0}, None,
                                                                   asof="17 Dec 18:45 IST")


def test_closed_summary():
    text = messages.closed_summary(_a(today=date(2026, 12, 15)))
    assert text.startswith("<b>🔒 Closed — Good Industries Limited")
    assert "Listing outlook: 🟢 strong" in text and "📊 Subscription" in text
    assert "APPLY" not in text


def test_after_close_no_apply_wording():
    a = _a(today=date(2026, 12, 15))
    assert a["stage"] == "closed"
    assert messages.final_verdict(a).startswith("<b>Listing outlook: 🟢 strong — Good Industries")
    assert "Listing outlook: 🟢 strong" in messages.ipo_list([a])
    for v, word in (("APPLY SMALL", "🟡 moderate"), ("AVOID", "🔴 weak"), ("NEUTRAL", "⚪ weak")):
        assert messages.outlook({**a, "verdict": v}) == f"Listing outlook: {word}"


def test_long_term_cap_is_shown():
    a = _a(price_high=600, pat=[90, 95, 100])  # P/E 60 vs peers 30
    assert a["long_term"] != "Yes"
    text = messages.final_verdict(a)
    assert "🏢 Long-term: " in text


def test_rough_odds_label():
    text = messages.final_verdict(_a())
    assert "rough, usually conservative" in text


def test_narrow_range_shows_paise_and_miss_size():
    res = messages.listing_result("Gujarat Victory Forging", 152, {"open": 152.0, "close": None},
                                  {"base": 152.33, "low": 152.18, "high": 152.5, "verdict": "AVOID"})
    assert "range ₹152.18–₹152.50" in res and "outside range by 0.1% of issue price" in res
    assert "Closed N/A" in res


def test_red_flags_and_weak_points_are_separate():
    a = _a()
    a = dict(a, red_flags=[], other_fails=["R9 OFS share: OFS 80% of the issue", "R14 Debt: debt/equity 1.4"])
    text = messages.final_verdict(a)
    assert "⚠️ Red flags: None" in text and "⚠️ Weak points:\n  • R9 OFS share" in text
    a = dict(a, red_flags=["R20 Pledge: promoter shares are pledged"], other_fails=[])
    text = messages.final_verdict(a)
    assert "🚩 Red flags:\n  • R20 Pledge" in text and "Weak points" not in text


def test_gmp_line_shows_falling_from_peak():
    a = _a()
    a = dict(a, gmp_trend={"dir": "falling from peak", "change_pct": 125.0, "first": 40, "last": 90, "days": 4,
                           "peak": 120, "off_peak_pct": 25.0})
    text = messages.final_verdict(a)
    assert "falling from peak ₹120" in text and "rising" not in text.split("💹")[1].split("\n")[0]


def test_verdict_backtest_built_when_missing(monkeypatch, tmp_path):
    import json
    from ipo import backtest
    rows = [{"name": f"Co{i}", "symbol": f"CO{i}", "listing_date": "2025-06-01", "listing_gain_pct": g,
             "qib": 20.0, "gmp_close_pct": 12.0, "gmp_eve_pct": 12.0, "gmp_pct": 12.0}
            for i, g in enumerate([10, 5, -2, 8, 3])]
    monkeypatch.setattr(backtest, "data_path", lambda *p: tmp_path.joinpath(*p))
    (tmp_path / "backtest_dataset.json").write_text(json.dumps(rows), encoding="utf-8")
    assert not (tmp_path / "calibration" / "verdict_stats.json").exists()
    st = backtest.stats_for("APPLY", C, date(2026, 12, 15))
    assert st and st["n"] == 5 and (tmp_path / "calibration" / "verdict_stats.json").exists()
    # stale file (> 7 days) is rebuilt; fresh one is reused
    old = json.loads((tmp_path / "calibration" / "verdict_stats.json").read_text())
    old["built"], old["APPLY"]["n"] = "2026-11-01", 999
    (tmp_path / "calibration" / "verdict_stats.json").write_text(json.dumps(old))
    assert backtest.stats_for("APPLY", C, date(2026, 12, 15))["n"] == 5
    old["built"] = "2026-12-14"
    (tmp_path / "calibration" / "verdict_stats.json").write_text(json.dumps(old))
    assert backtest.stats_for("APPLY", C, date(2026, 12, 15))["n"] == 999
