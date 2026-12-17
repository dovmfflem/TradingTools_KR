"""Bithumb spot adapter through the real REST encoder; mock HTTP only."""
import hashlib
import json
import unittest
from unittest.mock import Mock
import jwt
import requests
from src.exchanges.bithumb.bithumb_rest import BithumbRest
from src.exchanges.spot_trading import BithumbSpot


class BithumbSpotRestTests(unittest.TestCase):
    def test_batch_orders_signs_indexed_fields_and_returns_mixed_results(self):
        result = {"batch_orders_response": [{"order_id": "accepted"}, {"name": "rejected"}]}
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(result).encode()
        self.client._session.request = Mock(return_value=response)
        orders = [{"market": "KRW-USDT", "price": "1360"}, {"market": "KRW-BTC", "price": 1234}]
        self.assertEqual(self.client.place_orders(orders), result)
        request = self.client._session.request.call_args.kwargs
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["url"], "https://api.bithumb.com/v2/orders/batch")
        self.assertEqual(request["json"], {"batch_orders": orders})
        token = request["headers"]["Authorization"].removeprefix("Bearer ")
        claims = jwt.decode(token, self.client.secret_key, algorithms=["HS256"])
        expected = ("batch_orders[0][market]=KRW-USDT&batch_orders[0][price]=1360"
                    "&batch_orders[1][market]=KRW-BTC&batch_orders[1][price]=1234")
        self.assertEqual(claims["query_hash"], hashlib.sha512(expected.encode()).hexdigest())
        self.client.place_orders(orders * 15)
        self.assertEqual(len(self.client._session.request.call_args.kwargs["json"]["batch_orders"]), 30)
        with self.assertRaises(ValueError):
            self.client.place_orders(orders * 16)
        self.assertEqual(self.client._session.request.call_count, 2)

    def test_public_withdrawal_flags_use_unsigned_bulk_endpoint(self):
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"status":"0000","data":{"BTC":{"withdrawal_status":1}}}'
        self.client._session.request = Mock(return_value=response)
        self.assertEqual(self.client.list_public_asset_statuses(), {"BTC": {"withdrawal_status": 1}})
        self.client._session.request.assert_called_once_with(
            method="GET", url="https://api.bithumb.com/public/assetsstatus/ALL",
            headers={"accept": "application/json"}, params=None, timeout=3, allow_redirects=False)
        response._content = b'{"status":"5100","data":{}}'
        with self.assertRaisesRegex(RuntimeError, "INVALID_ASSET_STATUS_RESPONSE"):
            self.client.list_public_asset_statuses()

    def setUp(self):
        self.client = BithumbRest("fixture-key", "fixture-secret", timeout_seconds=3)
        self.addCleanup(self.client._session.close)
        self.adapter = BithumbSpot(self.client)
        self.calls = []
        self.client._session.request = Mock(side_effect=self.http)

    def http(self, **request):
        self.calls.append(request)
        self.assertEqual(request["timeout"], 3)
        self.assertFalse(request["allow_redirects"])
        path = request["url"].removeprefix("https://api.bithumb.com")
        body, params = request["json"] or {}, request["params"] or {}
        if path == "/v1/orders/chance":
            self.assertEqual(params["market"], "KRW-USDT")
            data = {"bid_fee": "0.0004", "ask_fee": "0.0004", "market": {
                "state": "active", "bid": {"min_total": "5000"}, "ask": {"min_total": "5000"}}}
        elif path == "/v2/orders":
            self.assertEqual(body["market"], "KRW-USDT")
            self.assertEqual(body["client_order_id"], "intent-1")
            self.assertEqual((body["order_type"], body["price"], body["volume"]), ("limit", "1360", "5"))
            data = {"order_id": "order-1", "client_order_id": "intent-1"}
        elif path == "/v1/order":
            self.assertTrue(params.get("uuid") == "order-1" or params.get("client_order_id") == "intent-1")
            data = {"uuid": "order-1", "client_order_id": "intent-1", "market": "KRW-USDT", "side": "bid",
                    "volume": "5", "executed_volume": "0", "state": "wait"}
        elif path == "/v2/order":
            self.assertEqual(params["order_id"], "order-1")
            data = {"order_id": "order-1"}
        else:
            self.fail(path)
        response = requests.Response()
        response.status_code = 201 if request["method"] == "POST" else 200
        response._content = json.dumps(data).encode()
        return response

    def test_policy_sends_canonical_market_over_http(self):
        self.adapter.policy("KRW-USDT").validate("buy", "1360", "5")

    def test_submit_lookup_and_cancel_use_real_rest_contract(self):
        self.assertEqual(self.adapter.submit("KRW-USDT", "buy", "1360", "5", "intent-1"), "order-1")
        self.assertEqual(self.adapter.lookup("KRW-USDT", order_id="order-1").id, "order-1")
        self.assertEqual(self.adapter.lookup("KRW-USDT", client_id="intent-1").client_id, "intent-1")
        self.adapter.cancel("KRW-USDT", "order-1")
        self.assertEqual([c["method"] for c in self.calls], ["POST", "GET", "GET", "DELETE"])

    def test_v2_order_id_is_acknowledged_without_uuid(self):
        client = Mock()
        client.place_order.return_value = {"order_id": "v2-order"}
        self.assertEqual(BithumbSpot(client).submit("KRW-USDT", "sell", "1360", "5", "intent-1"), "v2-order")

    def test_batch_cancel_uses_one_identifier_type_and_signs_array(self):
        self.client._request = Mock(return_value={"batch_orders_response": []})
        for singular in ("order_id", "client_order_id"):
            with self.subTest(identifier=singular):
                self.client.cancel_orders([{singular: "first"}, {singular: "second"}])
                body = {f"{singular}s": ["first", "second"]}
                self.client._request.assert_called_with("POST", "/v2/orders/cancel", json_body=body)
                self.assertEqual(self.client._build_query_string(body),
                                 f"{singular}s[]=first&{singular}s[]=second")
        for invalid in ([{"order_id": "first"}, {"client_order_id": "second"}],
                        [{"order_id": "first"}] * 31):
            with self.assertRaises(ValueError):
                self.client.cancel_orders(invalid)
        self.assertEqual(self.client._request.call_count, 2)
