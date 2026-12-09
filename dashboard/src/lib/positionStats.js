// 청산 성과 집계 (순수 함수) — bots/weekly_briefing.py 의 포지션 단위 집계와 같은 기준
//  - 포지션 단위: 같은 position_id(sql/v8, 없으면 시장+티커+buy_time) 의 청산 행을 1건으로 묶는다.
//    포지션 수익률 = 합산 손익 / 합산 매수금, |수익률| <= 0.5% 는 본전(BE), 승률은 본전 제외.
//    R = 수익률 / 최초 손절 폭 (initial_stop 이 기록된 포지션만), PF = 총이익 / |총손실|
//  - 행 단위: 분할 익절 1건을 각각 1건으로 센다 (기존 DB 집계 방식 — 승률이 부풀려지므로 비교용으로만 표시)

export const BE_BAND_PCT = 0.5

const num = (v) => {
  const n = Number(v)
  return Number.isFinite(n) ? n : 0
}

export function positionKey(t) {
  if (t.position_id) return String(t.position_id)
  return `${t.market}|${t.ticker}|${t.buy_time}`
}

// 청산 행 → 포지션 목록 (대시보드 청산 내역 표에서 쓰는 필드 포함)
export function groupSoldPositions(soldRows, fx) {
  const map = new Map()
  for (const t of soldRows || []) {
    const key = positionKey(t)
    if (!map.has(key)) {
      map.set(key, {
        id: key, position_id: t.position_id || null, market: t.market, ticker: t.ticker, name: t.name,
        buy_price: num(t.buy_price), buy_time: t.buy_time, initial_stop: t.initial_stop, is_live: t.is_live,
        parts: [], total_quantity: 0, total_invested: 0, total_returned: 0,
        latest_sell_time: t.sell_time || t.buy_time, combined_reason: [],
      })
    }
    const g = map.get(key)
    const qty = num(t.quantity)
    g.parts.push(t)
    g.total_quantity += qty
    g.total_invested += num(t.buy_price) * qty
    g.total_returned += num(t.sell_price) * qty
    if (g.initial_stop == null && t.initial_stop != null) g.initial_stop = t.initial_stop
    if (new Date(t.sell_time || t.buy_time) > new Date(g.latest_sell_time)) g.latest_sell_time = t.sell_time || t.buy_time
    if (t.sell_reason && !g.combined_reason.includes(t.sell_reason)) g.combined_reason.push(t.sell_reason)
  }
  return Array.from(map.values()).map((g) => {
    const fxM = g.market === 'US' ? fx : 1
    const pnlNative = g.total_returned - g.total_invested
    const retPct = g.total_invested > 0 ? (pnlNative / g.total_invested) * 100 : 0
    const buy = g.buy_price
    const stop = g.initial_stop == null ? NaN : Number(g.initial_stop)
    const riskPct = buy > 0 && stop > 0 && stop < buy ? ((buy - stop) / buy) * 100 : null
    return {
      ...g,
      sell_price: g.total_quantity > 0 ? g.total_returned / g.total_quantity : 0,
      sell_time: g.latest_sell_time,
      sell_reason: g.combined_reason.join(' + '),
      quantity: g.total_quantity,
      investment_amount: g.total_invested,
      parts: g.parts.sort((a, b) => new Date(a.sell_time || a.buy_time) - new Date(b.sell_time || b.buy_time)),
      pnl_krw: pnlNative * fxM,
      ret_pct: retPct,
      r_multiple: riskPct ? retPct / riskPct : null,
    }
  }).sort((a, b) => new Date(b.sell_time) - new Date(a.sell_time))
}

export function positionStats(positions, band = BE_BAND_PCT) {
  const wins = positions.filter((p) => p.ret_pct > band)
  const losses = positions.filter((p) => p.ret_pct < -band)
  const decided = wins.length + losses.length
  const grossProfit = positions.reduce((s, p) => s + (p.pnl_krw > 0 ? p.pnl_krw : 0), 0)
  const grossLoss = positions.reduce((s, p) => s + (p.pnl_krw < 0 ? p.pnl_krw : 0), 0)
  const rs = positions.map((p) => p.r_multiple).filter((r) => r !== null && Number.isFinite(r))
  return {
    count: positions.length,
    wins: wins.length,
    losses: losses.length,
    breakeven: positions.length - decided,
    winRate: decided > 0 ? wins.length / decided : null,
    breakevenRatio: positions.length > 0 ? (positions.length - decided) / positions.length : null,
    profitFactor: grossLoss < 0 ? grossProfit / Math.abs(grossLoss) : null,
    grossProfit,
    grossLoss,
    netPnlKrw: grossProfit + grossLoss,
    expectancyR: rs.length > 0 ? rs.reduce((s, r) => s + r, 0) / rs.length : null,
    rCount: rs.length,
  }
}

export function rowStats(soldRows) {
  let wins = 0
  let losses = 0
  for (const t of soldRows || []) {
    const d = num(t.sell_price) - num(t.buy_price)
    if (d > 0) wins += 1
    else if (d < 0) losses += 1
  }
  const decided = wins + losses
  return { count: (soldRows || []).length, wins, losses, winRate: decided > 0 ? wins / decided : null }
}
