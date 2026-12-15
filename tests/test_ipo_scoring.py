"""Allotment maths, scores, verdict, prediction, confidence."""

import pytest
from ipo_factory import BRLM_STATS, GOOD_CTX, cfg, healthy

from ipo import allotment, scoring
from ipo.models import RuleResult

C = cfg()
TODAY = healthy().close_date


# Allotment -----------------------------------------------------------------------
def test_retail_odds_from_application_count():
    ipo = healthy(applications={"retail": 466_660})  # 23,333 lots / 466,660 applications
    r = allotment.chances(ipo)["retail"]
    assert r["p"] == pytest.approx(0.05)
    assert r["one_in"] == 20 and r["rough"] is False


def test_retail_odds_rough_from_subscription():
    r = allotment.chances(healthy())["retail"]  # retail 15x, no application count
    assert r["p"] == pytest.approx(1 / 15)
    assert r["rough"] is True and r["one_in"] == 15


def test_retail_undersubscribed_is_certain():
    r = allotment.chances(healthy(subscription={"retail": 0.6}))["retail"]
    assert r["p"] == 1.0 and r["one_in"] == 1


def test_lots_fall_back_to_reserved_shares():
    ipo = healthy(max_allottees={}, applications={"retail": 46_667})
    r = allotment.chances(ipo)["retail"]
    assert r["lots"] == 1_750_000 // 75
    assert r["p"] == pytest.approx((1_750_000 / 75) / 46_667)


def test_shni_and_bhni():
    ch = allotment.chances(healthy())
    assert ch["snii"]["p"] == pytest.approx(1 / 45)
    # bHNI minimum bid (5025 sh) holds ~4.8 sHNI-sized tickets -> better rough odds than 1/70
    assert ch["bnii"]["p"] == pytest.approx(min(1, (5025 / 1050) / 70))
    assert allotment.chances(healthy(subscription={}))["retail"] is None


def test_one_in_has_a_decimal_below_ten():
    r = allotment.chances(healthy(subscription={"retail": 1.33}))["retail"]
    assert r["one_in"] == 1.3


def test_expected_value_formula():
    # EV = P(allot) x [P(up) x gain - P(down) x loss%] ; lot ₹15,000, gain ₹3,000, P(up) 80%, loss 8%
    ev = allotment.expected_value(0.1, 3000, 80, 8.0, 15000)
    assert ev == pytest.approx(0.1 * (0.8 * 3000 - 0.2 * 1200))
    assert allotment.expected_value(0.1, 3000, None, 8.0, 15000) is None


# Scores ------------------------------------------------------------------------
def test_weighted_ignores_na_and_reports_coverage():
    res = [RuleResult("R1", "a", "PASS", 1, ""), RuleResult("R2", "b", "FAIL", 0, ""), RuleResult("R3", "c", "NA", 0, "")]
    s, cov = scoring.weighted(res, {"R1": 1, "R2": 1, "R3": 2})
    assert s == 50.0 and cov == 0.5
    assert scoring.weighted([RuleResult("R1", "a", "NA", 0, "")], {"R1": 1}) == (None, 0.0)


def test_healthy_ipo_is_strong_apply():
    a = scoring.analyze(healthy(), GOOD_CTX, C, BRLM_STATS, TODAY, final=True)
    assert a["listing_score"] == 100 and a["quality_score"] == 100
    assert a["verdict"] == "STRONG APPLY"
    assert a["long_term"] == "Yes"
    assert a["red_flags"] == []
    p = a["prediction"]
    assert p["gmp"]["value"] == 68 and p["gmp_source"] == "lower of 2"     # same-day sources: the lower one
    assert p["base"] == pytest.approx(200 + 68 * 0.75)
    assert p["low"] == pytest.approx(200 + 68 * 0.35) and p["high"] == 268
    assert p["profit_base"] == round(68 * 0.75 * 75)
    assert p["p_above"] is None          # no approved calibration
    assert a["confidence"] == "Low"      # ...so confidence is Low


@pytest.mark.parametrize("change,expected", [
    ({"subscription": {"qib": 1.5, "nii": 2, "retail": 3, "total": 2}}, "AVOID"),
    ({"pledged": True}, "AVOID"),
])
def test_avoid_rules(change, expected):
    a = scoring.analyze(healthy(**change), GOOD_CTX, C, BRLM_STATS, TODAY, final=True)
    assert a["verdict"] == expected


def test_low_qib_before_final_day_is_not_an_automatic_avoid():
    v, why = scoring.verdict(C, 65, 1.0, 10, None, 10, [], qib_final=False)
    assert v == "APPLY SMALL"
    v, why = scoring.verdict(C, 65, 1.0, 10, None, 10, [], qib_final=True)
    assert v == "AVOID" and "QIB" in why


def test_verdict_bands():
    assert scoring.verdict(C, 80, 60, 20, None, 30, [], True)[0] == "STRONG APPLY"
    assert scoring.verdict(C, 80, 30, 20, None, 30, [], True)[0] == "APPLY"         # QIB 10-50x, high GMP: APPLY
    assert scoring.verdict(C, 80, 60, 10, None, 15, [], True)[0] == "APPLY"         # haircut GMP < 15%: APPLY band
    assert scoring.verdict(C, 55, 60, 20, None, 30, [], True)[0] == "APPLY"         # score 50-60 but QIB + GMP good
    assert scoring.verdict(C, 55, 5, 20, None, 30, [], True)[0] == "NEUTRAL"        # QIB < 10x
    assert scoring.verdict(C, 45, 60, 20, None, 30, [], True)[0] == "AVOID"
    assert scoring.verdict(C, 80, 60, 20, {"dir": "falling"}, 1.5, [], True)[0] == "AVOID"
    assert scoring.verdict(C, None, None, None, None, None, [], False)[0] == "PENDING"


def test_long_term_labels():
    assert scoring.long_term(C, 75, []) == ("Yes", None)
    assert scoring.long_term(C, 60, []) == ("Maybe", None)
    assert scoring.long_term(C, 40, []) == ("No", None)
    assert scoring.long_term(C, 90, ["pledge"]) == ("No", None)


@pytest.mark.parametrize("change,why", [
    ({"price_high": 600, "pat": [90, 95, 100]}, "P/E"),      # P/E 60 vs peer median 30: valuation FAIL
    ({"debt_equity": 1.4}, "D/E 1.40"),                    # D/E > 1
])
def test_long_term_yes_is_capped_at_maybe(change, why):
    a = scoring.analyze(healthy(**change), GOOD_CTX, C, BRLM_STATS, TODAY, final=True)
    assert a["quality_score"] >= C["verdict"]["long_term"]["yes_min"]
    assert a["long_term"] == "Maybe" and why in a["long_term_cap"]


def test_gmp_choice_lower_of_two_median_of_three():
    from ipo import rules
    two = healthy(gmp={"investorgain": {"value": 95}, "ipowatch": {"value": 82}})
    label, g = rules.pick_gmp(two)
    assert (label, g["value"], g["from"]) == ("lower of 2", 82, "ipowatch")
    three = healthy(gmp={"investorgain": {"value": 95}, "ipowatch": {"value": 82}, "ipocentral": {"value": 88}})
    label, g = rules.pick_gmp(three)
    assert (label, g["value"]) == ("median of 3", 88)
    assert g["pct"] == pytest.approx(44.0)
    # a date-only source from an older day is not used; from the same day it is (lower wins)
    older = healthy(gmp={"investorgain": {"value": 95, "updated": "14-Dec 18:00"},
                         "ipowatch": {"value": 82, "updated": "13 Dec 2026"}})
    label, g = rules.pick_gmp(older)
    assert g["value"] == 95 and g["sources"]["ipowatch"] == {"value": 82, "updated": "13 Dec 2026",
                                                              "timed": False, "used": False}
    same_day = healthy(gmp={"investorgain": {"value": 95, "updated": "14-Dec 18:00"},
                            "ipowatch": {"value": 82, "updated": "14 Dec 2026"}})
    assert rules.pick_gmp(same_day)[:1] == ("lower of 2",) and rules.pick_gmp(same_day)[1]["value"] == 82
    assert rules.gmp_day("2026-12-14T09:00:00+05:30") == rules.gmp_day("14-Dec 18:00") == (12, 14)
    both_timed = healthy(gmp={"investorgain": {"value": 95, "updated": "14-Dec 18:00"},
                              "ipowatch": {"value": 82, "updated": "14-Dec 17:30"}})
    assert rules.pick_gmp(both_timed)[1]["value"] == 82
    manual_ignored = healthy(gmp={"ipowatch": {"value": 82}, "manual": {"value": 10}})
    assert rules.pick_gmp(manual_ignored)[0] == "ipowatch"


def test_total_applications_give_a_floor_on_retail_odds():
    # 23,333 retail lots, 15x retail -> 1/15 = 6.7%; 200,000 total applications -> at least 11.7%
    r = allotment.chances(healthy(applications={"total": 200_000}))["retail"]
    assert r["p"] == pytest.approx(23_333 / 200_000) and r["basis"] == "total_apps" and r["rough"]
    r2 = allotment.chances(healthy(applications={"total": 2_000_000}))["retail"]
    assert r2["basis"] == "subscription"


# Prediction with an approved calibration -------------------------------------------
def _cal(n=34, hit=88.0):
    return {"buckets": {"joint": {"≥50|≥30": {"n": n, "hit_rate": hit, "avg_loss_pct": -6.0}},
                        "gmp": {"≥30": {"n": 60, "hit_rate": 91.0, "avg_loss_pct": -5.0}},
                        "qib": {}},
            "haircut": {"base": 0.3, "low": 0.6, "high": 0.05}}


def test_bucket_labels():
    p = C["prediction"]
    assert scoring.bucket_label(120, p["qib_buckets"]) == "≥50"
    assert scoring.bucket_label(5, p["qib_buckets"]) == "2–10"
    assert scoring.bucket_label(35, p["gmp_buckets"]) == "≥30"
    assert scoring.bucket_label(20, p["gmp_buckets"]) == "15–30"
    assert scoring.bucket_label(-3, p["gmp_buckets"]) == "-1000–0"


def test_p_above_uses_joint_bucket_when_n_is_enough():
    c = cfg()
    c["_calibration"] = _cal()
    p = scoring.predict(healthy(), c, stage_final=True)
    assert p["p_above"] == 88.0 and "n=34" in p["p_bucket"]
    assert p["base"] == pytest.approx(200 + 68 * 0.7)


def test_p_above_skips_small_buckets():
    c = cfg()
    c["_calibration"] = _cal(n=12)       # joint bucket too small -> GMP bucket (n=60)
    p = scoring.predict(healthy(), c, stage_final=True)
    assert p["p_above"] == 91.0 and "GMP" in p["p_bucket"]
    c["_calibration"]["buckets"]["gmp"]["≥30"]["n"] = 5
    assert scoring.predict(healthy(), c, stage_final=True)["p_above"] is None


def test_confidence_high_with_calibration_and_two_sources():
    c = cfg()
    c["_calibration"] = _cal()
    a = scoring.analyze(healthy(), GOOD_CTX, c, BRLM_STATS, TODAY, final=True)
    assert a["confidence"] == "High"
    assert a["ev_per_application"] is not None


def test_manual_gmp_lowers_confidence():
    c = cfg()
    c["_calibration"] = _cal()
    ipo = healthy(gmp={"manual": {"value": 70, "pct": 35.0, "history": [], "manual": True}})
    a = scoring.analyze(ipo, GOOD_CTX, c, BRLM_STATS, TODAY, final=True)
    assert a["prediction"]["gmp_source"] == "manual"
    assert a["confidence"] in ("Medium", "Low")
    assert "GMP entered manually" in a["confidence_why"]


@pytest.mark.parametrize("score,qib,adj,expected", [
    (65, 10, 5, "APPLY"),            # band edges: QIB >= 10x, 5% <= haircut GMP < 20%
    (65, 25, 19.9, "APPLY"),
    (65, 9.9, 10, "APPLY SMALL"),    # QIB below 10x
    (65, 25, 4.9, "APPLY SMALL"),    # haircut GMP below 5%
    (65, 25, 20, "APPLY"),           # no upper GMP cap
    (65, 30, 45, "APPLY"),           # high GMP but QIB < 50x: APPLY, not STRONG
    (70, 60, 30, "APPLY"),           # QIB and GMP strong but listing score < 75: APPLY
    (55, 12, 8, "APPLY"),            # listing score 50-60 does not block APPLY
    (45, 12, 8, "AVOID"),            # but an AVOID reason does
    (80, 60, 16, "STRONG APPLY"),    # STRONG wins over APPLY
])
def test_apply_band(score, qib, adj, expected):
    assert scoring.verdict(C, score, qib, adj, None, adj / 0.75, [], True)[0] == expected


def test_apply_blocked_by_red_flag():
    assert scoring.verdict(C, 70, 20, 10, None, 13, ["pledge"], True)[0] == "AVOID"
