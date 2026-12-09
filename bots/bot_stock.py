import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from market.stock_market import get_stock_candidates, is_kr_market_open, is_us_market_open, get_stock_regime_multiplier
from ai.ai_translator import translate_to_beginner
from infra.telegram_ui import send_telegram_message, format_buy_recommendation, format_additional_buy_notification
from infra import db_client
from infra import safety
from datetime import datetime, timezone, timedelta

_KST = timezone(timedelta(hours=9))
_alerted_today = set()   # {(경고 종류, KST 날짜)} - 같은 경고는 하루 1회만


def _alert_once_per_day(kind, message):
    key = (kind, datetime.now(_KST).date().isoformat())
    if key in _alerted_today:
        return
    _alerted_today.add(key)
    try:
        send_telegram_message(message, bot_type="stock")
    except Exception as e:
        print(f"[Stock] 경고 발송 실패: {e}")


def _pop_ai_log_id(name):
    """get_ai_score 가 남긴 AI 로그 id (게이트 결과 연결용). AI 엔진이 없거나 실패하면 None."""
    try:
        from ai import ai_engine
        fn = getattr(ai_engine, "pop_last_log_id", None)
        return fn(name) if fn else None
    except Exception:
        return None


def _gate(log_id, result, trade_id=None, final_score=None):
    """AI 로그에 진입 게이트 결과 기록 (실패해도 매매 흐름에 영향 없음)."""
    try:
        db_client.update_ai_log_gate(log_id, result, trade_id=trade_id, final_score=final_score)
    except Exception as e:
        print(f"[Stock] AI 로그 게이트 기록 실패 (무시): {e}")


def run_stock_bot():
    if safety.is_halted():
        print("[Stock] 긴급 정지 파일(.trading_halt)이 있어 신규 매수를 실행하지 않습니다.")
        return

    # [LIVE_STOCK 가드] KIS 주문 미구현 상태에서는 config.LIVE_STOCK 이 False 로 강제되어 is_live=False 로 기록된다.
    if getattr(config, 'LIVE_STOCK_REQUESTED', False) and not getattr(config, 'LIVE_STOCK', False):
        print("[Stock] LIVE_STOCK=True 요청됨, 그러나 KIS 주문 미구현 → 가상 투자로 처리합니다.")
        _alert_once_per_day("live-stock-guard",
                            "⚠️ <b>[LIVE_STOCK 가드]</b>\nKIS 주문 API 가 구현되지 않아 주식은 가상 투자(is_live=False)로 처리됩니다. "
                            "실제 증권사 주문은 나가지 않습니다.")

    # [시장·모드별 ON/OFF] 대시보드 bot_settings (sql/v8). 시장 OFF 는 신규 진입만 막고 보유 감시는 계속된다.
    settings = db_client.get_bot_settings()
    live_requested = getattr(config, 'LIVE_STOCK', False)
    entry_modes = {m: db_client.market_entry_mode(settings, m, live_requested) for m in ("KR", "US")}
    for m, mode in entry_modes.items():
        if mode is None:
            print(f"[Stock] 대시보드에서 {m} 신규 진입이 꺼져 있거나 설정 조회에 실패해 {m} 신규 매수를 건너뜁니다.")

    # [주식 시장 레짐 필터] 시장 대표 지수가 EMA20 아래로 꺾이면 신규 매수 차단/축소 (코인 BTC 필터와 동일 철학)
    regime_mult = {}
    candidates_kr, candidates_us = [], []
    if entry_modes["KR"] and is_kr_market_open():
        regime_mult["KR"] = get_stock_regime_multiplier("KR")
        if regime_mult["KR"] > 0:
            candidates_kr = get_stock_candidates("KR")
        else:
            print("[Stock Regime] 한국 시장 약세(지수 EMA20 대폭 하회). 한국 주식 신규 매수를 전면 차단합니다.")
    if entry_modes["US"] and is_us_market_open():
        regime_mult["US"] = get_stock_regime_multiplier("US")
        if regime_mult["US"] > 0:
            candidates_us = get_stock_candidates("US")
        else:
            print("[Stock Regime] 미국 시장 약세(지수 EMA20 대폭 하회). 미국 주식 신규 매수를 전면 차단합니다.")

    all_candidates = candidates_kr + candidates_us

    if not all_candidates:
        print("[Stock] 현재 열려있는 주식 시장이 없거나 추천할 만한 종목이 없습니다. (개장 시간 외)")
        return

    # [고정 비율 포지션 사이징] 총 자산 대비 POSITION_SIZE_PCT(10%)씩 투자
    portfolio_value = db_client.get_portfolio_value()

    # [일일 손실 킬스위치] 당일(KST) 주식(KR/US) 실현 손실이 기준 자산의 DAILY_LOSS_LIMIT_PCT 를 넘으면 당일 신규 매수 중단
    blocked, today_pnl, limit_krw = db_client.check_daily_loss_limit(portfolio_value, markets=("KR", "US"))
    if blocked:
        pnl_text = "조회 실패" if today_pnl is None else f"{today_pnl:,.0f}원"
        print(f"[Stock Kill Switch] 당일 실현 손익 {pnl_text} (한도 -{limit_krw:,.0f}원) → 오늘 신규 매수 중단")
        _alert_once_per_day("daily-loss",
                            f"🛑 <b>[일일 손실 킬스위치]</b>\n오늘(KST) 주식 실현 손익: {pnl_text}\n"
                            f"한도: -{limit_krw:,.0f}원\n오늘은 신규 매수/물타기를 하지 않습니다.")
        return

    base_position_krw = portfolio_value * config.POSITION_SIZE_PCT
    print(f"[Portfolio] 현재 총 자산: {portfolio_value:,.0f}원 → 1회 기본 매수금: {base_position_krw:,.0f}원")

    all_candidates.sort(key=lambda x: x["score"], reverse=True)
    from ai.ai_engine import get_ai_score

    # [손절 후 재진입 금지] 최근 7일 내 손절된 종목 목록 로드
    cooldown_tickers = db_client.get_cooldown_tickers()
    if cooldown_tickers:
        print(f"[Cooldown] 재진입 금지 종목: {cooldown_tickers}")

    # ---------------------------
    # 다중 매수 로직 (최대 10개 슬롯 제한)
    # ---------------------------
    ai_eval_count = 0
    for best in all_candidates:
        entry_mode = entry_modes.get(best.get("market")) or "virtual"
        # 해당 진입 모드(실전/가상) 기록만으로 슬롯·노출·물타기를 판단 (실전 코인 투자금이 가상 주식 한도를 잠식하지 않도록)
        active_trades = db_client.filter_trades_by_mode(db_client.get_active_trades(), entry_mode)
        # [가중 슬롯] 무손실(1차 익절+본전스탑 락) 종목은 0.5슬롯만 차지. 단, 물리적 보유 수 하드캡은 절대 초과 불가
        raw_slots, weighted_slots = db_client.count_stock_slots(active_trades)
        max_stock_positions = getattr(config, 'MAX_STOCK_POSITIONS', 5)
        hard_cap = getattr(config, 'MAX_STOCK_POSITIONS_HARD', 7)
        if raw_slots >= hard_cap:
            print(f"[Stock] 물리적 최대 보유 종목 수({hard_cap}개)에 도달하여 추가 매수를 중단합니다.")
            break
        if weighted_slots >= max_stock_positions:
            print(f"[Stock] 가중 슬롯 한도 도달 ({weighted_slots:.1f}/{max_stock_positions}, 보유 {raw_slots}종목). 추가 매수를 중단합니다.")
            break
            
        if best["score"] < 10:
            print(f"[Stock] {best['name']} 기술적 점수 미달({best['score']}점). 이후 종목 탐색 종료.")
            break

        # [손절 후 7일 쿨다운] 최근 손절된 종목은 재진입 차단
        ticker_id_check = best["name"].split("(")[-1].replace(")", "").strip() if "(" in best["name"] else best["name"]
        if ticker_id_check in cooldown_tickers:
            print(f"[Cooldown] {best['name']} 재진입 금지 기간({config.COOLDOWN_DAYS}일) 중. 스킵합니다.")
            continue
            
        print(f"\n[Stock] 1차 기술적 분석 합격: {best['name']} (점수: {best['score']}점). AI 분석을 시작합니다...")
        
        if ai_eval_count >= 3:
            print(f"[Stock] 안전망 발동: AI 면접 제한(TOP 3)에 도달하여 {best['name']} 이후 종목의 탐색을 조기 종료합니다.")
            break
            
        ai_eval_count += 1
        # AI 엔진에 raw 지표 통째로 전달
        db_market_type = best.get("market") # "KR" or "US"
        ai_score, ai_reason, ai_ratio = get_ai_score(best, "주식", db_market_type)
        ai_log_id = _pop_ai_log_id(best["name"])

        print(f" -> AI 점수: {ai_score}점 / 사유: {ai_reason} / 권장비중: {int(ai_ratio*100)}%")
        best['score'] += ai_score
        best['internal_reason'] += f" | [AI 딥러닝 판단] {ai_reason} (+{ai_score}점, 권장비중 {int(ai_ratio*100)}%)"
        final_score = best["score"]

        if best["score"] < 14 or ai_ratio <= 0.0 or ai_score < 4:
            print(f"[Stock] 최종 점수 미달({best['score']}점) 또는 AI 투자 거절. {best['name']} 패스합니다.")
            _gate(ai_log_id, "REJECTED_SCORE", final_score=final_score)
            continue

        atr = best.get("atr", best["price"] * 0.03)  
        is_kr = best["market"] == "KR"
        market_str = "한국 주식" if is_kr else "미국 주식"
        currency = "원" if is_kr else "$"
        
        # [AI 가치 기반 포지션 사이징]
        # 매수 기준금(자산의 10%) × AI 권장 비중(0.0~1.0), 단 언더사이징 방지 하한(자산의 5% 또는 50만 원) 보장
        # 미국 주식은 환율 변환 (1,350원/달러 기준)
        position_krw = db_client.calc_position_krw(portfolio_value, ai_ratio)
        # [시장 레짐 배율] 약세 구간(축소 모드)에서는 하한 보정 이후에도 매수금을 레짐 배율만큼 축소
        market_regime = regime_mult.get(best["market"], 1.0)
        if market_regime < 1.0:
            position_krw *= market_regime
            print(f"[Stock Regime] {best['name']} 시장 약세 구간 → 매수금 {int(market_regime*100)}%로 축소 ({position_krw:,.0f}원)")

        # [총 투자 비중 상한] 현재 투자금 + 이번 매수금이 총자산의 MAX_TOTAL_EXPOSURE_PCT 를 넘으면 매수 보류
        invested_krw = db_client.get_invested_krw(active_trades)
        max_total_krw = portfolio_value * getattr(config, 'MAX_TOTAL_EXPOSURE_PCT', 0.70)
        if invested_krw + position_krw > max_total_krw:
            print(f"[Stock] 총 투자 비중 상한 도달 (투자 {invested_krw:,.0f}원 + 신규 {position_krw:,.0f}원 > 한도 {max_total_krw:,.0f}원). 매수를 보류합니다.")
            _gate(ai_log_id, "REJECTED_EXPOSURE", final_score=final_score)
            continue

        if is_kr:
            investment_amount = position_krw
        else:
            investment_amount = position_krw / 1350  # KRW → USD 변환
        quantity = investment_amount / best["price"]

        ticker_id = best["name"].split("(")[-1].replace(")", "").strip() if "(" in best["name"] else best["name"]

        # ---------------------------
        # [실전 매수 처리]
        # ---------------------------
        import market.stock_market as stock_market
        current_price = stock_market.get_current_stock_price(ticker_id)
        if current_price and current_price > best["price"] * 1.015:
            print(f"[Stock] AI 대기 중 {best['name']} 가격 1.5% 이상 급등(Slippage). 뇌동매매 방지를 위해 추격 매수를 취소합니다.")
            _gate(ai_log_id, "REJECTED_CHASE", final_score=final_score)
            continue
            
        if getattr(config, 'LIVE_STOCK', False):
            # 향후 한국투자증권 등 주식 증권사 API 연동 지점
            # (KIS_ORDER_IMPLEMENTED=True 로 바꾸기 전에 반드시 아래 주문 로직과 DB 실패 시 safety.emergency_halt 처리를 구현할 것)
            # import market.stock_broker_api as broker_api
            # success, actual_price, executed_vol, msg = broker_api.buy_market_order(ticker_id, investment_amount)
            # if not success:
            #     print(f"[Stock] 실전 매수 실패로 DB 업데이트 건너뜀: {msg}")
            #     continue
            # if actual_price > 0 and executed_vol > 0:
            #     best["price"] = actual_price
            #     investment_amount = actual_price * executed_vol
            #     quantity = executed_vol
            pass
            
        existing_trade = next((t for t in active_trades if t["ticker"] == ticker_id and t["market"] == best["market"]), None)

        if existing_trade:
            old_qty = float(existing_trade.get("quantity", 0))
            old_inv = float(existing_trade.get("investment_amount", 0))
            old_avg_price = float(existing_trade.get("buy_price", 0))
            
            # [무한 매수 방지] 현재가가 평단가 대비 최소 3% 하락한 상태가 아니면 매수 보류 (단타 무한 매수 방지)
            if best["price"] > old_avg_price * 0.97:
                print(f"[Stock] {best['name']} 이미 보유 중. 물타기 조건(-3% 하락)을 만족하지 않아 매수를 보류합니다.")
                _gate(ai_log_id, "REJECTED_ADD_RULE", final_score=final_score)
                continue

            # [최대 투자 한도 방어 (블랙홀 방지)]
            max_buys = getattr(config, 'MAX_ADDITIONAL_BUYS', 3)
            base_amt = config.INVEST_AMOUNT_KRW if is_kr else config.INVEST_AMOUNT_USD
            max_exposure = base_amt * (max_buys + 1.05)
            if old_inv + investment_amount > max_exposure:
                print(f"[Stock] {best['name']} 최대 물타기 허용 한도 도달! 더 이상 물을 타지 않고 존버(Hold) 모드에 돌입합니다.")
                _gate(ai_log_id, "REJECTED_ADD_RULE", final_score=final_score)
                continue
            
            # 이미 보유 중인 경우 -> 추가 매수(물타기) 계산
            new_qty = old_qty + quantity
            new_inv = old_inv + investment_amount
            new_avg_price = new_inv / new_qty
            
            # 새로운 평단가 기준으로 목표가/손절가 재계산
            target_price = new_avg_price + (atr * config.ATR_TAKE_PROFIT_MULT)
            stop_loss_atr = new_avg_price - (atr * config.ATR_STOP_LOSS_MULT)
            stop_loss_cap = new_avg_price * (1 - config.MAX_LOSS_PCT)
            stop_loss = max(stop_loss_atr, stop_loss_cap)
            if stop_loss >= new_avg_price:
                stop_loss = stop_loss_cap
            
            # 기존 거래의 데이터
            old_target = float(existing_trade.get("target_price", 0))
            old_stop_loss = float(existing_trade.get("stop_loss", 0))
            
            db_ok = db_client.update_trade_add_position(
                trade_id=existing_trade["id"],
                new_quantity=new_qty,
                new_investment=new_inv,
                new_buy_price=new_avg_price,
                new_target=target_price,
                new_stop_loss=stop_loss,
                entry_atr=atr,
                initial_stop=stop_loss,
            )
            if not db_ok:
                _gate(ai_log_id, "DB_FAILED", final_score=final_score)
                continue
            _gate(ai_log_id, "ENTERED_ADD", trade_id=existing_trade["id"], final_score=final_score)

            format_price = f"{new_avg_price:,.2f}" if not is_kr else f"{new_avg_price:,.0f}"
            format_target = f"{target_price:,.2f}" if not is_kr else f"{target_price:,.0f}"

            beginner_reason = translate_to_beginner(
                symbol=best["name"],
                current_price=format_price,
                target_price=format_target,
                reason_data=best["internal_reason"],
                market_type=market_str,
            )
            combined_reason = f"🧐 전문가 의견:\n{ai_reason}\n\n🐣 초보자 요약:\n{beginner_reason}"

            msg = format_additional_buy_notification(
                market_type=market_str,
                symbol=best["name"],
                current_price=best["price"],
                old_avg_price=old_avg_price,
                new_avg_price=new_avg_price,
                old_target=old_target,
                new_target=target_price,
                old_stop_loss=old_stop_loss,
                new_stop_loss=stop_loss,
                old_investment=old_inv,
                added_investment=investment_amount,
                total_quantity=new_qty,
                ai_comment=combined_reason,
                currency=currency
            )
        else:
            # 신규 매수
            new_avg_price = best["price"]
            target_price = best["price"] + (atr * config.ATR_TAKE_PROFIT_MULT)
            stop_loss_atr = best["price"] - (atr * config.ATR_STOP_LOSS_MULT)
            stop_loss_cap = best["price"] * (1 - config.MAX_LOSS_PCT)
            stop_loss = max(stop_loss_atr, stop_loss_cap)
            if stop_loss >= best["price"]:
                stop_loss = stop_loss_cap
            
            db_ok = db_client.insert_trade(
                market=best["market"],
                ticker=ticker_id,
                name=best["name"],
                buy_price=best["price"],
                target_price=target_price,
                stop_loss=stop_loss,
                investment_amount=investment_amount,
                quantity=quantity,
                is_live=entry_mode == "live",
                entry_atr=atr,
                initial_stop=stop_loss,
            )
            if not db_ok:
                # 주식은 실주문이 없으므로(KIS 미구현) 기록 실패 시 알림만 생략하고 다음 후보로
                _gate(ai_log_id, "DB_FAILED", final_score=final_score)
                continue
            _gate(ai_log_id, "ENTERED", trade_id=db_ok, final_score=final_score)

            format_price = f"{new_avg_price:,.2f}" if not is_kr else f"{new_avg_price:,.0f}"
            format_target = f"{target_price:,.2f}" if not is_kr else f"{target_price:,.0f}"

            beginner_reason = translate_to_beginner(
                symbol=best["name"],
                current_price=format_price,
                target_price=format_target,
                reason_data=best["internal_reason"],
                market_type=market_str,
            )
            combined_reason = f"🧐 전문가 의견:\n{ai_reason}\n\n🐣 초보자 요약:\n{beginner_reason}"

            msg = format_buy_recommendation(
                market_type=market_str,
                symbol=best["name"],
                current_price=new_avg_price,
                target_price=target_price,
                stop_loss=stop_loss,
                ai_comment=combined_reason,
                investment_amount=investment_amount,
                quantity=quantity,
                currency=currency,
            )

        send_telegram_message(msg, bot_type="stock")
        print(f"[Stock] {best['name']} 매수 처리 완료.")


if __name__ == "__main__":
    run_stock_bot()
