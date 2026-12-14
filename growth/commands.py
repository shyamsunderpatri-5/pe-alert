"""/growth commands (answered from stored results; never fetches): top [in|us], <SYMBOL>, accuracy, approve."""

from __future__ import annotations

from datetime import date

from . import backtest, messages, store, tracker
from .config import load_config

HELP = ("🚀 <b>/growth</b> commands\n"
        "/growth top — companies meeting the alert condition (India + US)\n"
        "/growth top in | /growth top us — one market\n"
        "/growth SYMBOL — full rule-by-rule report (e.g. /growth KAYNES)\n"
        "/growth accuracy — how past alerts did vs the index\n"
        "/growth approve — apply the backtest's PROPOSED weights/thresholds")


def handle(text: str, today: date) -> list[str]:
    cfg = load_config()
    parts = text.strip().split()
    args = parts[1:]
    if not args or args[0].lower() in ("help", "?"):
        return [HELP]
    a0 = args[0].lower()
    if a0 == "top":
        mkt = {"in": "IN", "india": "IN", "us": "US"}.get(args[1].lower()) if len(args) > 1 else None
        rows = []
        for m in ([mkt] if mkt else ["IN", "US"]):
            rows += [r for r in store.all_results(m) if r.get("in_universe", True)]
        rows.sort(key=lambda r: -(r.get("overall") or 0))
        return messages.split(messages.top_list(rows, mkt, cfg))
    if a0 == "accuracy":
        return messages.split(messages.accuracy(tracker.summary(today, cfg["tracker"]["horizons_months"]), cfg))
    if a0 == "approve":
        prop = backtest.approve()
        if not prop:
            return ["Nothing to approve: no backtest proposal yet (it is built by the backtest night job)."]
        return [f"✅ Approved. From the next scan these override the defaults:\n{messages.e(prop['overrides'])}\n"
                f"(proposal from {messages.e(prop['proposed_at'][:16])})"]
    sym = args[0].upper().replace("NSE:", "").replace("NASDAQ:", "").replace("NYSE:", "")
    found = [r for m in ("IN", "US") if (r := store.load_result(m, sym))]
    if not found:
        why = []
        for m in ("IN", "US"):
            f = store.load_facts(m, sym)
            if f:
                why.append(f"{m}: {f.get('excluded') or f.get('status')}")
        return [f"No analysis for {messages.e(sym)} yet" + (f" ({messages.e('; '.join(why))})." if why else
                ". It may be outside the universe or not scanned yet.")]
    out = []
    for r in found:
        out += messages.split(messages.full_report(r, cfg))
    return out
