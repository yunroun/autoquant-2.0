"""
AutoQuant 2.0 주간 브리핑 (코드 집계)

매주 일요일 21:00 KST (run_scheduler 가 호출) 에 최근 7일 성과를 '코드로' 집계한다.
LLM 이 숫자를 만들지 않으므로 기준이 매주 동일하다. 해설은 피루(autoquant_brief)가 이 기록을 읽어 덧붙인다.

집계 기준
  - 청산: status='sold' 이고 sell_time 이 [기간 시작, 기간 끝) 인 행. 분할 익절은 별도 행으로 기록되므로 각각 1건으로 센다.
    (= '행 단위'. 분할 익절 1건이 승 1건으로 잡혀 승률이 부풀려지므로 아래 '포지션 단위'를 함께 표시한다)
  - 포지션 단위: 같은 position_id(sql/v8, 없으면 시장+티커+buy_time) 의 청산 행을 1건으로 묶는다.
    포지션 수익률 = 합산 손익 / 합산 매수금, |수익률| <= 0.5% 는 본전. R = 수익률 / 최초 손절 폭(initial_stop 이 있는 건만).
    기간 경계에 걸친 포지션은 기간 내 청산 행만 묶인다.
  - 손익(KRW): (sell_price - buy_price) × quantity. 미국 주식(US)은 × USD/KRW 환율.
  - 승/패/본전: 손익 > +1원 승, < -1원 패, 그 사이 본전(BE). 승률은 BE 제외 (승 / (승+패)).
  - PF: 총이익 / |총손실|. 손실이 0 이면 None(표시는 '∞' 또는 '-').
  - 미실현: 활성 포지션의 DB current_price (bot_monitor 가 15초마다 갱신) 기준. 현재가 0/누락이면 '시세 없음'으로 분리.

결과는 Supabase weekly_briefings 테이블에 저장(같은 week_key 는 1회만)하고 텔레그램으로 발송한다.
"""
import os
import sys
from datetime import datetime, timedelta, timezone
from html import escape

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from infra import db_client

KST = timezone(timedelta(hours=9))
PERIOD_DAYS = 7
BE_THRESHOLD_KRW = 1.0
POSITION_BE_BAND_PCT = 0.5
MARKETS = ("KR", "US", "CRYPTO")
MARKET_LABEL = {"KR": "국내주식", "US": "미국주식", "CRYPTO": "코인"}


def _f(value, default=0.0):
    try:
        return float(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def iso_week_key(dt):
    """KST 기준 ISO 주차 키. 예: '2026-W50' (일요일은 그 주 월요일과 같은 주차)."""
    y, w, _ = dt.astimezone(KST).isocalendar()
    return f"{y}-W{w:02d}"


def _empty_bucket():
    return {"count": 0, "wins": 0, "losses": 0, "breakeven": 0,
            "gross_profit": 0.0, "gross_loss": 0.0, "net_pnl": 0.0}


def _finish_bucket(b):
    decided = b["wins"] + b["losses"]
    b["win_rate"] = (b["wins"] / decided) if decided else None
    b["profit_factor"] = (b["gross_profit"] / abs(b["gross_loss"])) if b["gross_loss"] < 0 else None
    b["avg_win"] = (b["gross_profit"] / b["wins"]) if b["wins"] else None
    b["avg_loss"] = (b["gross_loss"] / b["losses"]) if b["losses"] else None
    for k in ("gross_profit", "gross_loss", "net_pnl", "avg_win", "avg_loss"):
        if b.get(k) is not None:
            b[k] = round(b[k], 2)
    return b


def compute_closed_stats(sold_rows, fx):
    """청산 행 목록 → 전체/시장별 손익·승률·PF."""
    total = _empty_bucket()
    by_market = {}
    live_count = 0
    trades = []
    for r in sold_rows or []:
        pnl = db_client.trade_pnl_krw(r, fx)
        market = r.get("market") or "?"
        bucket = by_market.setdefault(market, _empty_bucket())
        for b in (total, bucket):
            b["count"] += 1
            b["net_pnl"] += pnl
            if pnl > BE_THRESHOLD_KRW:
                b["wins"] += 1
                b["gross_profit"] += pnl
            elif pnl < -BE_THRESHOLD_KRW:
                b["losses"] += 1
                b["gross_loss"] += pnl
            else:
                b["breakeven"] += 1
        if r.get("is_live"):
            live_count += 1
        buy = _f(r.get("buy_price"))
        trades.append({
            "market": market,
            "ticker": r.get("ticker"),
            "name": r.get("name") or r.get("ticker"),
            "pnl_krw": round(pnl, 2),
            "pnl_pct": round((_f(r.get("sell_price")) - buy) / buy * 100, 2) if buy > 0 else None,
            "sell_reason": r.get("sell_reason"),
            "sell_time": r.get("sell_time"),
            "is_live": bool(r.get("is_live")),
        })
    total = _finish_bucket(total)
    total["by_market"] = {m: _finish_bucket(b) for m, b in by_market.items()}
    total["live_count"] = live_count
    total["trades"] = trades
    return total


def position_key(row):
    """청산 행 → 포지션 묶음 키. v8 position_id 우선, 없으면 (시장, 티커, buy_time)."""
    pid = row.get("position_id")
    if pid:
        return str(pid)
    return f"{row.get('market')}|{row.get('ticker')}|{row.get('buy_time')}"


def group_positions(sold_rows, fx):
    """청산 행 → 포지션 목록 [{key, market, ticker, cost_krw, pnl_krw, ret_pct, r_multiple, rows}]."""
    groups = {}
    for r in sold_rows or []:
        g = groups.setdefault(position_key(r), {"rows": []})
        g["rows"].append(r)
    out = []
    for key, g in groups.items():
        rows = g["rows"]
        first = rows[0]
        market = first.get("market") or "?"
        fx_m = fx if market == "US" else 1.0
        cost = sum(_f(r.get("buy_price")) * _f(r.get("quantity")) * fx_m for r in rows)
        pnl = sum(db_client.trade_pnl_krw(r, fx) for r in rows)
        ret_pct = pnl / cost * 100 if cost > 0 else 0.0
        buy = _f(first.get("buy_price"))
        init_stop = _f(first.get("initial_stop"))
        risk_pct = (buy - init_stop) / buy * 100 if buy > 0 and 0 < init_stop < buy else None
        out.append({
            "key": key, "market": market, "ticker": first.get("ticker"),
            "cost_krw": cost, "pnl_krw": pnl, "ret_pct": ret_pct,
            "r_multiple": (ret_pct / risk_pct) if risk_pct else None,
            "rows": len(rows), "is_live": bool(first.get("is_live")),
        })
    return out


def _position_bucket(positions, band):
    n = len(positions)
    wins = [p for p in positions if p["ret_pct"] > band]
    losses = [p for p in positions if p["ret_pct"] < -band]
    gp = sum(p["pnl_krw"] for p in positions if p["pnl_krw"] > 0)
    gl = sum(p["pnl_krw"] for p in positions if p["pnl_krw"] < 0)
    rs = [p["r_multiple"] for p in positions if p["r_multiple"] is not None]
    decided = len(wins) + len(losses)
    return {
        "count": n, "wins": len(wins), "losses": len(losses), "breakeven": n - decided,
        "win_rate": (len(wins) / decided) if decided else None,
        "breakeven_ratio": ((n - decided) / n) if n else None,
        "profit_factor": (gp / abs(gl)) if gl < 0 else None,
        "gross_profit": round(gp, 2), "gross_loss": round(gl, 2), "net_pnl": round(gp + gl, 2),
        "expectancy_R": (sum(rs) / len(rs)) if rs else None, "r_count": len(rs),
    }


def compute_position_stats(sold_rows, fx, band=POSITION_BE_BAND_PCT):
    """포지션 단위 집계 (분할 익절 행을 1건으로 묶음): 승률·본전 비율·PF·R 기대값, 전체/시장별."""
    positions = group_positions(sold_rows, fx)
    total = _position_bucket(positions, band)
    total["by_market"] = {m: _position_bucket([p for p in positions if p["market"] == m], band)
                          for m in sorted({p["market"] for p in positions})}
    total["be_band_pct"] = band
    return total


def compute_open_positions(active_rows, fx):
    """활성 포지션 → 종목별 미실현 손익 + 합계."""
    positions = []
    unpriced = []
    total_unrealized = 0.0
    for r in active_rows or []:
        buy = _f(r.get("buy_price"))
        cur = _f(r.get("current_price"))
        qty = _f(r.get("quantity"))
        market = r.get("market") or "?"
        if buy <= 0 or cur <= 0:
            unpriced.append(r.get("ticker"))
            continue
        pnl = (cur - buy) * qty * (fx if market == "US" else 1.0)
        total_unrealized += pnl
        positions.append({
            "market": market,
            "ticker": r.get("ticker"),
            "name": r.get("name") or r.get("ticker"),
            "buy_price": buy,
            "current_price": cur,
            "quantity": qty,
            "stop_loss": _f(r.get("stop_loss")),
            "target_price": _f(r.get("target_price")),
            "pnl_pct": round((cur - buy) / buy * 100, 2),
            "unrealized_krw": round(pnl, 2),
            "partial_sold": bool(r.get("partial_sold")),
            "is_live": bool(r.get("is_live")),
        })
    positions.sort(key=lambda p: p["unrealized_krw"], reverse=True)
    return {
        "count": len(positions) + len(unpriced),
        "priced_count": len(positions),
        "unpriced_tickers": unpriced,
        "total_unrealized_krw": round(total_unrealized, 2),
        "positions": positions,
    }


def _regime_label(mult):
    if mult is None:
        return "조회 실패"
    if mult >= 1.0:
        return "정상 매수"
    if mult <= 0:
        return "신규 매수 차단"
    return f"매수금 {mult*100:.0f}% 축소"


def collect_regime():
    """시장 레짐 배율 (BTC EMA20 필터, KR/US 지수 EMA20 필터). 네트워크 호출 실패는 None."""
    regime = {}
    try:
        from market.crypto_market import get_btc_trend_multiplier
        regime["CRYPTO"] = get_btc_trend_multiplier()
    except Exception as e:
        print(f"[Weekly] BTC 레짐 조회 실패: {e}")
        regime["CRYPTO"] = None
    for m in ("KR", "US"):
        try:
            from market.stock_market import get_stock_regime_multiplier
            regime[m] = get_stock_regime_multiplier(m)
        except Exception as e:
            print(f"[Weekly] {m} 레짐 조회 실패: {e}")
            regime[m] = None
    return {m: {"multiplier": v, "label": _regime_label(v)} for m, v in regime.items()}


def _krw(v):
    if v is None:
        return "-"
    sign = "+" if v > 0 else ""
    return f"{sign}{v:,.0f}원"


def _pct(v):
    return "-" if v is None else f"{v*100:.1f}%"


def _pf(stats):
    if stats["profit_factor"] is not None:
        return f"{stats['profit_factor']:.2f}"
    return "∞ (손실 없음)" if stats["gross_profit"] > 0 else "-"


def format_message(record):
    s = record["stats"]
    p = record["positions"]
    mode_tag = "<b>[실전 투자]</b>" if getattr(config, "LIVE_CRYPTO", False) else "<b>[가상 투자]</b>"
    start = datetime.fromisoformat(record["period_start"]).astimezone(KST)
    end = datetime.fromisoformat(record["period_end"]).astimezone(KST)

    lines = [
        f"{mode_tag}",
        f"📊 <b>AutoQuant 주간 브리핑 ({escape(record['week_key'])})</b>",
        f"기간: {start:%m/%d %H:%M} ~ {end:%m/%d %H:%M} KST",
        "",
        "<b>1. 청산 성과 (7일)</b>",
    ]
    pl = s.get("position_level")
    if pl and pl["count"]:
        r_text = "-" if pl["expectancy_R"] is None else f"{pl['expectancy_R']:+.2f}R (n={pl['r_count']})"
        lines += [
            f"▪️ <b>포지션 단위</b> {pl['count']}건: 승 {pl['wins']} / 패 {pl['losses']} / 본전 {pl['breakeven']}",
            f"▪️ 포지션 승률(본전 제외): {_pct(pl['win_rate'])} | PF: {_pf(pl)} | 본전 비율: {_pct(pl['breakeven_ratio'])}",
            f"▪️ R 기대값: {r_text}",
        ]
    lines += [
        f"▪️ 행 단위(분할 익절 각 1건) {s['count']}건: 승 {s['wins']} / 패 {s['losses']} / 본전 {s['breakeven']}",
        f"▪️ 행 단위 승률(본전 제외): {_pct(s['win_rate'])} | PF: {_pf(s)}",
        f"▪️ 실현 손익: {_krw(s['net_pnl'])} (이익 {_krw(s['gross_profit'])} / 손실 {_krw(s['gross_loss'])})",
    ]
    for m in MARKETS:
        b = s["by_market"].get(m)
        if b:
            lines.append(f"   - {MARKET_LABEL[m]}: {b['count']}건, {_krw(b['net_pnl'])}, 승률 {_pct(b['win_rate'])}")
    if s["live_count"]:
        lines.append(f"▪️ 이 중 실전 기록: {s['live_count']}건")

    lines += ["", f"<b>2. 보유 포지션 ({p['count']}종)</b>",
              f"▪️ 미실현 손익 합계: {_krw(p['total_unrealized_krw'])}"]
    for pos in p["positions"][:10]:
        tag = " [1차익절]" if pos["partial_sold"] else ""
        lines.append(f"   - {escape(str(pos['name']))} ({MARKET_LABEL.get(pos['market'], pos['market'])}) "
                     f"{pos['pnl_pct']:+.2f}% / {_krw(pos['unrealized_krw'])}{tag}")
    if len(p["positions"]) > 10:
        lines.append(f"   … 외 {len(p['positions']) - 10}종")
    if p["unpriced_tickers"]:
        lines.append(f"   ⚠️ 현재가 없음: {escape(', '.join(map(str, p['unpriced_tickers'])))}")

    lines += ["", "<b>3. 시장 레짐</b>"]
    for m in MARKETS:
        rg = record["regime"].get(m)
        if rg:
            lines.append(f"▪️ {MARKET_LABEL[m]}: {rg['label']}")

    if not record.get("_stored", True):
        lines += ["", "⚠️ weekly_briefings 테이블 저장 실패 (sql/v7 마이그레이션 적용 여부 확인)"]
    lines += ["", "<i>숫자는 DB 기록을 코드로 집계한 값입니다. 해설은 피루에게 요청하세요.</i>"]
    return "\n".join(lines)


def build_weekly_briefing(now, sold_rows, active_rows, regime, fx):
    """순수 함수: 입력 데이터 → weekly_briefings 레코드 (message 포함)."""
    end = now.astimezone(timezone.utc)
    start = end - timedelta(days=PERIOD_DAYS)
    stats = compute_closed_stats(sold_rows, fx)
    stats["position_level"] = compute_position_stats(sold_rows, fx)
    positions = compute_open_positions(active_rows, fx)
    record = {
        "week_key": iso_week_key(now),
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "fx_usd_krw": fx,
        "stats": stats,
        "positions": positions,
        "regime": regime,
    }
    record["message"] = format_message(record)
    return record


def _get_fx():
    try:
        from infra import telegram_ui
        fx = float(telegram_ui.get_exchange_rate())
        if fx > 0:
            return fx
    except Exception as e:
        print(f"[Weekly] 환율 조회 실패: {e}")
    return float(getattr(config, "USD_KRW_FALLBACK", 1350))


def run_weekly_briefing(now=None, force=False):
    """집계 → DB 저장 → 텔레그램 발송. 반환: 레코드 dict (건너뛰거나 실패하면 None)."""
    from infra import telegram_ui
    now = now or datetime.now(timezone.utc)
    week_key = iso_week_key(now)
    bot_type = getattr(config, "WEEKLY_BRIEFING_BOT_TYPE", "crypto")

    if not force and db_client.weekly_briefing_exists(week_key) is True:
        print(f"[Weekly] {week_key} 브리핑이 이미 저장돼 있어 건너뜁니다.")
        return None

    end = now.astimezone(timezone.utc)
    sold_rows = db_client.get_trades_sold_between(end - timedelta(days=PERIOD_DAYS), end)
    if sold_rows is None:
        telegram_ui.send_telegram_message("⚠️ <b>[주간 브리핑 실패]</b>\n청산 기록 조회에 실패했습니다. DB 상태를 확인해 주세요.",
                                          bot_type=bot_type)
        return None
    active_rows = db_client.get_active_trades()
    fx = _get_fx()
    regime = collect_regime()

    record = build_weekly_briefing(now, sold_rows, active_rows, regime, fx)
    db_record = {k: v for k, v in record.items() if not k.startswith("_")}
    stored = db_client.insert_weekly_briefing(db_record)
    if not stored:
        record["_stored"] = False
        record["message"] = format_message(record)
    telegram_ui.send_telegram_message(record["message"], bot_type=bot_type)
    print(f"[Weekly] {week_key} 주간 브리핑 발송 완료 (DB 저장 {'성공' if stored else '실패'})")
    return record


if __name__ == "__main__":
    # 수동 실행(EC2에서 PD 확인 후): python bots/weekly_briefing.py [--force]
    run_weekly_briefing(force="--force" in sys.argv)
