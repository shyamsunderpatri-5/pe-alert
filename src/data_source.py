"""
Live PE history data provider for Nifty Indices.

Fetches genuine historical P/E, P/B, and dividend yield metrics directly from
the official niftyindices.com backend API (BackPage/getpepbHistoricaldataDBtoString).
No dummy or synthetic data is used.
"""

import json
import logging
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests

logger = logging.getLogger(__name__)

# Real live endpoint from niftyindices.com
_NSE_URL = (
    "https://www.niftyindices.com/BackPage/getpepbHistoricaldataDBtoString"
)
_NSE_LANDING = "https://www.niftyindices.com/reports/historical-data"

_NSE_HEADERS = {
    "Content-Type": "application/json; charset=UTF-8",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "X-Requested-With": "XMLHttpRequest",
    "Referer": _NSE_LANDING,
}


def _canonical_index_names(index_name: str) -> tuple[str, str]:
    """
    Ensure the exact casing required by the niftyindices.com backend.
    NSE expects 'name' in uppercase and 'indexName' in Title Case.
    """
    cleaned = index_name.strip()
    upper = cleaned.upper()
    if upper == "NIFTY 500":
        return ("NIFTY 500", "Nifty 500")
    if upper == "NIFTY 50":
        return ("NIFTY 50", "Nifty 50")
    return (upper, cleaned)


def fetch_pe_history(
    index_name: str,
    years: int,
    attempts: int = 3,
    backoff_seconds: int = 5,
    min_rows_per_year: int = 180,
) -> pd.DataFrame:
    """
    Fetch genuine real-world PE history directly from niftyindices.com.

    Parameters
    ----------
    index_name : e.g. "NIFTY 500" or "Nifty 500"
    years : Historical window in years (e.g. 5)
    attempts : Retry attempts before failing
    backoff_seconds : Delay multiplier between retries
    min_rows_per_year : Minimum expected trading days per year to detect truncation

    Returns
    -------
    pd.DataFrame with sorted columns ['DATE', 'pe']

    Raises
    ------
    RuntimeError if the API cannot be reached, returns empty, or returns truncated data.
    """
    # Use the IST calendar date so the window is correct regardless of host timezone
    end = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
    start = end - timedelta(days=365 * years + 10)

    name_field, index_name_field = _canonical_index_names(index_name)

    payload = {
        "cinfo": json.dumps(
            {
                "name": name_field,
                "indexName": index_name_field,
                "startDate": start.strftime("%d-%b-%Y"),
                "endDate": end.strftime("%d-%b-%Y"),
            }
        )
    }

    last_err: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            logger.info(
                "Fetching live PE history from NSE (%s / %s, %dY), attempt %d/%d...",
                name_field,
                index_name_field,
                years,
                attempt,
                attempts,
            )

            resp = requests.post(
                _NSE_URL,
                headers=_NSE_HEADERS,
                json=payload,
                timeout=30,
            )
            resp.raise_for_status()

            raw_text = resp.text.strip()
            if not raw_text or raw_text.startswith("<!DOCTYPE") or raw_text.startswith("<html"):
                raise ValueError("NSE returned HTML instead of data. Check API availability.")

            data = resp.json()
            # If wrapped in ASP.NET 'd' property, unwrap it
            if isinstance(data, dict) and "d" in data:
                rows = json.loads(data["d"]) if isinstance(data["d"], str) else data["d"]
            elif isinstance(data, list):
                rows = data
            else:
                raise ValueError(f"Unexpected response structure: {type(data)}")

            if not rows or not isinstance(rows, list):
                raise RuntimeError(
                    f"Empty response from NSE for {name_field} ({start} to {end}). "
                    "Check index name casing or backend table availability."
                )

            df = pd.DataFrame(rows)
            if "DATE" not in df.columns or "pe" not in df.columns:
                raise KeyError(
                    f"NSE schema changed: expected 'DATE' and 'pe' columns, got: {list(df.columns)}"
                )

            df["DATE"] = pd.to_datetime(df["DATE"].astype(str).str.strip(), format="%d %b %Y")
            df["pe"] = pd.to_numeric(df["pe"], errors="coerce")

            # Drop missing/NaN/non-positive PE entries, de-duplicate dates, sort ascending
            df = df[df["pe"].notna() & (df["pe"] > 0)]
            df = (
                df.drop_duplicates(subset="DATE", keep="last")
                .sort_values("DATE")
                .reset_index(drop=True)
            )

            if df.empty:
                raise ValueError("Parsed records contained no valid numerical PE values.")

            # Minimum row count guard (on CLEAN rows) to prevent silent truncation
            min_expected = years * min_rows_per_year
            if len(df) < min_expected:
                raise RuntimeError(
                    f"Incomplete or truncated data returned from NSE: only {len(df)} valid records "
                    f"for a {years}-year window (minimum expected: {min_expected})."
                )

            logger.info(
                "Successfully fetched %d live PE data points from NSE (latest date: %s, latest PE: %s)",
                len(df),
                df.iloc[-1]["DATE"].strftime("%Y-%m-%d"),
                df.iloc[-1]["pe"],
            )
            return df[["DATE", "pe"]]

        except Exception as exc:
            last_err = exc
            logger.warning("Attempt %d failed: %s", attempt, exc)
            if attempt < attempts:
                time.sleep(backoff_seconds * attempt)

    raise RuntimeError(
        f"Live PE fetch from niftyindices.com failed after {attempts} attempts. Error: {last_err}"
    )
