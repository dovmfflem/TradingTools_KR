from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from src.exchanges.coinone.api_surface import API_SURFACE
from src.exchanges.coinone.coinone_rest import CoinoneRest
from src.exchanges.coinone.coinone_websocket import CoinoneDataBank, CoinoneMyOrder, CoinonePublicWebSocket


class CoinoneApiSurfaceTest(unittest.TestCase):
    def test_order_lookups_request_optional_user_order_id(self) -> None:
        client = CoinoneRest(access_token="access", secret_key="secret")
        row = {"user_order_id": "synthetic-order"}
        cases = (
            (client.get_order, {"ticker": "BTC-KRW", "order_id": "order"},
             "detail", {"order": row}),
            (client.get_order_detail, {"ticker": "BTC-KRW", "order_id": "order"},
             "detail", {"order": row}),
            (client.list_active_orders, {"ticker": "BTC-KRW"},
             "active_orders", {"active_orders": [row]}),
            (client.list_completed_orders, {"ticker": "BTC-KRW"},
             "completed_orders", {"completed_orders": [row]}),
            (client.list_completed_orders, {},
             "completed_orders/all", {"completed_orders": [row]}),
        )
        for lookup, arguments, endpoint, result in cases:
            with self.subTest(lookup=lookup.__name__, endpoint=endpoint):
                response = Mock(status_code=200, ok=True, headers={})
                response.json.return_value = result
                with patch.object(client._session, "post", return_value=response) as post:
                    self.assertEqual(lookup(**arguments, additional_data=True), result)
                    self.assertTrue(post.call_args.args[0].endswith(f"/v2.1/order/{endpoint}"))
                    self.assertIs(post.call_args.kwargs["json"]["additional_data"], True)

                    lookup(**arguments, additional_data=False)
                    self.assertIs(post.call_args.kwargs["json"]["additional_data"], False)

                    lookup(**arguments)
                    self.assertNotIn("additional_data", post.call_args.kwargs["json"])

    def test_completed_orders_uses_documented_market_endpoint(self) -> None:
        client = CoinoneRest(access_token="access", secret_key="secret")
        calls: list[tuple[str, dict[str, object]]] = []

        def capture(path: str, body: dict[str, object] | None = None) -> dict[str, object]:
            calls.append((path, body or {}))
            return {"completed_orders": []}

        client._request = capture  # type: ignore[method-assign]
        client.list_completed_orders(
            ticker="BTC-KRW",
            size=20,
            from_ts=1_000,
            to_ts=2_000,
        )

        self.assertEqual(calls[0][0], "/v2.1/order/completed_orders")
        self.assertEqual(
            calls[0][1],
            {
                "size": 20,
                "from_ts": 1_000,
                "to_ts": 2_000,
                "quote_currency": "KRW",
                "target_currency": "BTC",
            },
        )

    def test_rest_surface_has_no_missing_entries(self) -> None:
        self.assertEqual(API_SURFACE["modules"]["rest"]["missing"], {})

    def test_rest_declared_methods_exist(self) -> None:
        method_names = [
            "get_range_units",
            "list_markets",
            "get_market",
            "get_orderbook",
            "get_orderbook_parse",
            "get_trades",
            "list_tickers",
            "get_ticker",
            "list_utc_tickers",
            "get_utc_ticker",
            "list_currencies",
            "get_currency",
            "get_candles",
            "get_accounts",
            "get_balance",
            "list_trade_fees",
            "get_trade_fee",
            "get_deposit_address",
            "place_order",
            "cancel_order",
            "cancel_all_orders",
            "get_open_orders",
            "list_all_open_orders",
            "list_open_orders_by_market",
            "get_order",
            "get_order_detail",
            "list_completed_orders",
            "list_krw_transactions",
            "list_coin_transactions",
            "get_coin_transaction",
            "get_withdraw_limit",
            "list_withdraw_addresses",
            "create_coin_withdraw",
            "get_order_reward_markets",
            "list_order_rewards",
        ]
        for method_name in method_names:
            with self.subTest(method=method_name):
                self.assertTrue(hasattr(CoinoneRest, method_name))

    def test_websocket_declared_methods_exist(self) -> None:
        self.assertEqual(API_SURFACE["modules"]["public_websocket"]["missing"], {})
        self.assertEqual(API_SURFACE["modules"]["private_websocket"]["missing"], {})

        public_methods = [
            "connect",
            "close",
            "send_request",
            "ping",
            "subscribe",
            "unsubscribe",
            "subscribe_orderbook",
            "subscribe_ticker",
            "subscribe_trade",
            "subscribe_chart",
            "recv_once",
            "start_listen",
        ]
        for method_name in public_methods:
            with self.subTest(method=method_name):
                self.assertTrue(hasattr(CoinonePublicWebSocket, method_name))

        self.assertTrue(hasattr(CoinoneDataBank, "start"))
        self.assertTrue(hasattr(CoinoneDataBank, "stop"))
        self.assertTrue(hasattr(CoinoneDataBank, "get_data"))
        self.assertTrue(hasattr(CoinoneMyOrder, "subscribe_my_order"))
        self.assertTrue(hasattr(CoinoneMyOrder, "subscribe_my_asset"))

    def test_public_websocket_subscribe_validation(self) -> None:
        client = CoinonePublicWebSocket.__new__(CoinonePublicWebSocket)
        client._ws = object()
        client.sent_payloads = []
        client.send_request = client.sent_payloads.append

        client.subscribe_chart("btc-krw", interval="1m")
        self.assertEqual(client.sent_payloads[-1]["channel"], "CHART")
        self.assertEqual(client.sent_payloads[-1]["topic"]["quote_currency"], "KRW")
        self.assertEqual(client.sent_payloads[-1]["topic"]["target_currency"], "BTC")
        self.assertEqual(client.sent_payloads[-1]["topic"]["interval"], "1m")

        with self.assertRaises(ValueError):
            client.subscribe("UNKNOWN", "btc-krw")
        with self.assertRaises(ValueError):
            client.subscribe("CHART", "btc-krw")


if __name__ == "__main__":
    unittest.main()
