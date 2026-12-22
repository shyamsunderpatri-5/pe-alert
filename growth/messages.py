"""Telegram messages (HTML). All dynamic text is escaped; long messages are split under 4096 chars."""

from __future__ import annotations

import html
import math
from datetime import datetime

from ipo.messages import split  # same 4096-char splitter as the IPO alerts

from . import rules as rl

__all__ = ["split", "alert", "first_report", "full_report", "top_list", "accuracy", "failure", "backtest_line"]
CAT_ORDER = ["growth", "demand", "quality", "balance", "management", "valuation", "momentum"]
ICON = {rl.PASS: "✅", rl.WARN: "⚠️", rl.FAIL: "❌", rl.NA: "▫️", rl.SKIP: "➖"}


def e(x) -> str:
    return html.escape(str(x), quote=False)


def _f(v, d=0, suffix="") -> str:
    if v is None:
        return "N/A"
    if isinstance(v, float) and math.isinf(v):
        return "∞"
    return f"{v:.{d}f}{suffix}"


def _pct(v, sign=False) -> str:
    if v is None:
        return "N/A"
    return f"{v:+.0f}%" if sign else f"{v:.0f}%"


def mcap_txt(a: dict) -> str:
    mc = a["metrics"].get("mcap")
    if mc is None:
        return "N/A"
    if a["market"] == "IN":
        return f"₹{mc / 1e7:,.0f} Cr"
    return f"${mc / 1e9:,.1f} B" if mc >= 1e9 else f"${mc / 1e6:,.0f} M"


def _asof(a: dict) -> str:
    dd = a.get("data_date") or "N/A"
    px = a.get("price_date") or "N/A"
    return f"filings to {dd}, prices {px}"


def _rule(a: dict, rid: str) -> dict:
    return next((r for r in a["rules"] if r["id"] == rid), {"status": rl.NA, "reason": "N/A"})


def backtest_line(a: dict, bt: dict | None, cfg: dict) -> str:
    mkt = a["market"]
    note = " | US backtest: 1 yr only" if mkt == "US" else ""
    if not bt or not bt.get(mkt):
        return f"📊 Backtest: not run yet{note}"
    h = cfg["backtest"]["alert_horizon_in" if mkt == "IN" else "alert_horizon_us"]
    s = a["overall"] or 0
    for band in bt[mkt].get("bands", []):
        if band["lo"] <= s < band["hi"]:
            st = band.get(f"h{h}") or {}
            if st.get("n"):
                return (f"📊 Backtest: {st['beat_pct']:.0f}% of picks scoring {band['lo']}–{min(band['hi'], 100)} "
                        f"beat the index over {h} yr{'s' if h > 1 else ''} (n={st['n']}){note}")
            return f"📊 Backtest: no past picks in the {band['lo']}–{min(band['hi'], 100)} range yet{note}"
    return f"📊 Backtest: N/A{note}"


def _risks(a: dict) -> str:
    out = list(a.get("risks") or [])
    m = a["metrics"]
    if m.get("pe") and m["pe"] > 60:
        out.append(f"rich valuation (P/E {m['pe']:.0f})")
    if m.get("above_200dma") is not None and m["above_200dma"] > 40:
        out.append(f"extended {m['above_200dma']:.0f}% above 200-DMA")
    if m.get("de") is not None and not math.isinf(m["de"]) and m["de"] > 0.5:
        out.append(f"leverage D/E {m['de']:.1f}")
    if m.get("ocf") is not None and m["ocf"] <= 0:
        out.append("negative operating cash flow")
    for r in a["rules"]:
        if r["status"] == rl.WARN and len(out) < 5:
            out.append(r["reason"])
    na = [r["name"] for r in a["rules"] if r["status"] == rl.NA]
    if na:
        out.append(f"{len(na)} rule(s) had no data ({', '.join(na[:3])}{'…' if len(na) > 3 else ''})")
    if a.get("hard_unknown"):
        out.append("not verified: " + ", ".join(a["hard_unknown"]))
    return "; ".join(out[:6]) or "none specific beyond normal small/mid-cap risk"


def alert(a: dict, bt: dict | None, cfg: dict, now: datetime) -> str:
    m = a["metrics"]
    exch = a.get("exchange") or ("NSE" if a["market"] == "IN" else "US")
    listed = (a.get("listed") or "")[:4] or "N/A"
    trend = {"accelerating": "↑ accelerating", "steady": "→ steady", "slowing": "↓ slowing"}.get(m.get("trend"), "")
    cats = a["categories"]
    sc = ", ".join(f"{cfg['categories'][c]['label']} {_f(cats[c]['score'])}" for c in CAT_ORDER)
    lines = [
        f"🚀 <b>HIGH-GROWTH BUY CANDIDATE — {e(a.get('name') or a['symbol'])} ({e(exch)}: {e(a['symbol'])})</b>",
        f"Sector: {e(a.get('sector') or 'N/A')} | M-cap: {mcap_txt(a)} | Listed: {e(listed)}",
        f"📈 Revenue CAGR 3y {_pct(m.get('cagr3'))} | Last 4Q YoY {_pct(m.get('ttm_yoy'))} {trend}".rstrip(),
        f"🏭 Demand: {e(_rule(a, 'r8')['reason'])} | {e(_rule(a, 'r7')['reason'])}",
        f"💰 {e(_rule(a, 'r11')['reason'] if _rule(a, 'r11')['status'] not in (rl.SKIP, rl.NA) else 'Gross margin N/A')} | "
        f"{e(_rule(a, 'r13')['reason'] if _rule(a, 'r13')['status'] != rl.SKIP else _rule(a, 'r14')['reason'])} | "
        f"{e(_rule(a, 'r15')['reason'])}",
        f"🏦 D/E {_f(m.get('de'), 2)} | Dilution {_f(m.get('share_growth'), 1, '%/yr')} | {e(_rule(a, 'r20')['reason'])}",
        f"🧠 Smart money: {e(_rule(a, 'r22')['reason'])} | {e(_rule(a, 'r21')['reason'])}",
        f"💲 P/E {_f(m.get('pe'))} | PEG {_f(m.get('peg'), 1)} | {e(_rule(a, 'r28')['reason'])}",
        f"⭐ Score {_f(a['overall'])} ({sc})",
        e(backtest_line(a, bt, cfg)),
        f"⚠️ Risks: {e(_risks(a))}",
        f"Confidence: {a['confidence']} | Data as of {now:%d %b %Y %H:%M} IST ({e(_asof(a))})",
        f"<i>{e(cfg['disclaimer'])}</i>",
    ]
    return "\n".join(lines)


def _short(a: dict) -> str:
    m = a["metrics"]
    return (f"• <b>{e(a['symbol'])}</b> {e((a.get('name') or '')[:28])} — score {_f(a['overall'])} "
            f"(G {_f(a['categories']['growth']['score'])}) | CAGR {_pct(m.get('cagr3'))}, 4Q {_pct(m.get('ttm_yoy'))} | "
            f"{mcap_txt(a)} | {a['confidence']}")


def first_report(ins: list[dict], uss: list[dict], bt: dict | None, cfg: dict, now: datetime) -> str:
    lines = [f"🚀 <b>Growth scanner — first full scan</b> ({now:%d %b %Y %H:%M} IST)",
             "Companies that meet every alert condition (overall ≥ {o}, growth ≥ {g}, demand ≥ {d}, quality ≥ {q}, "
             "no hard-filter fails, zero red flags, confidence High/Medium):".format(
                 o=cfg["alert"]["overall_min"], g=cfg["alert"]["growth_min"], d=cfg["alert"]["demand_min"],
                 q=cfg["alert"]["quality_min"]), ""]
    for title, rows in (("🇮🇳 India (NSE)", ins), ("🇺🇸 US (NYSE/Nasdaq)", uss)):
        lines.append(f"<b>{title}</b> — {len(rows)} qualify" + (" (top 10)" if len(rows) > 10 else ""))
        lines += [_short(a) for a in rows[:10]] or ["• none qualify today"]
        if rows:
            lines.append(e(backtest_line(rows[0], bt, cfg)))
        lines.append("")
    lines += ["From now on: one message only when a company newly qualifies. /growth SYMBOL for the full report.",
              f"<i>{e(cfg['disclaimer'])}</i>"]
    return "\n".join(lines)


def full_report(a: dict, cfg: dict) -> str:
    m = a["metrics"]
    exch = a.get("exchange") or a["market"]
    lines = [f"🔎 <b>{e(a.get('name') or a['symbol'])} ({e(exch)}: {e(a['symbol'])})</b>",
             f"Sector: {e(a.get('sector') or 'N/A')} | M-cap: {mcap_txt(a)} | Listed: {e((a.get('listed') or 'N/A')[:10])}",
             f"Score {_f(a['overall'])} | Confidence {a['confidence']} ({a['data_share'] * 100:.0f}% of rules with data)",
             "✅ MEETS the alert condition" if a["qualified"] else "⛔ Does not meet the alert condition"]
    insufficient = [cfg["categories"][c]["label"] for c in cfg["alert"]["gate_categories"]
                    if not a["categories"][c]["sufficient"]]
    if insufficient:
        lines.append(f"⚠️ <b>Insufficient data</b>: {', '.join(insufficient)} (< {cfg['alert']['coverage_min'] * 100:.0f}% "
                     "of rules with real data) — cannot alert")
    if not a["qualified"]:
        lines.append("Why not: " + e("; ".join(a["not_qualified_because"][:6])))
    for c in CAT_ORDER:
        cat = a["categories"][c]
        lines.append(f"\n<b>{e(cfg['categories'][c]['label'])}</b> {_f(cat['score'])} "
                     f"(data {cat['n_data']}/{cat['n_applicable']})")
        for r in a["rules"]:
            if r["cat"] == c:
                lines.append(f"{ICON[r['status']]} {r['id'][1:]}. {e(r['name'])}: {e(r['reason'])}")
    lines.append("\n<b>Hard filters</b>: " + (e("; ".join(a["hard_failed"])) if a["hard_failed"] else "all passed") +
                 (f" | not verified: {e(', '.join(a['hard_unknown']))}" if a["hard_unknown"] else ""))
    dc = a.get("data_checks")
    if dc is not None:
        lines.append("\n<b>Data checks</b>: " + ("all passed" if not dc else
                     ("✅ confirmed by you (data_verified) — " if a.get("data_verified") else "")))
        for c in dc:
            lines.append(f"{'⛔' if c['severity'] == 'block' else '⚠️'} {e(c['check'])}: {e(c['detail'])}")
    st = a.get("step")
    if st:
        label = {"acquisition": "🔴 acquisition/merger found — inorganic, blocked",
                 "orders": "🟡 likely organic (order wins, no acquisition) — needs your OK",
                 "unclear": "❓ unclear — please check and confirm"}[st["status"]]
        if a.get("step_verified"):
            label = "✅ confirmed by you (step_verified)"
        lines.append(f"\n<b>Revenue jump check</b>: +{st['jump']:.0f}% in quarter to {e(st['quarter'])} — {label}")
        for ev in st["evidence"][:5]:
            link = f' <a href="{e(ev["url"])}">PDF</a>' if ev.get("url") else ""
            kind = {"acquisition": "acquisition", "internal_merger": "internal merger"}.get(ev["type"], "order")
            lines.append(f"• {e(ev['date'])} {kind}: {e(ev['text'][:140])}{link}")
        if len(st["evidence"]) > 5:
            lines.append(f"• … {len(st['evidence']) - 5} more")
        if st["status"] == "unclear" and st.get("n_internal"):
            lines.append("A merger of the company's own subsidiaries can move revenue into standalone figures once "
                         "effective (usually after NCLT approval). Check whether it applied in that quarter.")
        elif st["status"] == "unclear":
            lines.append("No acquisition or order-win announcement in the window (press releases without text are not "
                         "readable). Check the results PDF / investor presentation.")
    rf = a.get("red_flags")
    lines.append("<b>Red flags</b>: " + ("not checked" if rf is None else (e("; ".join(f["text"] for f in rf)) or "none")))
    lines.append(f"Data as of: {e(_asof(a))} | analysed {e(a['as_of'])}")
    lines.append(f"<i>{e(cfg['disclaimer'])}</i>")
    return "\n".join(lines)


def top_list(rows: list[dict], mkt: str | None, cfg: dict) -> str:
    title = {"IN": "India", "US": "US", None: "India + US"}[mkt]
    q = [a for a in rows if a["qualified"]]
    near = [a for a in rows if not a["qualified"] and a["overall"] is not None]
    lines = [f"🚀 <b>Growth scanner — {title}</b>", f"Meeting the alert condition: {len(q)}"]
    lines += [_short(a) for a in q[:15]] or ["• none"]
    lines.append("\nHighest scores that do not qualify (why):")
    for a in near[:10]:
        lines.append(f"• <b>{e(a['symbol'])}</b> {_f(a['overall'])} — {e((a['not_qualified_because'] or [''])[0])}")
    if not near:
        lines.append("• none: " + ("no company has a score yet" if rows else
                                   "no scan results stored yet (the nightly scan has not run: it pauses while the "
                                   "backtest fill is running)"))
    if rows:
        lines.append(f"\nAnalysed {len(rows)} companies | data as of {e(max(a['as_of'] for a in rows))}")
    lines.append(f"<i>{e(cfg['disclaimer'])}</i>")
    return "\n".join(lines)


def accuracy(summary: dict, cfg: dict) -> str:
    lines = ["📏 <b>Growth alerts — track record</b> (return vs index since the alert)"]
    if not summary.get("n"):
        lines.append("No alerts sent yet.")
    for h in cfg["tracker"]["horizons_months"]:
        s = summary.get(f"m{h}")
        if s and s["n"]:
            lines.append(f"{h} months: {s['beat']}/{s['n']} beat the index ({s['beat_pct']:.0f}%), "
                         f"avg excess {s['avg_excess']:+.1f}%, worst {s['worst']:+.1f}%")
        else:
            lines.append(f"{h} months: no alert old enough yet")
    for r in summary.get("rows", [])[:15]:
        lines.append(f"• {e(r['symbol'])} ({r['date']}): {r['ret']:+.1f}% vs index {r['idx']:+.1f}%"
                     if r.get("ret") is not None else f"• {e(r['symbol'])} ({r['date']}): price N/A")
    lines.append(f"<i>{e(cfg['disclaimer'])}</i>")
    return "\n".join(lines)


def failure(reason: str, now: datetime) -> str:
    return f"❌ <b>Growth job FAILED</b> ({now:%d %b %H:%M} IST)\n{e(reason[:600])}\nDetails: ~/data/logs/growth.log"
