from __future__ import annotations

import hashlib
import hmac
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import requests

from src.core.credentials import CredentialError, CredentialSource, load_credentials
from src.exchanges.arbitrage_timeout import deadline_timeout
from src.exchanges.binance.binance_futures_rest import _parse_simple_yaml_mapping


class BinanceSpotRestError(Exception):
    """Raised when a Binance Spot REST API request fails."""

    def __init__(self, message: str, *, status_code=None, code=None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class BinanceSpotRest:
    def __init__(
        self,
        api_key: str,
        secret_key: str,
        *,
        api_url: str = "https://api.binance.com",
        timeout_seconds: float = 10.0,
        recv_window_ms: int = 5000,
    ) -> None:
        if not api_key:
            raise ValueError("api_key is required")
        if not secret_key:
            raise ValueError("secret_key is required")
        if recv_window_ms <= 0:
            raise ValueError("recv_window_ms must be greater than 0")

        self.api_key = api_key
        self.secret_key = secret_key
        self.api_url = api_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.recv_window_ms = recv_window_ms
        self._session = requests.Session()
        self._server_time_offset_ms = 0

    @classmethod
    def from_info_yaml(cls, file_path: str = "info.yaml") -> "BinanceSpotRest":
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"{file_path} not found")

        config = _parse_simple_yaml_mapping(path.read_text(encoding="utf-8"))
        api_key = config.get("binance_api_key") or config.get("binance_futures_api_key")
        secret_key = config.get("binance_secret_key") or config.get("binance_futures_secret_key")
        if not api_key or not secret_key:
            raise ValueError(
                "info.yaml must include 'binance_api_key' and 'binance_secret_key' "
                "(or binance_futures_api_key/binance_futures_secret_key)"
            )
        return cls(api_key=str(api_key), secret_key=str(secret_key))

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
    ) -> "BinanceSpotRest":
        try:
            credentials = load_credentials(
                "binance",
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
        except CredentialError:
            if source != "auto":
                raise
            credentials = load_credentials(
                "binance_futures",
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
        filtered: dict[str, Any] = {}
        for key, value in payload.items():
            if value is None:
                continue
            filtered[key] = value
        return urlencode(filtered, doseq=True)

    def _current_timestamp_ms(self) -> int:
        return int(time.time() * 1000) + int(self._server_time_offset_ms)

    def _signed_params(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if params:
            payload.update(params)
        payload["timestamp"] = self._current_timestamp_ms()
        payload["recvWindow"] = self.recv_window_ms

        query_string = self._build_query_string(payload)
        signature = hmac.new(
            self.secret_key.encode("utf-8"),
            query_string.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        payload["signature"] = signature
        return payload

    def _request_public(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> Any:
        response = self._session.request(
            method=method,
            url=f"{self.api_url}{path}",
            params=params,
            timeout=deadline_timeout(self.timeout_seconds, getattr(self, "request_deadline", None)),
        )
        try:
            payload = response.json()
        except ValueError:
            payload = {"raw": response.text}
        if not response.ok:
            raise BinanceSpotRestError(
                f"{method} {path} failed (status={response.status_code}): {payload}",
                status_code=response.status_code, code=payload.get("code") if isinstance(payload, dict) else None,
            )
        return payload

    def _sync_server_time_offset(self) -> None:
        data = self._request_public("GET", "/api/v3/time")
        if not isinstance(data, dict):
            raise BinanceSpotRestError(f"invalid server time response: {data}")
        server_time = data.get("serverTime")
        if server_time is None:
            raise BinanceSpotRestError(f"serverTime missing in response: {data}")
        try:
            server_ms = int(str(server_time))
        except (TypeError, ValueError):
            raise BinanceSpotRestError(f"serverTime missing in response: {data}")
        self._server_time_offset_ms = server_ms - int(time.time() * 1000)

    def _request_signed(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> Any:
        for attempt in range(2):
            response = self._session.request(
                method=method,
                url=f"{self.api_url}{path}",
                headers={"X-MBX-APIKEY": self.api_key},
                params=self._signed_params(params),
                allow_redirects=False,
                timeout=deadline_timeout(self.timeout_seconds, getattr(self, "request_deadline", None)),
            )
            try:
                payload = response.json()
            except ValueError:
                payload = {"raw": response.text}
            if response.ok and not 300 <= response.status_code < 400:
                return payload

            error_code: int | None = None
            if isinstance(payload, dict):
                raw_code = payload.get("code")
                try:
                    error_code = int(raw_code) if raw_code is not None else None
                except (TypeError, ValueError):
                    error_code = None
            if error_code == -1021 and attempt == 0 and path != "/sapi/v1/capital/withdraw/apply":
                self._sync_server_time_offset()
                continue
            detail = "" if path == "/sapi/v1/capital/withdraw/apply" else f": {payload}"
            raise BinanceSpotRestError(
                f"{method} {path} failed (status={response.status_code}){detail}",
                status_code=response.status_code, code=error_code,
            )

        raise BinanceSpotRestError(f"{method} {path} failed: unknown retry state")

    def get_account(self, *, omit_zero_balances: bool | None = None) -> dict[str, Any]:
        data = self._request_signed(
            "GET",
            "/api/v3/account",
            params={"omitZeroBalances": "true" if omit_zero_balances else None},
        )
        return data if isinstance(data, dict) else {"data": data}

    def get_api_restrictions(self) -> dict[str, Any]:
        return self._request_signed("GET", "/sapi/v1/account/apiRestrictions")

    def get_symbol_info(self, symbol: str) -> dict[str, Any]:
        return self._request_public("GET", "/api/v3/exchangeInfo", params={"symbol": symbol})

    def get_book_ticker(self, symbol: str) -> dict[str, Any]:
        return self._request_public("GET", "/api/v3/ticker/bookTicker", params={"symbol": symbol})

    def get_book_tickers(self) -> list[dict[str, Any]]:
        rows = self._request_public("GET", "/api/v3/ticker/bookTicker")
        if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
            raise BinanceSpotRestError("Invalid spot book ticker response")
        return rows

    def get_minute_close(self, symbol: str, *, before_ms: int) -> str | None:
        """Only accept the complete UTC minute immediately preceding the event minute."""
        end = before_ms - before_ms % 60000 - 1
        start = end - 59999
        rows = self._request_public("GET", "/api/v3/klines", params={
            "symbol": symbol, "interval": "1m", "startTime": start, "endTime": end, "limit": 1,
        })
        if rows == []:
            return None
        if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], list)
                or len(rows[0]) < 7 or rows[0][0] != start or rows[0][6] != end
                or not isinstance(rows[0][4], str)):
            raise BinanceSpotRestError("Invalid spot minute candle")
        return rows[0][4]

    def market_buy_quote(self, symbol: str, quote_amount: str, *, client_order_id: str) -> dict[str, Any]:
        return self._request_signed("POST", "/api/v3/order", params={"symbol": symbol, "side": "BUY",
            "type": "MARKET", "quoteOrderQty": quote_amount, "newClientOrderId": client_order_id,
            "newOrderRespType": "FULL"})

    def get_spot_order(self, symbol: str, *, client_order_id: str) -> dict[str, Any]:
        return self._request_signed("GET", "/api/v3/order", params={"symbol": symbol, "origClientOrderId": client_order_id})

    def get_order_trades(self, symbol: str, order_id: int | str) -> list[dict[str, Any]]:
        return self._request_signed("GET", "/api/v3/myTrades", params={"symbol": symbol, "orderId": order_id, "limit": 1000})

    def user_universal_transfer(self, *, transfer_type: str, asset: str, amount: str) -> dict[str, Any]:
        return self._request_signed("POST", "/sapi/v1/asset/transfer", params={"type": transfer_type, "asset": asset, "amount": amount})

    def list_user_transfer_history(self, *, transfer_type: str, start_time: int, end_time: int,
                                   current: int = 1, size: int = 100) -> dict[str, Any]:
        return self._request_signed("GET", "/sapi/v1/asset/transfer", params={"type": transfer_type,
            "startTime": start_time, "endTime": end_time, "current": current, "size": size})

    def get_balances(self, *, omit_zero_balances: bool = True) -> list[dict[str, Any]]:
        data = self.get_account(omit_zero_balances=omit_zero_balances)
        balances = data.get("balances")
        if not isinstance(balances, list):
            return []
        return [item for item in balances if isinstance(item, dict)]

    def list_sub_accounts(
        self,
        *,
        email: str | None = None,
        page: int | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        data = self._request_signed(
            "GET",
            "/sapi/v1/sub-account/list",
            params={"email": email, "page": page, "limit": limit},
        )
        return data if isinstance(data, dict) else {"subAccounts": data}

    def get_sub_account_assets(self, email: str) -> dict[str, Any]:
        data = self._request_signed(
            "GET",
            "/sapi/v4/sub-account/assets",
            params={"email": email},
        )
        return data if isinstance(data, dict) else {"balances": data}

    def get_margin_account(self) -> dict[str, Any]:
        data = self._request_signed("GET", "/sapi/v1/margin/account")
        return data if isinstance(data, dict) else {"data": data}

    def get_sub_account_margin_account(self, email: str) -> dict[str, Any]:
        data = self._request_signed(
            "GET",
            "/sapi/v1/sub-account/margin/account",
            params={"email": email},
        )
        return data if isinstance(data, dict) else {"data": data}

    def get_sub_account_futures_account(self, email: str, *, futures_type: int = 1) -> dict[str, Any]:
        data = self._request_signed(
            "GET",
            "/sapi/v2/sub-account/futures/account",
            params={"email": email, "futuresType": futures_type},
        )
        return data if isinstance(data, dict) else {"data": data}

    def universal_transfer(
        self,
        *,
        from_account_type: str,
        to_account_type: str,
        asset: str,
        amount: str | float,
        from_email: str | None = None,
        to_email: str | None = None,
        client_tran_id: str | None = None,
    ) -> dict[str, Any]:
        data = self._request_signed(
            "POST",
            "/sapi/v1/sub-account/universalTransfer",
            params={
                "fromEmail": from_email,
                "toEmail": to_email,
                "fromAccountType": from_account_type,
                "toAccountType": to_account_type,
                "asset": asset,
                "amount": amount,
                "clientTranId": client_tran_id,
            },
        )
        return data if isinstance(data, dict) else {"data": data}

    def list_universal_transfer_history(
        self,
        *,
        from_email: str | None = None,
        to_email: str | None = None,
        client_tran_id: str | None = None,
        page: int | None = None,
        limit: int | None = None,
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> dict[str, Any]:
        data = self._request_signed(
            "GET",
            "/sapi/v1/sub-account/universalTransfer",
            params={
                "fromEmail": from_email,
                "toEmail": to_email,
                "clientTranId": client_tran_id,
                "page": page,
                "limit": limit,
                "startTime": start_time,
                "endTime": end_time,
            },
        )
        return data if isinstance(data, dict) else {"result": data}

    def list_withdraw_addresses(self) -> list[dict[str, Any]]:
        data = self._request_signed("GET", "/sapi/v1/capital/withdraw/address/list")
        return data if isinstance(data, list) else []

    def get_capital_config(self) -> list[dict[str, Any]]:
        data = self._request_signed("GET", "/sapi/v1/capital/config/getall")
        return data if isinstance(data, list) else []

    def create_withdraw(
        self,
        *,
        coin: str,
        address: str,
        amount: str | float,
        network: str | None = None,
        address_tag: str | None = None,
        withdraw_order_id: str | None = None,
        transaction_fee_flag: bool | None = None,
        name: str | None = None,
        wallet_type: int | None = None,
    ) -> dict[str, Any]:
        data = self._request_signed(
            "POST",
            "/sapi/v1/capital/withdraw/apply",
            params={
                "coin": coin,
                "address": address,
                "amount": amount,
                "network": network,
                "addressTag": address_tag,
                "withdrawOrderId": withdraw_order_id,
                "transactionFeeFlag": transaction_fee_flag,
                "walletType": wallet_type,
                "name": name,
            },
        )
        return data if isinstance(data, dict) else {"data": data}

    def list_withdraw_history(
        self,
        *,
        coin: str | None = None,
        withdraw_order_id: str | None = None,
        status: int | None = None,
        offset: int | None = None,
        limit: int | None = None,
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> list[dict[str, Any]]:
        data = self._request_signed(
            "GET",
            "/sapi/v1/capital/withdraw/history",
            params={
                "coin": coin,
                "withdrawOrderId": withdraw_order_id,
                "status": status,
                "offset": offset,
                "limit": limit,
                "startTime": start_time,
                "endTime": end_time,
            },
        )
        return data if isinstance(data, list) else []
