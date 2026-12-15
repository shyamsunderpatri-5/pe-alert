"""/growth commands (answered from stored results; never fetches): top [in|us], <SYMBOL>, accuracy, approve,
verify / unverify (revenue-jump OK, private chat only; written to the data dir, merged with manual_inputs.yaml)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import yaml

from . import backtest, messages, pipeline, store, tracker
from .config import MANUAL_FILE, load_config

HELP = ("🚀 <b>/growth</b> commands\n"
        "/growth top — companies meeting the alert condition (India + US)\n"
        "/growth top in | /growth top us — one market\n"
        "/growth SYMBOL — full rule-by-rule report (e.g. /growth KAYNES)\n"
        "/growth accuracy — how past alerts did vs the index\n"
        "/growth approve — apply the backtest's PROPOSED weights/thresholds\n"
        "/growth verify SYMBOL note — OK a revenue jump as organic, after checking the evidence in /growth SYMBOL\n"
        "/growth unverify SYMBOL — take that OK back\n"
        "/growth verifydata SYMBOL note — confirm figures a data check flagged (after checking the filing)\n"
        "/growth unverifydata SYMBOL — take that back")


def _market_of(sym: str) -> tuple[str, str]:
    if ":" in sym:
        m, s = sym.split(":", 1)
        return {"IN": "IN", "NSE": "IN", "US": "US", "NASDAQ": "US", "NYSE": "US"}.get(m.upper(), "IN"), s.upper()
    sym = sym.upper()
    for m in ("IN", "US"):
        if store.load_result(m, sym) or store.load_facts(m, sym):
            return m, sym
    return "IN", sym


def _bot_manual() -> tuple[Path, dict]:
    p = pipeline.bot_manual_file()
    raw = (yaml.safe_load(p.read_text(encoding="utf-8")) if p.is_file() else None) or {}
    return p, raw


def _save_bot_manual(p: Path, raw: dict) -> None:
    raw = {m: {s: e for s, e in (comps or {}).items() if e} for m, comps in raw.items()}
    raw = {m: c for m, c in raw.items() if c}
    tmp = p.with_suffix(".tmp")
    tmp.write_text("# Written by /growth verify (Telegram). Same format as growth/manual_inputs.yaml.\n" +
                   yaml.safe_dump(raw, sort_keys=True, allow_unicode=True), encoding="utf-8")
    tmp.replace(p)


def verify_data(args: list[str], today: date, from_owner: bool, undo: bool = False) -> str:
    if not from_owner:
        return "⛔ Works only in your private chat."
    if len(args) < (2 if undo else 3):
        return "Usage: /growth verifydata SYMBOL note | /growth unverifydata SYMBOL"
    mkt, sym = _market_of(args[1])
    p, raw = _bot_manual()
    ent = raw.setdefault(mkt, {}).setdefault(sym, {})
    if undo:
        if ent.pop("data_verified", None) is None:
            return f"{messages.e(sym)}: no data confirmation set from Telegram."
        _save_bot_manual(p, raw)
        return f"↩️ Removed the data confirmation for {messages.e(mkt)}:{messages.e(sym)} (from the next scan)."
    note = " ".join(args[2:])[:200]
    ent["data_verified"] = {"as_of": today.isoformat(), "note": note}
    _save_bot_manual(p, raw)
    dc = [c for c in (store.load_result(mkt, sym) or {}).get("data_checks") or [] if c["severity"] == "block"]
    tail = (f"{len(dc)} blocking data check(s) will no longer block the alert." if dc else
            "No blocking data check right now; the confirmation is kept.")
    return f"✅ Saved: {messages.e(mkt)}:{messages.e(sym)} figures confirmed ({messages.e(note)}).\n{tail}\nTakes effect at the next scan."


def verify(args: list[str], today: date, from_owner: bool) -> str:
    if not from_owner:
        return "⛔ /growth verify works only in your private chat."
    if len(args) < 3:
        return "Usage: /growth verify SYMBOL note (e.g. /growth verify NETWEB AI server orders, checked Q3 PDF)"
    mkt, sym = _market_of(args[1])
    note = " ".join(args[2:])[:200]
    p, raw = _bot_manual()
    raw.setdefault(mkt, {}).setdefault(sym, {})["step_verified"] = {"as_of": today.isoformat(), "note": note}
    _save_bot_manual(p, raw)
    st = (store.load_result(mkt, sym) or {}).get("step")
    if st and st["status"] == "acquisition":
        tail = ("⚠️ But an acquisition/merger announcement was found — inorganic growth stays blocked even with "
                "your OK.")
    elif st:
        tail = f"Revenue jump +{st['jump']:.0f}% (quarter to {messages.e(st['quarter'])}) will no longer block the alert."
    else:
        tail = "No revenue-jump check is pending for it right now; the OK is kept for when one appears."
    return (f"✅ Saved: {messages.e(mkt)}:{messages.e(sym)} revenue jump confirmed organic ({messages.e(note)}), "
            f"as of {today.isoformat()}.\n{tail}\nTakes effect at the next scan.")


def unverify(args: list[str], from_owner: bool) -> str:
    if not from_owner:
        return "⛔ /growth unverify works only in your private chat."
    if len(args) < 2:
        return "Usage: /growth unverify SYMBOL"
    mkt, sym = _market_of(args[1])
    p, raw = _bot_manual()
    ent = (raw.get(mkt) or {}).get(sym) or {}
    if "step_verified" not in ent:
        in_repo = "step_verified" in (pipeline._load_manual_file(MANUAL_FILE).get(f"{mkt}:{sym}") or {})
        return (f"{messages.e(sym)}: no OK set from Telegram." +
                (" It is set in growth/manual_inputs.yaml in the repo: remove it there." if in_repo else ""))
    ent.pop("step_verified")
    _save_bot_manual(p, raw)
    return f"↩️ Removed the OK for {messages.e(mkt)}:{messages.e(sym)}. A revenue jump blocks its alert again from the next scan."


def handle(text: str, today: date, from_owner: bool = False) -> list[str]:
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
    if a0 == "verify":
        return [verify(args, today, from_owner)]
    if a0 == "unverify":
        return [unverify(args, from_owner)]
    if a0 == "verifydata":
        return [verify_data(args, today, from_owner)]
    if a0 == "unverifydata":
        return [verify_data(args, today, from_owner, undo=True)]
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
