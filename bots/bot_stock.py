import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from market.stock_market import get_stock_candidates
from ai.ai_translator import translate_to_beginner
from infra.telegram_ui import send_telegram_message, format_buy_recommendation
from infra import db_client


def run_stock_bot():
    candidates_kr = get_stock_candidates("KR")
    candidates_us = get_stock_candidates("US")

    all_candidates = candidates_kr + candidates_us

    if not all_candidates:
        print("[Stock] 추천할 만한 상승 주식이 없습니다.")
        return

    all_candidates.sort(key=lambda x: x["score"], reverse=True)
    best = all_candidates[0]
    
    # ---------------------------
    # [AI 두뇌 개입] Gemini 평가
    # ---------------------------
    from ai_engine import get_ai_score
    print(f"[Stock] 1차 기술적 분석 1위: {best['name']} (점수: {best['score']}점). AI 분석을 시작합니다...")
    
    # AI 엔진에 raw 지표 통째로 전달
    ai_score, ai_reason = get_ai_score(best, "주식")
    
    print(f" -> AI 점수: {ai_score}점 / 사유: {ai_reason}")
    best['score'] += ai_score
    best['internal_reason'] += f" | [AI 딥러닝 판단] {ai_reason} (+{ai_score}점)"

    ratio = best.get("ratio", 0.0)
    if ai_score >= 8:
        ratio = min(1.0, ratio + 0.1)

    if ratio <= 0.0:
        print(f"[Stock] 가장 점수가 높은 종목({best['name']})도 매수 기준에 미달하여 보류합니다.")
        return

    atr = best.get("atr", best["price"] * 0.03)  
    is_kr = best["market"] == "KR"
    market_str = "한국 주식" if is_kr else "미국 주식"
    currency = "원" if is_kr else "$"
    base_amount = config.INVEST_AMOUNT_KRW if is_kr else config.INVEST_AMOUNT_USD
    
    # 신규 매입할 금액 및 수량
    investment_amount = base_amount * ratio
    quantity = investment_amount / best["price"]

    ticker_id = best["name"].split("(")[-1].replace(")", "").strip() if "(" in best["name"] else best["name"]

    # ---------------------------
    # 중복 매수(물타기) 로직 검사
    # ---------------------------
    active_trades = db_client.get_active_trades()
    existing_trade = next((t for t in active_trades if t["ticker"] == ticker_id and t["market"] in ("KR", "US")), None)

    if existing_trade:
        old_qty = float(existing_trade.get("quantity", 0))
        old_inv = float(existing_trade.get("investment_amount", 0))
        old_avg_price = float(existing_trade.get("buy_price", 0))
        
        # [무한 매수 방지] 현재가가 평단가 대비 최소 3% 하락한 상태가 아니면 매수 보류 (단타 무한 매수 방지)
        if best["price"] > old_avg_price * 0.97:
            print(f"[Stock] {best['name']} 이미 보유 중. 물타기 조건(-3% 하락)을 만족하지 않아 매수를 보류합니다.")
            return
        
        # 이미 보유 중인 경우 -> 추가 매수(물타기) 계산
        new_qty = old_qty + quantity
        new_inv = old_inv + investment_amount
        new_avg_price = new_inv / new_qty
        
        # 새로운 평단가 기준으로 목표가/손절가 재계산
        target_price = new_avg_price + (atr * 2.0)
        stop_loss = new_avg_price - (atr * 1.5)
        
        db_client.update_trade_add_position(
            trade_id=existing_trade["id"],
            new_quantity=new_qty,
            new_investment=new_inv,
            new_buy_price=new_avg_price,
            new_target=target_price,
            new_stop_loss=stop_loss
        )
        trade_type_msg = "🔥 [추가 매수 / 평단가 조절]"
    else:
        # 신규 매수
        new_avg_price = best["price"]
        target_price = best["price"] + (atr * 2.0)
        stop_loss = best["price"] - (atr * 1.5)
        
        db_client.insert_trade(
            market=best["market"],
            ticker=ticker_id,
            name=best["name"],
            buy_price=best["price"],
            target_price=target_price,
            stop_loss=stop_loss,
            investment_amount=investment_amount,
            quantity=quantity,
        )
        trade_type_msg = "🌱 [신규 매수]"

    format_price = f"{new_avg_price:,.0f}" if is_kr else f"{new_avg_price:,.2f}"
    format_target = f"{target_price:,.0f}" if is_kr else f"{target_price:,.2f}"

    beginner_reason = translate_to_beginner(
        symbol=best["name"],
        current_price=format_price,
        target_price=format_target,
        reason_data=best["internal_reason"],
        market_type=market_str,
    )

    combined_reason = f"🧐 전문가 의견:\n{ai_reason}\n\n🐣 초보자 요약:\n{beginner_reason}"

    msg = format_buy_recommendation(
        market_type="주식",
        symbol=trade_type_msg + " " + best["name"],
        current_price=new_avg_price,
        target_price=target_price,
        stop_loss=stop_loss,
        ai_comment=combined_reason,
        investment_amount=investment_amount,
        quantity=quantity,
        currency=currency,
    )

    send_telegram_message(msg, bot_type="stock")


if __name__ == "__main__":
    run_stock_bot()
