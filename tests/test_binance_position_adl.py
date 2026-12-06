from unittest import TestCase
from unittest.mock import Mock

from src.exchanges.binance.binance_futures_rest import BinanceFuturesRest, BinanceFuturesRestError


class BinancePositionAdlTest(TestCase):
    def test_bulk_quantile_uses_signed_endpoint_without_timestamp_retry(self):
        client = BinanceFuturesRest.__new__(BinanceFuturesRest)
        rows = [{"symbol": "ETHUSDT", "adlQuantile": {"BOTH": 4}}]
        client._request_signed = Mock(return_value=rows)
        self.assertEqual(client.get_position_adl_quantiles(), rows)
        client._request_signed.assert_called_once_with(
            "GET", "/fapi/v1/adlQuantile", params=None, retry_timestamp_error=False,
        )

    def test_invalid_signed_response_is_not_a_valid_snapshot(self):
        client = BinanceFuturesRest.__new__(BinanceFuturesRest)
        client._request_signed = Mock(return_value=[None])
        with self.assertRaises(BinanceFuturesRestError):
            client.get_position_adl_quantiles()
