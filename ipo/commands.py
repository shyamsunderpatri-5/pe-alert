"""/ipo bot commands. Answers from the latest stored analyses (fast: the bot never runs the slow RHP parse).

  /ipo  or  /ipo list          IPOs being tracked
  /ipo <name>                  full report for one IPO
  /ipo accuracy                prediction track record
  /ipo gmp <name> <value>      enter GMP by hand (used only when every GMP source fails; shown as "manual")
  /ipo approve                 apply the latest calibration proposal
"""

from __future__ import annotations

import re
from datetime import date

from . import backtest, messages
from . import state as st
from .models import ipo_key, norm_name

HELP = ("<b>/ipo commands</b>\n/ipo list — IPOs being tracked\n/ipo &lt;name&gt; — full report\n"
        "/ipo accuracy — prediction track record\n/ipo gmp &lt;name&gt; &lt;value&gt; — enter GMP by hand (marked manual)\n"
        "/ipo approve — apply the latest calibration proposal")


def _match(name: str, analyses: dict) -> list[tuple[str, dict]]:
    q = norm_name(name)
    if not q:
        return []
    exact = [(k, a) for k, a in analyses.items() if norm_name(a["ipo"]["name"]) == q]
    return exact or [(k, a) for k, a in analyses.items()
                     if q in norm_name(a["ipo"]["name"]) or q in norm_name(a["ipo"].get("ids", {}).get("aka", ""))]


def handle(text: str, today: date) -> list[str]:
    parts = (text or "").strip().split(maxsplit=1)
    arg = parts[1].strip() if len(parts) > 1 else ""
    sub = arg.split()[0].lower() if arg else "list"
    analyses = st.load_analyses()

    if sub == "list":
        live = [a for a in analyses.values()
                if not a["ipo"].get("listing_date") or a["ipo"]["listing_date"] >= today.isoformat()]
        live.sort(key=lambda a: a["ipo"].get("close_date") or "")
        return messages.split(messages.ipo_list(live))

    if sub == "help":
        return [HELP]

    if sub == "accuracy":
        acc = st.accuracy()
        rows = sorted((p for p in st.predictions().values() if p.get("actual") and not p.get("invalid_data")),
                      key=lambda p: p["actual"]["date"], reverse=True)[:10]
        lines = ["<b>IPO prediction track record</b>"]
        if not acc.get("n"):
            lines.append("No listed IPOs with a stored prediction yet.")
        else:
            line = f"{acc['n']} IPOs: direction right {acc['direction_hit_pct']:.0f}%"
            if acc.get("in_range_pct") is not None:
                line += (f", inside predicted range {acc['in_range_pct']:.0f}%, avg error "
                         f"{acc['avg_abs_err_pct']:.1f}% of issue price")
            lines.append(line)
            for p in rows:
                o = p["actual"]["open"]
                base = f"₹{p['base']:,.0f}" if p.get("base") is not None else "no price"
                lines.append(f"• {messages.e(p['name'])}: predicted {base} ({p['verdict']}), opened ₹{o:,.0f} "
                             f"({(o / p['issue_price'] - 1) * 100:+.1f}%)")
        return ["\n".join(lines)]

    if sub == "approve":
        try:
            cal = backtest.approve()
        except FileNotFoundError as exc:
            return [messages.e(str(exc))]
        return [f"✅ Calibration of {cal['date']} approved (n={cal['n']}). Used from the next run."]

    if sub == "gmp":
        m = re.match(r"gmp\s+(.+?)\s+(-?\d+(?:\.\d+)?)\s*$", arg, re.I)
        if not m:
            return ["Usage: /ipo gmp &lt;name&gt; &lt;value&gt;, e.g. /ipo gmp lalbaba 85"]
        name, value = m.group(1), float(m.group(2))
        hits = _match(name, analyses)
        if len(hits) > 1:
            return ["Which one? " + messages.e(", ".join(a["ipo"]["name"] for _, a in hits))]
        key, label = (hits[0][0], hits[0][1]["ipo"]["name"]) if hits else (ipo_key(name), name)
        st.set_manual_gmp(key, label, value)
        return [f"✅ Manual GMP ₹{value:g} saved for {messages.e(label)}. It is used only when every GMP source fails, "
                f"and messages mark it <b>(manual)</b>. Valid for {st.MANUAL_GMP_MAX_AGE_DAYS} days."]

    hits = _match(arg, analyses)
    if not hits:
        return [f"No tracked IPO matches “{messages.e(arg)}”. Send /ipo list."]
    if len(hits) > 1:
        return ["Which one? " + messages.e(", ".join(a["ipo"]["name"] for _, a in hits))]
    return messages.split(messages.full_report(hits[0][1]))
