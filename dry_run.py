"""
Dry-run script -- fetches live PE data, evaluates, and prints the result.
No notification credentials needed.
"""

import sys
import io
from pathlib import Path

# Force UTF-8 output on Windows
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# Allow importing from src/
sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

import yaml
from data_source import fetch_pe_history
from evaluator import evaluate
from main import _build_message


def dry_run():
    cfg = yaml.safe_load(open("config.yaml"))

    print("=" * 60)
    print(f"  PE Alert -- Dry Run")
    print(f"  Index: {cfg['index_name']}")
    print(f"  Window: {cfg['baseline']['window_years']}Y {cfg['baseline']['method']}")
    print("=" * 60)

    print("\n[...] Fetching PE history from niftyindices.com ...")
    df = fetch_pe_history(
        index_name=cfg["index_name"],
        years=cfg["baseline"]["window_years"],
        attempts=cfg["retry"]["attempts"],
        backoff_seconds=cfg["retry"]["backoff_seconds"],
    )

    print(f"[OK] Got {len(df)} data points")
    print(f"   Date range: {df.iloc[0]['DATE'].date()} to {df.iloc[-1]['DATE'].date()}")
    print(f"   PE range:   {df['pe'].min():.2f} - {df['pe'].max():.2f}")
    print()

    # Show last 5 rows
    print("Last 5 PE readings:")
    for _, row in df.tail(5).iterrows():
        print(f"   {row['DATE'].date()}  PE = {row['pe']:.2f}")
    print()

    # Evaluate
    result = evaluate(
        df,
        index_name=cfg["index_name"],
        window_years=cfg["baseline"]["window_years"],
        method=cfg["baseline"]["method"],
        margin_pct=cfg["trigger"]["margin_pct"],
    )

    print("Evaluation Result:")
    print(f"   Current PE:    {result.current_pe}")
    print(f"   Baseline PE:   {result.baseline_pe} ({cfg['baseline']['window_years']}Y {cfg['baseline']['method']})")
    print(f"   Discount:      {result.discount_pct}%")
    print(f"   Triggered:     {'YES -- favourable zone' if result.triggered else 'NO -- no signal'}")
    print()

    # Show the message that would be sent
    msg = _build_message(result)
    print("Message that would be sent:")
    print("-" * 60)
    print(msg)
    print("-" * 60)


if __name__ == "__main__":
    dry_run()
