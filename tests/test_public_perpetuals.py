import unittest
from unittest.mock import Mock

from src.exchanges.public_perpetuals import PublicPerpetuals


class PublicPerpetualTests(unittest.TestCase):
    def client(self, venue, rows):
        client = PublicPerpetuals(venue, timeout_seconds=3)
        self.addCleanup(client.close)
        response = Mock()
        response.json.return_value = rows if venue == "gate" else {"code": "0" if venue == "okx" else "00000", "data": rows}
        client.session.get = Mock(return_value=response)
        return client, response

    def test_bitget_catalog_excludes_rwa_and_reads_one_public_batch(self):
        base = {"symbolStatus": "normal", "symbolType": "perpetual", "quoteCoin": "USDT", "fundInterval": "8"}
        client, _ = self.client("bitget", [{**base, "baseCoin": "BTC", "symbol": "BTCUSDT"},
                                           {**base, "baseCoin": "TEST", "symbol": "TESTUSDT", "isRwa": "YES"}])
        self.assertEqual(client.markets(), {"BTCUSDT": {"symbol": "BTC", "fundingHours": 8}})
        client.session.get.assert_called_once_with("https://api.bitget.com/api/v2/mix/market/contracts",
                                                   params={"productType": "USDT-FUTURES"}, timeout=3)

    def test_gate_filters_delisting_and_normalizes_funding_seconds(self):
        active = {"name": "BTC_USDT", "status": "trading", "in_delisting": False,
                  "funding_interval": 14400, "funding_next_apply": 1800000000, "funding_rate": "-0.001"}
        client, _ = self.client("gate", [active, {**active, "name": "ETH_USDT", "in_delisting": True}])
        markets = client.markets()
        self.assertEqual(list(markets), ["BTC_USDT"])
        self.assertEqual(markets["BTC_USDT"]["funding"]["nextAt"], 1800000000000)
        self.assertEqual(markets["BTC_USDT"]["funding"]["hours"], 4)

    def test_okx_last_price_volume_conversion_is_flagged_as_estimated(self):
        client, response = self.client("okx", [{"instId": "BTC-USDT-SWAP", "last": "12",
                                                  "bidPx": "11", "askPx": "12", "open24h": "10", "volCcy24h": "3"}])
        value = client.tickers()["BTC-USDT-SWAP"]
        self.assertEqual(value["turnover24h"], 36)
        self.assertTrue(value["turnoverEstimated"])
        self.assertAlmostEqual(value["change24h"], 20)
        response.json.return_value = {"code": "50011", "data": []}
        with self.assertRaisesRegex(ValueError, "REQUEST_REJECTED"):
            client.tickers()
