from unittest import TestCase
from unittest.mock import Mock

from src.exchanges.binance.binance_futures_rest import BinanceAdlResponseError, BinanceFuturesRest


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
        with self.assertRaises(BinanceAdlResponseError):
            client.get_position_adl_quantiles()

    def test_individual_object_is_normalized_only_for_the_requested_symbol(self):
        client = BinanceFuturesRest.__new__(BinanceFuturesRest)
        row = {"symbol": "MEUSDT", "adlQuantile": {"BOTH": 4}}
        client._request_signed = Mock(return_value=row)
        self.assertEqual(client.get_position_adl_quantiles("me-usdt"), [row])
        client._request_signed.assert_called_once_with(
            "GET", "/fapi/v1/adlQuantile", params={"symbol": "MEUSDT"}, retry_timestamp_error=False,
        )
        with self.assertRaises(BinanceAdlResponseError):
            client.get_position_adl_quantiles("xrp-usdt")
        with self.assertRaises(BinanceAdlResponseError):
            client.get_position_adl_quantiles()
