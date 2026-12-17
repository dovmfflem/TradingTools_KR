"""Korbit Open API v2. Secrets stay here; requests have no automatic retries.

Reference: https://docs.digitalx.miraeasset.com/llms-full.txt (2026-09-25).
Default HTTP timeout is (3s connect, 3s read), configurable with a finite requests
timeout. Explicit urllib3 total budgets include signing/time-sync overhead.
The parent job still owns its absolute deadline.
Signed calls never follow redirects or expose URLs/response bodies in errors.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import math
import re
import time
from urllib.parse import urlencode

import requests
from ..api_error import ExchangeRequestError, ExchangeResponseMixin, response_metadata, reject_retrying_transport
from ..arbitrage_timeout import bounded_timeout, after_signing

BASE_URL = "https://api.digitalx.miraeasset.com"
PRIVATE_WS_URL = "wss://ws-api.digitalx.miraeasset.com/v2/private"


class KorbitRestError(ExchangeRequestError):
    pass


class KorbitRest(ExchangeResponseMixin):
    def __init__(self, access, secret, *, session=None, timeout_seconds=(3, 3)):
        self.access, self.secret = access, secret
        self._session = session or requests.Session()
        self._server_time = None
        self._synced_at = 0.0
        self.timeout_seconds = timeout_seconds

    @property
    def timeout_seconds(self):
        return self._timeout_seconds

    @timeout_seconds.setter
    def timeout_seconds(self, value):
        self._timeout_seconds = bounded_timeout(value)

    def timestamp(self):
        if self._server_time is None or time.monotonic() - self._synced_at > 30:
            data = self.request("GET", "/v2/time", private=False)
            self._server_time = int(data["time"])
            self._synced_at = time.monotonic()
        return self._server_time + int((time.monotonic() - self._synced_at) * 1000)

    def signed_params(self, params=None):
        encoded = urlencode({**(params or {}), "timestamp": self.timestamp(), "recvWindow": 5000})
        if self.secret.lstrip().startswith("-----BEGIN PRIVATE KEY-----"):
            from cryptography.hazmat.primitives.serialization import load_pem_private_key
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
            key = load_pem_private_key(self.secret.encode(), password=None)
            if not isinstance(key, Ed25519PrivateKey):
                raise ValueError("KORBIT_ED25519_KEY_REQUIRED")
            signature = base64.b64encode(key.sign(encoded.encode())).decode()
        else:
            signature = hmac.new(self.secret.encode(), encoded.encode(), hashlib.sha256).hexdigest()
        return encoded + "&" + urlencode({"signature": signature})

    def request(self, method, path, params=None, *, private=True):
        started = time.monotonic()
        timeout = bounded_timeout(self.timeout_seconds)
        self._clear_response()
        if method in {"POST", "DELETE"}:
            reject_retrying_transport(self._session, BASE_URL + path)
        encoded = self.signed_params(params) if private else urlencode(params or {})
        try:
            timeout = after_signing(timeout, time.monotonic() - started)
        except TimeoutError:
            raise KorbitRestError("korbit", "TIMED_OUT", public_message="API_EXCHANGE_TIMED_OUT",
                                  outcome_unknown=False) from None
        headers = {"X-KAPI-KEY": self.access} if private else {}
        kwargs = {"headers": headers, "timeout": timeout, "allow_redirects": False}
        if method == "POST":
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            kwargs["data"] = encoded
        else:
            kwargs["params"] = encoded
        try:
            response = self._session.request(method, BASE_URL + path, **kwargs)
        except requests.Timeout:
            self._clear_response()
            raise KorbitRestError("korbit", "ORDER_RESULT_UNKNOWN" if method == "POST" else "TIMED_OUT",
                                  public_message=None if method == "POST" else "API_EXCHANGE_TIMED_OUT",
                                  outcome_unknown=method in {"POST", "DELETE"}) from None
        except requests.RequestException:
            self._clear_response()
            raise KorbitRestError("korbit", "ORDER_RESULT_UNKNOWN" if method == "POST" else "CONNECTION_FAILED",
                                  outcome_unknown=method in {"POST", "DELETE"}) from None
        self._remember_response(response)
        retry_after, remaining = response_metadata(response)
        if response.status_code == 429:
            raise KorbitRestError("korbit", "RATE_LIMITED", status_code=429,
                                  retry_after_seconds=retry_after, rate_limit=remaining)
        if 300 <= response.status_code < 400:
            raise KorbitRestError("korbit", "REDIRECT_REJECTED", status_code=response.status_code,
                                  rate_limit=remaining, outcome_unknown=method in {"POST", "DELETE"})
        if response.status_code >= 500:
            raise KorbitRestError("korbit", "ORDER_RESULT_UNKNOWN" if method == "POST" else "UNAVAILABLE",
                                  status_code=response.status_code, retry_after_seconds=retry_after,
                                  rate_limit=remaining, outcome_unknown=method in {"POST", "DELETE"})
        try:
            body = response.json()
        except ValueError:
            raise KorbitRestError("korbit", "ORDER_RESULT_UNKNOWN" if method == "POST" else "INVALID_RESPONSE",
                                  status_code=response.status_code, outcome_unknown=method in {"POST", "DELETE"}) from None
        if not isinstance(body, dict):
            raise KorbitRestError("korbit", "ORDER_RESULT_UNKNOWN" if method == "POST" else "INVALID_RESPONSE",
                                  status_code=response.status_code, outcome_unknown=method in {"POST", "DELETE"})
        if response.status_code >= 400 or body.get("success") is not True:
            code = (body.get("error") or {}).get("message", "")
            public_code = code if isinstance(code, str) and re.fullmatch(r"[A-Z_]{1,80}", code) else "REQUEST_FAILED"
            raise KorbitRestError("korbit", public_code, status_code=response.status_code,
                                  retry_after_seconds=retry_after, rate_limit=remaining)
        return body.get("data")

    def list_currencies(self):
        return self.request("GET", "/v2/currencies", private=False)

    def list_withdraw_addresses(self):
        return self.request("GET", "/v2/coin/withdrawableAddresses", {"accountSeq": 1})

    def get_withdraw_amount(self, currency):
        return self.request("GET", "/v2/coin/withdrawableAmount", {"accountSeq": 1, "currency": currency.lower()})

    def list_deposit_addresses(self):
        return self.request("GET", "/v2/coin/depositAddresses", {"accountSeq": 1})

    def get_withdraw(self, currency, withdrawal_id):
        return self.request("GET", "/v2/coin/withdrawal", {"accountSeq": 1, "currency": currency.lower(), "coinWithdrawalId": withdrawal_id})

    def list_deposits(self, currency):
        return self.request("GET", "/v2/coin/recentDeposits", {"accountSeq": 1, "currency": currency.lower(), "limit": 100})

    def create_coin_withdraw(self, *, currency, network, amount, address, secondary_address=""):
        if not network or not address:
            raise ValueError("WITHDRAW_DESTINATION_REQUIRED")
        return self.request("POST", "/v2/coin/withdrawal", {"accountSeq": 1, "currency": currency.lower(),
                            "network": network, "amount": str(amount), "address": address, "secondaryAddress": secondary_address})

    def get_tick_size_policy(self, symbol):
        return self.request("GET", "/v2/tickSizePolicy", {"symbol": symbol}, private=False)

    def get_orderbook(self, ticker):
        symbol = str(ticker).strip().lower().replace("/", "_").replace("-", "_")
        if not re.fullmatch(r"[a-z0-9]+_[a-z0-9]+", symbol):
            raise ValueError("INVALID_MARKET")
        return self.request("GET", "/v2/orderbook", {"symbol": symbol}, private=False)

    def get_candles(self, symbol, *, interval="1", start=None, end=None, limit=200):
        """Public historical candles; native interval and epoch-ms boundaries.

        Official reference: /llms-full.txt#get-_v2_candles (2026-10-23).
        Native response timestamps identify candle starts, not receipt times.
        """
        symbol = str(symbol).strip().lower().replace("/", "_").replace("-", "_")
        if not re.fullmatch(r"[a-z0-9]+_[a-z0-9]+", symbol):
            raise ValueError("INVALID_MARKET")
        if interval not in ("1", "5", "15", "30", "60", "240", "1D", "1W"):
            raise ValueError("INVALID_CANDLE_INTERVAL")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("CANDLE_LIMIT_MUST_BE_1_TO_200")
        params = {"symbol": symbol, "interval": interval, "limit": limit}
        for name, value in (("start", start), ("end", end)):
            if value is not None:
                if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 253402300799999:
                    raise ValueError("INVALID_CANDLE_TIMESTAMP_MS")
                params[name] = value
        if start is not None and end is not None and end <= start:
            raise ValueError("CANDLE_END_MUST_EXCEED_START")
        return self.request("GET", "/v2/candles", params, private=False)

    def get_orderbook_parse(self, ticker, *, count=5):
        if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
            raise ValueError("count must be a positive integer")
        book = self.get_orderbook(ticker)
        result = {"source": "digitalx-rest", "exchange": "korbit", "ticker": ticker}
        for side in ("bids", "asks"):
            levels = []
            for raw in book.get(side, []):
                try:
                    price, qty = float(raw["price"]), float(raw["qty"])
                except (KeyError, TypeError, ValueError):
                    continue
                if math.isfinite(price) and math.isfinite(qty) and price > 0 and qty >= 0:
                    levels.append({"price": price, "qty": qty})
            result[side] = sorted(levels, key=lambda row: row["price"], reverse=side == "bids")[:count]
        return result

    def get_trading_fee_policy(self, symbol, *, account_seq=1):
        return self.request("GET", "/v2/tradingFeePolicy", {"symbol": symbol, "accountSeq": account_seq})

    def get_balances(self, *, account_seq=1):
        return self.request("GET", "/v2/balance", {"accountSeq": account_seq})

    def get_order(self, symbol, *, order_id=None, client_order_id=None, account_seq=1):
        if (order_id is None) == (client_order_id is None):
            raise ValueError("exactly one of order_id or client_order_id is required")
        params = {"symbol": symbol, "accountSeq": account_seq}
        params["orderId" if order_id is not None else "clientOrderId"] = (
            order_id if order_id is not None else client_order_id)
        return self.request("GET", "/v2/orders", params)

    def get_open_orders(self, symbol, *, account_seq=1, limit=1000):
        return self.request("GET", "/v2/openOrders", {"symbol": symbol,
                            "accountSeq": account_seq, "limit": limit})

    def list_all_orders(self, symbol, *, account_seq=1, limit=100,
                        start_time=None, end_time=None):
        params = {"symbol": symbol, "accountSeq": account_seq, "limit": limit}
        if start_time is not None:
            params["startTime"] = start_time
        if end_time is not None:
            params["endTime"] = end_time
        return self.request("GET", "/v2/allOrders", params)

    def get_my_trades(self, symbol, *, account_seq=1, limit=20,
                      start_time=None, end_time=None):
        params = {"symbol": symbol, "accountSeq": account_seq, "limit": limit}
        if start_time is not None:
            params["startTime"] = start_time
        if end_time is not None:
            params["endTime"] = end_time
        return self.request("GET", "/v2/myTrades", params)

    def place_order(self, *, symbol, side, order_type, client_order_id, account_seq=1,
                    price=None, qty=None, amount=None, price_protection: bool | None = None,
                    price_protection_percent: int | None = None):
        """With price_protection=True, a range omitted by the caller defaults to 5%."""
        if not client_order_id:
            raise ValueError("client_order_id is required")
        params = {"symbol": symbol, "side": side, "orderType": order_type,
                  "accountSeq": account_seq, "clientOrderId": client_order_id}
        if order_type == "limit":
            if price is None or qty is None:
                raise ValueError("limit order requires price and qty")
            params.update(price=price, qty=qty)
        elif order_type == "market" and side == "buy":
            if amount is None:
                raise ValueError("market buy requires amount")
            params["amt"] = amount
        elif order_type == "market" and side == "sell":
            if qty is None:
                raise ValueError("market sell requires qty")
            params["qty"] = qty
        else:
            raise ValueError("invalid order side/type")
        if price_protection is not None:
            params["pp"] = "true" if price_protection else "false"
        if price_protection_percent is not None:
            if type(price_protection_percent) is not int or not 1 <= price_protection_percent <= 100:
                raise ValueError("price_protection_percent must be an integer between 1 and 100")
            params["ppPercent"] = str(price_protection_percent)
        return self.request("POST", "/v2/orders", params)

    def cancel_order(self, *, symbol, order_id=None, client_order_id=None, account_seq=1):
        if (order_id is None) == (client_order_id is None):
            raise ValueError("exactly one of order_id or client_order_id is required")
        params = {"symbol": symbol, "accountSeq": account_seq}
        params["orderId" if order_id is not None else "clientOrderId"] = (
            order_id if order_id is not None else client_order_id)
        return self.request("DELETE", "/v2/orders", params)


def private_connection_config(access, secret, markets, *, include_assets=True, include_trades=False, account_seq=1):
    client = KorbitRest(access, secret)
    try:
        query = client.signed_params()
    finally:
        client._session.close()
    from ..stream_transport import _markets
    symbols = [f"{ticker.lower()}_{quote.lower()}"
               for quote, ticker in (market.split("-", 1) for market in _markets(markets))]
    subscriptions = [{"requestId": 1, "method": "subscribe", "type": "myOrder",
                      "symbols": symbols, "accountSeqs": [account_seq]}]
    if include_assets:
        subscriptions.append({"requestId": 2, "method": "subscribe", "type": "myAsset",
                              "accountSeqs": [account_seq]})
    if include_trades:
        subscriptions.append({"requestId": 3, "method": "subscribe", "type": "myTrade",
                              "symbols": symbols, "accountSeqs": [account_seq]})
    return PRIVATE_WS_URL + "?" + query, [f"X-KAPI-KEY: {access}"], subscriptions

