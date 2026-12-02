from __future__ import annotations

import unittest
from unittest.mock import Mock

from src.exchanges.binance.api_surface import API_SURFACE
from src.exchanges.binance.binance_futures_rest import BinanceFuturesRest
from src.exchanges.binance.binance_spot_rest import BinanceSpotRest


class BinanceApiSurfaceTest(unittest.TestCase):
    def test_all_futures_24h_tickers_use_public_endpoint(self) -> None:
        client = BinanceFuturesRest(api_key="fixture", secret_key="fixture")
        self.addCleanup(client._session.close)
        rows = [{"symbol": "BTCUSDT", "lastPrice": "100", "quoteVolume": "1000"}]
        client._request_public = Mock(return_value=rows)
        self.assertEqual(client.get_24h_tickers(), rows)
        client._request_public.assert_called_once_with("GET", "/fapi/v1/ticker/24hr")
        client._request_public.return_value = {}
        with self.assertRaisesRegex(Exception, "Invalid 24h ticker response"):
            client.get_24h_tickers()

    def test_futures_open_orders_optional_symbol_preserves_named_call(self) -> None:
        client = BinanceFuturesRest(api_key="fixture", secret_key="fixture")
        client._request_signed = Mock(return_value=[{"orderId": "fixture"}])
        self.assertEqual(client.get_open_orders(), [{"orderId": "fixture"}])
        client._request_signed.assert_called_once_with("GET", "/fapi/v1/openOrders", params={})
        client._request_signed.reset_mock()
        self.assertEqual(client.get_open_orders("eth-usdt"), [{"orderId": "fixture"}])
        client._request_signed.assert_called_once_with("GET", "/fapi/v1/openOrders", params={"symbol": "ETHUSDT"})

    def test_futures_open_orders_failure_propagates_without_retry(self) -> None:
        client = BinanceFuturesRest(api_key="fixture", secret_key="fixture")
        client._request_signed = Mock(side_effect=TimeoutError("fixture timeout"))
        with self.assertRaises(TimeoutError):
            client.get_open_orders()
        self.assertEqual(client._request_signed.call_count, 1)

    def test_surface_has_no_missing_entries(self) -> None:
        self.assertEqual(API_SURFACE["modules"]["spot_rest"]["missing"], {})
        self.assertEqual(API_SURFACE["modules"]["futures_rest"]["missing"], {})

    def test_spot_declared_methods_exist(self) -> None:
        for method_name in ("from_info_yaml", "from_config", "get_account", "get_balances"):
            with self.subTest(method=method_name):
                self.assertTrue(hasattr(BinanceSpotRest, method_name))

    def test_futures_declared_methods_exist(self) -> None:
        for method_name in (
            "from_info_yaml",
            "from_config",
            "get_balances",
            "get_balances_v2",
            "get_user_trades",
        ):
            with self.subTest(method=method_name):
                self.assertTrue(hasattr(BinanceFuturesRest, method_name))

    def test_futures_user_trades_queries_symbol_and_order_id(self) -> None:
        client = BinanceFuturesRest(api_key="api", secret_key="secret")
        calls = []

        def fake_request(method, path, *, params=None, **_kwargs):
            calls.append((method, path, params))
            return [{"orderId": 123, "commission": "0.01"}]

        client._request_signed = fake_request

        result = client.get_user_trades("eth-usdt", "123")

        self.assertEqual(result, [{"orderId": 123, "commission": "0.01"}])
        self.assertEqual(
            calls,
            [("GET", "/fapi/v1/userTrades", {"symbol": "ETHUSDT", "orderId": 123})],
        )

    def test_futures_order_supports_client_order_identity_for_submit_and_lookup(self) -> None:
        client = BinanceFuturesRest(api_key="api", secret_key="secret")
        calls = []

        def fake_request(method, path, *, params=None, **_kwargs):
            calls.append((method, path, params))
            return {"orderId": 123, "clientOrderId": "gb_test"}

        client._request_signed = fake_request
        client.place_order(
            ticker="eth-usdt",
            side="SELL",
            order_type="MARKET",
            quantity="1.25",
            client_order_id="gb_test",
        )
        client.get_order(None, "eth-usdt", client_order_id="gb_test")

        self.assertEqual(calls[0][2]["newClientOrderId"], "gb_test")
        self.assertEqual(
            calls[1],
            (
                "GET",
                "/fapi/v1/order",
                {"symbol": "ETHUSDT", "origClientOrderId": "gb_test"},
            ),
        )

    def test_spot_balance_parser_returns_list(self) -> None:
        client = BinanceSpotRest(api_key="api", secret_key="secret")
        client.get_account = lambda omit_zero_balances=True: {
            "balances": [
                {"asset": "BTC", "free": "0.1", "locked": "0"},
                "invalid",
            ]
        }
        self.assertEqual(
            client.get_balances(),
            [{"asset": "BTC", "free": "0.1", "locked": "0"}],
        )


if __name__ == "__main__":
    unittest.main()
