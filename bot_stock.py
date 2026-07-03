import config
from stock_market import get_stock_candidates
from ai_translator import translate_to_beginner
from telegram_ui import send_telegram_message, format_buy_recommendation
import db_client


def run_stock_bot():
    candidates_kr = get_stock_candidates("KR")
    candidates_us = get_stock_candidates("US")

    all_candidates = candidates_kr + candidates_us
    
    # 중복 매수 방지 로직: 이미 보유중인 종목은 후보에서 제외
    active_trades = db_client.get_active_trades()
    active_tickers = [t["ticker"] for t in active_trades if t["market"] in ("KR", "US")]
    
    filtered_candidates = []
    for c in all_candidates:
        ticker = c["name"].split("(")[-1].replace(")", "").strip() if "(" in c["name"] else c["name"]
        if ticker not in active_tickers:
            filtered_candidates.append(c)
            
    all_candidates = filtered_candidates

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
    ai_score, ai_reason = get_ai_score(best['name'], best['price'], best['score'], "주식")
    
    print(f" -> AI 점수: {ai_score}점 / 사유: {ai_reason}")
    best['score'] += ai_score
    best['internal_reason'] += f" | [AI 딥러닝 판단] {ai_reason} (+{ai_score}점)"

    # AI 평가 이후에도 비중이 0 이하라면 보류 (technical 점수 기준 비중)
    ratio = best.get("ratio", 0.0)
    # AI가 8점 이상의 고득점을 주면 비중을 10% 추가 (최대 1.0)
    if ai_score >= 8:
        ratio = min(1.0, ratio + 0.1)

    if ratio <= 0.0:
        print(
            f"[Stock] 가장 점수가 높은 종목({best['name']})도 매수 기준(비중 0%)에 미달하여 매매를 보류합니다."
        )
        return

    atr = best.get("atr", best["price"] * 0.03)  # fallback 3%

    # 동적 변동성 기반 익절/손절가 설정 (ATR 활용)
    target_price = best["price"] + (atr * 2.0)
    stop_loss = best["price"] - (atr * 1.5)

    is_kr = best["market"] == "KR"
    market_str = "한국 주식" if is_kr else "미국 주식"
    currency = "원" if is_kr else "$"

    base_amount = config.INVEST_AMOUNT_KRW if is_kr else config.INVEST_AMOUNT_USD
    investment_amount = base_amount * ratio

    quantity = investment_amount / best["price"]

    format_price = f"{best['price']:,.0f}" if is_kr else f"{best['price']:,.2f}"
    format_target = f"{target_price:,.0f}" if is_kr else f"{target_price:,.2f}"

    reason = translate_to_beginner(
        symbol=best["name"],
        current_price=format_price,
        target_price=format_target,
        reason_data=best["internal_reason"],
        market_type=market_str,
    )

    msg = format_buy_recommendation(
        market_type="주식",
        symbol=best["name"],
        current_price=best["price"],
        target_price=target_price,
        stop_loss=stop_loss,
        ai_comment=reason,
        investment_amount=investment_amount,
        quantity=quantity,
        currency=currency,
    )

    send_telegram_message(msg, bot_type="stock")

    db_client.insert_trade(
        market=best["market"],
        ticker=(
            best["name"].split("(")[-1].replace(")", "").strip()
            if "(" in best["name"]
            else best["name"]
        ),
        name=best["name"],
        buy_price=best["price"],
        target_price=target_price,
        stop_loss=stop_loss,
        investment_amount=investment_amount,
        quantity=quantity,
    )


if __name__ == "__main__":
    run_stock_bot()
