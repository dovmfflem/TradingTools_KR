from __future__ import annotations

import hashlib
import os
import re
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlencode
import uuid
from decimal import Decimal, InvalidOperation

os.environ.setdefault("CRYPTOGRAPHY_OPENSSL_NO_LEGACY", "1")

import jwt
import requests

from src.core.credentials import CredentialSource, load_credentials
from src.core.event_constants import EXCHANGE_BITHUMB, SOURCE_ORDERBOOK
from src.exchanges.api_error import ExchangeRequestError, ExchangeResponseMixin, response_metadata, safe_code, reject_retrying_transport


class BithumbRestError(ExchangeRequestError):
    """Raised when a Bithumb REST API request fails."""

    def __init__(self, exchange: str, code: str | None = None, **metadata):
        super().__init__("bithumb", code or "LEGACY_RESPONSE_INVALID", **metadata)


def _required_wallet_text(**values: Any) -> None:
    for key, value in values.items():
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{key} is required")


def _wallet_object(data: Any, *, mutation: bool = False) -> dict[str, Any]:
    if not isinstance(data, dict) or not data:
        raise BithumbRestError("bithumb", "INVALID_RESPONSE", outcome_unknown=mutation)
    return data


def _wallet_rows(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, list) or any(not isinstance(row, dict) for row in data):
        raise BithumbRestError("bithumb", "INVALID_RESPONSE")
    return data


def _wallet_page(page: int | None, limit: int | None, order_by: str | None) -> None:
    if page is not None and (type(page) is not int or page < 1):
        raise ValueError("page must be a positive integer")
    if limit is not None and (type(limit) is not int or not 1 <= limit <= 100):
        raise ValueError("limit must be an integer from 1 to 100")
    if order_by is not None and order_by not in {"asc", "desc"}:
        raise ValueError("order_by must be asc or desc")


def _strip_comment(line: str) -> str:
    in_single = False
    in_double = False
    result: list[str] = []

    for ch in line:
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            break
        result.append(ch)

    return "".join(result).rstrip()


def _parse_simple_yaml_mapping(text: str) -> dict[str, Any]:
    root: dict[str, Any] = {}
    stack: list[tuple[int, dict[str, Any]]] = [(-1, root)]

    for raw_line in text.splitlines():
        if not raw_line.strip():
            continue

        line = _strip_comment(raw_line)
        if not line.strip():
            continue

        indent = len(line) - len(line.lstrip(" "))
        content = line.strip()
        if ":" not in content:
            continue

        key, value = content.split(":", 1)
        key = key.strip()
        value = value.strip()

        while stack and indent <= stack[-1][0]:
            stack.pop()
        if not stack:
            raise ValueError("invalid YAML indentation")

        current = stack[-1][1]
        if value == "":
            child: dict[str, Any] = {}
            current[key] = child
            stack.append((indent, child))
        else:
            if (value.startswith('"') and value.endswith('"')) or (
                value.startswith("'") and value.endswith("'")
            ):
                value = value[1:-1]
            current[key] = value

    return root


def _to_market_code(ticker: str) -> str:
    normalized = ticker.strip().upper()
    parts = normalized.split("-", 1)
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ValueError(f"invalid ticker '{ticker}'. expected format like 'btc-krw'")
    base_coin, quote = parts
    return f"{quote}-{base_coin}"


def _validate_client_order_id(value: str | None) -> None:
    if value is not None and (
        not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,36}", value)
    ):
        raise ValueError("client_order_id must contain 1..36 ASCII letters, digits, '_' or '-'")


class BithumbRest(ExchangeResponseMixin):
    def __init__(
        self,
        api_key: str,
        secret_key: str,
        *,
        api_url: str = "https://api.bithumb.com",
        timeout_seconds: float = 10.0,
    ) -> None:
        if not api_key:
            raise ValueError("api_key is required")
        if not secret_key:
            raise ValueError("secret_key is required")

        self.api_key = api_key
        self.secret_key = secret_key
        self.api_url = api_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self._session = requests.Session()

    def close(self) -> None:
        self._session.close()

    @classmethod
    def from_info_yaml(cls, file_path: str = "info.yaml") -> "BithumbRest":
        return cls.from_config(source="info_yaml", file_path=file_path)

    @classmethod
    def from_config(
        cls,
        *,
        source: CredentialSource = "auto",
        file_path: str = "info.yaml",
        env_prefix: str | None = None,
        env_primary: str | None = None,
        env_secret: str | None = None,
        yaml_primary: str | None = None,
        yaml_secret: str | None = None,
        keyring_primary: str | None = None,
        keyring_secret: str | None = None,
        keyring_service: str = "TradingTools_KR",
    ) -> "BithumbRest":
        credentials = load_credentials(
            "bithumb",
            source=source,
            file_path=file_path,
            env_prefix=env_prefix,
            env_primary=env_primary,
            env_secret=env_secret,
            yaml_primary=yaml_primary,
            yaml_secret=yaml_secret,
            keyring_primary=keyring_primary,
            keyring_secret=keyring_secret,
            keyring_service=keyring_service,
        )
        return cls(api_key=credentials.api_key, secret_key=credentials.secret_key)

    @staticmethod
    def _build_query_string(payload: dict[str, Any]) -> str:
        if "batch_orders" in payload:
            return "&".join(
                f"batch_orders[{index}][{key}]={value}"
                for index, order in enumerate(payload["batch_orders"])
                for key, value in order.items()
            )
        filtered: dict[str, Any] = {}
        for key, value in payload.items():
            if value is None:
                continue
            if key in {"order_ids", "client_order_ids"} and isinstance(value, (list, tuple)):
                key += "[]"
            filtered[key] = value
        # Bithumb verifies array parameters against the expanded
        # ``states[]=done&states[]=cancel`` form, not percent-encoded brackets.
        return unquote(urlencode(filtered, doseq=True))

    @staticmethod
    def _filter_none(payload: dict[str, Any] | None) -> dict[str, Any]:
        if not payload:
            return {}
        return {key: value for key, value in payload.items() if value is not None}

    def _auth_headers(
        self,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, str]:
        jwt_payload: dict[str, Any] = {
            "access_key": self.api_key,
            "nonce": str(uuid.uuid4()),
            "timestamp": int(time.time() * 1000),
        }

        merged: dict[str, Any] = {}
        if params:
            merged.update(params)
        if json_body:
            merged.update(json_body)

        if merged:
            query_string = self._build_query_string(merged)
            jwt_payload["query_hash"] = hashlib.sha512(
                query_string.encode("utf-8")
            ).hexdigest()
            jwt_payload["query_hash_alg"] = "SHA512"

        token = jwt.encode(jwt_payload, self.secret_key, algorithm="HS256")
        return {"Authorization": f"Bearer {token}"}

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        clean_params = self._filter_none(params)
        clean_json_body = self._filter_none(json_body)
        self._clear_response()
        url = f"{self.api_url}{path}"
        if method != "GET":
            reject_retrying_transport(self._session, url)
        try:
            response = self._session.request(
                method=method,
                url=url,
                headers=self._auth_headers(params=clean_params, json_body=clean_json_body),
                params=clean_params or None,
                json=clean_json_body or None,
                timeout=self.timeout_seconds,
                allow_redirects=False,
            )
        except requests.RequestException:
            raise BithumbRestError("bithumb", "TRANSPORT_FAILED", outcome_unknown=method != "GET") from None

        self._remember_response(response)
        status = response.status_code
        retry_after, remaining = response_metadata(response)
        if 300 <= status < 400:
            raise BithumbRestError("bithumb", "REDIRECT_REJECTED", status_code=status,
                                   rate_limit=remaining, outcome_unknown=method != "GET")

        try:
            payload = response.json()
        except ValueError:
            raise BithumbRestError("bithumb", "INVALID_RESPONSE", status_code=status,
                                   retry_after_seconds=retry_after, rate_limit=remaining,
                                   outcome_unknown=method != "GET") from None

        if not response.ok:
            raise BithumbRestError("bithumb", safe_code(payload) if status != 429 else "RATE_LIMITED",
                                   status_code=status, retry_after_seconds=retry_after,
                                   rate_limit=remaining, outcome_unknown=method != "GET" and status >= 500)

        return payload

    def _public_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> Any:
        clean_params = self._filter_none(params)
        self._clear_response()
        url = f"{self.api_url}{path}"
        try:
            response = self._session.request(
                method=method,
                url=url,
                headers={"accept": "application/json"},
                params=clean_params or None,
                timeout=self.timeout_seconds,
                allow_redirects=False,
            )
        except requests.RequestException:
            raise BithumbRestError("bithumb", "TRANSPORT_FAILED") from None

        self._remember_response(response)
        status = response.status_code
        retry_after, remaining = response_metadata(response)
        if 300 <= status < 400:
            raise BithumbRestError("bithumb", "REDIRECT_REJECTED", status_code=status, rate_limit=remaining)

        try:
            payload = response.json()
        except ValueError:
            raise BithumbRestError("bithumb", "INVALID_RESPONSE", status_code=status,
                                   retry_after_seconds=retry_after, rate_limit=remaining) from None

        if not response.ok:
            raise BithumbRestError("bithumb", safe_code(payload) if status != 429 else "RATE_LIMITED",
                                   status_code=status, retry_after_seconds=retry_after, rate_limit=remaining)

        return payload

    @staticmethod
    def _market_list(tickers: list[str] | tuple[str, ...] | str) -> str:
        values = [tickers] if isinstance(tickers, str) else list(tickers)
        if not values:
            raise ValueError("tickers is required")
        return ",".join(_to_market_code(ticker) for ticker in values)

    @staticmethod
    def _array(values: list[str] | tuple[str, ...] | None) -> list[str] | None:
        return list(values) if values is not None else None

    def list_trading_pairs(self, *, is_details: bool = False) -> list[dict[str, Any]]:
        data = self._public_request(
            "GET",
            "/v1/market/all",
            params={"isDetails": "true" if is_details else "false"},
        )
        return data if isinstance(data, list) else []

    def get_minute_candles(
        self,
        ticker: str,
        *,
        unit: int = 1,
        to: str | None = None,
        count: int = 200,
    ) -> list[dict[str, Any]]:
        if unit not in {1, 3, 5, 10, 15, 30, 60, 240}:
            raise ValueError("unit must be one of: 1, 3, 5, 10, 15, 30, 60, 240")
        data = self._public_request(
            "GET",
            f"/v1/candles/minutes/{unit}",
            params={"market": _to_market_code(ticker), "to": to, "count": count},
        )
        return data if isinstance(data, list) else []

    def get_day_candles(
        self,
        ticker: str,
        *,
        to: str | None = None,
        count: int = 200,
        converting_price_unit: str | None = None,
    ) -> list[dict[str, Any]]:
        data = self._public_request(
            "GET",
            "/v1/candles/days",
            params={
                "market": _to_market_code(ticker),
                "to": to,
                "count": count,
                "convertingPriceUnit": converting_price_unit,
            },
        )
        return data if isinstance(data, list) else []

    def get_week_candles(
        self,
        ticker: str,
        *,
        to: str | None = None,
        count: int = 200,
    ) -> list[dict[str, Any]]:
        data = self._public_request(
            "GET",
            "/v1/candles/weeks",
            params={"market": _to_market_code(ticker), "to": to, "count": count},
        )
        return data if isinstance(data, list) else []

    def get_month_candles(
        self,
        ticker: str,
        *,
        to: str | None = None,
        count: int = 200,
    ) -> list[dict[str, Any]]:
        data = self._public_request(
            "GET",
            "/v1/candles/months",
            params={"market": _to_market_code(ticker), "to": to, "count": count},
        )
        return data if isinstance(data, list) else []

    def get_trades(
        self,
        ticker: str,
        *,
        to: str | None = None,
        count: int = 200,
        cursor: str | None = None,
        days_ago: int | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch recent trades in newest-first order.

        For the next page, pass the last trade's ``sequential_id`` as a
        string cursor for the same market. Start with a fresh page if your
        saved cursor predates Bithumb's 2026-12-17 trade ID change. Each trade
        now shares its ID with the public WebSocket message for that market.
        """
        data = self._public_request(
            "GET",
            "/v1/trades/ticks",
            params={
                "market": _to_market_code(ticker),
                "to": to,
                "count": count,
                "cursor": cursor,
                "daysAgo": days_ago,
            },
        )
        return data if isinstance(data, list) else []

    def get_ticker(self, tickers: list[str] | tuple[str, ...] | str) -> list[dict[str, Any]]:
        """Get current prices in batches of at most 200 markets per request."""
        markets = self._market_list(tickers).split(",")
        rows = []
        batch_size = 200
        for offset in range(0, len(markets), batch_size):
            data = self._public_request(
                "GET",
                "/v1/ticker",
                params={"markets": ",".join(markets[offset:offset + batch_size])},
            )
            if not isinstance(data, list):
                return []
            rows.extend(data)
        return rows

    def list_warning_markets(self) -> Any:
        return self._public_request("GET", "/v1/market/virtual_asset_warning")

    def list_notices(
        self,
        *,
        page: int | None = None,
        count: int | None = None,
    ) -> Any:
        return self._public_request(
            "GET",
            "/v1/notices",
            params={"page": page, "count": count},
        )

    def list_deposit_withdraw_fees(self, *, currency: str = "ALL") -> Any:
        return self._public_request(
            "GET",
            f"/v2/fee/inout/{currency.upper()}",
        )

    def get_orderbook(self, ticker: str) -> dict[str, Any]:
        payload = self._public_request(
            "GET",
            "/v1/orderbook",
            params={"markets": _to_market_code(ticker)},
        )
        if isinstance(payload, list) and payload:
            first = payload[0]
            return first if isinstance(first, dict) else {"data": payload}
        if isinstance(payload, dict):
            return payload
        return {"data": payload}

    @staticmethod
    def _to_float(value: Any) -> float | None:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def get_orderbooks(self, tickers: list[str]) -> list[dict[str, Any]]:
        if not tickers or len(tickers) > 100:
            raise ValueError("orderbook batch must contain 1..100 markets")
        data = self._public_request("GET", "/v1/orderbook", params={"markets": self._market_list(tickers)})
        if not isinstance(data, list):
            raise BithumbRestError("Invalid orderbook batch response")
        return data

    def get_orderbook_parse(self, ticker: str, *, count: int = 5) -> dict[str, Any]:
        if count <= 0:
            raise ValueError("count must be greater than 0")

        key = ticker.split("-", 1)[0].strip().lower()
        raw_book = self.get_orderbook(ticker)
        raw_units = (
            raw_book.get("orderbook_units") if isinstance(raw_book, dict) else None
        )

        asks: list[dict[str, float]] = []
        bids: list[dict[str, float]] = []

        if isinstance(raw_units, list):
            for level in raw_units:
                if not isinstance(level, dict):
                    continue

                ask_price = self._to_float(level.get("ask_price"))
                ask_qty = self._to_float(level.get("ask_size"))
                if ask_price is not None and ask_qty is not None and len(asks) < count:
                    asks.append({"price": ask_price, "qty": ask_qty})

                bid_price = self._to_float(level.get("bid_price"))
                bid_qty = self._to_float(level.get("bid_size"))
                if bid_price is not None and bid_qty is not None and len(bids) < count:
                    bids.append({"price": bid_price, "qty": bid_qty})

                if len(asks) >= count and len(bids) >= count:
                    break

        return {
            "source": SOURCE_ORDERBOOK,
            "exchange": EXCHANGE_BITHUMB,
            "ticker": key,
            "asks": asks,
            "bids": bids,
            "updated_at": time.time(),
        }

    def get_order(
        self,
        uuid_value: str | None = None,
        *,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        _validate_client_order_id(client_order_id)
        if not uuid_value and not client_order_id:
            raise ValueError("uuid_value or client_order_id is required")
        data = self._request(
            "GET",
            "/v1/order",
            params={"uuid": uuid_value, "client_order_id": client_order_id},
        )
        return data if isinstance(data, dict) else {"data": data}

    def get_order_chance(self, ticker: str) -> dict[str, Any]:
        data = self._request(
            "GET",
            "/v1/orders/chance",
            params={"market": _to_market_code(ticker)},
        )
        return data if isinstance(data, dict) else {"data": data}

    def list_orders(
        self,
        *,
        ticker: str | None = None,
        state: str | None = None,
        states: list[str] | tuple[str, ...] | None = None,
        uuids: list[str] | tuple[str, ...] | None = None,
        client_order_ids: list[str] | tuple[str, ...] | None = None,
        side: str | None = None,
        limit: int | None = None,
        page: int | None = None,
        order_by: str | None = None,
    ) -> list[dict[str, Any]]:
        if limit is not None and limit <= 0:
            raise ValueError("limit must be greater than 0")
        if page is not None and page <= 0:
            raise ValueError("page must be greater than 0")
        for client_order_id in client_order_ids or ():
            _validate_client_order_id(client_order_id)

        params: dict[str, Any] = {
            "market": _to_market_code(ticker) if ticker else None,
            "state": state,
            "states[]": self._array(states),
            "uuids[]": self._array(uuids),
            "client_order_ids[]": self._array(client_order_ids),
            "side": side.lower() if side is not None else None,
            "limit": limit,
            "page": page,
            "order_by": order_by,
        }

        data = self._request("GET", "/v1/orders", params=params)
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            data = data["data"]
        if not isinstance(data, list) or any(not isinstance(item, dict) for item in data):
            raise BithumbRestError("bithumb", "INVALID_RESPONSE", status_code=200)
        return data

    def get_open_orders(self, **kwargs: Any) -> list[dict[str, Any]]:
        kwargs.setdefault("state", "wait")
        return self.list_orders(**kwargs)

    def place_order(
        self,
        *,
        ticker: str,
        side: str,
        order_type: str,
        price: str | float | int | None = None,
        volume: str | float | int | None = None,
        client_order_id: str | None = None,
        time_in_force: str | None = None,
    ) -> dict[str, Any]:
        side_lower = side.lower()
        order_type_lower = order_type.lower()

        if side_lower not in {"bid", "ask"}:
            raise ValueError("side must be 'bid' or 'ask'")
        if order_type_lower not in {"limit", "price", "market", "best"}:
            raise ValueError("order_type must be one of: limit, price, market, best")

        market = _to_market_code(ticker)
        _validate_client_order_id(client_order_id)
        if time_in_force is not None:
            if not isinstance(time_in_force, str) or time_in_force not in {"ioc", "fok", "post_only"}:
                raise ValueError("time_in_force must be one of: ioc, fok, post_only")
            if order_type_lower not in {"limit", "best"}:
                raise ValueError("time_in_force is only supported for limit or best orders")
            if not market.startswith("KRW-"):
                raise ValueError("time_in_force is only supported for KRW markets")
        if order_type_lower == "best" and time_in_force not in {"ioc", "fok"}:
            raise ValueError("best order_type requires time_in_force ioc or fok")

        body: dict[str, Any] = {
            "market": market,
            "side": side_lower,
            "order_type": order_type_lower,
            "client_order_id": client_order_id,
            "time_in_force": time_in_force,
        }

        if price is not None:
            body["price"] = str(price)
        if volume is not None:
            body["volume"] = str(volume)

        if order_type_lower == "limit":
            if price is None or volume is None:
                raise ValueError("limit order requires both price and volume")
        elif order_type_lower == "price":
            if side_lower != "bid":
                raise ValueError("price order_type is for market buy(bid) only")
            if price is None:
                raise ValueError("price order_type requires price")
        elif order_type_lower == "market":
            if side_lower != "ask":
                raise ValueError("market order_type is for market sell(ask) only")
            if volume is None:
                raise ValueError("market order_type requires volume")
        elif order_type_lower == "best":
            if side_lower == "bid" and price is None:
                raise ValueError("best bid order requires price")
            if side_lower == "ask" and volume is None:
                raise ValueError("best ask order requires volume")

        data = self._request("POST", "/v2/orders", json_body=body)
        return data if isinstance(data, dict) else {"data": data}

    def cancel_order(
        self,
        order_id: str | None = None,
        *,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        _validate_client_order_id(client_order_id)
        if not order_id and not client_order_id:
            raise ValueError("order_id or client_order_id is required")
        data = self._request(
            "DELETE",
            "/v2/order",
            params={"order_id": order_id, "client_order_id": client_order_id},
        )
        return data if isinstance(data, dict) else {"data": data}

    def place_orders(self, orders: list[dict[str, Any]]) -> Any:
        """Submit up to 30 orders. Inspect each entry in batch_orders_response."""
        if not 1 <= len(orders) <= 30:
            raise ValueError("orders must contain 1..30 entries")
        return self._request("POST", "/v2/orders/batch", json_body={"batch_orders": orders})

    def cancel_orders(self, orders: list[dict[str, Any]]) -> Any:
        """Cancel up to 30 orders using a common identifier type for the batch."""
        if not 1 <= len(orders) <= 30:
            raise ValueError("orders must contain 1..30 entries")
        order_ids = [order.get("order_id") for order in orders]
        if all(isinstance(value, str) and value for value in order_ids):
            return self._request("POST", "/v2/orders/cancel", json_body={"order_ids": order_ids})
        client_order_ids = [order.get("client_order_id") for order in orders]
        if not all(isinstance(value, str) and value for value in client_order_ids):
            raise ValueError("all orders must provide order_id or all must provide client_order_id")
        for client_order_id in client_order_ids:
            _validate_client_order_id(client_order_id)
        return self._request("POST", "/v2/orders/cancel", json_body={"client_order_ids": client_order_ids})

    def create_twap_order(
        self,
        *,
        ticker: str,
        side: str,
        duration: str | int,
        frequency: str | int,
        price: str | float | int | None = None,
        volume: str | float | int | None = None,
    ) -> dict[str, Any]:
        side_lower = side.lower()
        if side_lower not in {"bid", "ask"}:
            raise ValueError("side must be 'bid' or 'ask'")

        duration_int = int(duration)
        if duration_int < 300 or duration_int > 43200:
            raise ValueError("duration must be between 300 and 43200 seconds")

        frequency_value = str(frequency)
        if frequency_value not in {"15", "20", "30", "60", "120"}:
            raise ValueError("frequency must be one of: 15, 20, 30, 60, 120")

        if side_lower == "bid" and price is None:
            raise ValueError("bid TWAP order requires price")
        if side_lower == "ask" and volume is None:
            raise ValueError("ask TWAP order requires volume")

        body = {
            "market": _to_market_code(ticker),
            "side": side_lower,
            "volume": str(volume) if volume is not None else None,
            "price": str(price) if price is not None else None,
            "duration": str(duration_int),
            "frequency": frequency_value,
        }
        data = self._request("POST", "/v1/twap", json_body=body)
        return data if isinstance(data, dict) else {"data": data}

    def cancel_twap_order(self, *, algo_order_id: str) -> dict[str, Any]:
        if not algo_order_id:
            raise ValueError("algo_order_id is required")
        data = self._request(
            "DELETE",
            "/v1/twap",
            params={"algo_order_id": algo_order_id},
        )
        return data if isinstance(data, dict) else {"data": data}

    def list_twap_orders(
        self,
        *,
        ticker: str | None = None,
        uuids: list[str] | tuple[str, ...] | None = None,
        state: str | None = None,
        next_key: str | None = None,
        limit: int | None = None,
        order_by: str | None = None,
    ) -> list[dict[str, Any]]:
        if state is not None and state not in {"progress", "done", "cancel"}:
            raise ValueError("state must be one of: progress, done, cancel")
        if order_by is not None and order_by not in {"asc", "desc"}:
            raise ValueError("order_by must be 'asc' or 'desc'")
        if limit is not None and (limit <= 0 or limit > 100):
            raise ValueError("limit must be between 1 and 100")

        data = self._request(
            "GET",
            "/v1/twap",
            params={
                "market": _to_market_code(ticker) if ticker else None,
                "uuids[]": self._array(uuids),
                "state": state,
                "next_key": next_key,
                "limit": limit,
                "order_by": order_by,
            },
        )
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            return [item for item in data["data"] if isinstance(item, dict)]
        return []

    def get_accounts(self) -> list[dict[str, Any]]:
        data = self._request("GET", "/v1/accounts")
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            data = data["data"]
        return _wallet_rows(data)

    def list_api_keys(self) -> list[dict[str, Any]]:
        data = self._request("GET", "/v1/api_keys")
        return data if isinstance(data, list) else []

    def list_wallet_statuses(self) -> Any:
        return self._request("GET", "/v1/status/wallet")

    def list_public_asset_statuses(self) -> dict[str, Any]:
        """Asset-level deposit/withdrawal flags without signing a request."""
        payload = self._public_request("GET", "/public/assetsstatus/ALL")
        if not isinstance(payload, dict) or payload.get("status") != "0000" or not isinstance(payload.get("data"), dict):
            raise BithumbRestError("bithumb", "INVALID_ASSET_STATUS_RESPONSE")
        return payload["data"]

    def get_withdraw_chance(self, *, currency: str, net_type: str | None = None) -> dict[str, Any]:
        _required_wallet_text(currency=currency, net_type=net_type)
        data = self._request(
            "GET",
            "/v1/withdraws/chance",
            params={"currency": currency, "net_type": net_type},
        )
        return _wallet_object(data)

    def list_withdraw_addresses(
        self,
        *,
        currency: str | None = None,
        net_type: str | None = None,
    ) -> list[dict[str, Any]]:
        data = self._request(
            "GET",
            "/v1/withdraws/coin_addresses",
        )
        return [row for row in _wallet_rows(data)
                if (currency is None or row.get("currency") == currency)
                and (net_type is None or row.get("net_type") == net_type)]

    def get_withdraw(
        self,
        *,
        uuid_value: str | None = None,
        txid: str | None = None,
        currency: str | None = None,
    ) -> dict[str, Any]:
        _required_wallet_text(currency=currency)
        if not uuid_value and not txid:
            raise ValueError("uuid_value or txid is required")
        data = self._request(
            "GET",
            "/v1/withdraw",
            params={"uuid": uuid_value, "txid": txid, "currency": currency},
        )
        return _wallet_object(data)

    def list_coin_withdraws(
        self,
        *,
        currency: str | None = None,
        state: str | None = None,
        uuids: list[str] | tuple[str, ...] | None = None,
        txids: list[str] | tuple[str, ...] | None = None,
        page: int | None = None,
        limit: int | None = None,
        order_by: str | None = None,
    ) -> list[dict[str, Any]]:
        _wallet_page(page, limit, order_by)
        data = self._request(
            "GET",
            "/v1/withdraws",
            params={
                "currency": currency,
                "state": state,
                "uuids[]": self._array(uuids),
                "txids[]": self._array(txids),
                "page": page,
                "limit": limit,
                "order_by": order_by,
            },
        )
        return _wallet_rows(data)

    def list_krw_withdraws(
        self,
        *,
        state: str | None = None,
        page: int | None = None,
        limit: int | None = None,
        order_by: str | None = None,
    ) -> list[dict[str, Any]]:
        _wallet_page(page, limit, order_by)
        data = self._request(
            "GET",
            "/v1/withdraws/krw",
            params={"state": state, "page": page, "limit": limit, "order_by": order_by},
        )
        return _wallet_rows(data)

    def create_coin_withdraw(
        self,
        *,
        currency: str,
        net_type: str,
        amount: str | float | int,
        address: str,
        secondary_address: str | None = None,
        transaction_type: str | None = None,
        exchange_name: str | None = None,
        receiver_type: str | None = None,
        receiver_ko_name: str | None = None,
        receiver_en_name: str | None = None,
        receiver_corp_ko_name: str | None = None,
        receiver_corp_en_name: str | None = None,
    ) -> dict[str, Any]:
        _required_wallet_text(currency=currency, net_type=net_type, address=address)
        try:
            quantity = Decimal(str(amount))
        except (InvalidOperation, ValueError):
            raise ValueError("amount must be a positive finite decimal") from None
        if not quantity.is_finite() or quantity <= 0:
            raise ValueError("amount must be a positive finite decimal")
        if transaction_type not in (None, "default"):
            raise ValueError("Bithumb does not support a transaction_type request parameter")
        if exchange_name is not None:
            _required_wallet_text(exchange_name=exchange_name)
        if receiver_type is not None:
            if receiver_type not in {"personal", "corporation"}:
                raise ValueError("receiver_type must be personal or corporation")
            _required_wallet_text(exchange_name=exchange_name, receiver_ko_name=receiver_ko_name,
                                  receiver_en_name=receiver_en_name)
        elif any(v is not None for v in (receiver_ko_name, receiver_en_name,
                                        receiver_corp_ko_name, receiver_corp_en_name)):
            raise ValueError("receiver_type is required with receiver names")
        if receiver_type == "corporation":
            _required_wallet_text(receiver_corp_ko_name=receiver_corp_ko_name,
                                  receiver_corp_en_name=receiver_corp_en_name)
        elif receiver_corp_ko_name is not None or receiver_corp_en_name is not None:
            raise ValueError("corporation names require receiver_type=corporation")
        data = self._request(
            "POST",
            "/v1/withdraws/coin",
            json_body={
                "currency": currency,
                "net_type": net_type,
                "amount": str(amount),
                "address": address,
                "secondary_address": secondary_address,
                "exchange_name": exchange_name,
                "receiver_type": receiver_type,
                "receiver_ko_name": receiver_ko_name,
                "receiver_en_name": receiver_en_name,
                "receiver_corp_ko_name": receiver_corp_ko_name,
                "receiver_corp_en_name": receiver_corp_en_name,
            },
        )
        result = _wallet_object(data, mutation=True)
        if not result.get("uuid"):
            raise BithumbRestError("bithumb", "INVALID_RESPONSE", outcome_unknown=True)
        return result

    def create_krw_withdraw(
        self,
        *,
        amount: str | float | int,
        two_factor_type: str,
    ) -> dict[str, Any]:
        data = self._request(
            "POST",
            "/v1/withdraws/krw",
            json_body={"amount": str(amount), "two_factor_type": two_factor_type},
        )
        return data if isinstance(data, dict) else {"data": data}

    def cancel_coin_withdraw(self, *, uuid_value: str) -> dict[str, Any]:
        if not uuid_value:
            raise ValueError("uuid_value is required")
        data = self._request("DELETE", "/v1/withdraws/coin", params={"uuid": uuid_value})
        return data if isinstance(data, dict) else {"data": data}

    def list_deposit_addresses(
        self,
        *,
        currency: str | None = None,
        net_type: str | None = None,
    ) -> list[dict[str, Any]]:
        data = self._request(
            "GET",
            "/v1/deposits/coin_addresses",
        )
        return [row for row in _wallet_rows(data)
                if (currency is None or row.get("currency") == currency)
                and (net_type is None or row.get("net_type") == net_type)]

    def get_deposit_address(self, *, currency: str, net_type: str | None = None) -> dict[str, Any]:
        _required_wallet_text(currency=currency, net_type=net_type)
        data = self._request(
            "GET",
            "/v1/deposits/coin_address",
            params={"currency": currency, "net_type": net_type},
        )
        return _wallet_object(data)

    def create_deposit_address(self, *, currency: str, net_type: str | None = None) -> dict[str, Any]:
        _required_wallet_text(currency=currency, net_type=net_type)
        data = self._request(
            "POST",
            "/v1/deposits/generate_coin_address",
            json_body={"currency": currency, "net_type": net_type},
        )
        return _wallet_object(data, mutation=True)

    def get_deposit(
        self,
        *,
        uuid_value: str | None = None,
        txid: str | None = None,
        currency: str | None = None,
    ) -> dict[str, Any]:
        _required_wallet_text(currency=currency)
        if not uuid_value and not txid:
            raise ValueError("uuid_value or txid is required")
        data = self._request(
            "GET",
            "/v1/deposit",
            params={"uuid": uuid_value, "txid": txid, "currency": currency},
        )
        return _wallet_object(data)

    def list_coin_deposits(
        self,
        *,
        currency: str | None = None,
        state: str | None = None,
        uuids: list[str] | tuple[str, ...] | None = None,
        txids: list[str] | tuple[str, ...] | None = None,
        page: int | None = None,
        limit: int | None = None,
        order_by: str | None = None,
    ) -> list[dict[str, Any]]:
        _wallet_page(page, limit, order_by)
        data = self._request(
            "GET",
            "/v1/deposits",
            params={
                "currency": currency,
                "state": state,
                "uuids[]": self._array(uuids),
                "txids[]": self._array(txids),
                "page": page,
                "limit": limit,
                "order_by": order_by,
            },
        )
        return _wallet_rows(data)

    def list_krw_deposits(
        self,
        *,
        state: str | None = None,
        page: int | None = None,
        limit: int | None = None,
        order_by: str | None = None,
    ) -> list[dict[str, Any]]:
        _wallet_page(page, limit, order_by)
        data = self._request(
            "GET",
            "/v1/deposits/krw",
            params={"state": state, "page": page, "limit": limit, "order_by": order_by},
        )
        return _wallet_rows(data)

    def create_krw_deposit(self, *, amount: str | float | int) -> dict[str, Any]:
        data = self._request(
            "POST",
            "/v1/deposits/krw",
            json_body={"amount": str(amount)},
        )
        return data if isinstance(data, dict) else {"data": data}


def tradeTest(client: BithumbRest, test_ticker: str = "usdt-krw") -> None:
    order_id: str | None = None

    try:
        print("[TEST] 1) Get accounts")
        try:
            accounts = client.get_accounts()
            # Example return: [{"currency": "KRW", "balance": "12345.67", "locked": "0", "avg_buy_price": "0", "avg_buy_price_modified": False, "unit_currency": "KRW"}]
            print(accounts)
        except Exception as account_err:
            print(f"[TEST] get accounts failed: {account_err}")

        print("[TEST] 2) Get orderbook and place bid limit (USDT 5)")
        orderbook = client.get_orderbook(test_ticker)
        units = (
            orderbook.get("orderbook_units") if isinstance(orderbook, dict) else None
        )
        if not isinstance(units, list) or not units:
            raise BithumbRestError(f"orderbook_units is empty: {orderbook}")

        best_unit = units[0]
        best_bid_price = best_unit.get("bid_price")
        if best_bid_price is None:
            raise BithumbRestError(f"best bid price is missing: {best_unit}")

        print(f"[TEST] best bid price={best_bid_price}")
        placed = client.place_order(
            ticker=test_ticker,
            side="bid",
            order_type="limit",
            price=str(best_bid_price),
            volume="5",
        )
        # Example return: {"order_id": "1234567890", "market": "KRW-USDT", "side": "bid", "order_type": "limit", "price": "1476", "volume": "5", "state": "wait", "created_at": "2026-02-15T20:48:49+09:00"}
        print("[TEST] place_order response:", placed)

        if isinstance(placed, dict):
            order_id = str(placed.get("order_id") or "")
        if not order_id:
            raise BithumbRestError(f"order_id missing in place response: {placed}")

        print("[TEST] 3) Get order")
        order = client.get_order(order_id)
        # Example return: {"order_id": "1234567890", "market": "KRW-USDT", "side": "bid", "order_type": "limit", "state": "wait", "price": "1476", "volume": "5", "remaining_volume": "5", "executed_volume": "0", "paid_fee": "0", "created_at": "2026-02-15T20:48:49+09:00"}
        print(order)
        time.sleep(1)

    finally:
        if order_id:
            try:
                print("[TEST] 4) Cancel order")
                cancelled = client.cancel_order(order_id)
                # Example return: {"order_id": "1234567890", "market": "KRW-USDT", "side": "bid", "order_type": "limit", "state": "cancel", "price": "1476", "volume": "5", "remaining_volume": "5", "executed_volume": "0"}
                print(cancelled)
            except Exception as cancel_err:
                print(f"[TEST] cancel failed: {cancel_err}")

            try:
                print("[TEST] 5) Get order")
                order = client.get_order(order_id)
                # Example return: {"order_id": "1234567890", "market": "KRW-USDT", "side": "bid", "order_type": "limit", "state": "wait", "price": "1476", "volume": "5", "remaining_volume": "5", "executed_volume": "0", "paid_fee": "0", "created_at": "2026-02-15T20:48:49+09:00"}
                print(order)
            except Exception as order_err:
                print(f"[TEST] get order failed: {order_err}")


def orderbookTest(client: BithumbRest, test_ticker: str = "usdt-krw") -> None:
    print("[TEST] 1) Get orderbook (raw)")
    orderbook = client.get_orderbook(test_ticker)
    print(orderbook)

    print("[TEST] 2) Get orderbook (parsed)")
    parsed = client.get_orderbook_parse(test_ticker, count=5)
    print(parsed)


if __name__ == "__main__":
    client = BithumbRest.from_info_yaml("info.yaml")
    test_ticker = "usdt-krw"

    # Default to orderbook test for safer quick checks.
    # Use `python bithumb_rest.py trade` to run tradeTest.
    if len(sys.argv) > 1 and sys.argv[1].lower() in {
        "trade",
        "trade_test",
        "tradetest",
    }:
        tradeTest(client, test_ticker)
    else:
        orderbookTest(client, test_ticker)
