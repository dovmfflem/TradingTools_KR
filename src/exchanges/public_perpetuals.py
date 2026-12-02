"""Public KRW-board inputs for Bitget, Gate and OKX USDT perpetuals."""
import math
from time import time_ns

import requests


BASE_URLS = {
    "bitget": "https://api.bitget.com",
    "gate": "https://api.gateio.ws",
    "okx": "https://www.okx.com",
}


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def positive(value):
    result = number(value)
    return result if result is not None and result > 0 else None


def funding(rate, hours, next_at, observed):
    return {"rate": number(rate), "hours": positive(hours), "nextAt": positive(next_at), "observedAt": observed}


class PublicPerpetuals:
    def __init__(self, exchange, *, timeout_seconds=3):
        self.exchange = exchange
        self.timeout = timeout_seconds
        self.session = requests.Session()

    def close(self):
        self.session.close()

    def _list(self, path, params=None):
        response = self.session.get(BASE_URLS[self.exchange] + path, params=params, timeout=self.timeout)
        response.raise_for_status()
        payload = response.json()
        if self.exchange != "gate":
            expected = "00000" if self.exchange == "bitget" else "0"
            if not isinstance(payload, dict) or payload.get("code") != expected:
                raise ValueError("PUBLIC_PERPETUAL_REQUEST_REJECTED")
            payload = payload.get("data")
        if not isinstance(payload, list) or not all(isinstance(item, dict) for item in payload):
            raise ValueError("PUBLIC_PERPETUAL_RESPONSE_INVALID")
        return payload

    def markets(self):
        if self.exchange == "bitget":
            rows = self._list("/api/v2/mix/market/contracts", {"productType": "USDT-FUTURES"})
            return {r["symbol"]: {"symbol": r["baseCoin"], "fundingHours": positive(r.get("fundInterval"))}
                    for r in rows if r.get("symbolStatus") == "normal" and r.get("symbolType") == "perpetual"
                    and r.get("isRwa") != "YES" and r.get("quoteCoin") == "USDT"
                    and r.get("symbol") == str(r.get("baseCoin")) + "USDT"}
        if self.exchange == "gate":
            rows = self._list("/api/v4/futures/usdt/contracts")
            now = time_ns() // 1_000_000
            return {r["name"]: {"symbol": r["name"][:-5],
                                "fundingHours": (positive(r.get("funding_interval")) or 0) / 3600 or None,
                                "funding": funding(r.get("funding_rate"), (positive(r.get("funding_interval")) or 0) / 3600,
                                                   (positive(r.get("funding_next_apply")) or 0) * 1000, now)}
                    for r in rows if str(r.get("name", "")).endswith("_USDT") and r.get("in_delisting") is False
                    and r.get("status", "trading") == "trading" and r.get("is_pre_market") is not True}
        rows = self._list("/api/v5/public/instruments", {"instType": "SWAP"})
        return {r["instId"]: {"symbol": r["instId"][:-10]} for r in rows if r.get("state") == "live"
                and r.get("ctType") == "linear" and r.get("settleCcy") == "USDT"
                and str(r.get("instId", "")).endswith("-USDT-SWAP")}

    def tickers(self):
        if self.exchange == "bitget":
            rows = self._list("/api/v2/mix/market/tickers", {"productType": "USDT-FUTURES"})
        elif self.exchange == "gate":
            rows = self._list("/api/v4/futures/usdt/tickers")
        else:
            rows = self._list("/api/v5/market/tickers", {"instType": "SWAP"})
        now = time_ns() // 1_000_000
        result = {}
        for r in rows:
            extra = {}
            if self.exchange == "bitget":
                key, last, bid, ask = r.get("symbol"), r.get("lastPr"), r.get("bidPr"), r.get("askPr")
                change, turnover = number(r.get("change24h")), number(r.get("quoteVolume"))
                change = change * 100 if change is not None else None
                extra["funding"] = funding(r.get("fundingRate"), None, r.get("nextFundingTime"), now)
            elif self.exchange == "gate":
                key, last, bid, ask = r.get("contract"), r.get("last"), r.get("highest_bid"), r.get("lowest_ask")
                change, turnover = number(r.get("change_percentage")), number(r.get("volume_24h_quote"))
            else:
                key, last, bid, ask = r.get("instId"), r.get("last"), r.get("bidPx"), r.get("askPx")
                last, opened, volume = positive(last), positive(r.get("open24h")), number(r.get("volCcy24h"))
                change, turnover = (last / opened - 1) * 100 if last and opened else None, last * volume if last and volume is not None else None
                extra["turnoverEstimated"] = True
            if isinstance(key, str):
                result[key] = dict(last=positive(last), bid=positive(bid), ask=positive(ask), at=positive(r.get("ts")) or now,
                                   turnover24h=turnover if turnover is not None and turnover >= 0 else None, change24h=change, **extra)
        return result
