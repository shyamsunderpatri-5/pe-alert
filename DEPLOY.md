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
| `~/data/gold_state.json`, `alert_state.json`, `pe_pool.json` | alert history, PE pool | no |
| `~/data/logs/*.log` | gold, pe, deploy logs (cleared monthly) | no |
| `~/venv` | Python packages | no |

## Schedules (IST)
| Job | When | Act on a buy signal |
|---|---|---|
| Gold (IBJA India rate, 22K + 24K, shop grams) | 12:05 PM, retried every 30 min till 2:35 PM, Mon–Sat | same day: ETF before 3:30 PM, or pay the shop |
| PE (NIFTY 500) + ₹10,000/month carry-forward pool | 9:30 PM Mon–Fri | next trading day before 2 PM |

## Useful commands (from this PC)
```sh
ssh -i ~/.ssh/oracle_gold ubuntu@<VM_IP>
ssh -i ~/.ssh/oracle_gold ubuntu@<VM_IP> 'tail -40 ~/data/logs/gold.log ~/data/logs/deploy.log'
ssh -i ~/.ssh/oracle_gold ubuntu@<VM_IP> 'bash ~/app/deploy/update.sh --force'   # deploy now
```

## Settings
- Gold (`~/app/GE/.env`): `MONTHLY_AMOUNT`, `SHOP_ACCOUNTS` (default `11000,11000`), `DIP_PERCENT`, `ONE_DAY_FALL_PERCENT`, `DEADLINE_DAY`.
- PE (`config.yaml`): `pool.monthly_amount` (₹10,000). MILD_VALUE alert → invest 50% of pool; DEEP_VALUE → 100%.

## Staying free
Only Always Free resources are used (E2.1.Micro VM, ~47 GB boot volume, VCN). Never upgrade the account
to Pay As You Go. Oracle may reclaim idle Always Free VMs; if the daily gold update stops arriving,
check the instance in the Oracle console.
