"""Every rule: PASS / WARN / FAIL / NA on sample IPOs."""

import pytest
from ipo_factory import BRLM_STATS, GOOD_CTX, cfg, healthy

from ipo import rules

C = cfg()


def status(fn, ipo, *extra):
    return fn(ipo, C, *extra).status


def test_healthy_ipo_passes_every_rule():
    res, _ = rules.run_all(healthy(), GOOD_CTX, C, BRLM_STATS, final=True)
    assert len(res) == 29
    assert [r.rid for r in res] == [f"R{i}" for i in range(1, 30)]
    bad = [(r.rid, r.status, r.detail) for r in res if r.status != "PASS"]
    assert bad == []


# A. Issue structure ---------------------------------------------------------
@pytest.mark.parametrize("fresh,ofs,expected", [(80, 20, "PASS"), (50, 50, "WARN"), (20, 80, "FAIL"), (100, None, "NA")])
def test_r1_ofs(fresh, ofs, expected):
    assert status(rules.r1_ofs, healthy(fresh_cr=fresh, ofs_cr=ofs)) == expected


def test_r2_objects_growth_debt_ofs():
    assert status(rules.r2_objects, healthy()) == "PASS"
    debt = healthy(objects=[{"text": "Repayment/prepayment of outstanding borrowings", "amount_cr": 300},
                            {"text": "Setting up a new plant", "amount_cr": 80}])
    assert status(rules.r2_objects, debt) == "WARN"
    mostly_ofs = healthy(fresh_cr=100, ofs_cr=400, objects=[{"text": "General corporate purposes", "amount_cr": 100}])
    assert status(rules.r2_objects, mostly_ofs) == "FAIL"
    assert status(rules.r2_objects, healthy(objects=[])) == "NA"


def test_r2_classifier():
    assert rules.classify_object("Funding capital expenditure requirement for expansion of Haldia Facility") == "growth"
    assert rules.classify_object("Repayment/ prepayment, in full or in part, of certain outstanding borrowings") == "debt"
    assert rules.classify_object("General corporate purposes") == "gcp"
    assert rules.classify_object("Augmenting capital base to meet future onward lending requirements") == "growth"


@pytest.mark.parametrize("post,pledged,expected", [(60, False, "PASS"), (45, False, "WARN"), (30, False, "FAIL"),
                                                   (70, True, "FAIL"), (None, None, "NA")])
def test_r3_promoter(post, pledged, expected):
    r = rules.r3_promoter(healthy(promoter_post=post, pledged=pledged), C)
    assert r.status == expected
    assert r.red_flag is bool(pledged)


@pytest.mark.parametrize("size,expected", [(500, "PASS"), (1500, "WARN"), (3000, "FAIL"), (None, "NA")])
def test_r4_size_vs_networth(size, expected):
    assert status(rules.r4_size_vs_networth, healthy(issue_size_cr=size)) == expected


# B. Financial quality --------------------------------------------------------
@pytest.mark.parametrize("rev,expected", [([600, 750, 950], "PASS"), ([600, 650, 700], "WARN"), ([600, 610, 615], "FAIL"),
                                          ([600, 900, 800], "WARN"), ([None], "NA")])
def test_r5_revenue(rev, expected):
    assert status(rules.r5_revenue, healthy(revenue=rev)) == expected


@pytest.mark.parametrize("pat,expected", [([60, 78, 100], "PASS"), ([60, 50, 100], "WARN"), ([-5, 20, 40], "WARN"),
                                          ([20, 10, -3], "FAIL"), ([5], "NA")])
def test_r6_profit(pat, expected):
    assert status(rules.r6_profit, healthy(pat=pat)) == expected


def test_r7_profit_jump_window_dressing():
    assert status(rules.r7_profit_jump, healthy(pat=[50, 55, 140])) == "WARN"
    assert status(rules.r7_profit_jump, healthy()) == "PASS"
    assert status(rules.r7_profit_jump, healthy(pat=[-1, 55, 140])) == "NA"


@pytest.mark.parametrize("ocf,expected", [([50, 70, 95], "PASS"), ([10, 20, 30], "WARN"), ([50, -10, -40], "FAIL"), ([], "NA")])
def test_r8_cashflow(ocf, expected):
    assert status(rules.r8_cashflow, healthy(ocf=ocf)) == expected


def test_r9_debt_equity_and_lender_thresholds():
    assert status(rules.r9_debt, healthy(debt_equity=0.5)) == "PASS"
    assert status(rules.r9_debt, healthy(debt_equity=1.5)) == "WARN"
    assert status(rules.r9_debt, healthy(debt_equity=2.5)) == "FAIL"
    # An NBFC with D/E 5 is normal: lender thresholds apply
    assert status(rules.r9_debt, healthy(name="Svatantra Microfin Limited", debt_equity=5.0)) == "PASS"
    # D/E falls back to borrowing / net worth
    assert status(rules.r9_debt, healthy(debt_equity=None, borrowing=[900], net_worth=[600])) == "WARN"
    assert status(rules.r9_debt, healthy(debt_equity=None, borrowing=[], net_worth=[])) == "NA"


@pytest.mark.parametrize("roe,roce,expected", [(18, 21, "PASS"), (18, 12, "WARN"), (8, 21, "FAIL"), (None, None, "NA")])
def test_r10_returns(roe, roce, expected):
    assert status(rules.r10_returns, healthy(roe=roe, roce=roce)) == expected


def test_r11_receivables_and_inventory():
    assert status(rules.r11_working_capital, healthy()) == "PASS"
    assert status(rules.r11_working_capital, healthy(receivable_days=[40, 50, 70])) == "WARN"
    assert status(rules.r11_working_capital, healthy(inventory=[50, 100, 200])) == "WARN"
    assert status(rules.r11_working_capital, healthy(receivable_days=[], inventory=[])) == "NA"


# C. Valuation ------------------------------------------------------------------
def test_valuation_numbers():
    v = rules.valuation(healthy())
    assert v["mcap_cr"] == pytest.approx(2000)
    assert v["pe"] == pytest.approx(20)
    assert v["peer_pe_median"] == 30
    assert v["ev_ebitda"] == pytest.approx(2080 / 180)


def test_r12_pe_vs_peers_and_peg_rescue():
    assert status(rules.r12_pe, healthy(), rules.valuation(healthy())) == "PASS"
    pricey = healthy(price_high=330)            # P/E 33 vs 30 -> +10%
    assert status(rules.r12_pe, pricey, rules.valuation(pricey)) == "WARN"
    very = healthy(price_high=600, pat=[90, 95, 100])  # P/E 60, slow growth -> FAIL
    assert status(rules.r12_pe, very, rules.valuation(very)) == "FAIL"
    fast = healthy(price_high=600, pat=[20, 45, 100])  # P/E 60 but PAT CAGR 124% -> PEG < 1 -> WARN
    assert status(rules.r12_pe, fast, rules.valuation(fast)) == "WARN"
    nopeer = healthy(peers=[])
    assert status(rules.r12_pe, nopeer, rules.valuation(nopeer)) == "NA"


def test_r13_r14():
    ipo = healthy()
    assert status(rules.r13_ev, ipo, rules.valuation(ipo)) == "PASS"
    rich = healthy(price_high=2000)
    assert status(rules.r13_ev, rich, rules.valuation(rich)) == "FAIL"
    nopeer = healthy(peers=[])
    assert status(rules.r14_peers, nopeer, rules.valuation(nopeer)) == "WARN"


# D. Governance -------------------------------------------------------------------
def test_r15_litigation():
    assert status(rules.r15_litigation, healthy()) == "PASS"
    crim = healthy(litigation={"against_company": {"criminal": 2, "tax": 0, "regulatory": 0, "sebi_disciplinary": 0},
                               "against_promoters": {"criminal": 0, "tax": 0, "regulatory": 0, "sebi_disciplinary": 0}})
    assert status(rules.r15_litigation, crim) == "WARN"
    sebi = healthy(litigation={"against_company": {}, "against_promoters": {"criminal": 0, "tax": 0, "regulatory": 1,
                                                                            "sebi_disciplinary": 1}})
    r = rules.r15_litigation(sebi, C)
    assert r.status == "FAIL" and r.red_flag
    assert status(rules.r15_litigation, healthy(litigation={})) == "NA"


@pytest.mark.parametrize("rpt,expected", [(4, "PASS"), (18, "WARN"), (40, "FAIL"), (None, "NA")])
def test_r16_rpt(rpt, expected):
    assert status(rules.r16_rpt, healthy(rpt_pct=rpt)) == expected


@pytest.mark.parametrize("tc,expected", [({"n": 5, "pct": 30}, "PASS"), ({"n": 5, "pct": 62}, "WARN"), ({}, "NA")])
def test_r17_customers(tc, expected):
    assert status(rules.r17_customers, healthy(top_customers=tc)) == expected


def test_r18_brlm_record():
    assert rules.r18_brlm(healthy(), C, BRLM_STATS).status == "PASS"
    bad = {"kotak mahindra": {"n": 10, "avg_gain": -3.0, "below_pct": 60}}
    assert rules.r18_brlm(healthy(), C, bad).status == "FAIL"
    mid = {"kotak mahindra": {"n": 10, "avg_gain": 5.0, "below_pct": 30}}
    assert rules.r18_brlm(healthy(), C, mid).status == "WARN"
    few = {"kotak mahindra": {"n": 2, "avg_gain": 50.0, "below_pct": 0}}
    assert rules.r18_brlm(healthy(), C, few).status == "NA"
    assert rules.brlm_key("IIFL Capital Services Limited") == "iifl capital"


def test_r19_anchor_quality():
    assert status(rules.r19_anchors, healthy()) == "PASS"
    unknown = healthy(anchors=[{"name": "TINY FUND", "group": "TINY", "amount_cr": 50}])
    assert status(rules.r19_anchors, unknown) == "WARN"
    assert status(rules.r19_anchors, healthy(anchors=[])) == "NA"


# E. Demand -----------------------------------------------------------------------------
@pytest.mark.parametrize("qib,expected,score", [(80, "PASS", 1), (20, "PASS", 0.75), (5, "WARN", 0.35), (1.2, "FAIL", 0)])
def test_r20_qib_buckets(qib, expected, score):
    r = rules.r20_qib(healthy(subscription={"qib": qib}), C, True)
    assert (r.status, r.score) == (expected, score)


def test_r20_not_final_is_labelled():
    assert "bidding still on" in rules.r20_qib(healthy(), C, False).detail
    assert rules.r20_qib(healthy(subscription={}), C, True).status == "NA"


def test_r21_prefers_bnii():
    r = rules.r21_nii(healthy(subscription={"nii": 40, "bnii": 0.5}), C, True)
    assert r.status == "FAIL" and "bNII" in r.detail


def test_r22_retail_hype():
    hype = healthy(subscription={"qib": 1.5, "retail": 25})
    assert rules.r22_retail(hype, C, True).status == "WARN"
    assert "hype" in rules.r22_retail(hype, C, True).detail
    assert rules.r22_retail(healthy(subscription={"qib": 40, "retail": 8}), C, True).status == "PASS"
    assert rules.r22_retail(healthy(subscription={"retail": 0.4}), C, True).status == "FAIL"


def test_r23_total():
    assert rules.r23_total(healthy(subscription={"total": 1.5}), C, True).status == "FAIL"


# F. Grey market -------------------------------------------------------------------------
def test_r24_gmp_levels_and_source_order():
    assert status(rules.r24_gmp, healthy()) == "PASS"
    low = healthy(gmp={"ipowatch": {"value": 6, "pct": 3.0, "history": []}})
    r = rules.r24_gmp(low, C)
    assert r.status == "FAIL" and "ipowatch" in r.detail
    assert status(rules.r24_gmp, healthy(gmp={})) == "NA"


def test_r25_trend_directions():
    assert rules.gmp_trend(healthy(), C)["dir"] == "rising"
    falling = healthy(gmp={"investorgain": {"value": 10, "pct": 5, "history": [["2026-12-14", 10], ["2026-12-13", 30],
                                                                                ["2026-12-12", 50]]}})
    assert rules.gmp_trend(falling, C)["dir"] == "falling sharply"
    assert status(rules.r25_trend, falling) == "FAIL"
    flat = healthy(gmp={"investorgain": {"value": 50, "pct": 25, "history": [["2026-12-14", 50], ["2026-12-12", 49]]}})
    assert rules.gmp_trend(flat, C)["dir"] == "stable"
    assert status(rules.r25_trend, healthy(gmp={"investorgain": {"value": 5, "pct": 2, "history": []}})) == "NA"


def test_r26_haircut_default_and_calibrated():
    r = rules.r26_haircut(healthy(), C)  # lower same-day GMP 34% x (1 - 0.25)
    assert r.status == "PASS" and "25.5%" in r.detail and "default" in r.detail
    c2 = cfg()
    c2["_calibration"] = {"haircut": {"base": 0.8, "low": 0.95, "high": 0.5}}
    r2 = rules.r26_haircut(healthy(), c2)  # 34% x 0.2 = 6.8%
    assert r2.status == "WARN" and "default" not in r2.detail


def test_r27_source_agreement():
    assert status(rules.r27_agreement, healthy()) == "PASS"
    split = healthy(gmp={"investorgain": {"value": 70, "pct": 35}, "ipowatch": {"value": 30, "pct": 15}})
    assert status(rules.r27_agreement, split) == "WARN"
    single = healthy(gmp={"investorgain": {"value": 70, "pct": 35}})
    assert status(rules.r27_agreement, single) == "NA"


# G. Market -------------------------------------------------------------------------------
def test_r28_market():
    assert rules.r28_market(GOOD_CTX, C).status == "PASS"
    stress = {"indices": {**GOOD_CTX["indices"], "vix": {"last": 24}}}
    assert rules.r28_market(stress, C).status == "FAIL"
    assert rules.r28_market({}, C).status == "NA"


def test_r29_recent_listings():
    assert rules.r29_recent(GOOD_CTX, C).status == "PASS"
    cold = {"recent": {"n": 10, "avg_gain": -2.0, "positive_pct": 40.0}}
    assert rules.r29_recent(cold, C).status == "FAIL"
    assert rules.r29_recent({}, C).status == "NA"


def test_calibrated_haircut_never_below_floor():
    c2 = {**C, "_calibration": {"haircut": {"base": 0.10, "low": 0.42, "high": -0.19, "n": 197}}}
    h = rules.haircut(c2)
    assert h["base"] == 0.25 and h["low"] == 0.42 and h["calibrated"]


def test_gmp_falling_from_5_day_peak_is_not_rising():
    # 40 -> 120 peak -> 90 now: +125% vs the window start, but 25% below the peak
    spike = healthy(gmp={"investorgain": {"value": 90, "pct": 20, "history": [
        ["2026-12-10", 40], ["2026-12-11", 80], ["2026-12-12", 120], ["2026-12-13", 100], ["2026-12-14", 90]]}})
    tr = rules.gmp_trend(spike, C)
    assert tr["dir"] == "falling from peak" and tr["peak"] == 120 and tr["off_peak_pct"] == 25.0
    r = rules.r25_trend(spike, C)
    assert r.status == "WARN" and "peak ₹120" in r.detail
    # 10% below the peak: still rising
    near = healthy(gmp={"investorgain": {"value": 108, "pct": 20, "history": [
        ["2026-12-10", 40], ["2026-12-12", 120], ["2026-12-14", 108]]}})
    assert rules.gmp_trend(near, C)["dir"] == "rising"
    # a peak older than the 5-day window does not count
    old = healthy(gmp={"investorgain": {"value": 90, "pct": 20, "history": [
        ["2026-12-01", 200], ["2026-12-09", 60], ["2026-12-10", 70], ["2026-12-11", 75], ["2026-12-12", 80],
        ["2026-12-13", 85], ["2026-12-14", 90]]}})
    assert rules.gmp_trend(old, C)["dir"] == "rising"
