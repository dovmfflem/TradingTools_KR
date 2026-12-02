export const additionalTickerExchanges = {
  bitget: "wss://ws.bitget.com/v2/ws/public",
  gate: "wss://fx-ws.gateio.ws/v4/ws/usdt",
  okx: "wss://ws.okx.com:8443/ws/v5/public",
}

export function perpetualSubscriptions(exchange, symbols, now = Date.now) {
  const frames = []
  for (let index = 0; index < symbols.length; index += 40) {
    const batch = symbols.slice(index, index + 40)
    if (exchange === "bitget") {
      frames.push({ op: "subscribe", args: batch.map(symbol => ({ instType: "USDT-FUTURES", channel: "ticker", instId: symbol + "USDT" })) })
    } else if (exchange === "gate") {
      for (const channel of ["futures.tickers", "futures.book_ticker"]) {
        frames.push({ time: Math.floor(now() / 1000), channel, event: "subscribe", payload: batch.map(s => s + "_USDT") })
      }
    } else {
      for (const channel of ["tickers", "funding-rate"]) {
        frames.push({ op: "subscribe", args: batch.map(s => ({ channel, instId: s + "-USDT-SWAP" })) })
      }
    }
  }
  return frames
}

const finite = value => typeof value === "number" || (typeof value === "string" && value.trim()) ? Number(value) : NaN
const positive = value => Number.isFinite(finite(value)) && finite(value) > 0 ? finite(value) : null

export function perpetualEvents(exchange, message, receivedAt) {
  const rows = exchange === "gate" && message?.event === "update" ? message.result : message?.data
  const events = []
  for (const row of Array.isArray(rows) ? rows : rows ? [rows] : []) {
    if (!row || typeof row !== "object") continue
    const symbol = exchange === "bitget" ? (row.instId ?? message.arg?.instId)?.match(/^([A-Z0-9]{1,20})USDT$/)?.[1]
      : exchange === "gate" ? (row.contract ?? row.s)?.match(/^([A-Z0-9]{1,20})_USDT$/)?.[1]
        : row.instId?.match(/^([A-Z0-9]{1,20})-USDT-SWAP$/)?.[1]
    if (!symbol) continue
    const stamp = positive(row.ts ?? row.t ?? message.time_ms ?? message.ts) ?? receivedAt
    if (stamp > receivedAt + 5000) continue
    const at = Math.min(stamp, receivedAt)
    const quote = { symbol, at }
    let last, bid, ask, turnover, change
    if (exchange === "bitget" && message.arg?.channel === "ticker") {
      last = row.lastPr
      bid = row.bidPr
      ask = row.askPr
      turnover = row.quoteVolume ?? row.usdtVolume
      change = finite(row.change24h) * 100
      const nextAt = positive(row.nextFundingTime)
      if (nextAt) quote.funding = { rate: Number.isFinite(finite(row.fundingRate)) ? finite(row.fundingRate) : null, nextAt, observedAt: at }
    } else if (exchange === "gate" && message.channel === "futures.tickers") {
      last = row.last
      turnover = row.volume_24h_quote
      change = finite(row.change_percentage)
    } else if (exchange === "gate" && message.channel === "futures.book_ticker") {
      bid = row.b
      ask = row.a
    } else if (exchange === "okx" && message.arg?.channel === "tickers") {
      last = row.last
      bid = row.bidPx
      ask = row.askPx
      const opened = positive(row.open24h)
      if (opened) change = (finite(last) / opened - 1) * 100
      turnover = finite(last) * finite(row.volCcy24h)
      quote.turnoverEstimated = true
    } else if (exchange === "okx" && message.arg?.channel === "funding-rate") {
      const nextAt = positive(row.fundingTime), following = positive(row.nextFundingTime)
      if (nextAt) quote.funding = { rate: Number.isFinite(finite(row.fundingRate)) ? finite(row.fundingRate) : null, nextAt,
        hours: following > nextAt ? (following - nextAt) / 3600000 : null, observedAt: at }
    }
    const bestBid = positive(bid), bestAsk = positive(ask)
    if ((bestBid || bestAsk) && !(bestBid && bestAsk && bestBid > bestAsk)) quote.book = { bid: bestBid, ask: bestAsk, at }
    if (positive(last)) quote.last = positive(last)
    if (Number.isFinite(change)) quote.change24h = change
    if (Number.isFinite(finite(turnover)) && finite(turnover) >= 0) quote.turnover24h = finite(turnover)
    if (quote.last || quote.book || quote.funding) events.push(quote)
  }
  return events
}
