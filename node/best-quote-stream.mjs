import { createBinanceFuturesMarketSocket, createBybitLinearSocket, createPublicPerpetualSocket, createPublicSocket, spotDepthQuote, spotDepthSubscriptions } from "./public-streams.mjs"
import { parseLastPrice, tickerSubscriptions } from "./ticker-protocol.mjs"
import { additionalTickerExchanges, perpetualEvents, perpetualSubscriptions } from "./perpetual-tickers.mjs"
import { startPublicHeartbeat } from "./public-heartbeat.mjs"

export function bestQuoteSubscriptions(exchange, symbols) {
  if (!Array.isArray(symbols) || symbols.length === 0 || symbols.length > 600 ||
      symbols.some(symbol => !/^[A-Z0-9]{1,20}$/.test(symbol))) throw new Error("INVALID_QUOTE_SYMBOLS")
  if (exchange === "binance") {
    const frames = []
    for (let i = 0; i < symbols.length; i += 100) frames.push({ method: "SUBSCRIBE", id: frames.length + 1,
      params: symbols.slice(i, i + 100).map(s => s.toLowerCase() + "usdt@bookTicker") })
    return frames
  }
  if (exchange === "bybit") return [{ op: "subscribe", args: symbols.map(s => "orderbook.1." + s + "USDT") }]
  return spotDepthSubscriptions(exchange, symbols.map(s => "KRW-" + s))
}

export function parseBestQuote(exchange, message, receivedAt) {
  let quote, timestamp
  if (exchange === "binance" || exchange === "bybit") {
    const row = message?.data ?? message
    if (!/^[A-Z0-9]{1,20}USDT$/.test(row?.s)) return null
    const symbol = row.s.slice(0, -4)
    if (exchange === "bybit") {
      if (message.type !== "snapshot" || message.topic !== "orderbook.1." + row.s ||
          !(Number(row.b?.[0]?.[1]) > 0 && Number(row.a?.[0]?.[1]) > 0)) return null
      quote = { symbol, bid: Number(row.b[0][0]), ask: Number(row.a[0][0]),
        bidSize: Number(row.b[0][1]), askSize: Number(row.a[0][1]) }
      timestamp = message.ts
    } else {
      if (row.e !== "bookTicker" || !(Number(row.B) > 0 && Number(row.A) > 0)) return null
      quote = { symbol, bid: Number(row.b), ask: Number(row.a), bidSize: Number(row.B), askSize: Number(row.A) }
      timestamp = row.E
    }
  } else {
    quote = spotDepthQuote(exchange, message, { includeSizes: true })
    timestamp = message?.data?.timestamp ?? message?.timestamp ?? message?.tms
  }
  if (!quote || !Number.isFinite(quote.bid) || !Number.isFinite(quote.ask) || quote.bid <= 0 || quote.bid > quote.ask) return null
  let at = timestamp == null ? receivedAt : Number(timestamp)
  if (at > 100_000_000_000_000) at = Math.floor(at / 1000)
  if (!Number.isFinite(at) || at < receivedAt - 60_000 || at > receivedAt + 5_000) return null
  return { ...quote, bidSize: Number.isFinite(quote.bidSize) && quote.bidSize > 0 ? quote.bidSize : null,
    askSize: Number.isFinite(quote.askSize) && quote.askSize > 0 ? quote.askSize : null, at: Math.min(at, receivedAt) }
}

// One public socket, no credentials, Origin override or internal reconnect.
// Bound connection setup (10s), first quote / idle data (45s) and subscription pacing.
export function openBestQuoteStream(exchange, symbols, callbacks, options) {
  return openMarketStream(exchange, symbols, callbacks, bestQuoteSubscriptions, parseBestQuote, options)
}

export function openTickerStream(exchange, symbols, callbacks, options) {
  if (Object.hasOwn(additionalTickerExchanges, exchange)) {
    return openMarketStream(exchange, symbols, callbacks, perpetualSubscriptions, perpetualEvents, options,
      options => createPublicPerpetualSocket(exchange, options))
  }
  const previous = exchange === "bybit" ? new Map() : undefined
  return openMarketStream(exchange, symbols, callbacks, tickerSubscriptions,
    (venue, message, received) => parseLastPrice(venue, message, received, previous), options,
    exchange === "binance" ? createBinanceFuturesMarketSocket : undefined)
}

function openMarketStream(exchange, symbols, { onQuote, onFailure }, subscriptions, parse, {
  now = Date.now, later = setTimeout, cancel = clearTimeout, WebSocketImpl = globalThis.WebSocket,
} = {}, socketFactory) {
  const frames = subscriptions(exchange, symbols, now)
  const allowed = new Set(symbols)
  const options = { WebSocketImpl, setTimeoutImpl: later, clearTimeoutImpl: cancel }
  const socket = socketFactory ? socketFactory(options) : exchange === "bybit" ? createBybitLinearSocket(options)
    : createPublicSocket(exchange === "binance" ? "binance_futures" : exchange, options)
  socket.binaryType = "arraybuffer"
  const decoder = new TextDecoder()
  let stopped = false, sendTimer, idleTimer, heartbeat, lastData = now(), index = 0
  function stop() {
    if (stopped) return
    stopped = true
    cancel(sendTimer)
    cancel(idleTimer)
    heartbeat?.stop()
    if (socket.readyState < 2) socket.close()
    // A server ws transport can release a peer that never acknowledges close.
    if (socket.readyState !== 3 && typeof socket.terminate === "function") {
      const closing = later(() => socket.terminate(), 2000)
      socket.addEventListener("close", () => cancel(closing), { once: true })
    }
  }
  function fail(code) {
    if (stopped) return
    stop()
    onFailure(code)
  }
  function watch() {
    const remaining = lastData + 45_000 - now()
    if (remaining <= 0) return fail("QUOTE_DATA_TIMED_OUT")
    idleTimer = later(watch, remaining)
  }
  function sendNext() {
    if (stopped) return
    try { socket.send(JSON.stringify(frames[index++])) } catch { return fail("QUOTE_SUBSCRIBE_FAILED") }
    if (index < frames.length) sendTimer = later(sendNext, exchange === "bitget" ? 150 : 50)
  }
  socket.addEventListener("open", () => {
    if (stopped) return
    lastData = now()
    watch()
    heartbeat = startPublicHeartbeat(exchange, socket, { later, cancel, onFailure: fail })
    sendNext()
  })
  socket.addEventListener("message", ({ data }) => {
    if (stopped) return
    let message
    const payload = typeof data === "string" ? data : decoder.decode(data)
    if (payload === "pong" && heartbeat?.receive(payload)) return
    try { message = JSON.parse(payload) }
    catch { return fail("QUOTE_FRAME_INVALID") }
    if (heartbeat?.receive(message)) return
    if (message?.error || message?.event === "error" || message?.code && exchange === "binance" || message?.success === false ||
        ["error", "fail"].includes(message?.status) || message?.response_type === "ERROR") return fail("QUOTE_SUBSCRIBE_REJECTED")
    const received = now()
    const parsed = parse(exchange, message, received)
    for (const quote of Array.isArray(parsed) ? parsed : parsed ? [parsed] : []) {
      if (!allowed.has(quote.symbol)) continue
      lastData = received
      onQuote(quote)
    }
  })
  socket.addEventListener("error", () => fail(socket.tradingToolsFailure ?? "QUOTE_SOCKET_ERROR"))
  socket.addEventListener("close", event => fail(socket.tradingToolsFailure ?? "QUOTE_SOCKET_CLOSED_" + event.code))
  return stop
}
