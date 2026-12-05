import { parseExchangeOrderbook } from "./orderbook-protocol.mjs"

const endpoints = {
  upbit: (base, quote) => `https://api.upbit.com/v1/orderbook?markets=${quote}-${base}&count=15`,
  bithumb: (base, quote) => `https://api.bithumb.com/v1/orderbook?markets=${quote}-${base}`,
  coinone: (base, quote) => `https://api.coinone.co.kr/public/v2/orderbook/${quote}/${base}?size=15`,
  korbit: (base, quote) => `https://api.digitalx.miraeasset.com/v2/orderbook?symbol=${base.toLowerCase()}_${quote.toLowerCase()}`,
  binance_spot: (base, quote) => `https://api.binance.com/api/v3/depth?symbol=${base}${quote}&limit=20`,
  binance_futures: (base, quote) => `https://fapi.binance.com/fapi/v1/depth?symbol=${base}${quote}&limit=20`,
}

/** One public snapshot. The caller owns when to show it and when to open the stream. */
export async function fetchPublicOrderbook(exchangeId, ticker, quoteCurrency, { signal, fetchImpl = fetch } = {}) {
  if (!Object.hasOwn(endpoints, exchangeId)) throw new Error("UNSUPPORTED_EXCHANGE")
  if (!/^[A-Z0-9]{2,15}$/.test(ticker) || !/^(KRW|BTC|USDT)$/.test(quoteCurrency)) throw new Error("INVALID_MARKET")
  const deadline = AbortSignal.timeout(5000)
  const requestSignal = signal ? AbortSignal.any([signal, deadline]) : deadline
  const response = await fetchImpl(endpoints[exchangeId](ticker, quoteCurrency), { signal: requestSignal, cache: "no-store", redirect: "error" })
  if (!response.ok) { void response.body?.cancel().catch(() => {}); throw new Error(`PUBLIC_ORDERBOOK_HTTP_${response.status}`) }
  const payload = await response.json()
  requestSignal.throwIfAborted()
  const market = `${quoteCurrency}-${ticker}`
  let frame = payload
  let expectedMarket = market
  if (exchangeId === "upbit" || exchangeId === "bithumb") frame = { ...payload?.[0], code: payload?.[0]?.market }
  if (exchangeId === "coinone") {
    if (payload?.result !== "success" || payload.quote_currency !== quoteCurrency || payload.target_currency !== ticker) throw new Error("INVALID_ORDERBOOK")
    frame = { response_type: "DATA", channel: "ORDERBOOK", data: payload }
  }
  if (exchangeId === "korbit") {
    if (payload?.success !== true) throw new Error("INVALID_ORDERBOOK")
    frame = { type: "orderbook", symbol: `${ticker.toLowerCase()}_${quoteCurrency.toLowerCase()}`, data: payload.data }
  }
  if (exchangeId.startsWith("binance_")) {
    expectedMarket = `${ticker}${quoteCurrency}`
    frame = { ...payload, s: payload?.symbol ?? expectedMarket }
  }
  const book = parseExchangeOrderbook(exchangeId, frame)
  if (!book || book.market !== expectedMarket || (!book.asks.length && !book.bids.length)) throw new Error("INVALID_ORDERBOOK")
  return { ...book, market }
}
