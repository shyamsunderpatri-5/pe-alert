"""Unit tests for data_source.fetch_pe_history with mocked HTTP."""

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# Allow importing from src/
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from data_source import fetch_pe_history, _canonical_index_names


class TestFetchPeHistory:
    def test_canonical_casing(self):
        assert _canonical_index_names("Nifty 500") == ("NIFTY 500", "Nifty 500")
        assert _canonical_index_names("nifty 500") == ("NIFTY 500", "Nifty 500")
        assert _canonical_index_names("NIFTY 50") == ("NIFTY 50", "Nifty 50")

    @patch("data_source.requests.post")
    def test_fetch_success_direct_list(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        # 2 records, set min_rows_per_year=1 to pass
        rows = [
            {"DATE": "18 Oct 2026", "pe": "21.4"},
            {"DATE": "19 Oct 2026", "pe": "21.5"},
        ]
        mock_resp.text = json.dumps(rows)
        mock_resp.json.return_value = rows
        mock_post.return_value = mock_resp

        df = fetch_pe_history("NIFTY 500", years=1, attempts=1, min_rows_per_year=1)
        assert len(df) == 2
        assert list(df.columns) == ["DATE", "pe"]
        assert df.iloc[-1]["pe"] == 21.5

    @patch("data_source.requests.post")
    def test_truncation_guard_raises(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        # Only 5 records returned for a 5-year request
        rows = [{"DATE": "19 Oct 2026", "pe": "21.5"}] * 5
        mock_resp.text = json.dumps(rows)
        mock_resp.json.return_value = rows
        mock_post.return_value = mock_resp

        with pytest.raises(RuntimeError, match="Incomplete or truncated data returned from NSE"):
            fetch_pe_history("NIFTY 500", years=5, attempts=1, min_rows_per_year=180)

    @patch("data_source.requests.post")
    def test_fetch_failure_raises_runtime_error(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 500
        mock_resp.raise_for_status.side_effect = Exception("Server error")
        mock_post.return_value = mock_resp

        with pytest.raises(RuntimeError, match="Live PE fetch from niftyindices.com failed"):
            fetch_pe_history("NIFTY 500", years=1, attempts=2, backoff_seconds=0.01)
