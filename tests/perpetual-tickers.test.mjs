import test from "node:test"
import assert from "node:assert/strict"
import { perpetualEvents, perpetualSubscriptions } from "../node/perpetual-tickers.mjs"

const at = 1_800_000_000_000

test("Bitget subscribes to USDT ticker; preserves book and converts fractional change", () => {
  assert.deepEqual(perpetualSubscriptions("bitget", ["BTC"])[0].args, [{ instType: "USDT-FUTURES", channel: "ticker", instId: "BTCUSDT" }])
  const [quote] = perpetualEvents("bitget", { arg: { channel: "ticker" }, data: [{
    instId: "BTCUSDT", lastPr: "11", bidPr: "10", askPr: "11", change24h: "-0.02", quoteVolume: "12", fundingRate: "0",
    nextFundingTime: String(at + 3600000), ts: String(at),
  }] }, at)
  assert.deepEqual(quote.book, { bid: 10, ask: 11, at })
  assert.equal(quote.change24h, -2)
  assert.equal(quote.turnover24h, 12)
  assert.equal(quote.funding.rate, 0)
})

test("Gate accepts all ticker events and maps its independent book channel", () => {
  const frames = perpetualSubscriptions("gate", ["BTC", "ETH"], () => at)
  assert.deepEqual(frames.map(frame => frame.channel), ["futures.tickers", "futures.book_ticker"])
  const tickers = perpetualEvents("gate", { channel: "futures.tickers", event: "update", time_ms: at, result: [
    { contract: "BTC_USDT", last: "10", volume_24h_quote: "20", change_percentage: "4" },
    { contract: "ETH_USDT", last: "30" },
  ] }, at)
  assert.deepEqual(tickers.map(quote => quote.symbol), ["BTC", "ETH"])
  assert.equal(tickers[0].turnover24h, 20)
  assert.equal(tickers[0].change24h, 4)
  assert.deepEqual(perpetualEvents("gate", { channel: "futures.book_ticker", event: "update",
    result: { s: "BTC_USDT", b: "9", a: "10", t: at } }, at), [{ symbol: "BTC", at, book: { bid: 9, ask: 10, at } }])
})

test("OKX prices use SWAP markets, convert base volume to estimated quote turnover, and parse funding schedule", () => {
  assert.deepEqual(perpetualSubscriptions("okx", ["BTC"]).map(frame => frame.args[0].channel), ["tickers", "funding-rate"])
  const [quote] = perpetualEvents("okx", { arg: { channel: "tickers" },
    data: [{ instId: "BTC-USDT-SWAP", ts: at, last: "10", volCcy24h: "3", open24h: "8" }] }, at)
  assert.equal(quote.turnover24h, 30)
  assert.equal(quote.turnoverEstimated, true)
  assert.equal(quote.change24h, 25)
  const nextAt = at + 3600000
  const [fund] = perpetualEvents("okx", { arg: { channel: "funding-rate" },
    data: [{ instId: "BTC-USDT-SWAP", fundingRate: "-0.0005", fundingTime: nextAt, nextFundingTime: nextAt + 4 * 3600000 }] }, at)
  assert.deepEqual(fund.funding, { rate: -0.0005, nextAt, hours: 4, observedAt: at })
})
