"""Offline fixtures only. No exchange credentials or requests."""

import json
import unittest
from unittest.mock import Mock, patch

from src.exchanges.bybit.bybit_linear import BybitLinear, LinearError
from src.exchanges.binance.binance_spot_rest import BinanceSpotRest, BinanceSpotRestError


def response(result, code=0):
    reply = Mock(ok=True, status_code=200, is_redirect=False)
    reply.json.return_value = dict(retCode=code, result=result, retMsg="sensitive")
    return reply


class LinearTests(unittest.TestCase):
    def setUp(self):
        self.client = BybitLinear("fixture", "fixture")
        self.addCleanup(self.client.close)
        self.http = self.client.transport._session = Mock()

    def test_account_and_paging(self):
        self.http.get.side_effect = [
            response(dict(userID=234, readOnly=1, isMaster=True, apiKey="omit")),
            response(dict(list=[dict(size="1")], nextPageCursor="next/1")),
            response(dict(list=[dict(size="2")])),
        ]
        self.assertEqual(self.client.identity(), dict(uid="234", readOnly=True, master=True))
        self.assertEqual(len(self.client.positions()), 2)
        params = self.http.get.call_args.kwargs
        self.assertEqual(params["params"]["cursor"], "next/1")
        self.assertFalse(params["allow_redirects"])
        self.assertEqual(params["timeout"], 3)

    def test_paging_never_returns_a_truncated_account(self):
        self.http.get.return_value = response(dict(list=[], nextPageCursor="same"))
        with self.assertRaisesRegex(LinearError, "REPEATED_CURSOR"):
            self.client.open_orders()
        self.assertEqual(self.http.get.call_count, 2)
        with patch("src.exchanges.bybit.bybit_linear.time.monotonic", side_effect=[0, 13]):
            with self.assertRaisesRegex(LinearError, "TIMEOUT"):
                self.client.positions()
        self.assertEqual(self.http.get.call_count, 2)

    def test_short_and_close_are_explicit_ioc(self):
        self.http.request.return_value = response(dict(orderId="id", orderLinkId="order"))
        for close in (True, False):
            self.client.short_ioc("CPUSDT", "1.23", "2", "order", reduce_only=close, position_idx=2)
            req = self.http.request.call_args.kwargs
            self.assertFalse(req["allow_redirects"])
            body = json.loads(req["data"])
            self.assertEqual(
                (body["timeInForce"], body["reduceOnly"], body["side"], body["positionIdx"]),
                ("IOC", close, "Buy" if close else "Sell", 2),
            )
        with self.assertRaises(ValueError):
            self.client.short_ioc("CPUSDT", "1", "2", "order", reduce_only=True, position_idx=1)
        self.assertEqual(self.http.request.call_count, 2)

    def test_partial_ioc_confirmation_deduplicates_and_waits_for_history(self):
        order = dict(
            orderId="order",
            orderLinkId="client",
            symbol="CPUSDT",
            side="Buy",
            qty="10",
            reduceOnly=True,
            positionIdx=2,
            timeInForce="IOC",
            orderStatus="Cancelled",
            cumExecQty="4.5",
        )
        fill = dict(
            orderId="order", execType="Trade", execId="fill", symbol="CPUSDT", side="Buy", execQty="4.5"
        )
        self.client.orders = Mock(side_effect=[[], [order], [order], [order], [order]])
        self.client.executions = Mock(
            side_effect=[[], [fill, fill], [fill, {**fill, "execQty": "3"}], [{**fill, "orderId": "other"}]]
        )

        def read():
            return self.client.confirmed_short(
                "CPUSDT", "client", reduce_only=True, position_idx=2, quantity="10"
            )

        self.assertIsNone(read())
        self.assertIsNone(read())
        result = read()
        self.assertEqual((result["filled"], result["remaining"], len(result["fills"])), ("4.5", "5.5", 1))
        with self.assertRaisesRegex(LinearError, "CONFLICTING_EXECUTION"):
            read()
        with self.assertRaisesRegex(LinearError, "UNEXPECTED_EXECUTION"):
            read()
        self.http.request.assert_not_called()

    def test_uncertain_post_is_not_repeated(self):
        self.http.request.side_effect = [TimeoutError("sensitive"), response({}, 10006), response({})]
        for i in range(3):
            with self.assertRaises(LinearError) as e:
                self.client.short_ioc("CPUSDT", 1, 2, "x", reduce_only=False, position_idx=0)
            self.assertTrue(e.exception.outcome_unknown)
            self.assertEqual(e.exception.rate_limited, i == 1)
            self.assertNotIn("sensitive", str(e.exception))
            self.assertEqual(self.http.request.call_count, i + 1)

    def test_deposit_network_and_history(self):
        self.http.get.side_effect = [
            response(
                dict(rows=[dict(coin="USDT", chains=[dict(chain="TRX", chainDeposit="1", depositMin="5")])])
            ),
            response(dict(coin="USDT", chains=[dict(chain="TRX", addressDeposit="test", tagDeposit="")])),
            response(dict(rows=[dict(txID="t")])),
        ]
        self.assertEqual(self.client.deposit_route("TRX")["address"], "test")
        self.assertEqual(self.client.deposits("t"), [{"txID": "t"}])

    def test_binance_withdrawal_no_replay_or_redirect(self):
        b = BinanceSpotRest("fixture", "fixture")
        self.addCleanup(b._session.close)
        b._session = Mock()
        reply = Mock(status_code=400, ok=False)
        reply.json.return_value = {"code": -1021}
        b._session.request.return_value = reply
        with self.assertRaises(BinanceSpotRestError):
            b.create_withdraw(coin="USDT", amount="20", network="TRX", address="fixture", wallet_type=0)
        self.assertEqual(b._session.request.call_count, 1)
        self.assertEqual(b._session.request.call_args.kwargs["params"]["walletType"], 0)
        self.assertFalse(b._session.request.call_args.kwargs["allow_redirects"])
