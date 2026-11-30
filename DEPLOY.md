# Oracle Cloud deployment (Always Free)

Both alerts run on an Oracle Cloud Always Free VM (VM.Standard.E2.1.Micro, Ubuntu 22.04,
timezone Asia/Kolkata). GitHub Actions schedules are disabled (manual trigger only).

| Alert | Program | Schedule (IST) | Act on a buy signal |
|---|---|---|---|
| Gold ETF (GOLDBEES) | `GE/etf_alert.py` | every 15 min, Mon–Fri 9:15–15:30 | immediately, before 3:30 PM |
| NIFTY 500 PE | `src/main.py` | 9:30 PM, Mon–Fri | next trading day, before 2 PM |

Server layout: `~/alerts` (code, `.env`, `GE/.env`, `state/`, `GE/etf_state.json`, `logs/`), venv in `~/alerts/.venv`.
Wrappers `run_etf.sh` / `run_pe.sh` use `flock` so runs never overlap. Logs: `~/alerts/logs/*.log` (cleared monthly).

## Common commands (from this PC)
```sh
ssh -i ~/.ssh/oracle_gold ubuntu@<VM_IP>                       # log in
ssh -i ~/.ssh/oracle_gold ubuntu@<VM_IP> 'tail -50 ~/alerts/logs/etf.log'
# Push code updates (keeps server state and .env files):
tar czf - src config.yaml requirements.txt GE/etf_alert.py | ssh -i ~/.ssh/oracle_gold ubuntu@<VM_IP> 'tar xzf - -C ~/alerts'
```

## Settings (`~/alerts/GE/.env`)
`ETF_SYMBOL` (default GOLDBEES), `MONTHLY_AMOUNT`, `DIP_PERCENT`, `ONE_DAY_FALL_PERCENT`,
`DEADLINE_DAY`, `DEADLINE_TIME` (14:00), `STATUS_TIME` (15:15).

## Staying free
Only Always Free resources are used (E2.1.Micro VM, ~47 GB boot volume, VCN). Never upgrade the account
to Pay As You Go. Oracle may reclaim Always Free VMs that stay idle for 7 days; if the daily
3:15 PM ETF update stops arriving on trading days, check the instance in the Oracle console.
