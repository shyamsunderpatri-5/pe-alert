"""Every rule (PASS / WARN / FAIL / NA / SKIP), the hard filters and red flags — synthetic data only."""

from datetime import date, timedelta

import pytest

from growth import metrics, pit, rules
from growth.config import load_config
from growth_factory import AS_OF, company, ctx_for, write_prices

CFG = load_config(with_approved=False)


def info(sector="Capital Goods", market="IN", checked=True, flags=()):
    return {"key": f"{market}:GROWCO", "market": market, "symbol": "GROWCO", "sector": sector,
            "sector_cfg": CFG["sectors"].get(sector) or {}, "events_checked": checked,
            "red_flags": list(flags) if checked else None}


def base_m(**over):
    write_prices("IN", "GROWCO")
    from growth import store
    f = company(**over)
    v = pit.view(f, AS_OF)
    m = metrics.compute(v, store.load_prices("IN", "GROWCO"), store.load_prices("IN", "^INDEX"), AS_OF)
    return m, v


def run(m, **kw):
    ctx = kw.pop("ctx", ctx_for())
    return {r["id"]: r for r in rules.evaluate(m, info(**kw), ctx, CFG)}


def st(m, rid, **kw):
    return run(m, **kw)[rid]["status"]


# -- the strong synthetic company passes its growth rules ---------------------------------------------------------
def test_strong_company_growth_rules_pass():
    m, _v = base_m()
    r = run(m)
    assert m["cagr3"] > 30 and m["ttm_yoy"] > 25
    for rid in ("r1", "r2", "r3", "r4", "r5"):
        assert r[rid]["status"] == "PASS", (rid, r[rid]["reason"])


@pytest.mark.parametrize("cagr,status,frac", [(35, "PASS", 1.0), (25, "PASS", 0.8), (17, "WARN", 0.5),
                                               (10, "FAIL", 0.0), (None, "NA", None)])
def test_r1_cagr_bands(cagr, status, frac):
    m, _ = base_m()
    m["cagr3"] = cagr
    r = run(m)["r1"]
    assert r["status"] == status and r["frac"] == frac


@pytest.mark.parametrize("yoy,status", [(30, "PASS"), (20, "WARN"), (5, "FAIL"), (None, "NA")])
def test_r2_ttm_yoy(yoy, status):
    m, _ = base_m()
    m["ttm_yoy"] = yoy
    assert st(m, "r2") == status


@pytest.mark.parametrize("slow,status", [(-5, "PASS"), (8, "PASS"), (15, "WARN"), (25, "FAIL"), (None, "NA")])
def test_r3_slowdown(slow, status):
    m, _ = base_m()
    m["slowdown_pp"] = slow
    assert st(m, "r3") == status


@pytest.mark.parametrize("down,status", [(0, "PASS"), (1, "PASS"), (2, "WARN"), (3, "FAIL"), (None, "NA")])
def test_r4_down_quarters(down, status):
    m, _ = base_m()
    m["down_quarters"] = down
    assert st(m, "r4") == status


def test_r5_operating_leverage():
    m, _ = base_m()
    m.update(ttm_yoy=30, ebitda_growth=40, ebitda_turned_positive=False)
    assert st(m, "r5") == "PASS"
    m["ebitda_growth"] = 28
    assert st(m, "r5") == "WARN"
    m["ebitda_growth"] = 10
    assert st(m, "r5") == "FAIL"
    m.update(ebitda_growth=None, pat_growth=None)
    assert st(m, "r5") == "NA"
    m["ebitda_turned_positive"] = True
    assert st(m, "r5") == "PASS"


def test_r6_r7_industry_from_universe_median():
    m, _ = base_m()
    m["cagr3"] = 30
    assert st(m, "r6", ctx=ctx_for(median=15)) == "PASS"
    assert st(m, "r6", ctx=ctx_for(median=10)) == "WARN"
    assert st(m, "r6", ctx=ctx_for(median=5)) == "FAIL"
    assert st(m, "r6", ctx=ctx_for(n=3)) == "NA"           # too few peers
    assert st(m, "r7", ctx=ctx_for(median=18)) == "PASS"   # 30 vs 18: gaining share
    assert st(m, "r7", ctx=ctx_for(median=33)) == "WARN"
    assert st(m, "r7", ctx=ctx_for(median=45)) == "FAIL"
    assert "gaining share" in run(m, ctx=ctx_for(median=18))["r7"]["reason"]


def test_r8_order_book_manual_and_point_in_time():
    m, _ = base_m()
    rev = m["revenue_ttm"]
    m["manual"] = {"order_book": {"value": 3 * rev, "inflow_growth": 20, "as_of": "2026-11-01"}}
    assert st(m, "r8") == "PASS"
    m["manual"]["order_book"]["value"] = 1.6 * rev
    assert st(m, "r8") == "WARN"
    m["manual"]["order_book"]["value"] = 0.5 * rev
    assert st(m, "r8") == "FAIL"
    m["manual"]["order_book"]["as_of"] = "2027-01-01"      # published after the as-of date: not used
    assert st(m, "r8") == "NA"


def test_r8_extracted_order_book_and_other_demand_types():
    m, _ = base_m()
    m["order_book"] = {"value": 2.5 * m["revenue_ttm"], "inflow_growth": 10, "date": "2026-11-15", "url": "x"}
    r = run(m)["r8"]
    assert r["status"] == "PASS" and "NSE filing" in r["reason"]
    m["manual"] = {"saas": {"nrr": 120, "customer_growth": 10, "as_of": "2026-10-01"}}
    assert st(m, "r8", sector="Information Technology") == "PASS"
    m["manual"] = {"saas": {"nrr": 100, "customer_growth": 10, "as_of": "2026-10-01"}}
    assert st(m, "r8", sector="Information Technology") == "WARN"
    m["manual"] = {"consumer": {"volume_growth": -2, "as_of": "2026-10-01"}}
    assert st(m, "r8", sector="Fast Moving Consumer Goods") == "FAIL"
    assert st(m, "r8", sector="Healthcare") == "SKIP"


def test_r9_r10():
    m, _ = base_m()
    assert st(m, "r9") == "PASS"
    assert st(m, "r9", sector="Realty") == "WARN"
    assert st(m, "r9", sector=None) == "NA"
    assert st(m, "r10") == "NA"
    m["manual"] = {"tam": {"value": m["mcap"] * 20, "as_of": "2026-01-01"}}
    r = run(m)["r10"]
    assert r["status"] == "PASS" and "judgement" in r["reason"]


def test_quality_rules():
    m, _ = base_m()
    r = run(m)
    assert r["r11"]["status"] == "PASS" and "↑" in r["r11"]["reason"]
    assert r["r12"]["status"] in ("PASS", "WARN")
    assert r["r13"]["status"] == "PASS"
    assert r["r14"]["status"] == "SKIP"                       # profitable
    assert r["r15"]["status"] == "PASS"
    m.update(gm=20, gm_prev=25)
    assert st(m, "r11") == "FAIL"                             # below sector median and falling
    assert st(m, "r11", sector="Financial Services") == "SKIP"
    m.update(opm=10, opm_prev=15)
    assert st(m, "r12") == "FAIL"
    m.update(roce=12)
    assert st(m, "r13") == "WARN"
    m.update(ocf=-5, ocf_prev=-10)
    assert st(m, "r15") == "WARN"                            # negative but improving
    m.update(rec_growth=80, inv_growth=10, ttm_yoy=30)
    assert st(m, "r16") == "FAIL"
    m.update(rec_growth=40)
    assert st(m, "r16") == "PASS"


def test_r14_loss_maker():
    m, _ = base_m(loss=True)
    assert m["loss_making"] is True
    assert st(m, "r13") == "SKIP" and st(m, "r24") == "SKIP"
    m.update(rule40=55, loss_shrinking_q=4, runway_months=40)
    assert st(m, "r14") == "PASS"
    m.update(runway_months=12)
    assert st(m, "r14") == "WARN"
    m.update(rule40=10, loss_shrinking_q=1)
    assert st(m, "r14") == "FAIL"


def test_balance_sheet_rules():
    m, _ = base_m()
    for de, s in ((0.2, "PASS"), (0.8, "WARN"), (1.5, "FAIL")):
        m["de"] = de
        assert st(m, "r17") == s
    assert st(m, "r17", sector="Financial Services") == "SKIP"
    for icr, s in ((8, "PASS"), (3, "WARN"), (1, "FAIL"), (float("inf"), "PASS")):
        m["icr"] = icr
        assert st(m, "r18") == s
    for g, s in ((1, "PASS"), (7, "WARN"), (12, "FAIL"), (None, "NA")):
        m["share_growth"] = g
        assert st(m, "r19") == s


def test_management_rules_india():
    m, _ = base_m()
    r = run(m)
    assert r["r20"]["status"] == "PASS" and "no pledge" in r["r20"]["reason"]
    assert r["r22"]["status"] == "PASS"                       # MF+FII rising
    m["pledged"] = True
    assert st(m, "r20") == "FAIL"
    m.update(pledged=False, promoter=30)
    assert st(m, "r20") == "WARN"
    m["promoter_change"] = -5
    assert st(m, "r21") == "FAIL"
    m["promoter_change"] = 0
    assert st(m, "r21") == "PASS"
    m.update(inst_rising_q=0, inst_trend=-2)
    assert st(m, "r22") == "FAIL"


def test_management_rules_us():
    m, _ = base_m()
    m.update(insider_pct=12, insider_net_value=-1e6, mcap=2e9, inst_rising_q=None)
    r = run(m, market="US")
    assert r["r20"]["status"] == "PASS"
    assert r["r21"]["status"] == "PASS" and "no heavy selling" in r["r21"]["reason"]
    assert r["r22"]["status"] == "NA"
    m["insider_net_value"] = -5e7                             # 2.5% of m-cap sold
    assert st(m, "r21", market="US") == "FAIL"
    m["insider_net_value"] = None
    assert st(m, "r21", market="US") == "NA"


def test_r23_red_flags():
    m, _ = base_m()
    assert st(m, "r23") == "PASS"
    assert st(m, "r23", checked=False) == "NA"
    assert st(m, "r23", flags=[{"text": "auditor resigned (2026-05-01)"}]) == "FAIL"


def test_valuation_rules():
    m, _ = base_m()
    m.update(pe=40, peg=1.2)
    assert st(m, "r24") == "PASS"
    m["peg"] = 2.0
    assert st(m, "r24") == "WARN"
    m["peg"] = 3.0
    assert st(m, "r24") == "FAIL"
    m.update(peg=None, pe=40, peg_growth=-5)
    assert st(m, "r24") == "FAIL"
    m.update(loss_making=True, ev_sales=3.0)
    assert st(m, "r25") == "PASS"
    m["ev_sales"] = 5.0
    assert st(m, "r25") == "WARN"
    m["ev_sales"] = 9.0
    assert st(m, "r25") == "FAIL"
    for p, s in ((50, "PASS"), (80, "WARN"), (95, "FAIL"), (None, "NA")):
        m["ps_pct_rank"] = p
        assert st(m, "r26") == s


def test_momentum_rules():
    m, _ = base_m()
    r = run(m)
    assert r["r27"]["status"] == "PASS"
    assert r["r28"]["status"] == "PASS"
    ctx = ctx_for()
    ctx["rs_rank"]["IN:GROWCO"] = {"r6": 80.0, "r12": 40.0}
    assert st(m, "r27", ctx=ctx) == "WARN"
    m["above_200dma"] = 75
    assert "overheated" in run(m)["r28"]["reason"] and st(m, "r28") == "FAIL"
    m["above_200dma"] = -5
    assert st(m, "r28") == "WARN"


# -- hard filters ------------------------------------------------------------------------------------------------------
def test_hard_filters():
    m, v = base_m()
    failed, unknown = rules.hard_filters(m, v, info(), CFG, AS_OF)
    assert failed == [] and unknown == []
    m2 = dict(m, de=2.5, share_growth=20, pledged=True, history_years=2.0)
    failed, _ = rules.hard_filters(m2, v, info(), CFG, AS_OF)
    assert len(failed) == 4
    assert rules.hard_filters(dict(m, de=2.5), v, info(sector="Financial Services"), CFG, AS_OF)[0] == []
    v2 = dict(v, events=[{"type": "going_concern", "date": "2026-06-01"},
                         {"type": "auditor_resignation", "date": "2026-03-01"}])
    failed, _ = rules.hard_filters(m, v2, info(), CFG, AS_OF)
    assert any("going-concern" in x for x in failed) and any("auditor resigned" in x for x in failed)
    old = dict(v, events=[{"type": "auditor_resignation", "date": "2024-01-01"}])
    assert rules.hard_filters(m, old, info(), CFG, AS_OF)[0] == []   # older than 12 months
    _, unknown = rules.hard_filters(dict(m, pledged=None), v, info(checked=False), CFG, AS_OF)
    assert "promoter pledge" in unknown and "going concern" in unknown


def test_red_flag_window_and_equity_raises():
    v = {"events": [{"type": "auditor_change", "date": "2026-02-01", "url": None},
                    {"type": "auditor_change", "date": "2024-01-01", "url": None},
                    {"type": "equity_raise", "date": "2026-03-01"}, {"type": "equity_raise", "date": "2026-09-01"}]}
    flags = rules.red_flags(v, AS_OF, CFG, True)
    assert {f["type"] for f in flags} == {"auditor_change", "equity_raises"}
    assert rules.red_flags(v, AS_OF, CFG, False) is None
    assert rules.red_flags({"events": []}, AS_OF, CFG, True) == []


def test_metrics_never_invent_numbers():
    m = metrics.compute({"periods": [], "balance": [], "holdings": []}, [], [], AS_OF)
    assert m["cagr3"] is None and m["ttm_yoy"] is None and m["mcap"] is None and m["pe"] is None
    r = rules.evaluate(m, info(), {}, CFG)
    # only config-based (r9 tailwind) and "checked, nothing found" (r23) can score without financial data
    assert all(x["status"] in ("NA", "SKIP") for x in r if x["id"] not in ("r9", "r23"))


def test_negative_ttm_revenue_gives_no_cagr():
    """negative ** (1/3) is a complex number: it crashed the whole night run (26-Dec-2026)"""
    write_prices("IN", "GROWCO")
    from growth import store
    f = company()
    f["periods"] = [p for p in f["periods"] if p["months"] == 3]     # no annuals -> the TTM fallback is used
    for p in f["periods"][-4:]:
        p["revenue"] = -p["revenue"]
    m = metrics.compute(pit.view(f, AS_OF), store.load_prices("IN", "GROWCO"), store.load_prices("IN", "^INDEX"), AS_OF)
    assert m["revenue_ttm"] < 0 and m["cagr3"] is None


def test_bad_company_is_skipped_unless_too_many(monkeypatch):
    from growth import pipeline, store
    syms = [f"CO{i:02d}" for i in range(40)]
    for s in syms:
        write_prices("IN", s)
        store.save_facts("IN", s, company(symbol=s))
    real = pipeline.metrics_for
    bad = {"CO03": "complex", "CO07": "raise"}

    def fake(mkt, facts, *a, **kw):
        v, m = real(mkt, facts, *a, **kw)
        kind = bad.get(facts["symbol"])
        if kind == "raise":
            raise ValueError("bad record")
        if kind == "complex":
            m["cagr3"] = (-8) ** (1 / 3)
        return v, m

    monkeypatch.setattr(pipeline, "metrics_for", fake)
    skipped = set()
    res = pipeline.analyze_all("IN", CFG, AS_OF, {}, None, syms, skipped)   # 2 of 40 = 5%: still passes
    assert skipped == {"CO03", "CO07"} and len(res) == 38
    bad["CO11"] = "raise"                                                   # 3 of 40 > 5%
    with pytest.raises(RuntimeError, match="3 of 40"):
        pipeline.analyze_all("IN", CFG, AS_OF, {}, None, syms)
