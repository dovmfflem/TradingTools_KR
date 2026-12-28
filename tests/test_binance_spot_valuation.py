import unittest
from unittest.mock import Mock, patch

from src.exchanges.binance.binance_futures_rest import BinanceFuturesRest
from src.exchanges.binance.binance_spot_rest import BinanceSpotRest, BinanceSpotRestError


class SpotMarketValuationTest(unittest.TestCase):
    def setUp(self):
        self.client = BinanceFuturesRest("fixture", "fixture")
        self.addCleanup(self.client._session.close)
        session = patch("src.exchanges.binance.binance_spot_rest.requests.Session")
        self.session = session.start().return_value
        self.addCleanup(session.stop)
        self.response = Mock(ok=True)
        self.session.request.return_value = self.response

    def test_spot_books_are_public_and_batched(self):
        rows = [{"symbol":"MANTRAUSDT","bidPrice":"0.10","bidQty":"5"}]
        self.response.json.return_value = rows
        self.assertEqual(self.client.get_spot_book_tickers(), rows)
        self.session.request.assert_called_once_with(method="GET", url="https://api.binance.com/api/v3/ticker/bookTicker",
                                                     params=None, timeout=(2,3))
        self.session.close.assert_called_once()

    def test_exact_previous_completed_minute_in_utc(self):
        self.response.json.return_value = [[60000, "0", "0", "0", "0.1", "1", 119999]]
        self.assertEqual(self.client.get_spot_minute_close("MANTRAUSDT", before_ms=135000), "0.1")
        self.session.request.assert_called_once_with(method="GET", url="https://api.binance.com/api/v3/klines",
            params=dict(symbol="MANTRAUSDT", interval="1m", startTime=60000, endTime=119999, limit=1), timeout=(2,3))

    def test_absent_malformed_or_wrong_time_never_substitutes_other_prices(self):
        self.response.json.return_value = []
        self.assertIsNone(self.client.get_spot_minute_close("MANTRAUSDT", before_ms=120000))
        for output in ([[]], [[0,"0","0","0","1","1",59999]], [[120000,"0","0","0","1","1",179999]]):
            self.response.json.return_value = output
            with self.assertRaises(BinanceSpotRestError):
                self.client.get_spot_minute_close("MANTRAUSDT", before_ms=120000)

    def test_timeout_and_rate_limit_no_retry(self):
        self.response.ok = False
        self.response.status_code = 429
        self.response.json.return_value = {"code":-1003}
        with self.assertRaises(BinanceSpotRestError) as raised:
            self.client.get_spot_book_tickers()
        self.assertEqual(raised.exception.status_code, 429)
        self.client.request_deadline = 1
        with patch("src.exchanges.arbitrage_timeout.time.monotonic", return_value=2), self.assertRaises(TimeoutError):
            self.client.get_spot_minute_close("MANTRAUSDT", before_ms=120000)
        self.session.request.assert_called_once()
