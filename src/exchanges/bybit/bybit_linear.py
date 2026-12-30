"""Bounded, single-attempt Bybit V5 linear perpetual operations."""

import re
import time
from decimal import Decimal
from uuid import UUID

from .bybit_spot_rest import BybitSpotRest, BybitSpotRestError


class LinearError(RuntimeError):
    def __init__(self, code, unknown=False):
        self.code = code
        self.outcome_unknown = unknown
        self.rate_limited = code in (429, 10006, 10429)
        super().__init__(f"BYBIT_LINEAR_{code}")


def positive(value):
    number = Decimal(str(value))
    if (
        not number.is_finite()
        or number <= 0
        or number > Decimal("1e24")
        or number.as_tuple().exponent < -24
    ):
        raise ValueError("Positive amount required")
    return format(number, "f")


def order_key(symbol, identifier):
    if not re.fullmatch(r"[A-Z0-9]{1,30}USDT", symbol) or not re.fullmatch(
        r"[A-Za-z0-9_-]{1,36}", identifier
    ):
        raise ValueError("Invalid linear order key")
    return dict(category="linear", symbol=symbol, orderLinkId=identifier)


class BybitLinear:
    def __init__(self, api_key, secret_key, *, timeout_seconds=3):
        if not 0 < timeout_seconds <= 15:
            raise ValueError("Invalid timeout")
        self.transport = BybitSpotRest(api_key, secret_key, timeout_seconds=timeout_seconds)

    def close(self):
        self.transport._session.close()

    def _call(self, path, *, write=False, **params):
        try:
            result = self.transport._request_signed(
                "POST" if write else "GET",
                "/v5/" + path,
                **({"body": params} if write else {"params": params}),
            )
        except BybitSpotRestError as exc:
            raise LinearError(exc.code or "REJECTED", write) from None
        except Exception:
            raise LinearError("TRANSPORT", write) from None
        if (
            not isinstance(result, dict)
            or result.get("retCode") != 0
            or not isinstance(result.get("result"), dict)
        ):
            raise LinearError("INVALID_RESPONSE", write)
        return result["result"]

    def _pages(self, path, *, field="list", **params):
        end = time.monotonic() + 12
        rows, seen = [], set()
        for _ in range(20):
            if time.monotonic() >= end:
                raise LinearError("TIMEOUT")
            page = self._call(path, **params)
            values = page.get(field)
            if not isinstance(values, list) or not all(isinstance(x, dict) for x in values):
                raise LinearError("INVALID_PAGE")
            rows.extend(values)
            cursor = page.get("nextPageCursor")
            if not cursor:
                return rows
            if cursor in seen:
                raise LinearError("REPEATED_CURSOR")
            seen.add(cursor)
            params["cursor"] = cursor
        raise LinearError("PAGE_LIMIT")

    def identity(self):
        data = self._call("user/query-api")
        if not str(data.get("userID", "")).isdigit() or int(data["userID"]) <= 0:
            raise LinearError("INVALID_IDENTITY")
        permissions = data.get("permissions") or {}
        contract = permissions.get("ContractTrade")
        wallet = permissions.get("Wallet")
        writable = str(data.get("readOnly")) == "0"
        return {
            "uid": str(data["userID"]),
            "readOnly": not writable,
            "canTrade": writable
            and isinstance(contract, list)
            and {"Order", "Position"}.issubset(contract),
            "canTransfer": writable and isinstance(wallet, list) and "AccountTransfer" in wallet,
            "master": data.get("isMaster") is True,
        }

    def wallet(self):
        rows = self._pages("account/wallet-balance", accountType="UNIFIED")
        if len(rows) != 1 or rows[0].get("accountType") != "UNIFIED":
            raise LinearError("WALLET_MISSING")
        return rows[0]

    def positions(self):
        return self._pages("position/list", category="linear", settleCoin="USDT", limit=200)

    def contract_position(self, symbol):
        if not re.fullmatch(r"[A-Z0-9]{1,30}USDT", symbol):
            raise ValueError("Invalid symbol")
        return self._pages("position/list", category="linear", symbol=symbol)

    def trade_account(self):
        return self._call("account/info")

    def funding_usdt(self):
        result = self._call("asset/transfer/query-account-coin-balance", accountType="FUND", coin="USDT")
        balance = result.get("balance") or {}
        if result.get("accountType") != "FUND" or balance.get("coin") != "USDT":
            raise LinearError("UNEXPECTED_FUND_ACCOUNT")
        available = Decimal(str(balance["transferBalance"]))
        if not available.is_finite() or available < 0:
            raise LinearError("INVALID_FUND_BALANCE")
        return available

    def open_orders(self):
        return self._pages("order/realtime", category="linear", settleCoin="USDT", openOnly=0, limit=50)

    def orders(self, symbol, identifier, *, history=False):
        return self._pages(
            "order/history" if history else "order/realtime", **order_key(symbol, identifier)
        )

    def executions(self, symbol, identifier):
        return self._pages("execution/list", limit=100, **order_key(symbol, identifier))

    def short_ioc(self, symbol, quantity, price, identifier, *, reduce_only, position_idx):
        if type(reduce_only) is not bool or type(position_idx) is not int or position_idx not in (0, 2):
            raise ValueError("Unsupported position mode")
        result = self._call(
            "order/create",
            write=True,
            **order_key(symbol, identifier),
            side="Buy" if reduce_only else "Sell",
            reduceOnly=reduce_only,
            positionIdx=position_idx,
            orderType="Limit",
            timeInForce="IOC",
            qty=positive(quantity),
            price=positive(price),
        )
        if not result.get("orderId") or result.get("orderLinkId") != identifier:
            raise LinearError("UNCONFIRMED", True)
        return result

    def cancel(self, symbol, identifier):
        return self._call("order/cancel", write=True, **order_key(symbol, identifier))

    def confirmed_short(self, symbol, identifier, *, reduce_only, position_idx, quantity):
        """A missing or delayed history record is not evidence of zero execution."""
        if type(reduce_only) is not bool or type(position_idx) is not int or position_idx not in (0, 2):
            raise ValueError("Unsupported position mode")
        requested = Decimal(positive(quantity))
        side = "Buy" if reduce_only else "Sell"
        rows = self.orders(symbol, identifier, history=True)
        if not rows:
            return None
        if len(rows) != 1:
            raise LinearError("AMBIGUOUS_ORDER")
        row = rows[0]
        if (
            not row.get("orderId")
            or row.get("orderLinkId") != identifier
            or row.get("symbol") != symbol
            or row.get("side") != side
            or row.get("positionIdx") != position_idx
            or row.get("reduceOnly") is not reduce_only
            or row.get("timeInForce") != "IOC"
            or Decimal(positive(row["qty"])) != requested
        ):
            raise LinearError("ORDER_MISMATCH")
        status = row.get("orderStatus")
        if status not in {"Filled", "Cancelled", "Rejected", "PartiallyFilledCanceled"}:
            return None
        executed = Decimal(str(row["cumExecQty"]))
        if (
            not executed.is_finite()
            or not 0 <= executed <= requested
            or (status == "Filled" and executed != requested)
            or (status == "Rejected" and executed != 0)
        ):
            raise LinearError("INVALID_EXECUTED_QUANTITY")
        fills = {}
        for fill in self.executions(symbol, identifier):
            key = fill.get("execId")
            if (
                not key
                or fill.get("orderId") != row["orderId"]
                or fill.get("symbol") != symbol
                or fill.get("side") != side
                or fill.get("execType") != "Trade"
            ):
                raise LinearError("UNEXPECTED_EXECUTION")
            if key in fills and fills[key] != fill:
                raise LinearError("CONFLICTING_EXECUTION")
            fills[key] = fill
        total = sum((Decimal(positive(f["execQty"])) for f in fills.values()), Decimal(0))
        if total > executed:
            raise LinearError("OVERFILL")
        if total < executed:
            return None
        return {
            "orderId": row["orderId"],
            "filled": format(total, "f"),
            "remaining": format(requested - total, "f"),
            "status": status,
            "fills": list(fills.values()),
        }

    def deposits(self, txid):
        if not txid:
            raise ValueError("Transaction ID required")
        return self._pages("asset/deposit/query-record", field="rows", coin="USDT", txID=txid, limit=50)

    def deposit_route(self, chain):
        info = self._call("asset/coin/query-info", coin="USDT")
        details = self._call("asset/deposit/query-address", coin="USDT", chainType=chain)
        networks = [
            c
            for coin in info.get("rows", [])
            if coin.get("coin") == "USDT"
            for c in coin["chains"]
            if c["chain"] == chain
        ]
        targets = [c for c in details.get("chains", []) if c["chain"] == chain]
        if len(networks) != 1 or len(targets) != 1 or details.get("coin") != "USDT":
            raise LinearError("INVALID_DEPOSIT_NETWORK")
        network, target = networks[0], targets[0]
        return dict(
            enabled=network["chainDeposit"] == "1",
            minimum=network.get("depositMin") or "0",
            address=target["addressDeposit"],
            tag=target.get("tagDeposit") or "",
            releaseLimit=target.get("batchReleaseLimit"),
        )

    def fund_to_unified(self, amount, transfer_id):
        return self._call(
            "asset/transfer/inter-transfer",
            write=True,
            transferId=str(UUID(transfer_id)),
            coin="USDT",
            amount=positive(amount),
            fromAccountType="FUND",
            toAccountType="UNIFIED",
        )

    def internal_transfers(self, transfer_id):
        return self._pages("asset/transfer/query-inter-transfer-list", transferId=str(UUID(transfer_id)))

    def settlements(self, start_ms, end_ms):
        if not 0 < end_ms - start_ms < 7 * 86400000:
            raise ValueError("Use bounded settlement intervals")
        return self._pages(
            "account/transaction-log",
            accountType="UNIFIED",
            category="linear",
            currency="USDT",
            type="SETTLEMENT",
            startTime=start_ms,
            endTime=end_ms,
            limit=50,
        )
