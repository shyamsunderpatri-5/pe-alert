"""
Telegram commands for the gold plan, so you can correct what the program thinks you bought.

    /bought 11475   record a buy today at ₹11,475/g (or fix today's alert price to what you paid)
    /bought         same, at today's IBJA rate
    /skip           you did NOT buy on the last alert: remove that buy, the program keeps watching
    /status         buys this month and what happens next
    /help           this list

    /gold           official IBJA rate + your buy trigger price (read-only, no estimates)
    /pe             live NIFTY 500 PE + buy zone (read-only)
    /ipo ...        IPO analysis: list, <name>, accuracy, gmp <name> <value>, approve (see ipo/commands.py)
    /momentum       paper momentum portfolio: holdings, return vs indices, worst drawdown (read-only)
    /growth ...     growth scanner: top [in|us], <SYMBOL>, accuracy, approve, verify/unverify (see growth/commands.py)

Started every minute by cron (deploy/run.sh bot) and long-polls ~55 s, so replies come in seconds.
Only messages from TELEGRAM_CHAT_ID are obeyed. State edits take the same lock file as the gold check
(GOLD_LOCK_FILE), so the two never edit the state file at once.
"""

import contextlib
from datetime import date, datetime
import json
import logging
import os
from pathlib import Path
import re
import time

import requests

import gold_alert as ga
import share

logger = logging.getLogger("gold_bot")
OFFSET_FILE = Path(os.getenv("BOT_OFFSET_FILE", str(ga._STATE_FILE.parent / "bot_offset.json")))

HELP = ("Commands:\n"
        "/gold — live gold rate now + how far it is from your buy trigger\n"
        "/pe — live NIFTY 500 PE now + buy zone\n"
        "/bought 11475 — I bought today at ₹11,475/g (also fixes today's alert price)\n"
        "/bought — I bought today at today's IBJA rate\n"
        "/skip — I did NOT buy on the last alert; keep watching\n"
        "/status — buys this month and what happens next\n"
        "/ipo — IPOs being tracked (/ipo help for more)\n"
        "/growth — long-term growth scanner (/growth help for more)\n"
        "/momentum — PAPER momentum portfolio (virtual money)")

# Shown in Telegram's "/" menu (set once per deploy via setMyCommands)
MENU = [("gold", "Gold rate right now"), ("pe", "NIFTY 500 PE right now"),
        ("status", "Gold buys this month"), ("bought", "I bought gold today (optional price)"),
        ("skip", "I did not buy on the last alert"), ("ipo", "IPO analysis (list / name / accuracy)"),
        ("growth", "Growth scanner (top / SYMBOL / accuracy)"),
        ("momentum", "Paper momentum portfolio (virtual)"),
        ("help", "All commands")]


def _pct_vs(p: float, ref: float) -> str:
    d = (p - ref) / ref * 100
    return f"{abs(d):.1f}% {'below' if d < 0 else 'above'}"


def quote_gold(today: date, st: dict, rates: dict | None = None, market: dict | None = None) -> str:
    """
    Read-only gold snapshot from official IBJA rates only — no estimates. The next buy day comes from
    ga.next_buy_day, the same function the daily reminder uses. A live call (rates not given) also
    shows the Khazana app rate and the GOLDBEES quote when those sites answer.
    """
    if market is None and rates is None:
        market = ga.fetch_market_extras()
    market = market or {}
    if rates is None:
        try:
            rates = ga.fetch_ibja_rates(retries=1, today=today)
        except Exception as exc:
            return f"⚠️ IBJA website not reachable right now ({exc}). Try again in a few minutes."
    st = json.loads(json.dumps(st or {}))
    am_hist = ga.merge_am_history(st, rates, today)
    am, pm = rates.get("am", {}), rates.get("pm", {})
    lines: list[str] = []
    p22 = None
    if today in am:
        p24, p22 = am[today]
        lines.append(f"💰 IBJA AM {today:%d %b} (official): 22K ₹{p22:,.2f}/g | 24K ₹{p24:,.2f}/g")
        if today in pm:
            lines.append(f"   IBJA PM {today:%d %b}: 22K ₹{pm[today][1]:,.2f}/g | 24K ₹{pm[today][0]:,.2f}/g")
    else:
        if today in rates.get("holidays", ()):
            lines.append(f"🏖️ {today:%d %b} is an IBJA market holiday — no official rate today.")
        else:
            lines.append(f"⏳ IBJA hasn't published today's AM rate yet (usually 12:00–12:30 PM).")
        if am:
            d = max(am)
            lines.append(f"Latest official IBJA AM ({d:%d %b}): 22K ₹{am[d][1]:,.2f}/g | 24K ₹{am[d][0]:,.2f}/g")

    if market.get("khazana_22k"):
        lines.append(f"🏪 Khazana app now: 22K ₹{market['khazana_22k']:,.0f}/g (GST incl.)")
    gb = market.get("goldbees")
    if gb and gb.get("price"):
        chg = f" ({(gb['price'] / gb['prev_close'] - 1) * 100:+.1f}% vs prev close)" if gb.get("prev_close") else ""
        lines.append(f"📈 GOLDBEES ₹{gb['price']:,.2f}{chg}")

    avg = ga.avg_22k_30d(am_hist, today)
    month = today.strftime("%Y-%m")
    buys = st.get("buys", []) if st.get("month") == month else []
    lines.append("")
    if avg:
        n_days = sum(1 for d in am_hist if today - ga.timedelta(days=ga.AVG_DAYS) <= d < today)
        lines.append(f"📊 {ga.AVG_DAYS}-day avg (official AM, {n_days} trading days): ₹{avg:,.2f}/g"
                     + (f" — today {_pct_vs(p22, avg)}" if p22 else ""))
    else:
        lines.append(f"📊 {ga.AVG_DAYS}-day average: not enough official AM rates available right now.")
    n = len(ga.BUY_AMOUNTS)
    if len(buys) >= n:
        paid = ", ".join("₹{:,}".format(round(b["price"])) for b in buys)
        lines.append(f"✅ Both buys done this month ({paid}).")
    else:
        k, due = ga.next_buy_day(buys, today)
        when = "today" if due <= today else f"on {due:%d %b}"
        lines.append(f"🗓️ Next: Buy {k} of {n} {when} (fixed date; next IBJA rate day if a holiday).")
    lines.append("ℹ️ Official IBJA rates only. The 12:05 PM check sends the actual buy alert.")
    return "\n".join(lines)


def quote_pe() -> str:
    """Read-only live PE snapshot, using the same data and rules as the 9:30 PM PE alert."""
    import sys
    src = Path(__file__).resolve().parent.parent / "src"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    import yaml
    from data_source import fetch_pe_history
    from evaluator import evaluate
    import pool as pe_pool

    cfg = yaml.safe_load((src.parent / "config.yaml").read_text())
    try:
        df = fetch_pe_history(index_name=cfg["index_name"], years=cfg["baseline"]["window_years"],
                              attempts=2, backoff_seconds=3)
        r = evaluate(df, index_name=cfg["index_name"], window_years=cfg["baseline"]["window_years"],
                     method=cfg["baseline"]["method"], margin_pct=cfg["trigger"]["margin_pct"])
    except Exception as exc:
        return f"⚠️ Couldn't get PE right now ({exc}). Try again in a few minutes."
    margin = cfg["trigger"]["margin_pct"]
    buy_pe = pe_pool.max_pe_at_or_below(r.exact_baseline(), margin)
    direction = "below" if r.discount_pct >= 0 else "above"
    lines = [f"📊 {r.index_name} PE (NSE close {r.as_of}): {r.current_pe}",
             f"{cfg['baseline']['window_years']}Y median: {r.baseline_pe} — now {abs(r.discount_pct)}% {direction}",
             f"Tier: {r.valuation_tier}"]
    if r.triggered:
        lines.append(f"🟢 In BUY zone — ladder says invest {pe_pool.invest_percent(r.exact_discount())}% "
                     f"of your remaining PE money.")
    else:
        lines.append(f"❌ Not in buy zone. Buy zone starts at PE ≤ {buy_pe} ({margin:g}% below median).")
    last = _load_pe_state()
    if r.triggered:
        deeper = sorted(f for f, _ in pe_pool.LADDER if f > r.exact_discount() + 1e-9)
        if deeper:
            lines.append(f"Next alert: PE ≤ {pe_pool.max_pe_at_or_below(r.exact_baseline(), deeper[0])} "
                         f"({deeper[0]:g}% below median → invest {pe_pool.invest_percent(deeper[0])}%).")
    if last.get("last_alert_pe"):
        lines.append(f"Last buy alert: PE {last['last_alert_pe']} on {last.get('last_alert_date')}.")
    lines.append("ℹ️ NSE publishes PE after market close; during the day this is the last close.")
    return "\n".join(lines)


def _load_pe_state() -> dict:
    p = os.getenv("PE_STATE_FILE")
    try:
        return json.loads(Path(p).read_text()) if p else {}
    except Exception:
        return {}


def set_menu() -> None:
    """Register the command list so it appears in Telegram's '/' menu."""
    token = ga.TELEGRAM_BOT_TOKEN
    if token:
        requests.post(f"https://api.telegram.org/bot{token}/setMyCommands",
                      json={"commands": [{"command": c, "description": d} for c, d in MENU]}, timeout=20)


def _parse_price(arg: str) -> float | None:
    s = re.sub(r"[₹,\s/g]", "", arg.lower()).replace("rs", "")
    try:
        p = float(s)
    except ValueError:
        return None
    if not ga.is_valid_22k_price(p) and ga.is_valid_22k_price(p / 10):   # typed the per-10 g rate
        p = p / 10
    return round(p, 2) if ga.is_valid_22k_price(p) else None


def _fmt_buys(buys: list[dict]) -> str:
    if not buys:
        return "No buys recorded this month."
    return "\n".join(f"Buy {i + 1}: ₹{round(b['price']):,}/g on {b['date'][8:10]}/{b['date'][5:7]} ({b['reason']})"
                     for i, b in enumerate(buys))


def handle(text: str, st: dict, today: date, n_buys: int = 2) -> tuple[dict, str]:
    """Pure: apply one command to the gold state. Returns (new_state, reply)."""
    st = json.loads(json.dumps(st or {}))
    parts = (text or "").strip().split()
    cmd = parts[0].lower().split("@")[0] if parts else ""
    today_s, month = today.isoformat(), today.strftime("%Y-%m")
    this_month = st.get("month") == month
    buys = st.setdefault("buys", []) if this_month else st.setdefault("pending_buys", [])
    if not this_month:
        buys[:] = [b for b in buys if b["date"][:7] == month]

    if cmd == "/bought":
        if len(parts) > 1:
            price = _parse_price("".join(parts[1:]))
            if price is None:
                return st, "❓ Couldn't read that price. Send the 22K rate per gram, e.g. /bought 11475"
        elif this_month and st.get("last_check_date") == today_s and st.get("last_price"):
            price = float(st["last_price"])
        else:
            return st, "Today's IBJA rate isn't known yet. Send the price per gram, e.g. /bought 11475"
        ref = st.get("last_price")
        if ref and abs(price - float(ref)) / float(ref) > 0.25:
            return st, (f"❓ ₹{round(price):,}/g is far from the latest IBJA 22K rate ₹{round(float(ref)):,}/g. "
                        f"Send the 22K price per gram, e.g. /bought {round(float(ref))}")
        if buys and buys[-1]["date"] == today_s:
            old = buys[-1]["price"]
            buys[-1]["price"] = price
            buys[-1]["reason"] = f"{buys[-1]['reason']}, you paid ₹{round(price):,}"
            return st, (f"✅ Buy {len(buys)} price updated: ₹{round(old):,} → ₹{round(price):,}/g.\n\n"
                        + _fmt_buys(buys))
        if len(buys) >= n_buys:
            return st, "Both buys are already recorded this month ✅\n\n" + _fmt_buys(buys) + \
                "\n\nIf one is wrong, send /skip first."
        buys.append({"date": today_s, "price": price, "reason": "you confirmed in Telegram"})
        if this_month:
            st["last_buy_date"] = today_s
        nxt = ("Buy 2 is now being watched every day." if len(buys) < n_buys
               else "Both buys done this month ✅")
        return st, f"✅ Recorded Buy {len(buys)} of {n_buys}: ₹{round(price):,}/g today. {nxt}\n\n" + _fmt_buys(buys)

    if cmd == "/skip":
        if not buys:
            return st, "Nothing to skip — no buys recorded this month."
        b = buys.pop()
        return st, (f"↩️ Removed Buy {len(buys) + 1} (₹{round(b['price']):,}/g on {b['date'][8:10]}/{b['date'][5:7]}). "
                    f"The program will alert you again for it.\n\n" + _fmt_buys(buys))

    if cmd == "/status":
        nxt = (f"Next: Buy {len(buys) + 1} of {n_buys} — the daily 12:05 PM update shows the trigger price."
               if len(buys) < n_buys else "Both buys done this month ✅")
        return st, f"Gold {today.strftime('%B %Y')}:\n{_fmt_buys(buys)}\n{nxt}"

    return st, HELP


def _load_offset() -> int:
    try:
        return int(json.loads(OFFSET_FILE.read_text())["offset"])
    except Exception:
        return 0


def _save_offset(offset: int) -> None:
    OFFSET_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = OFFSET_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"offset": offset}))
    os.replace(tmp, OFFSET_FILE)


def poll(listen_seconds: int = 0) -> int:
    """
    Read new Telegram messages, apply commands, reply. Returns number handled.
    With listen_seconds > 0, keeps long-polling that long, so replies come within a second or two
    (cron starts it every minute with ~55 s).
    """
    token, chat = ga.TELEGRAM_BOT_TOKEN, str(ga.TELEGRAM_CHAT_ID)
    if not token or not chat:
        logger.error("Telegram credentials missing.")
        return 0
    end = time.monotonic() + listen_seconds
    handled = 0
    while True:
        wait = max(0, min(25, int(end - time.monotonic())))
        try:
            resp = requests.get(f"https://api.telegram.org/bot{token}/getUpdates",
                                params={"offset": _load_offset(), "timeout": wait,
                                        "allowed_updates": '["message","my_chat_member"]'},
                                timeout=wait + 15)
            resp.raise_for_status()
            updates = resp.json().get("result", [])
        except Exception as exc:
            # Never log the URL — it contains the bot token.
            logger.warning("Telegram getUpdates failed (%s); retrying.", type(exc).__name__ +
                           (f" {exc.response.status_code}" if getattr(exc, "response", None) is not None else ""))
            if time.monotonic() >= end:
                return handled
            time.sleep(3)
            continue
        for upd in updates:
            _save_offset(int(upd["update_id"]) + 1)        # never process the same message twice
            if "my_chat_member" in upd:
                handled += _handle_channel_membership(upd["my_chat_member"], chat)
                continue
            msg = upd.get("message") or {}
            if str((msg.get("chat") or {}).get("id")) != chat:
                logger.warning("Ignored message from another chat.")
                continue
            handled += _handle_message(msg)
        if time.monotonic() >= end:
            return handled


def _handle_channel_membership(m: dict, owner_chat: str) -> int:
    """
    The owner added / removed the bot as a channel admin -> connect / disconnect the shared
    (market-only) channel. Ignored if anyone else did it, or for groups and private chats.
    """
    ch = m.get("chat") or {}
    if ch.get("type") != "channel":
        return 0
    if str((m.get("from") or {}).get("id")) != owner_chat:
        logger.warning("Ignored channel change by someone other than the owner.")
        return 0
    status = (m.get("new_chat_member") or {}).get("status")
    title = ch.get("title", "channel")
    if status == "administrator":
        share.connect(ch["id"], title)
        ok = share.post(share.WELCOME)
        ga.send_telegram(f"✅ Shared channel connected: {title}\n"
                         "It gets market-only updates (gold rate, 30-day average, PE vs median). "
                         "Never your buys, amounts or prices paid. Remove the bot from the channel to stop."
                         + ("" if ok else "\n⚠️ Couldn't post the welcome message — give the bot 'Post messages' permission."))
    elif status in ("left", "kicked", "member", "restricted"):
        cur = share.channel()
        if cur and cur["chat_id"] == str(ch["id"]):
            share.disconnect()
            ga.send_telegram(f"⏹️ Shared channel disconnected: {title}. Nothing more will be posted there.")
    return 1


@contextlib.contextmanager
def _gold_lock():
    """Same lock file as the gold check (deploy/run.sh), held only while the state file is edited."""
    path = os.getenv("GOLD_LOCK_FILE")
    if not path:
        yield
        return
    import fcntl
    with open(path, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def ipo_reply(text: str, today: date) -> list[str]:
    """/ipo commands live in the ipo package at the repo root (answers come from its stored analyses)."""
    import sys
    root = str(Path(__file__).resolve().parent.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    from ipo import commands

    return commands.handle(text, today)


def growth_reply(text: str, today: date) -> list[str]:
    """/growth commands live in the growth package at the repo root (answers come from its stored results)."""
    import sys
    root = str(Path(__file__).resolve().parent.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    from growth import commands

    # only reached for messages from TELEGRAM_CHAT_ID (the private chat): see poll()
    return commands.handle(text, today, from_owner=True)


def momentum_reply() -> list[str]:
    """/momentum: the paper portfolio job's stored state (growth/paper_momentum.py)."""
    import sys
    root = str(Path(__file__).resolve().parent.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    from growth import messages, paper_momentum
    return messages.split(paper_momentum.status(paper_momentum.load_state()))  # two holding lists: may be long


def _handle_message(msg: dict) -> int:
    text = msg.get("text", "") or ""
    today = datetime.fromtimestamp(int(msg.get("date", 0)), ga.IST).date() if msg.get("date") else ga.today_ist()
    cmd = text.strip().split()[0].lower().split("@")[0] if text.strip() else ""
    try:
        if cmd in ("/gold", "gold"):
            ga.send_telegram("⏳ Checking gold rate…")
            reply = quote_gold(today, ga.load_state())
        elif cmd in ("/pe", "pe"):
            ga.send_telegram("⏳ Checking PE…")
            reply = quote_pe()
        elif cmd == "/ipo":
            for part in ipo_reply(text, today):
                ga.send_telegram(part, parse_mode="HTML")
            logger.info("Command %r handled.", text[:40])
            return 1
        elif cmd == "/momentum":
            for part in momentum_reply():
                ga.send_telegram(part, parse_mode="HTML")
            logger.info("Command %r handled.", text[:40])
            return 1
        elif cmd == "/growth":
            for part in growth_reply(text, today):
                ga.send_telegram(part, parse_mode="HTML")
            logger.info("Command %r handled.", text[:40])
            return 1
        else:
            with _gold_lock():
                st, reply = handle(text, ga.load_state(), today, len(ga.BUY_AMOUNTS))
                ga.save_state(st)
    except Exception as exc:
        logger.exception("Command %r failed", text[:40])
        reply = f"⚠️ Something went wrong with {cmd or 'that'}: {exc}"
    ga.send_telegram(reply)
    logger.info("Command %r handled.", text[:40])
    return 1


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-8s  %(message)s")
    if "--set-menu" in sys.argv:
        set_menu()
    poll(int(os.getenv("BOT_LISTEN_SECONDS", "0")))
