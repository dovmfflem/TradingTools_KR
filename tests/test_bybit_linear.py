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
        self.assertEqual(
            self.client.identity(),
            dict(uid="234", readOnly=True, master=True, canTrade=False, canTransfer=False),
        )
        self.assertEqual(len(self.client.positions()), 2)
        params = self.http.get.call_args.kwargs
        self.assertEqual(params["params"]["cursor"], "next/1")
        self.assertFalse(params["allow_redirects"])
        self.assertEqual(params["timeout"], 3)

    def test_trade_and_transfer_are_independent(self):
        for permissions, trade, transfer in [
            ({"ContractTrade": ["Order", "Position"]}, True, False),
            ({"ContractTrade": ["Position"], "Wallet": ["AccountTransfer"]}, False, True),
            ({"Wallet": ["Withdraw"]}, False, False),
        ]:
            self.http.get.return_value = response(dict(userID=234, readOnly=0, permissions=permissions))
            key = self.client.identity()
            self.assertEqual((key["canTrade"], key["canTransfer"]), (trade, transfer))

    def test_public_book_and_position_contract(self):
        from src.exchanges.bybit.bybit_futures_public import BybitFuturesPublic

        api = BybitFuturesPublic()
        self.addCleanup(api.close)
        api._client._request_public = Mock(
            side_effect=[
                dict(retCode=0, result=dict(list=[dict(symbol="CPUSDT")])),
                dict(retCode=0, result=dict(s="CPUSDT", a=[["1", "3"]], b=[["0.9", "4"]])),
            ]
        )
        self.assertEqual(api.instrument("CPUSDT")["symbol"], "CPUSDT")
        self.assertEqual(api.orderbook("CPUSDT")["a"][0][1], "3")
        self.http.get.side_effect = [
            response(dict(marginMode="REGULAR_MARGIN")),
            response(dict(list=[dict(symbol="CPUSDT")])),
        ]
        self.assertEqual(self.client.trade_account()["marginMode"], "REGULAR_MARGIN")
        self.assertEqual(self.client.contract_position("CPUSDT")[0]["symbol"], "CPUSDT")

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

    def test_internal_transfer_contract(self):
        key = "e1845837-c431-4666-8654-35caae8c22b8"
        self.http.get.side_effect = [
            response(dict(accountType="FUND", balance=dict(coin="USDT", transferBalance="42"))),
            response(dict(list=[dict(transferId=key, status="SUCCESS")])),
            response(dict(accountType="UNIFIED", balance=dict(coin="USDT", transferBalance="42"))),
        ]
        self.http.request.return_value = response(dict(transferId=key))
        self.assertEqual(self.client.funding_usdt(), 42)
        self.client.fund_to_unified("4", key)
        self.assertEqual(
            json.loads(self.http.request.call_args.kwargs["data"]),
            dict(transferId=key, coin="USDT", amount="4", fromAccountType="FUND", toAccountType="UNIFIED"),
        )
        self.assertEqual(self.client.internal_transfers(key)[0]["status"], "SUCCESS")
        with self.assertRaises(LinearError):
            self.client.funding_usdt()
        self.http.request.assert_called_once()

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
