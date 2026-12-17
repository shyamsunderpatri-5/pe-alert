"""Source parsers on saved pages (no network), RHP extractors, and the fetcher (cache, robots, failures)."""

import json
from datetime import date

import pytest
import requests
from ipo_factory import FIX, cfg, fixture, healthy

from ipo.fetch import Fetcher, FetchError
from ipo.sources import chittorgarh, investorgain, ipocentral, ipowatch, nse, rhp


# NSE ------------------------------------------------------------------------
def test_nse_issue_list():
    rows = nse.parse_issue_list(json.loads(fixture("nse_current.json")))
    lal = next(r for r in rows if r["symbol"] == "LALBABA")
    assert lal["name"] == "Lalbaba Engineering Limited"
    assert (lal["price_low"], lal["price_high"]) == (400, 422)
    assert lal["open_date"] == date(2026, 12, 10) and lal["close_date"] == date(2026, 12, 14)
    up = nse.parse_issue_list(json.loads(fixture("nse_upcoming.json")))
    assert {r["board"] for r in up} == {"sme", "mainboard"}


def test_nse_detail():
    d = nse.parse_detail(json.loads(fixture("nse_detail_lalbaba.json")))
    assert d["lot_size"] == 35
    assert d["brlms"] == ["IIFL Capital Services Limited", "Motilal Oswal Investment Advisors Limited",
                          "Nuvama Wealth Management Limited"]
    assert d["registrar"] == "MUFG Intime India Private Limited"
    assert d["rhp_url"].endswith("RHP_LALBABA.zip")
    assert d["fresh_cr"] == 680.0 and d["ofs_cr"] == 287.0


def test_nse_consolidated_category_subscription():
    c = nse.parse_category(json.loads(fixture("nse_category_lalbaba.json")))
    t = c["times"]
    assert t["qib"] == pytest.approx(141.11) and t["total"] == pytest.approx(62.71)
    assert t["bnii"] == pytest.approx(73.58) and t["snii"] == pytest.approx(54.07)
    assert t["retail"] == pytest.approx(16.04) and t["nii"] == pytest.approx(67.08)
    assert c["updated"] == "14-Dec-2026 17:42:00"


def test_nse_holidays_and_indices():
    h = nse.parse_holidays(json.loads(fixture("nse_holidays.json")))
    assert date(2026, 12, 25) in h
    ix = nse.parse_indices(json.loads(fixture("nse_indices.json")))
    assert set(ix) == {"nifty", "smallcap", "vix"}
    assert ix["vix"]["last"] == pytest.approx(14.97)


# chittorgarh -------------------------------------------------------------------
def test_chittorgarh_list():
    idx = chittorgarh.parse_list(fixture("cg_list.html"))
    assert idx["lalbaba engineering"] == {"slug": "lalbaba-engineering-ipo", "id": "2660", "name": "Lalbaba Engineering IPO"}


def test_chittorgarh_ipo_page():
    p = chittorgarh.parse_ipo_page(fixture("cg_ipo.html"))
    assert (p["issue_size_cr"], p["fresh_cr"], p["ofs_cr"]) == (967.0, 680.0, 287.0)
    assert p["shares_post"] == 118_498_284 and p["lot_size"] == 35
    assert p["quota_pct"]["retail"] == 35.0 and p["quota_pct"]["qib_ex_anchor"] == 20.0 and p["quota_pct"]["anchor"] == 30.0
    assert p["max_allottees"] == {"retail": 229_146, "bnii": 4_676, "snii": 2_338}
    assert p["min_app"] == {"retail": 35, "snii": 490, "bnii": 2380}
    assert p["fy_labels"] == ["FY24", "FY25", "FY26"]
    assert p["pat"] == [26.61, 42.44, 71.36] and p["revenue"] == [600.44, 773.45, 1097.95]
    assert p["revenue_is_total_income"] is True
    assert (p["roe"], p["roce"], p["debt_equity"]) == (27.93, 24.79, 1.44)
    assert (p["promoter_pre"], p["promoter_post"]) == (100.0, 80.66)
    assert p["objects"][0]["amount_cr"] == 265.03 and len(p["objects"]) >= 3
    assert p["anchor_cr"] == 290.10 and "Jan 14, 2027" in p["anchor_lockin_30"]
    assert p["rhp_url"].endswith("RHP_LALBABA.zip")


def test_chittorgarh_subscription_and_anchors():
    s = chittorgarh.parse_subscription_page(fixture("cg_sub.html"))
    assert s["subscription"]["qib"] == 148.87 and s["subscription"]["bnii"] == 77.63 and s["subscription"]["total"] == 66.16
    assert len(s["sub_daywise"]) == 3
    assert s["anchors"][0] == {"name": "SBI INFRASTRUCTURE FUND", "group": "SBI MUTUAL FUND", "amount_cr": 8.0}


def test_chittorgarh_peers():
    peers = chittorgarh.parse_peers(fixture("cg_rec.html"))
    assert peers[0]["name"] == "Titagarh Rail Systems Ltd." and peers[0]["pe"] == 82.29
    assert len(peers) == 7 and peers[-1]['name'] == 'Goodluck India Ltd.'


# GMP sources ---------------------------------------------------------------------
def test_investorgain_live_table():
    rows = investorgain.parse_live(fixture("ig_live.html"))
    lal = next(r for r in rows if r["name"] == "Lalbaba Engineering")
    assert lal["gmp"] == 88 and lal["gmp_pct"] == 20.85
    assert lal["listing_date"] == date(2026, 12, 17) and lal["allotment_date"] == date(2026, 12, 15)
    assert lal["path"] == "/gmp/lalbaba-engineering-ipo/1929/"


def test_investorgain_trend_and_year_inference():
    hist = investorgain.parse_ipo_trend(fixture("ig_ipo.html"), date(2026, 12, 14))
    assert hist[0] == ["2026-12-14", 90.0]
    assert ["2026-12-08", 50.5] in hist
    assert investorgain._infer_year("30-Dec", date(2027, 1, 2)) == date(2026, 12, 30)


def test_investorgain_tracker_for_backtest():
    rows = investorgain.parse_tracker(fixture("ig_tracker.html"))
    assert rows and all("listing_date" in r for r in rows)
    r = next(x for x in rows if x["listing_open"])
    assert r["issue_price"] > 0 and r["listing_open"] > 0
    assert all(x["symbol"] is None or "," not in x["symbol"] for x in rows)


def test_ipowatch_live():
    rows = ipowatch.parse_live(fixture("ipowatch.html"))
    assert rows["lalbaba engineering"]["gmp"] == 82
    assert rows["oravel stays oyo"]["gmp"] == 0.5


def test_ipocentral_gmp_table():
    p = ipocentral.parse_ipo(fixture("ipocentral_ipo.html"))
    assert p["gmp_history"][0] == ["2026-12-14", 88.0]
    assert p["revenue"] == [599.5, 771.61, 1093.72] and p["fy_labels"] == ["FY24", "FY25", "FY26"]


def test_ipocentral_disabled_makes_no_request():
    class NoFetch:
        def get(self, *a, **k):
            raise AssertionError("ipocentral fetched while disabled")
    c = {"sources": {"ipocentral": {"enabled": False, "home": "https://ipocentral.in/"}}}
    assert ipocentral.index(NoFetch(), c) == {}


def test_ipocentral_disabled_in_shipped_config():
    from ipo.config import load_config
    assert load_config()["sources"]["ipocentral"]["enabled"] is False


# RHP -----------------------------------------------------------------------------
def test_rhp_extractors_on_real_excerpt():
    t = fixture("rhp_excerpt.txt")
    ex = rhp.extract_all(t)
    assert ex["ocf"] == [6.21, 13.67, 52.74]                 # ₹ million -> crore, oldest first, stub dropped
    assert ex["pledged"] is False
    assert ex["litigation"]["against_company"] == {"criminal": 0, "tax": 7, "regulatory": 0, "sebi_disciplinary": 0}
    assert ex["litigation"]["against_promoters"]["regulatory"] == 0
    assert ex["rpt_pct"] == 22.55
    assert ex["top_customers"] == {"n": 10, "pct": 53.56}
    assert ex["receivable_days"] == [48.0, 63.0, 57.0]


def test_rhp_extractors_return_empty_when_missing():
    ex = rhp.extract_all("nothing useful here")
    assert ex == {"ocf": [], "pledged": None, "litigation": {}, "rpt_pct": None, "top_customers": {},
                  "receivable_days": [], "inventory": []}


def test_rhp_negative_numbers_in_brackets():
    assert rhp._nums("(48.53) 1,234.5 (2.1)") == [-48.53, 1234.5, -2.1]


# Fetcher -----------------------------------------------------------------------------
class _Resp:
    def __init__(self, status, body=b"ok"):
        self.status_code, self.content, self.text = status, body, body.decode()

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


def _fetcher(tmp_path, monkeypatch, responses, robots="User-agent: *\nDisallow: /private"):
    c = cfg()
    c["sources"]["min_interval_seconds"] = 0
    c["sources"]["backoff_seconds"] = 0
    f = Fetcher(c, tmp_path / "cache")
    calls = []

    def fake_get(url, timeout=None, headers=None):
        calls.append(url)
        if url.endswith("/robots.txt"):
            return _Resp(200, robots.encode())
        return responses.pop(0) if responses else _Resp(500)

    monkeypatch.setattr(f._session, "get", fake_get)
    return f, calls


def test_fetcher_caches(tmp_path, monkeypatch):
    f, calls = _fetcher(tmp_path, monkeypatch, [_Resp(200, b'{"a": 1}')])
    assert f.get("https://example.com/x", "test", "chittorgarh", as_json=True) == {"a": 1}
    assert f.get("https://example.com/x", "test", "chittorgarh", as_json=True) == {"a": 1}
    assert [c for c in calls if not c.endswith("robots.txt")] == ["https://example.com/x"]


def test_fetcher_respects_robots(tmp_path, monkeypatch):
    f, calls = _fetcher(tmp_path, monkeypatch, [_Resp(200)])
    with pytest.raises(FetchError):
        f.get("https://example.com/private/page", "test", "chittorgarh")
    assert "https://example.com/private/page" not in calls
    assert f.failures[0]["error"] == "disallowed by robots.txt"


def test_fetcher_does_not_retry_a_403(tmp_path, monkeypatch):
    f, calls = _fetcher(tmp_path, monkeypatch, [_Resp(403), _Resp(200)])
    with pytest.raises(FetchError):
        f.get("https://example.com/y", "test", "chittorgarh")
    assert len([c for c in calls if c.endswith("/y")]) == 1
    assert "403" in f.failures[0]["error"]


def test_fetcher_retries_then_logs_failure(tmp_path, monkeypatch):
    f, calls = _fetcher(tmp_path, monkeypatch, [_Resp(500), _Resp(500), _Resp(500)])
    with pytest.raises(FetchError):
        f.get("https://example.com/z", "test", "chittorgarh")
    assert len([c for c in calls if c.endswith("/z")]) == 3
    assert f.failures and f.failures[0]["source"] == "test"


def test_fixture_dir_exists():
    assert (FIX / "cg_ipo.html").is_file()


def test_nse_brlms_split_on_and():
    d = {"issueInfo": {"dataList": [{"title": "Book Running Lead Managers",
                                     "value": "ICICI Securities Limited, Avendus Capital Private Limited and IIFL Capital Services Limited"}]}}
    assert nse.parse_detail(d)["brlms"] == ["ICICI Securities Limited", "Avendus Capital Private Limited",
                                            "IIFL Capital Services Limited"]


def test_nse_recent_unlisted_from_past_issues():
    rows = [{"company": "Veritas Finance Limited", "symbol": "VERITASFIN", "ipoStartDate": "09-DEC-2026",
             "ipoEndDate": "11-DEC-2026", "listingDate": "-", "priceRange": "Rs.333 to Rs.351", "securityType": "Equity"},
            {"company": "Old Co", "symbol": "OLD", "ipoStartDate": "01-NOV-2026", "ipoEndDate": "03-NOV-2026",
             "listingDate": "-", "priceRange": "Rs.10", "securityType": "Equity"},
            {"company": "Listed Co", "symbol": "LST", "ipoStartDate": "08-DEC-2026", "ipoEndDate": "10-DEC-2026",
             "listingDate": "15-DEC-2026", "priceRange": "Rs.10", "securityType": "Equity"},
            {"company": "Some InvIT", "symbol": "INV", "ipoStartDate": "08-DEC-2026", "ipoEndDate": "10-DEC-2026",
             "listingDate": "-", "priceRange": "Rs.100", "securityType": "InvIT"}]
    out = nse.parse_recent_unlisted(rows, date(2026, 12, 14))
    assert [r["symbol"] for r in out] == ["VERITASFIN"]
    assert out[0]["price_high"] == 351 and out[0]["close_date"] == date(2026, 12, 11)


def test_issue_split_prefers_chittorgarh_table(monkeypatch):
    """NSE only has free text for the fresh/OFS split; chittorgarh's table wins, NSE is the fallback."""
    from ipo import collect
    from ipo.models import IPO

    c = cfg()
    ipo = IPO(name="Atomberg Technologies Limited", symbol="ATOMBERG", open_date=date(2026, 12, 11),
              close_date=date(2026, 12, 15))
    monkeypatch.setattr(nse, "detail", lambda *a, **k: {"lot_size": 118, "fresh_cr": 425.0, "ofs_cr": 4.0})
    monkeypatch.setattr(nse, "category", lambda *a, **k: {"times": {}, "updated": None})
    monkeypatch.setattr(chittorgarh, "ipo_page", lambda *a: {"fresh_cr": 425.0, "ofs_cr": 905.0, "lot_size": 999})
    monkeypatch.setattr(chittorgarh, "subscription_page", lambda *a: {})
    monkeypatch.setattr(chittorgarh, "peers", lambda *a: [])
    idx = {"atomberg technologies": {"slug": "atomberg-technologies-ipo", "id": "1"}}
    collect.enrich(ipo, None, c, date(2026, 12, 14), idx, {}, with_rhp=False)
    assert (ipo.fresh_cr, ipo.ofs_cr, ipo.lot_size) == (425.0, 905.0, 118)
    ipo2 = IPO(name="No Cg Limited", symbol="NOCG", open_date=date(2026, 12, 11), close_date=date(2026, 12, 15))
    collect.enrich(ipo2, None, c, date(2026, 12, 14), {}, {}, with_rhp=False)
    assert (ipo2.fresh_cr, ipo2.ofs_cr) == (425.0, 4.0) and "fundamentals" in ipo2.missing


def test_chittorgarh_basis_of_allotment_total_applications():
    assert chittorgarh.parse_boa(fixture("cg_boa.html")) == {"total": 189093}
    assert chittorgarh.parse_boa("<html></html>") == {}


def test_chittorgarh_ids_are_remembered_after_close(monkeypatch):
    c = cfg()
    pages = iter([fixture("cg_list.html"), "<html></html>"])
    monkeypatch.setattr(Fetcher, "get", lambda self, *a, **k: next(pages))
    f = Fetcher.__new__(Fetcher)
    assert "lalbaba engineering" in chittorgarh.ipo_index(f, c, False)
    # next day the list page no longer shows it, but the id is still known
    assert chittorgarh.ipo_index(f, c, False)["lalbaba engineering"]["id"] == "2660"


def test_fetcher_time_limit_uses_stale_cache_and_never_downloads(tmp_path, monkeypatch):
    import os
    import time

    f, calls = _fetcher(tmp_path, monkeypatch, [_Resp(200, b"old"), _Resp(200, b"new")])
    assert f.get("https://example.com/a", "test", "chittorgarh") == "old"
    old = time.time() - 10**6
    os.utime(f._cache_file("https://example.com/a"), (old, old))     # cache now expired
    f.deadline = time.monotonic() - 1                                # time is up
    assert f.get("https://example.com/a", "test", "chittorgarh") == "old"
    with pytest.raises(FetchError, match="time limit"):
        f.get("https://example.com/b", "test", "chittorgarh")
    assert not any(c.endswith(("/b",)) for c in calls) and calls.count("https://example.com/a") == 1


def test_fetcher_stale_ok_keys_skip_refetch(tmp_path, monkeypatch):
    import os
    import time

    f, calls = _fetcher(tmp_path, monkeypatch, [_Resp(200, b"page"), _Resp(200, b"fresh")])
    f.get("https://example.com/p", "test", "chittorgarh_static")
    old = time.time() - 10**6
    os.utime(f._cache_file("https://example.com/p"), (old, old))
    f.stale_ok = {"chittorgarh_static"}
    assert f.get("https://example.com/p", "test", "chittorgarh_static") == "page"
    assert calls.count("https://example.com/p") == 1


def test_rhp_parsed_only_when_allowed_then_reused(monkeypatch):
    from ipo import collect
    from ipo.sources import rhp as rhp_src

    c = cfg()
    parsed = []
    monkeypatch.setattr(rhp_src, "rhp_text", lambda *a: parsed.append(1) or fixture("rhp_excerpt.txt"))
    ipo = healthy(rhp_url="https://example.com/x.zip")
    collect._rhp(ipo, None, c, with_rhp=False)              # daytime: never parses
    assert parsed == [] and "rhp" in ipo.missing
    collect._rhp(ipo2 := healthy(rhp_url="https://example.com/x.zip"), None, c, with_rhp=True)   # night
    assert parsed == [1] and ipo2.sources.get("rhp") == "NSE RHP"
    collect._rhp(ipo3 := healthy(rhp_url="https://example.com/x.zip"), None, c, with_rhp=False)  # next day: saved copy
    assert parsed == [1] and ipo3.sources.get("rhp") == "NSE RHP" and "rhp" not in ipo3.missing
