"""Message builder, /growth commands, Telegram limits, and secret safety of the fetch layer."""

import json
from datetime import datetime

import pytest

from growth import commands, fetch, messages, pipeline, scoring, store
from growth.config import IST, data_path, load_config
from growth_factory import AS_OF, company, ctx_for, write_prices

CFG = load_config(with_approved=False)
NOW = datetime(2026, 12, 15, 6, 30, tzinfo=IST)


def strong_analysis(market="IN", name="Growco <Tech> & Co", symbol="GROWCO"):
    write_prices(market, symbol)
    f = company(market=market, symbol=symbol)
    f["name"] = name
    store.save_facts(market, symbol, f)
    rev = sum(p["revenue"] for p in f["periods"] if p["months"] == 3)
    manual = {f"{market}:{symbol}": {"order_book": {"value": rev, "inflow_growth": 30, "as_of": "2026-11-01"}}}
    v, m = pipeline.metrics_for(market, f, AS_OF, manual, CFG)
    info = pipeline.company_info(market, f, CFG)
    info["events_checked"] = True
    a = scoring.analyze(v, [], [], info, ctx_for(), CFG, AS_OF, m=m)
    a["in_universe"] = True
    return a


def test_alert_format_and_limits():
    a = strong_analysis()
    t = messages.alert(a, None, CFG, NOW)
    lines = t.split("\n")
    assert lines[0].startswith("🚀 <b>HIGH-GROWTH BUY CANDIDATE — Growco &lt;Tech&gt; &amp; Co (NSE: GROWCO)")
    for prefix in ("Sector:", "📈 Revenue CAGR 3y", "🏭 Demand:", "💰", "🏦 D/E", "🧠 Smart money:", "💲 P/E",
                   "⭐ Score", "📊 Backtest:", "⚠️ Risks:", "Confidence:"):
        assert any(l.startswith(prefix) for l in lines), prefix
    assert "M-cap: ₹" in t and "Data as of 15 Dec 2026 06:30" in t
    assert lines[-1] == "<i>Not investment advice. Screening result, can be wrong. Do your own research.</i>"
    assert all(len(p) <= 4096 for p in messages.split(t))


def test_us_alert_says_backtest_1yr_only_and_band_hit_rate():
    a = strong_analysis(market="US", name="Usco Inc")
    a["exchange"] = "NASDAQ"
    assert "US backtest: 1 yr only" in messages.alert(a, None, CFG, NOW)
    bt = {"US": {"bands": [{"lo": 0, "hi": 101, "h1": {"n": 48, "beat_pct": 71.0}}]}}
    t = messages.alert(a, bt, CFG, NOW)
    assert "71% of picks scoring" in t and "(n=48)" in t and "over 1 yr" in t and "US backtest: 1 yr only" in t
    assert "$" in t.split("M-cap: ")[1][:3]


def test_first_report_and_full_report():
    a = strong_analysis()
    t = messages.first_report([a] * 12, [], None, CFG, NOW)
    assert "12 qualify (top 10)" in t and t.count("• <b>GROWCO") == 10 and "none qualify today" in t
    assert all(len(p) <= 4096 for p in messages.split(t))
    a2 = dict(a, categories={**a["categories"], "demand": {**a["categories"]["demand"], "sufficient": False}})
    r = messages.full_report(a2, CFG)
    assert "Insufficient data" in r and "Demand" in r
    assert r.count("\n✅") + r.count("\n⚠️") + r.count("\n❌") + r.count("\n▫️") + r.count("\n➖") >= 28
    assert all(len(p) <= 4096 for p in messages.split(r))


def test_failure_message_has_no_secret_and_is_short():
    t = messages.failure("x" * 5000, NOW)
    assert "Growth job FAILED" in t and len(t) < 900


def test_growth_commands():
    a = strong_analysis()
    store.save_result("IN", "GROWCO", a)
    assert "/growth top" in commands.handle("/growth", AS_OF)[0]
    top = "\n".join(commands.handle("/growth top in", AS_OF))
    assert "GROWCO" in top
    rep = "\n".join(commands.handle("/growth growco", AS_OF))
    assert "Revenue CAGR 3 yr" in rep and "Hard filters" in rep
    assert "No analysis" in commands.handle("/growth NOPE", AS_OF)[0]
    assert "Nothing to approve" in commands.handle("/growth approve", AS_OF)[0]
    assert "track record" in commands.handle("/growth accuracy", AS_OF)[0]


def test_bot_routes_growth(monkeypatch):
    import bot_commands as bc
    import gold_alert as ga
    sent = []
    monkeypatch.setattr(ga, "send_telegram", lambda text, *a, **k: sent.append(text) or True)
    bc._handle_message({"text": "/growth help", "date": 1797000000})
    assert sent and "/growth top" in sent[0]


# -- secrets never appear in URLs, logs or failure records -----------------------------------------------------------
class _Resp:
    def __init__(self, status=200, body=b"{}", headers=None):
        self.status_code, self._b, self.headers = status, body, headers or {}

    def iter_content(self, n):
        yield self._b

    def raise_for_status(self):
        if self.status_code >= 400:
            raise __import__("requests").HTTPError(str(self.status_code))

    def close(self):
        pass

    @property
    def text(self):
        return ""


def test_massive_key_only_in_header_and_429_backoff(monkeypatch, caplog):
    key = "TESTKEY_should_never_leak_123"
    monkeypatch.setenv("MASSIVE_API_KEY", key)
    cfg = load_config(with_approved=False)
    cfg["sources"]["rate_limit_backoff_seconds"] = [0]
    f = fetch.GrowthFetcher(cfg, data_path("cache", "x").parent)
    f._robots["https://api.massive.com"] = None
    calls = []
    seq = [_Resp(429, headers={"Retry-After": "0"}), _Resp(500), _Resp(500), _Resp(500)]

    def fake_get(url, timeout=None, headers=None, stream=None):
        calls.append((url, dict(headers or {})))
        return seq.pop(0)
    monkeypatch.setattr(f._session, "get", fake_get)
    monkeypatch.setattr(fetch.time, "sleep", lambda s: None)
    with pytest.raises(fetch.FetchError):
        f.get_bytes(cfg["sources"]["massive"]["grouped"].format(day="2026-12-11"), "massive", "massive")
    assert calls and all(key not in u for u, _h in calls)
    assert all(h.get("Authorization") == f"Bearer {key}" for _u, h in calls)
    blob = caplog.text + json.dumps(f.failures) + data_path("fetch_failures.jsonl").read_text(encoding="utf-8") + \
        data_path("rate_limits.jsonl").read_text(encoding="utf-8")
    assert key not in blob
    assert json.loads(data_path("rate_limits.jsonl").read_text(encoding="utf-8").splitlines()[0])["host"] == "api.massive.com"


def test_sec_requires_user_agent_and_never_uses_browser_ua(monkeypatch):
    cfg = load_config(with_approved=False)
    f = fetch.GrowthFetcher(cfg, data_path("cache", "x").parent)
    with pytest.raises(fetch.FetchError, match="SEC_USER_AGENT"):
        f.get("https://data.sec.gov/submissions/CIK0000000001.json", "sec", "sec_meta")
    monkeypatch.setenv("SEC_USER_AGENT", "Test App test@example.com")
    seen = []
    f._robots["https://data.sec.gov"] = None
    monkeypatch.setattr(f._session, "get", lambda url, timeout=None, headers=None, stream=None:
                        seen.append(headers) or _Resp(200, b'{"ok": 1}'))
    assert f.get("https://data.sec.gov/submissions/CIK0000000001.json", "sec", "sec_meta", as_json=True) == {"ok": 1}
    assert seen[0]["User-Agent"] == "Test App test@example.com"


def test_massive_403_on_latest_day_is_skipped_not_fatal(monkeypatch):
    from datetime import date

    cfg = load_config(with_approved=False)
    cfg["limits"]["price_backfill_days_us"] = 6
    today = date(2026, 12, 15)                      # Tuesday IST
    asked = []

    def fake_fetch(f, cfg_, d, keep):
        asked.append(d)
        if d == date(2026, 12, 14):
            raise fetch.FetchError("massive: HTTP 403 (not authorized for this request)")
        return {"AAA": (10.0, 1e6), "SPY": (600.0, 1e9)}
    monkeypatch.setattr(pipeline.massive, "fetch_day", fake_fetch)
    r = pipeline.update_prices_us(None, cfg, today, {"AAA"}, pipeline.Budget(3600, 10_000))
    assert date(2026, 12, 11) in asked and r["days_added"] >= 3   # kept going past the 403 day
    assert "2026-12-14" not in store.done_days("US")              # retried on the next run


def test_massive_403_does_not_block_host(monkeypatch):
    monkeypatch.setenv("MASSIVE_API_KEY", "k")
    cfg = load_config(with_approved=False)
    f = fetch.GrowthFetcher(cfg, data_path("cache", "x").parent)
    f._robots["https://api.massive.com"] = None
    monkeypatch.setattr(f._session, "get", lambda url, timeout=None, headers=None, stream=None: _Resp(403))
    monkeypatch.setattr(fetch.time, "sleep", lambda s: None)
    with pytest.raises(fetch.FetchError):
        f.get_bytes("https://api.massive.com/v2/x", "massive", "massive")
    assert "api.massive.com" not in f.blocked_hosts


def test_top_list_says_why_the_near_list_is_empty():
    assert "no scan results stored yet" in messages.top_list([], None, CFG)
    row = {"symbol": "X", "qualified": False, "overall": None, "not_qualified_because": [], "as_of": "2026-12-01"}
    assert "no company has a score yet" in messages.top_list([row], "IN", CFG)
