import { binanceDepthSubscriptionStatus, orderbookSubscription } from "../node/public-streams.mjs"
import assert from "node:assert/strict"
import test from "node:test"
import { fetchPublicOrderbook } from "../node/public-orderbook-rest.mjs"

const timestamp = 1780000000000
const unit = { ask_price: 101, ask_size: 2, bid_price: 100, bid_size: 3 }
const sides = { asks: [{ price: "101", qty: "2" }], bids: [{ price: "100", qty: "3" }] }
const depth = { asks: [["101", "2"]], bids: [["100", "3"]], E: timestamp }

for (const [exchange, quote, endpoint, payload] of [
  ["upbit", "BTC", "https://api.upbit.com/v1/orderbook?markets=BTC-ETH&count=15", [{ market: "BTC-ETH", timestamp, orderbook_units: [unit] }]],
  ["bithumb", "KRW", "https://api.bithumb.com/v1/orderbook?markets=KRW-ETH", [{ market: "KRW-ETH", timestamp, orderbook_units: [unit] }]],
  ["coinone", "KRW", "https://api.coinone.co.kr/public/v2/orderbook/KRW/ETH?size=15", { ...sides, result: "success", timestamp, quote_currency: "KRW", target_currency: "ETH" }],
  ["korbit", "KRW", "https://api.digitalx.miraeasset.com/v2/orderbook?symbol=eth_krw", { success: true, data: { ...sides, timestamp } }],
  ["binance_spot", "USDT", "https://api.binance.com/api/v3/depth?symbol=ETHUSDT&limit=20", depth],
  ["binance_futures", "USDT", "https://fapi.binance.com/fapi/v1/depth?symbol=ETHUSDT&limit=20", depth],
]) {
  test(`${exchange} public GET ${endpoint}`, async () => {
    let calls = 0
    const snapshot = await fetchPublicOrderbook(exchange, "ETH", quote, { fetchImpl: async (url, options) => {
      calls++
      assert.equal(url, endpoint)
      assert.equal(options.signal.aborted, false)
      return Response.json(payload)
    } })
    assert.equal(calls, 1)
    assert.deepEqual(snapshot, { market: `${quote}-ETH`, timestamp, asks: [{ price: 101, quantity: 2 }], bids: [{ price: 100, quantity: 3 }] })
  })
}

test("wrong market is rejected and caller abort reaches the public HTTP request", async () => {
  await assert.rejects(fetchPublicOrderbook("upbit", "ETH", "KRW", { fetchImpl: async () =>
    Response.json([{ market: "KRW-BTC", timestamp, orderbook_units: [unit] }]) }), /INVALID_ORDERBOOK/)
  const controller = new AbortController()
  const reading = fetchPublicOrderbook("binance_futures", "ETH", "USDT", { signal: controller.signal,
    fetchImpl: (_, { signal }) => new Promise((_resolve, reject) => signal.addEventListener("abort", () => reject(signal.reason))) })
  controller.abort()
  await assert.rejects(reading, { name: "AbortError" })
})

test("Binance Futures O uses OUSDT for REST and ousdt for the live order book", async () => {
  const book = await fetchPublicOrderbook("binance_futures", "O", "USDT", {
    fetchImpl: async (url) => {
      assert.equal(new URL(url).searchParams.get("symbol"), "OUSDT")
      return Response.json({ symbol: "OUSDT", E: timestamp, asks: [["1", "2"]], bids: [["0.9", "3"]] })
    },
  })
  assert.deepEqual(book, { market: "USDT-O", timestamp, asks: [{ price: 1, quantity: 2 }], bids: [{ price: 0.9, quantity: 3 }] })
  assert.deepEqual(orderbookSubscription("binance_futures", "USDT", "O").params, ["ousdt@depth20@100ms"])
})

test("Binance subscription acknowledgements are distinguished from books and errors", () => {
  const { id } = orderbookSubscription("binance_spot", "USDT", "ETH")
  assert.equal(binanceDepthSubscriptionStatus({ result: null, id }), "SUBSCRIBED")
  assert.equal(binanceDepthSubscriptionStatus({ result: null, id: "different" }), null)
  assert.equal(binanceDepthSubscriptionStatus({ lastUpdateId: 1, asks: [], bids: [] }), null)
  assert.equal(binanceDepthSubscriptionStatus({ code: 2, id, msg: "invalid request" }), "REJECTED")
  assert.equal(binanceDepthSubscriptionStatus({ code: 2, msg: "invalid request" }), "REJECTED")
})
