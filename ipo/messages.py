"""Telegram messages (HTML parse mode). All dynamic text is escaped; long messages are split under 4096 chars."""

from __future__ import annotations

import html
from datetime import date

DISCLAIMER = "<i>Not investment advice. Based on historical patterns; can be wrong.</i>"
TG_LIMIT = 4096
ICON = {"STRONG APPLY": "🟢 STRONG APPLY", "APPLY": "🟢 APPLY", "APPLY (QIB-only)": "🟢 APPLY (QIB-only)",
        "APPLY SMALL": "🟡 APPLY SMALL", "AVOID": "🔴 AVOID",
        "NEUTRAL": "⚪ NEUTRAL (skip unless you want a small lottery ticket)", "PENDING": "⏳ VERDICT PENDING"}
TREND_ARROW = {"rising": "↑ rising", "stable": "→ stable", "falling": "↓ falling", "falling sharply": "⇊ falling sharply",
               "falling from peak": "↘ falling from peak"}
REGISTRARS = {
    "mufg": "https://in.mpms.mufg.com/Initial_Offer/public-issues.html",
    "link intime": "https://in.mpms.mufg.com/Initial_Offer/public-issues.html",
    "kfin": "https://ipostatus.kfintech.com/",
    "bigshare": "https://ipo.bigshareonline.com/IPO_Status.html",
    "skyline": "https://www.skylinerta.com/ipo.php",
    "cameo": "https://ipostatus1.cameoindia.com/",
    "purva": "https://www.purvashare.com/investor-service/ipo-query",
    "maashitla": "https://maashitla.com/allotment-status/public-issues",
}
FAMILY_TIP = ("💡 Each family member's PAN (own demat + bank account) is a separate lottery ticket. "
              "More lots from one retail PAN does NOT improve the odds.")


def e(x) -> str:
    return html.escape(str(x), quote=False)


def inr(x, decimals: int = 0) -> str:
    """Indian digit grouping: 123456 -> ₹1,23,456."""
    if x is None:
        return "N/A"
    neg = x < 0
    x = abs(x)
    whole = int(round(x, decimals)) if decimals == 0 else int(x)
    s = str(whole)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts) + "," + tail
    if decimals:
        s += f"{x - int(x):.{decimals}f}"[1:]
    return ("−₹" if neg else "₹") + s


def rs(x: float, fine: bool) -> str:
    """Price: paise when the range is narrow (so ₹152.2–₹152.5 doesn't print as ₹152–₹152)."""
    return f"₹{x:,.2f}" if fine else f"₹{x:,.0f}"


def xs(v) -> str:
    if v is None:
        return "N/A"
    return f"{v:.0f}x" if v >= 10 else f"{v:.2f}x" if v < 1 else f"{v:.1f}x"


def pct(v, sign=False) -> str:
    return "N/A" if v is None else (f"{v:+.1f}%" if sign else f"{v:.1f}%")


def _d(iso: str | None) -> str:
    return date.fromisoformat(iso).strftime("%a %d %b") if iso else "N/A"


def split(text: str, limit: int = TG_LIMIT - 96) -> list[str]:
    if len(text) <= limit:
        return [text]
    out, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:  # a single huge line: hard-cut
            out.append(cur) if cur else None
            cur = ""
            out.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) + 1 > limit:
            out.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        out.append(cur)
    n = len(out)
    return [f"{p}\n<i>({i}/{n})</i>" for i, p in enumerate(out, 1)] if n > 1 else out


# ---------------------------------------------------------------------------
def _head(a: dict) -> tuple[dict, str]:
    ipo = a["ipo"]
    board = "SME" if ipo["board"] == "sme" else "Mainboard"
    return ipo, f"{e(ipo['name'])} ({board})"


def _price_line(a: dict, closes=True) -> str:
    ipo = a["ipo"]
    band = (f"₹{ipo['price_low']:g}–{ipo['price_high']:g}" if ipo.get("price_low") and ipo["price_low"] != ipo["price_high"]
            else f"₹{ipo['price_high']:g}" if ipo.get("price_high") else "N/A")
    lot = f"{ipo['lot_size']} shares = {inr(a['lot_value'])}" if ipo.get("lot_size") and a.get("lot_value") else "N/A"
    tail = f" | Closes: {_d(ipo.get('close_date'))} 5 PM" if closes else ""
    return f"Price: {band} | Lot: {lot}{tail}"


def _sub_line(a: dict) -> str:
    s = a["ipo"]["subscription"]
    if not s:
        return "📊 Subscription: N/A"
    nii = f"NII {xs(s.get('nii'))}" + (f" (bHNI {xs(s.get('bnii'))}, sHNI {xs(s.get('snii'))})" if s.get("bnii") is not None else "")
    src = a["ipo"].get("sub_source") or ""
    note = f" <i>[{e(src)}]</i>" if src and src != "NSE" else ""
    return f"📊 Subscription: QIB {xs(s.get('qib'))} | {nii} | Retail {xs(s.get('retail'))} | Total {xs(s.get('total'))}{note}"


def _short_time(t) -> str:
    """'14-Dec 18:37' / '2026-12-14T18:37:00+05:30' / '14 Dec 2026' -> compact display."""
    if not t:
        return "time N/A"
    t = str(t)
    if "T" in t and t[:4].isdigit():
        return f"{date.fromisoformat(t[:10]).strftime('%d %b')} {t[11:16]}"
    return t


def _gmp_line(a: dict) -> str:
    p = a["prediction"]
    method = p.get("gmp_source")
    if not method:
        return "💹 GMP: N/A (all GMP sources failed — send /ipo gmp &lt;name&gt; &lt;value&gt; to enter it)"
    g = p.get("gmp") or {}
    tr = a.get("gmp_trend")
    arrow = f" {TREND_ARROW[tr['dir']]}" if tr else ""
    if tr and tr["dir"] == "falling from peak":
        arrow = f" ↘ falling from peak ₹{tr['peak']:g}"
    hc = f" | After haircut: ~{p['gmp_after_haircut_pct']:.0f}%" if p.get("gmp_after_haircut_pct") is not None else ""
    if method == "manual":
        head = f"💹 GMP: ₹{g['value']:g} ({pct(g.get('pct'))}) <b>(manual, {e(_short_time(g.get('updated')))})</b>"
        return head + arrow + hc
    srcs = g.get("sources") or {}
    used = "" if len(srcs) < 2 else f" — {e(method)}"

    def one(k, v):
        when = _short_time(v.get("updated")) + ("" if v.get("timed") else ", time unknown")
        return f"{e(k)} ₹{v['value']:g} @ {e(when)}" + ("" if v.get("used", True) else " (not used)")
    each = " / ".join(one(k, v) for k, v in srcs.items())
    return f"💹 GMP used: ₹{g['value']:g} ({pct(g.get('pct'))}){used}{arrow}{hc}\n   [{each}]"


def _asof(a: dict) -> str:
    ts = a.get("ts")
    when = f"{date.fromisoformat(ts[:10]).strftime('%d %b')} {ts[11:16]} IST" if ts else a.get("date", "N/A")
    sub = a.get("sub_note") or a["ipo"].get("sub_updated")
    src = a["ipo"].get("sub_source")
    subs = f" · subscription {e(sub)}" if sub else (f" · subscription via {e(src)}" if src else "")
    return f"🕒 Data as of {when}{subs}"


def _expect_lines(a: dict) -> list[str]:
    p = a["prediction"]
    lines = []
    if p.get("base") is not None:
        fine = p["high"] - p["low"] < 10
        lines.append(f"🎯 Expected listing: {rs(p['low'], fine)} – {rs(p['high'], fine)} (base {rs(p['base'], fine)})")
    else:
        lines.append("🎯 Expected listing: N/A (no GMP)")
    if p.get("p_above") is not None:
        lines.append(f"✅ P(list above issue): {p['p_above']:.0f}% (backtest bucket {e(p['p_bucket'])})")
    else:
        lines.append(f"✅ P(list above issue): N/A — {e(p['p_bucket'])}")
    return lines


def _allot_lines(a: dict) -> list[str]:
    ch = a.get("allotment") or {}
    lines = []
    r = ch.get("retail")
    if r:
        rough = ""
        if r.get("basis") == "total_apps" and r["p"] < 1:
            rough = " (at least — total applications used as the upper bound on retail ones)"
        elif r["rough"] and r["p"] < 1:
            rough = " (rough, usually conservative: 1 ÷ retail subscription)"
        odds = "certain if the issue stays undersubscribed" if r["p"] >= 1 else f"1 in {r['one_in']:g}"
        lines.append(f"🎟 1-lot allotment chance: ~{r['p'] * 100:.1f}% ({odds}){rough}")
    else:
        lines.append("🎟 1-lot allotment chance: N/A")
    extra = []
    for k, lab in (("snii", "sHNI"), ("bnii", "bHNI")):
        v = ch.get(k)
        if v:
            extra.append(f"{lab} ~{v['p'] * 100:.1f}%" + ("" if v["p"] >= 1 else f" (1 in {v['one_in']:g})")
                         + (" rough" if v["rough"] else ""))
    if extra:
        extra[-1] += " — rough, usually conservative"
    if extra:
        lines.append("   " + " | ".join(extra).replace(" rough — rough", " — rough"))
    return lines


def _profit_line(a: dict) -> str:
    p = a["prediction"]
    if p.get("profit_low") is None:
        return "💰 Expected profit/lot if allotted: N/A"
    ev = a.get("ev_per_application")
    evs = f" | EV per application: {inr(ev)}" if ev is not None else ""
    return f"💰 Expected profit/lot if allotted: {inr(p['profit_low'])} – {inr(p['profit_high'])}{evs}"


def _long_term_line(a: dict) -> str:
    ipo, v = a["ipo"], a["valuation"]
    bits = []
    if v.get("pe"):
        bits.append(f"P/E {v['pe']:.0f}" + (f" vs peer {v['peer_pe_median']:.0f}" if v.get("peer_pe_median") else ""))
    if ipo.get("roe") is not None:
        bits.append(f"ROE {ipo['roe']:.0f}%")
    tot = (ipo.get("fresh_cr") or 0) + (ipo.get("ofs_cr") or 0)
    if tot and ipo.get("ofs_cr") is not None:
        bits.append(f"OFS {ipo['ofs_cr'] / tot * 100:.0f}%")
    q = a.get("quality_score")
    qs = f" — quality {q:.0f}/100" if q is not None else ""
    cap = f" — capped: {e(a['long_term_cap'])}" if a.get("long_term_cap") else ""
    return f"🏢 Long-term: {a['long_term']}{qs}" + (f" ({e(', '.join(bits))})" if bits else "") + cap


def _flags_line(a: dict) -> str:
    """Red flags = only the rules marked red_flag (they force AVOID); other failed rules are weak points."""
    red, weak = a.get("red_flags") or [], a.get("other_fails") or []
    out = ["⚠️ Red flags: None" if not red else "🚩 Red flags:\n" + "\n".join(f"  • {e(f)}" for f in red[:6])]
    if weak:
        out.append("⚠️ Weak points:\n" + "\n".join(f"  • {e(f)}" for f in weak[:6]))
    return "\n".join(out)


def _conf_line(a: dict) -> str:
    why = a.get("confidence_why") or []
    return f"Confidence: {a['confidence']}" + (f" <i>({e('; '.join(why[:4]))})</i>" if why else "")


def _scores_line(a: dict) -> str:
    ls, qs = a.get("listing_score"), a.get("quality_score")
    return (f"Scores: listing {ls:.0f}/100" if ls is not None else "Scores: listing N/A") + \
        (f" | quality {qs:.0f}/100" if qs is not None else " | quality N/A")


# After bidding closes nobody can apply any more: say how listing looks, not what to do.
OUTLOOK = {"STRONG APPLY": "🟢 strong", "APPLY": "🟢 good", "APPLY (QIB-only)": "🟢 good (QIB-only)",
           "APPLY SMALL": "🟡 moderate", "NEUTRAL": "⚪ weak", "AVOID": "🔴 weak",
           "PENDING": "N/A"}


def closed(a: dict) -> bool:
    return a["stage"] in ("closed", "listed")


def outlook(a: dict) -> str:
    return f"Listing outlook: {OUTLOOK[a['verdict']]}"


def verdict_label(a: dict, short: bool = False) -> str:
    if closed(a):
        return outlook(a)
    label = ICON[a["verdict"]]
    return label.split(" (skip")[0] if short else label


# ---------------------------------------------------------------------------
def final_verdict(a: dict, title: str = "") -> str:
    _, name = _head(a)
    # QIB-only: there is no GMP, so no GMP / expected-price / profit lines - the note says what it rests on
    qib_only = a["verdict"] == "APPLY (QIB-only)"
    demand = [QIB_ONLY_NOTE] if qib_only else [_gmp_line(a), *_expect_lines(a)]
    lines = [f"<b>{verdict_label(a)} — {name}</b>" + (f"\n<i>{e(title)}</i>" if title else ""),
             _price_line(a), _sub_line(a), *demand, *_allot_lines(a), "" if qib_only else _profit_line(a),
             _long_term_line(a), _flags_line(a), _scores_line(a) + f" | why: {e(a['verdict_why'])}", _conf_line(a),
             *_backtest_lines(a), FAMILY_TIP, _asof(a), DISCLAIMER]
    return "\n".join(x for x in lines if x)


QIB_ONLY_NOTE = ("⚠️ <b>No GMP available (SEBI advisory) — based on QIB demand only.</b> Backtest: 94% listed above "
                 "issue (n=139), median +26.9%, worst −10.1%; no AVOID filter applied in backtest.")
APPLY_NOTE = "ℹ️ <b>Lower expected gain than STRONG APPLY</b>: demand and GMP are good, not exceptional."


def _backtest_lines(a: dict) -> list[str]:
    """Backtest of this verdict bucket with a 95% confidence interval (Wilson) for the share listing above issue."""
    v = a.get("verdict")
    out = [APPLY_NOTE] if v == "APPLY" else []
    if v not in ("STRONG APPLY", "APPLY"):
        return out
    b = a.get("verdict_backtest")
    if not b or not b.get("n"):
        return out + ["📊 Backtest for this verdict: not available yet."]
    line = (f"📊 Backtest ({b['years']}, n={b['n']}): {b['above_pct']:.0f}% listed above issue "
            f"(95% CI {b['ci_low']:.0f}–{b['ci_high']:.0f}%) · avg {b['avg']:+.1f}% · median {b['median']:+.1f}% · "
            f"worst {b['worst']:+.1f}%")
    if b["n"] < 30:
        line += " — small sample, treat with care"
    out.append(e(line))
    if b.get("late_share", 0) >= 0.5:
        out.append("<i>Most past IPOs here use GMP or QIB from after 2:30 PM, so this backtest is likely optimistic.</i>")
    return out


def last_call(a: dict) -> str:
    return final_verdict(a, "⏰ LAST CALL — bidding closes 5 PM (UPI mandate cut-off 5 PM). Latest numbers:")


def new_ipo(a: dict) -> str:
    ipo, name = _head(a)
    v = a["valuation"]
    fin = []
    if ipo.get("revenue"):
        from .rules import cagr
        g = cagr(ipo["revenue"])
        fin.append(f"Revenue {' → '.join(f'{x:,.0f}' for x in ipo['revenue'] if x is not None)} Cr"
                   + (f" (CAGR {g:.0f}%)" if g is not None else ""))
    if ipo.get("pat"):
        fin.append(f"PAT {' → '.join(f'{x:,.1f}' for x in ipo['pat'] if x is not None)} Cr")
    kp = []
    for k, lab in (("roe", "ROE"), ("roce", "ROCE")):
        if ipo.get(k) is not None:
            kp.append(f"{lab} {ipo[k]:.1f}%")
    if ipo.get("debt_equity") is not None:
        kp.append(f"D/E {ipo['debt_equity']:.2f}")
    if kp:
        fin.append(", ".join(kp))
    size = f"₹{ipo['issue_size_cr']:,.0f} Cr" if ipo.get("issue_size_cr") else "N/A"
    split_ = (f" (fresh ₹{ipo['fresh_cr'] or 0:,.0f} Cr + OFS ₹{ipo['ofs_cr'] or 0:,.0f} Cr)"
              if ipo.get("fresh_cr") is not None or ipo.get("ofs_cr") is not None else "")
    val = []
    if v.get("pe"):
        val.append(f"P/E {v['pe']:.1f}" + (f" vs peer median {v['peer_pe_median']:.1f} ({v['peer_n']} peers)" if v.get("peer_pe_median") else " (no listed peers)"))
    if v.get("ev_ebitda"):
        val.append(f"EV/EBITDA {v['ev_ebitda']:.1f}")
    if v.get("mcap_cr"):
        val.append(f"M-cap ₹{v['mcap_cr']:,.0f} Cr")
    lines = [f"<b>🆕 New IPO — {name}</b>",
             f"Opens {_d(ipo.get('open_date'))} → closes {_d(ipo.get('close_date'))} 5 PM | Listing {_d(ipo.get('listing_date'))}",
             _price_line(a, closes=False), f"Issue: {size}{split_}",
             f"Lead managers: {e(', '.join(ipo.get('brlms') or []) or 'N/A')}",
             "📈 " + e(" | ".join(fin) if fin else "Financials: N/A"),
             "💲 " + e(" | ".join(val) if val else "Valuation: N/A")]
    if a["stage"] == "open" and ipo.get("subscription"):
        # found while bidding is already on: show demand and the current listing verdict too
        lines += [_sub_line(a), _gmp_line(a), *_expect_lines(a)[:1], *_allot_lines(a)[:1],
                  f"Listing verdict now: {ICON[a['verdict']]} ({e(a['verdict_why'])})", _long_term_line(a), _flags_line(a)]
    else:
        lines += [_gmp_line(a), _long_term_line(a), _flags_line(a),
                  "Early verdict (quality only — listing verdict comes with subscription data on the final day)."]
    lines += [_conf_line(a), _asof(a), DISCLAIMER]
    return "\n".join(lines)


def closed_summary(a: dict) -> str:
    """For an IPO first seen after bidding closed: final demand, GMP and odds only."""
    ipo, name = _head(a)
    lines = [f"<b>🔒 Closed — {name}</b>", f"Bidding closed {_d(ipo.get('close_date'))} | Allotment {_d(ipo.get('allotment_date'))} "
             f"| Listing {_d(ipo.get('listing_date'))}", _sub_line(a), _gmp_line(a), *_expect_lines(a)[:1],
             *_allot_lines(a)[:1], outlook(a), _asof(a), DISCLAIMER]
    return "\n".join(lines)


def bidding_update(a: dict, day_no: int | None) -> str:
    _, name = _head(a)
    dn = f"Day {day_no} " if day_no else ""
    lines = [f"<b>📊 {dn}update — {name}</b>", _price_line(a), _sub_line(a), _gmp_line(a),
             *_expect_lines(a)[:1], _scores_line(a) + f" | current lean: {ICON[a['verdict']]}", _asof(a), DISCLAIMER]
    return "\n".join(lines)


def registrar_link(registrar: str | None) -> str | None:
    r = (registrar or "").lower()
    return next((u for k, u in REGISTRARS.items() if k in r), None)


def allotment_day(a: dict) -> str:
    ipo, name = _head(a)
    link = registrar_link(ipo.get("registrar"))
    lines = [f"<b>🎟 Allotment day — {name}</b>",
             f"Registrar: {e(ipo.get('registrar') or 'N/A')}",
             f"Check status: {link}" if link else "Check status: registrar link N/A",
             "Also: https://www.nseindia.com/invest/check-trades-bids-verify-ipo-bids | https://www.bseindia.com/investors/appli_check.aspx",
             f"Listing: {_d(ipo.get('listing_date'))}", _asof(a), DISCLAIMER]
    return "\n".join(lines)


def listing_preopen(a: dict, exit_plan: dict) -> str:
    _, name = _head(a)
    issue = a["ipo"]["price_high"]
    lines = [f"<b>🔔 Listing today — {name}</b>", f"Issue price: ₹{issue:g}", _gmp_line(a), *_expect_lines(a),
             "Pre-open session 9:00–9:45 AM; trading starts 10:00 AM.",
             f"📋 Exit plan:\n  • {e(exit_plan['above_issue'])}\n  • {e(exit_plan['below_issue'])}", _asof(a), DISCLAIMER]
    return "\n".join(lines)


def listing_result(name: str, issue: float, actual: dict, pred: dict | None, asof: str = "") -> str:
    o, c = actual.get("open"), actual.get("close")
    lines = [f"<b>📈 Listed — {e(name)}</b>",
             f"Opened ₹{o:,.2f} ({pct((o / issue - 1) * 100, True)}) | Closed {('₹%s' % f'{c:,.2f}') if c else 'N/A'}"
             + (f" ({pct((c / issue - 1) * 100, True)})" if c else "")]
    if pred and pred.get("base") is not None:
        hit = pred["low"] <= o <= pred["high"]
        fine = pred["high"] - pred["low"] < 10
        miss = "" if hit else f" by {abs(o - (pred['low'] if o < pred['low'] else pred['high'])) / issue * 100:.1f}% of issue price"
        lines.append(f"Our prediction: base {rs(pred['base'], fine)}, range {rs(pred['low'], fine)}–{rs(pred['high'], fine)} → "
                     + ("✅ inside range" if hit else "❌ outside range" + miss))
        lines.append(f"Our verdict was: {ICON.get(pred.get('verdict'), pred.get('verdict'))}")
    else:
        lines.append("No stored prediction for this IPO.")
    if asof:
        lines.append(f"🕒 Data as of {e(asof)} (investorgain listing tracker)")
    return "\n".join(lines)


def weekly_summary(week_acc: dict, all_acc: dict, upcoming: list[str], asof: str = "") -> str:
    def fmt(a):
        if not a.get("n"):
            return "no listings yet"
        line = f"{a['n']} IPOs — direction right {a['direction_hit_pct']:.0f}%"
        if a.get("in_range_pct") is None:  # only QIB-only verdicts: no price was predicted
            return line
        return line + f", inside range {a['in_range_pct']:.0f}%, avg error {a['avg_abs_err_pct']:.1f}% of issue price"
    lines = ["<b>🗓 IPO weekly summary</b>", f"This week: {fmt(week_acc)}", f"All time: {fmt(all_acc)}"]
    if upcoming:
        lines.append("Next week / open: " + e(", ".join(upcoming[:10])))
    if asof:
        lines.append(f"🕒 Data as of {e(asof)}")
    lines.append(DISCLAIMER)
    return "\n".join(lines)


def ipo_list(rows: list[dict]) -> str:
    if not rows:
        return "No upcoming/open IPOs tracked right now."
    lines = ["<b>IPOs being tracked</b>"]
    for a in rows:
        ipo = a["ipo"]
        lines.append(f"• {e(ipo['name'])} — {a['stage']} ({_d(ipo.get('open_date'))}–{_d(ipo.get('close_date'))}) "
                     f"{verdict_label(a, short=True)}")
    lines.append("Send /ipo &lt;name&gt; for the full report.")
    return "\n".join(lines)


def full_report(a: dict) -> str:
    head = final_verdict(a, f"Full report — {a['stage']}, as of {a['date']}")
    rules = ["<b>Rule checks</b>"]
    for r in a["rules"]:
        icon = {"PASS": "✅", "WARN": "⚠️", "FAIL": "❌", "NA": "➖"}[r["status"]]
        rules.append(f"{icon} {r['rid']} {e(r['name'])}: {e(r['detail'])}")
    return head + "\n\n" + "\n".join(rules)
