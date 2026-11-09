import unittest
from unittest.mock import Mock, patch
from src.exchanges.binance.binance_spot_rest import BinanceSpotRest
from src.exchanges.binance.binance_futures_rest import BinanceFuturesRest, BinanceFuturesRestError


class BnbApiTest(unittest.TestCase):
    def test_futures_errors_preserve_status_and_code_without_retry(self):
        for request in ("_request_api_key", "_request_signed"):
            for payload, code in (({"code": -2015, "msg": "fixture rejection"}, -2015), (["fixture"], None)):
                with self.subTest(request=request, payload=payload):
                    client = BinanceFuturesRest("fixture", "fixture")
                    self.addCleanup(client._session.close)
                    response = Mock(ok=False, status_code=403)
                    response.json.return_value = payload
                    client._session.request = Mock(return_value=response)
                    with self.assertRaises(BinanceFuturesRestError) as caught:
                        getattr(client, request)("POST", "/fixture")
                    self.assertEqual(caught.exception.status_code, 403)
                    self.assertEqual(caught.exception.code, code)
                    self.assertEqual(client._session.request.call_count, 1)

    def test_expired_deadline_never_reaches_transport(self):
        client = BinanceFuturesRest("fixture", "fixture")
        client._session.request = Mock()
        client.request_deadline = 10
        with patch("src.exchanges.arbitrage_timeout.time.monotonic", return_value=11):
            with self.assertRaises(TimeoutError): client.get_bnb_burn()
        client._session.request.assert_not_called()

    def test_market_buy_is_quote_sized_with_client_id(self):
        client = BinanceSpotRest("fixture", "fixture")
        client._request_signed = Mock(return_value={"orderId": 1})
        client.market_buy_quote("BNBUSDT", "10", client_order_id="bnb-fixture")
        args, kw = client._request_signed.call_args
        self.assertEqual(args, ("POST", "/api/v3/order"))
        self.assertEqual(kw["params"]["quoteOrderQty"], "10")
        self.assertEqual(kw["params"]["newClientOrderId"], "bnb-fixture")
        self.assertNotIn("quantity", kw["params"])

    def test_purchase_transport_failure_is_not_retried(self):
        client = BinanceSpotRest("fixture", "fixture")
        client._request_signed = Mock(side_effect=TimeoutError("fixture"))
        with self.assertRaises(TimeoutError): client.market_buy_quote("BNBUSDT", "10", client_order_id="bnb-fixture")
        self.assertEqual(client._request_signed.call_count, 1)

    def test_main_transfer_and_query_use_user_wallet_endpoint(self):
        client = BinanceSpotRest("fixture", "fixture")
        client._request_signed = Mock(return_value={})
        client.user_universal_transfer(transfer_type="MAIN_UMFUTURE", asset="BNB", amount="0.1")
        self.assertEqual(client._request_signed.call_args.args, ("POST", "/sapi/v1/asset/transfer"))
        client.list_user_transfer_history(transfer_type="MAIN_UMFUTURE", start_time=1, end_time=2)
        self.assertEqual(client._request_signed.call_args.args, ("GET", "/sapi/v1/asset/transfer"))

    def test_burn_requires_boolean_and_income_pages_are_preserved(self):
        client = BinanceFuturesRest("fixture", "fixture")
        client._request_signed = Mock(return_value={"feeBurn": True})
        with self.assertRaises(ValueError): client.set_bnb_burn("true")
        client.set_bnb_burn(True)
        self.assertEqual(client._request_signed.call_args.kwargs["params"], {"feeBurn": "true"})
        client.get_commission_income(start_time=1, end_time=2, page=3)
        self.assertEqual(client._request_signed.call_args.kwargs["params"]["page"], 3)


if __name__ == "__main__": unittest.main()
