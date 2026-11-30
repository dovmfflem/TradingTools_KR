import test from "node:test"
import assert from "node:assert/strict"
import { tickerSubscriptions, parseLastPrice } from "../node/ticker-protocol.mjs"

const at = 1_800_000_000_000
for (const [exchange, message, channel] of [
  ["upbit", { type: "ticker", code: "KRW-BTC", trade_price: 123, timestamp: at }, "ticker"],
  ["bithumb", { type: "ticker", code: "KRW-BTC", trade_price: 123, timestamp: at }, "ticker"],
  ["coinone", { response_type: "DATA", channel: "TICKER", data: { quote_currency: "KRW", target_currency: "BTC", last: "123", ask_best_price: "140", timestamp: at } }, "TICKER"],
  ["korbit", { type: "ticker", symbol: "btc_krw", timestamp: at, data: { close: "123", bestAskPrice: "140" } }, "ticker"],
  ["binance", { data: { e: "24hrTicker", s: "BTCUSDT", c: "123", E: at } }, "btcusdt@ticker"],
  ["bybit", { type: "delta", topic: "tickers.BTCUSDT", ts: at, data: { symbol: "BTCUSDT", lastPrice: "123", markPrice: "140" } }, "tickers.BTCUSDT"],
]) {
  test(exchange + " subscription and last-price event", () => {
    assert.ok(JSON.stringify(tickerSubscriptions(exchange, ["BTC"])).includes(channel))
    const expected = { symbol: "BTC", last: 123, at }
    if (exchange === "coinone" || exchange === "korbit") expected.book = { bid: null, ask: 140, at }
    assert.deepEqual(parseLastPrice(exchange, message, at + 50), expected)
    assert.equal(parseLastPrice(exchange, { result: null }, at), null)
  })
}

test("an unrelated Bybit delta or a non-KRW spot ticker does not overwrite the last trade", () => {
  assert.equal(parseLastPrice("bybit", { topic: "tickers.BTCUSDT", ts: at, data: { symbol: "BTCUSDT", markPrice: "100" } }, at), null)
  assert.equal(parseLastPrice("upbit", { type: "ticker", code: "BTC-ETH", trade_price: 123, timestamp: at }, at), null)
})

test("a full Binance catalog uses bounded subscription frames on one socket", () => {
  const symbols = Array.from({ length: 600 }, (_, index) => "ASSET" + index)
  const frames = tickerSubscriptions("binance", symbols)
  assert.equal(frames.length, 6)
  assert.deepEqual(frames.flatMap(frame => frame.params), symbols.map(s => s.toLowerCase() + "usdt@ticker"))
})

test("ticker metrics use rolling quote-currency turnover and signed percent units", () => {
  const base = { type: "ticker", code: "KRW-BTC", trade_price: 100, timestamp: at,
    acc_trade_price_24h: 12, acc_trade_price: 900, signed_change_rate: 0.77 }
  for (const exchange of ["upbit", "bithumb"]) {
    const q = parseLastPrice(exchange, base, at)
    assert.equal(q.turnover24h, 12)
    assert.equal(q.change24h, undefined)
  }
  const coinone = parseLastPrice("coinone", { response_type: "DATA", channel: "TICKER",
    data: { quote_currency: "KRW", target_currency: "BTC", last: "100", first: "80", quote_volume: "0", timestamp: at } }, at)
  assert.equal(coinone.turnover24h, 0)
  assert.equal(coinone.change24h, undefined)
  for (const [exchange, frame] of [
    ["korbit", { type: "ticker", symbol: "btc_krw", timestamp: at, data: { close: "100", quoteVolume: "42", priceChangePercent: "-2" } }],
    ["binance", { data: { e: "24hrTicker", s: "BTCUSDT", c: "100", E: at, q: "42", v: "850", P: "-2" } }],
  ]) {
    const q = parseLastPrice(exchange, frame, at)
    assert.equal(q.turnover24h, 42)
    assert.equal(q.change24h, -2)
  }
})

test("Bybit stats-only and last-only deltas merge per connection and symbol", () => {
  const previous = new Map()
  const parse = (type, data, ts) => parseLastPrice("bybit", { type, topic: "tickers.BTCUSDT", ts, data: { symbol: "BTCUSDT", ...data } }, ts, previous)
  parse("snapshot", { lastPrice: "100", turnover24h: "42", price24hPcnt: "-0.02" }, at)
  assert.deepEqual(parse("delta", { turnover24h: "50" }, at + 1), { symbol: "BTC", last: 100, at: at + 1, turnover24h: 50, change24h: -2 })
  assert.equal(parse("delta", { lastPrice: "102" }, at + 2).turnover24h, 50)
  assert.equal(parse("snapshot", { lastPrice: "99" }, at + 3).turnover24h, undefined)
})

test("ticker best bid/ask are independent of last trade and preserve the book observation time", () => {
  const coinone = parseLastPrice("coinone", { response_type: "DATA", channel: "TICKER", data: {
    quote_currency: "KRW", target_currency: "BTC", last: "111", bid_best_price: "99", ask_best_price: "100", timestamp: at } }, at)
  assert.deepEqual(coinone.book, { bid: 99, ask: 100, at })
  const digitalx = parseLastPrice("korbit", { type: "ticker", symbol: "btc_krw", timestamp: at,
    data: { close: "90", bestBidPrice: null, bestAskPrice: "100" } }, at)
  assert.deepEqual(digitalx.book, { bid: null, ask: 100, at })
  const previous = new Map()
  const parse = (type, data, ts) => parseLastPrice("bybit", { type, topic: "tickers.BTCUSDT", ts, data: { symbol: "BTCUSDT", ...data } }, ts, previous)
  parse("snapshot", { lastPrice: "102", bid1Price: "99", ask1Price: "100" }, at)
  const bookUpdate = parse("delta", { bid1Price: "98" }, at + 1)
  assert.deepEqual(bookUpdate.book, { bid: 98, ask: 100, at: at + 1 })
  assert.equal(bookUpdate.at, at)
  assert.deepEqual(parse("delta", { turnover24h: "500" }, at + 2).book, { bid: 98, ask: 100, at: at + 1 })
  assert.equal(parse("delta", { ask1Price: "" }, at + 3).book.ask, null)
})
