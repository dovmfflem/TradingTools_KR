import json
import unittest
from pathlib import Path
from unittest.mock import patch

from src.exchanges.binance.binance_futures_rest import BinanceFuturesRest, BinanceFuturesRestError


class BinanceAssetIndexTest(unittest.TestCase):
    def test_single_symbol_public_index(self):
        fixture = json.loads((Path(__file__).parent / "fixtures" / "binance" / "futures" / "asset-index.json").read_text(encoding="utf-8"))
        client = object.__new__(BinanceFuturesRest)
        with patch.object(client, "_request_public", return_value=fixture["response"]) as request:
            self.assertEqual(client.get_asset_index("usdt-usd"), fixture["response"])
            request.assert_called_once_with(fixture["method"], fixture["endpoint"], params=fixture["params"])

    def test_wrong_symbol_and_aggregate_response_are_not_used(self):
        client = object.__new__(BinanceFuturesRest)
        for invalid in ({"symbol": "BTCUSD"}, [{"symbol": "USDTUSD"}], None):
            with self.subTest(invalid=invalid), patch.object(client, "_request_public", return_value=invalid):
                with self.assertRaises(BinanceFuturesRestError):
                    client.get_asset_index("USDT-USD")
