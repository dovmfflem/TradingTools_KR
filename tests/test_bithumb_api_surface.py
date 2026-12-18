from __future__ import annotations

import json
import unittest
from unittest.mock import Mock, patch

import requests

from src.exchanges.bithumb.api_surface import API_SURFACE
from src.exchanges.bithumb.bithumb_rest import BithumbRest
from src.exchanges.bithumb.bithumb_websocket import (
    BithumbDataBank,
    BithumbMyOrder,
    BithumbPublicWebSocket,
)
from examples.bithumb_exchange_test import _find_deposit_address_pair


class BithumbApiSurfaceTest(unittest.TestCase):
    def test_trade_id_matches_websocket_and_round_trips_as_cursor(self) -> None:
        trade_id = 1_793_597_458_418_411
        client = BithumbRest(api_key="api", secret_key="secret")
        self.addCleanup(client._session.close)
        first_page = requests.Response()
        first_page.status_code = 200
        first_page._content = json.dumps([{"market": "KRW-BTC", "sequential_id": trade_id}]).encode()
        next_page = requests.Response()
        next_page.status_code = 200
        next_page._content = b"[]"

        with patch.object(client._session, "request", side_effect=[first_page, next_page]) as request:
            cursor_id = client.get_trades("BTC-KRW", count=1)[-1]["sequential_id"]
            self.assertEqual(cursor_id, trade_id)
            self.assertIsInstance(cursor_id, int)
            self.assertEqual(client.get_trades("BTC-KRW", count=1, cursor=str(cursor_id)), [])
            self.assertEqual(request.call_args.kwargs["url"], "https://api.bithumb.com/v1/trades/ticks")
            self.assertEqual(request.call_args.kwargs["params"], {
                "market": "KRW-BTC", "count": 1, "cursor": "1793597458418411",
            })

        stream = BithumbPublicWebSocket()
        self.addCleanup(stream.close)
        stream._ws = Mock()
        for field, frame in (
            ("sequential_id", {"type": "trade", "code": "KRW-BTC", "sequential_id": trade_id}),
            ("sid", {"ty": "trade", "cd": "KRW-BTC", "sid": trade_id}),
        ):
            with self.subTest(field=field):
                stream._ws.recv.return_value = json.dumps(frame)
                self.assertEqual(stream.recv_once()[field], cursor_id)

    def test_get_ticker_batches_at_documented_market_limit(self) -> None:
        client = BithumbRest(api_key="api", secret_key="secret")
        tickers = tuple(f"SYMBOL{index}-KRW" for index in range(201))
        markets = [f"KRW-SYMBOL{index}" for index in range(201)]
        responses = [[{"market": market} for market in batch] for batch in (markets[:200], markets[200:])]
        with patch.object(client, "_public_request", side_effect=responses) as request:
            self.assertEqual(client.get_ticker(tickers), responses[0] + responses[1])
        self.assertEqual(
            [(call.args, call.kwargs["params"]["markets"]) for call in request.call_args_list],
            [(("GET", "/v1/ticker"), ",".join(markets[:200])),
             (("GET", "/v1/ticker"), markets[200])],
        )

    def test_private_array_query_hash_keeps_bracket_notation(self) -> None:
        self.assertEqual(
            BithumbRest._build_query_string(
                {
                    "market": "KRW-BTC",
                    "states[]": ["done", "cancel"],
                    "limit": 20,
                }
            ),
            "market=KRW-BTC&states[]=done&states[]=cancel&limit=20",
        )

    def test_deposit_address_pair_prefers_requested_pair(self) -> None:
        addresses = [
            {"currency": "USDT", "net_type": "TRX"},
            {"currency": "BTC", "net_type": "BTC"},
        ]

        self.assertEqual(
            _find_deposit_address_pair(
                addresses,
                preferred_currency="BTC",
                preferred_net_type="BTC",
            ),
            {"currency": "BTC", "net_type": "BTC"},
        )

    def test_deposit_address_pair_returns_none_when_requested_pair_is_missing(self) -> None:
        addresses = [
            {"currency": "USDT", "net_type": "TRX"},
            {"currency": "ETH", "net_type": "ETH"},
        ]

        self.assertIsNone(
            _find_deposit_address_pair(
                addresses,
                preferred_currency="BTC",
                preferred_net_type="BTC",
            )
        )

    def test_surface_has_no_missing_entries(self) -> None:
        for module in API_SURFACE["modules"].values():
            self.assertEqual(module["missing"], {})

    def test_rest_declared_methods_exist(self) -> None:
        method_names = [
            "list_trading_pairs",
            "get_minute_candles",
            "get_day_candles",
            "get_week_candles",
            "get_month_candles",
            "get_trades",
            "get_ticker",
            "get_orderbook",
            "get_orderbook_parse",
            "list_warning_markets",
            "list_notices",
            "list_deposit_withdraw_fees",
            "get_accounts",
            "get_order",
            "list_orders",
            "get_open_orders",
            "get_order_chance",
            "place_order",
            "cancel_order",
            "place_orders",
            "cancel_orders",
            "create_twap_order",
            "cancel_twap_order",
            "list_twap_orders",
            "get_withdraw_chance",
            "list_withdraw_addresses",
            "get_withdraw",
            "list_coin_withdraws",
            "list_krw_withdraws",
            "create_coin_withdraw",
            "create_krw_withdraw",
            "cancel_coin_withdraw",
            "list_deposit_addresses",
            "get_deposit_address",
            "create_deposit_address",
            "get_deposit",
            "list_coin_deposits",
            "list_krw_deposits",
            "create_krw_deposit",
            "list_wallet_statuses",
            "list_api_keys",
        ]
        for method_name in method_names:
            with self.subTest(method=method_name):
                self.assertTrue(hasattr(BithumbRest, method_name))

    def test_websocket_declared_methods_exist(self) -> None:
        self.assertTrue(hasattr(BithumbDataBank, "start"))
        self.assertTrue(hasattr(BithumbDataBank, "stop"))
        self.assertTrue(hasattr(BithumbDataBank, "get_data"))
        for method_name in [
            "connect",
            "send_request",
            "recv_once",
            "start_listen",
            "close",
            "subscribe_orderbook",
            "subscribe_ticker",
            "subscribe_trade",
            "subscribe_candle",
        ]:
            with self.subTest(method=method_name):
                self.assertTrue(hasattr(BithumbPublicWebSocket, method_name))
        self.assertTrue(hasattr(BithumbMyOrder, "subscribe_my_order"))
        self.assertTrue(hasattr(BithumbMyOrder, "subscribe_my_asset"))

    def test_twap_parameter_validation(self) -> None:
        client = BithumbRest(api_key="api", secret_key="secret")

        with self.assertRaises(ValueError):
            client.create_twap_order(
                ticker="btc-krw",
                side="bid",
                duration=299,
                frequency=15,
                price="6000",
            )

        with self.assertRaises(ValueError):
            client.create_twap_order(
                ticker="btc-krw",
                side="ask",
                duration=300,
                frequency=17,
                volume="0.001",
            )

        with self.assertRaises(ValueError):
            client.list_twap_orders(limit=101)


if __name__ == "__main__":
    unittest.main()
