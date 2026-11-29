import assert from "node:assert/strict"
import test from "node:test"
import { bestQuoteSubscriptions, openBestQuoteStream, parseBestQuote } from "../node/best-quote-stream.mjs"

const at = 1_800_000_000_000
test("public futures subscribe and parse only current executable top-of-book snapshots", () => {
  assert.deepEqual(bestQuoteSubscriptions("binance", ["BTC"])[0].params, ["btcusdt@bookTicker"])
  assert.deepEqual(bestQuoteSubscriptions("bybit", ["BTC"])[0].args, ["orderbook.1.BTCUSDT"])
  const data = { e: "bookTicker", s: "BTCUSDT", b: "99", B: "1", a: "100", A: "3", E: at }
  assert.deepEqual(parseBestQuote("binance", { data }, at), { symbol: "BTC", bid: 99, ask: 100, bidSize: 1, askSize: 3, at })
  assert.equal(parseBestQuote("binance", { ...data, E: at - 60_001 }, at), null)
  assert.equal(parseBestQuote("binance", { ...data, B: "0" }, at), null)
  const item = { topic: "orderbook.1.BTCUSDT", type: "snapshot", ts: at, data: { s: "BTCUSDT", b: [["99", "1"]], a: [["100", "2"]] } }
  assert.deepEqual(parseBestQuote("bybit", item, at), { symbol: "BTC", bid: 99, ask: 100, bidSize: 1, askSize: 2, at })
  assert.equal(parseBestQuote("bybit", { ...item, type: "delta" }, at), null)
  assert.equal(parseBestQuote("bybit", { ...item, topic: "orderbook.50.BTCUSDT" }, at), null)
})

test("idle data deadline and a subscription rejection close the socket once", () => {
  for (const cause of ["QUOTE_DATA_TIMED_OUT", "QUOTE_SUBSCRIBE_REJECTED"]) {
    let socket, time = at
    const timers = new Map(), failures = []
    const later = (fn, ms) => { const token = {}; timers.set(token, { fn, ms }); return token }
    class Socket extends EventTarget {
      readyState = 0
      constructor() { super(); socket = this }
      send() {}
      close() { this.readyState = 3; this.dispatchEvent(new Event("close")) }
    }
    const stop = openBestQuoteStream("binance", ["BTC"], { onFailure: code => failures.push(code), onQuote: assert.fail },
      { now: () => time, WebSocketImpl: Socket, later, cancel: token => timers.delete(token) })
    assert.ok([...timers.values()].some(t => t.ms === 10_000))
    socket.readyState = 1
    socket.dispatchEvent(new Event("open"))
    if (cause === "QUOTE_DATA_TIMED_OUT") {
      time += 45_000
      const idle = [...timers.values()].find(t => t.ms === 45_000)
      idle.fn()
    } else socket.dispatchEvent(new MessageEvent("message", { data: '{"code":2,"msg":"bad subscription"}' }))
    stop()
    assert.deepEqual(failures, [cause])
    assert.equal(timers.size, 0)
  }
})
