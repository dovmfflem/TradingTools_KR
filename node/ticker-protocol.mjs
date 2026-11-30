// Public ticker snapshots and updates in the market's native quote currency.
export function tickerSubscriptions(exchange, symbols) {
  if (!Array.isArray(symbols) || !symbols.length || symbols.length > 600 ||
      symbols.some(s => typeof s !== "string" || !/^[A-Z0-9]{1,20}$/.test(s))) throw new Error("INVALID_TICKER_SYMBOLS")
  if (exchange === "upbit" || exchange === "bithumb") {
    return [[{ ticket: globalThis.crypto.randomUUID() }, { type: "ticker", codes: symbols.map(s => "KRW-" + s) }, { format: "DEFAULT" }]]
  }
  if (exchange === "coinone") return symbols.map(target_currency => ({
    request_type: "SUBSCRIBE", channel: "TICKER", topic: { quote_currency: "KRW", target_currency }, format: "DEFAULT",
  }))
  if (exchange === "korbit") return [[{ requestId: 1, method: "subscribe", type: "ticker",
    symbols: symbols.map(s => s.toLowerCase() + "_krw") }]]
  if (exchange === "binance") {
    const frames = []
    for (let i = 0; i < symbols.length; i += 100) {
      frames.push({ id: frames.length + 1, method: "SUBSCRIBE", params: symbols.slice(i, i + 100).map(s => s.toLowerCase() + "usdt@ticker") })
    }
    return frames
  }
  if (exchange === "bybit") return [{ op: "subscribe", args: symbols.map(s => "tickers." + s + "USDT") }]
  throw new Error("UNSUPPORTED_EXCHANGE")
}

function metric(value) {
  if (typeof value !== "number" && (typeof value !== "string" || !value.trim())) return null
  const number = Number(value)
  return Number.isFinite(number) ? number : null
}

export function parseLastPrice(exchange, message, receivedAt, previous) {
  if (!message || typeof message !== "object") return null
  let symbol, price, timestamp, turnover, change, bid, ask, bookAt, statsAt
  const data = message.data
  switch (exchange) {
    case "upbit":
    case "bithumb":
      if (message.type !== "ticker" || !message.code?.startsWith("KRW-")) return null
      symbol = message.code.slice(4)
      price = message.trade_price
      timestamp = message.timestamp
      turnover = message.acc_trade_price_24h
      break
    case "coinone":
      if (message.response_type !== "DATA" || message.channel !== "TICKER" || data?.quote_currency !== "KRW") return null
      symbol = data.target_currency
      price = data.last
      timestamp = data.timestamp
      turnover = data.quote_volume
      bid = data.bid_best_price
      ask = data.ask_best_price
      bookAt = timestamp
      break
    case "korbit":
      if (message.type !== "ticker" || !message.symbol?.endsWith("_krw")) return null
      symbol = message.symbol.slice(0, -4).toUpperCase()
      price = data?.close
      timestamp = message.timestamp
      turnover = data?.quoteVolume
      change = data?.priceChangePercent
      bid = data?.bestBidPrice
      ask = data?.bestAskPrice
      bookAt = timestamp
      break
    case "binance": {
      const ticker = data ?? message
      if (ticker.e !== "24hrTicker" || !ticker.s?.endsWith("USDT")) return null
      symbol = ticker.s.slice(0, -4)
      price = ticker.c
      timestamp = ticker.E
      turnover = ticker.q
      change = ticker.P
      break
    }
    case "bybit":
      if (!data?.symbol?.endsWith("USDT") || message.topic !== "tickers." + data.symbol) return null
      symbol = data.symbol.slice(0, -4)
      const hasBook = Object.hasOwn(data, "bid1Price") || Object.hasOwn(data, "ask1Price")
      const hasStats = data.lastPrice != null || data.turnover24h != null || data.price24hPcnt != null
      if (!hasBook && !hasStats) return null
      const prior = message.type === "delta" ? previous?.get(symbol) : undefined
      if (prior && message.ts < Math.max(prior.at, prior.book?.at ?? 0)) return null
      price = data.lastPrice ?? prior?.last
      turnover = data.turnover24h ?? prior?.turnover24h
      const fraction = metric(data.price24hPcnt)
      change = data.price24hPcnt == null ? prior?.change24h : fraction == null ? null : fraction * 100
      timestamp = message.ts
      statsAt = hasStats ? timestamp : prior?.at
      bid = Object.hasOwn(data, "bid1Price") ? data.bid1Price : prior?.book?.bid
      ask = Object.hasOwn(data, "ask1Price") ? data.ask1Price : prior?.book?.ask
      bookAt = hasBook ? timestamp : prior?.book?.at
      break
    default: return null
  }
  const last = Number(price), at = Number(timestamp)
  if (typeof symbol !== "string" || !/^[A-Z0-9]{1,20}$/.test(symbol) || !Number.isFinite(last) || last <= 0 ||
      !Number.isSafeInteger(at) || at <= 0 || at > receivedAt + 5000) return null
  const quote = { symbol, last, at: Math.min(statsAt ?? at, receivedAt) }
  const amount = metric(turnover), percent = metric(change)
  if (amount !== null && amount >= 0) quote.turnover24h = amount
  if (percent !== null) quote.change24h = percent
  const bestBid = metric(bid), bestAsk = metric(ask)
  if ((bestBid > 0 || bestAsk > 0) && !(bestBid > 0 && bestAsk > 0 && bestBid > bestAsk)) {
    quote.book = { bid: bestBid > 0 ? bestBid : null, ask: bestAsk > 0 ? bestAsk : null, at: Math.min(Number(bookAt), receivedAt) }
  }
  if (exchange === "bybit") previous?.set(symbol, quote)
  return quote
}
