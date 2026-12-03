# Oracle Cloud deployment (Always Free)

Both alerts run on an Oracle Cloud **Always Free** VM (VM.Standard.E2.1.Micro, Ubuntu 22.04,
timezone Asia/Kolkata). GitHub Actions schedules are disabled (manual trigger only).

## How code gets to the server — just `git push`
The server has a read-only deploy key and checks GitHub `main` every 5 minutes (`deploy/update.sh`):
1. new commit found → `git reset --hard origin/main`, install requirements
2. run the full test suite on the server
3. tests pass → reload cron from `deploy/crontab`, Telegram "✅ Server updated to <sha>"
4. tests fail → roll back to the previous version, Telegram "❌ … kept previous version"

So: change code locally → commit → push. Nothing is copied by hand. Schedules live in `deploy/crontab`.

## Server layout
| Path | What | Touched by git? |
|---|---|---|
| `~/app` | git clone of this repo | yes (auto-updated) |
| `~/app/.env`, `~/app/GE/.env` | Telegram / email secrets | no (git-ignored) |
| `~/data/gold_state.json`, `alert_state.json` | gold buys this month, PE alert history | no |
| `~/data/logs/*.log` | gold, pe, deploy logs (cleared monthly) | no |
| `~/venv` | Python packages | no |

## Schedules (IST)
| Job | When | Act on a buy signal |
|---|---|---|
| Gold (IBJA India rate, 22K + 24K, shop grams) — 2 buys of ₹11,000/month | 12:05 PM, retried every 30 min till 3:05 PM, Mon–Fri (official IBJA AM rate only; "no rate today" notice if IBJA does not publish) | same day: GOLDBEES before 3:30 PM, or pay the shop |
| PE (NIFTY 500) — buy alerts give a % of your remaining money | 9:30 PM Mon–Fri | next trading day before 2 PM |

## Telegram commands (gold)
The server reads your messages to the bot every 2 minutes (`GE/bot_commands.py`, log `~/data/logs/bot.log`).
Only your chat (`TELEGRAM_CHAT_ID`) is obeyed.
- `/bought 11475` — you bought today at ₹11,475/g (also fixes the price of today's alert buy)
- `/bought` — you bought today at today's IBJA rate
- `/skip` — you did NOT buy on the last alert; it is removed and the program keeps watching
- `/status` — buys this month
A buy alert is recorded as bought automatically; use these only when you did something different.

## Useful commands (from this PC)
```sh
ssh -i ~/.ssh/oracle_gold ubuntu@<VM_IP>
ssh -i ~/.ssh/oracle_gold ubuntu@<VM_IP> 'tail -40 ~/data/logs/gold.log ~/data/logs/deploy.log'
ssh -i ~/.ssh/oracle_gold ubuntu@<VM_IP> 'bash ~/app/deploy/update.sh --force'   # deploy now
```

## Settings
- Gold (`~/app/GE/.env`): `BUY_AMOUNTS` (`11000,11000`), `BUY1_DEADLINE` (15), `BUY2_DEADLINE` (28),
  `BUY2_BELOW_BUY1_PCT` (1.0), `BELOW_AVG_PCT` (3.0), `AVG_DAYS` (30).
  The 30-day average comes from IBJA's daily history (~80 days on ibjarates.com), so it crosses months.
  Buy 1 (1st–15th): first day 22K is 3% below its 30-day average, else on the 15th.
  Buy 2 (any day after Buy 1, by the 28th): first day 22K is 1% below Buy 1, or 3% below its 30-day
  average and not above Buy 1, else on the 28th.
  Weekend deadlines move back to Friday; a buy missed by month end is flagged on the 1st.
- PE (`config.yaml`): buy alerts give a % of your remaining PE money (ladder in `src/pool.py`), lump sum in Parag Parikh Flexi Cap Fund – Direct Growth.

## Staying free
Only Always Free resources are used (E2.1.Micro VM, ~47 GB boot volume, VCN). Never upgrade the account
to Pay As You Go. Oracle may reclaim idle Always Free VMs; if the daily gold update stops arriving,
check the instance in the Oracle console.
