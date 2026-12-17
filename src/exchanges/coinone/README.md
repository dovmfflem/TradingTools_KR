# Coinone WebSocket Notes

## REST order lookup

Pass `additional_data=True` to `get_order`, `get_order_detail`,
`list_active_orders`, or `list_completed_orders` (with or without a ticker) to
include `user_order_id` for orders that were placed with one. The field is in
`order` for an individual lookup and in each applicable list entry. Omitting
the option uses the Coinone default of `false`.

[Coinone v1.8.0 release notice](https://docs.coinone.co.kr/changelog/주문-조회-user_order_id-응답-지원-안내)

## What This Module Does

- `coinone_websocket.py` subscribes to Coinone ORDERBOOK streams and stores normalized top levels in-memory.
- Stored shape per ticker key:
  - `asks`: list of `{price, qty}` sorted ascending by price
  - `bids`: list of `{price, qty}` sorted descending by price
  - `updated_at`, `asks_updated_at`, `bids_updated_at`

## Main Flow

1. Subscribe with `request_type=SUBSCRIBE`, `channel=ORDERBOOK`, and topic `{quote_currency, target_currency}`.
2. Parse incoming `DATA/ORDERBOOK` payload.
3. Normalize each level (`price|p`, `qty|q`) into floats.
4. Sort and keep top `count` levels.
5. Update in-memory book and emit `SOURCE_ORDERBOOK` event.

## Quick Usage

Use `CoinoneDataBank` to collect live orderbook snapshots in memory.

```python
import time

from src.exchanges.coinone.coinone_websocket import CoinoneDataBank


bank = CoinoneDataBank(["usdt-krw"], count=5, auto_start=True)
time.sleep(3)
print(bank.get_orderbook("usdt-krw"))
bank.stop()
```

## Self-match prevention

Pass `smp_type="CANCEL_TAKER"` to `CoinoneRest.place_order` to request cancellation
of the incoming order's unfilled remainder before it would match an order from
the same account. Coinone excludes post-only orders. A successful submission
can still lead to `CANCELED_SMP` in order details or a `prevented` MYORDER event.
In a prevention event, `prevented_qty` and `prevented_amount` describe the canceled
quantity or amount.

[Coinone self-match prevention notice](https://docs.coinone.co.kr/changelog/자전거래-체결-방지smp-지원-안내)
