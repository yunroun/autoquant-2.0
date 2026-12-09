// node --test src/lib  (외부 의존성 없음, Node 내장 테스트 러너)
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { groupSoldPositions, positionStats, rowStats, positionKey } from './positionStats.js'

const row = (over) => ({
  market: 'KR', ticker: 'A', name: 'A', buy_price: 100, quantity: 1, sell_price: 100,
  buy_time: '2026-12-01T00:00:00Z', sell_time: '2026-12-02T00:00:00Z', sell_reason: 'x', ...over,
})

test('position_id 가 없으면 시장+티커+buy_time 으로 묶는다', () => {
  assert.equal(positionKey(row({})), 'KR|A|2026-12-01T00:00:00Z')
  assert.equal(positionKey(row({ position_id: 'p1' })), 'p1')
})

test('분할 익절 + 본전 잔량 = 포지션 1건 (행 단위로는 1승 1본전)', () => {
  const rows = [
    row({ quantity: 0.3, sell_price: 110, sell_time: '2026-12-02T00:00:00Z', initial_stop: 95 }),   // +3
    row({ quantity: 0.7, sell_price: 100, sell_time: '2026-12-03T00:00:00Z', initial_stop: 95 }),   // 0
  ]
  const pos = groupSoldPositions(rows, 1350)
  assert.equal(pos.length, 1)
  assert.ok(Math.abs(pos[0].ret_pct - 3.0) < 1e-9)            // 3 / 100
  assert.ok(Math.abs(pos[0].r_multiple - 0.6) < 1e-9)          // 3% / 5%
  const s = positionStats(pos)
  assert.deepEqual([s.count, s.wins, s.losses, s.breakeven], [1, 1, 0, 0])
  const r = rowStats(rows)
  assert.deepEqual([r.count, r.wins, r.losses], [2, 1, 0])
})

test('PF·본전 비율·R 기대값, 미국 주식은 환율 반영', () => {
  const rows = [
    row({ ticker: 'W', sell_price: 110, initial_stop: 95 }),                       // KR +10원 (+10%, R = 10/5)
    row({ ticker: 'L', market: 'US', sell_price: 95, initial_stop: 95 }),          // -5 USD → -6,750원
    row({ ticker: 'B', sell_price: 100.3 }),                                       // +0.3% → 본전, R 없음
  ]
  const s = positionStats(groupSoldPositions(rows, 1350))
  assert.deepEqual([s.wins, s.losses, s.breakeven], [1, 1, 1])
  assert.ok(Math.abs(s.profitFactor - (10.3 / 6750)) < 1e-9)
  assert.ok(Math.abs(s.breakevenRatio - 1 / 3) < 1e-9)
  assert.equal(s.rCount, 2)
  assert.ok(Math.abs(s.expectancyR - ((10 / 5) + (-5 / 5)) / 2) < 1e-9)
  assert.equal(s.winRate, 0.5)
})

test('청산이 없으면 지표는 null', () => {
  const s = positionStats([])
  assert.equal(s.winRate, null)
  assert.equal(s.profitFactor, null)
  assert.equal(s.expectancyR, null)
})
