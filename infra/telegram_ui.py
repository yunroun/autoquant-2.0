import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests
import config

def send_telegram_message(message, bot_type="stock"):
    """
    Sends a message via the Telegram Bot API.
    bot_type: 'crypto' or 'stock'
    """
    if bot_type == "crypto":
        token = config.TELEGRAM_CRYPTO_BOT_TOKEN
        chat_id = config.CRYPTO_TELEGRAM_CHAT_ID
    else:
        token = config.TELEGRAM_STOCK_BOT_TOKEN
        chat_id = config.STOCK_TELEGRAM_CHAT_ID

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    
    # 공통 버튼: 수시로 진단 / 내역 확인
    reply_markup = {
        "keyboard": [
            [{"text": "📊 내 보유종목 진단하기"}, {"text": "📜 최근 매매 기록 보기"}]
        ],
        "resize_keyboard": True,
        "one_time_keyboard": False
    }

    payload = {
        "chat_id": chat_id,
        "text": message,
        "parse_mode": "HTML",
        "reply_markup": reply_markup
    }
    
    try:
        response = requests.post(url, json=payload, timeout=10)
        response.raise_for_status()
    except requests.exceptions.RequestException as e:
        print(f"Failed to send Telegram message: {e}")

def format_buy_recommendation(market_type, symbol, current_price, target_price, stop_loss, ai_comment, investment_amount, quantity, currency="원"):
    """
    완벽하게 통일된 깔끔하고 예쁜 매수 추천 알림 템플릿 (투자 금액 포함)
    """
    emoji = "📈" if market_type == "주식" else "🚀"
    
    # 소수점 처리 (수량)
    qty_str = f"{quantity:,.4f}" if quantity < 100 else f"{quantity:,.2f}"
    
    # 예상 이익/손실 계산
    expected_profit_total = quantity * target_price
    expected_loss_total = quantity * stop_loss
    
    profit_diff = expected_profit_total - investment_amount
    loss_diff = investment_amount - expected_loss_total
    
    # 포맷팅
    if currency == "원":
        curr_price_str = f"{current_price:,.0f}원"
        invest_str = f"{investment_amount:,.0f}원"
        profit_total_str = f"{expected_profit_total:,.0f}원"
        profit_diff_str = f"+{profit_diff:,.0f}원"
        loss_total_str = f"{expected_loss_total:,.0f}원"
        loss_diff_str = f"-{loss_diff:,.0f}원"
        t_price_str = f"{target_price:,.0f}원"
        s_price_str = f"{stop_loss:,.0f}원"
    else:
        curr_price_str = f"${current_price:,.2f}"
        invest_str = f"${investment_amount:,.2f}"
        profit_total_str = f"${expected_profit_total:,.2f}"
        profit_diff_str = f"+${profit_diff:,.2f}"
        loss_total_str = f"${expected_loss_total:,.2f}"
        loss_diff_str = f"-${loss_diff:,.2f}"
        t_price_str = f"${target_price:,.2f}"
        s_price_str = f"${stop_loss:,.2f}"
        
    msg = f"<b>{emoji} 새로운 {market_type} 투자 기회 발견!</b>\n\n"
    msg += f"📌 <b>추천 종목</b>: <b>{symbol}</b>\n"
    msg += f"💵 <b>현재 가격</b>: {curr_price_str}\n\n"
    
    msg += f"💡 <b>왜 추천하나요?</b>\n"
    msg += f"<i>\"{ai_comment}\"</i>\n\n"
    
    msg += f"💰 <b>가상 투자 진입 내역</b>\n"
    msg += f"▪️ <b>투입 금액</b>: {invest_str}\n"
    msg += f"▪️ <b>매수 수량</b>: {qty_str} 개\n\n"
    
    msg += f"🎯 <b>우리의 목표</b>\n"
    msg += f"🟢 <b>목표가 (익절)</b>: {t_price_str}\n"
    msg += f"   👉 도달 시 회수: {profit_total_str} (수익 {profit_diff_str})\n"
    msg += f"🔴 <b>안전선 (손절)</b>: {s_price_str}\n"
    msg += f"   👉 도달 시 회수: {loss_total_str} (손실 {loss_diff_str})\n\n"
    
    msg += f"🤖 <i>이 가격에 맞춰서 모의 투자를 자동으로 시작했어요! 편하게 지켜봐주세요.</i>"
    
    return msg

def format_additional_buy_notification(market_type, symbol, current_price, old_avg_price, new_avg_price, old_target, new_target, old_stop_loss, new_stop_loss, old_investment, added_investment, total_quantity, ai_comment, currency="원"):
    """
    물타기(추가 매수) 전용 알림 템플릿
    기존 값 대비 변경된 값을 비교하여 출력합니다.
    """
    emoji = "🔥" if market_type == "주식" else "🌊"
    
    # 소수점 처리 (수량)
    qty_str = f"{total_quantity:,.4f}" if total_quantity < 100 else f"{total_quantity:,.2f}"
    
    total_investment = old_investment + added_investment
    
    # 평단가 변화율
    avg_price_change = ((new_avg_price - old_avg_price) / old_avg_price) * 100
    avg_price_change_str = f"🔻 {avg_price_change:.2f}%" if avg_price_change < 0 else f"🔺 {avg_price_change:.2f}%"
    
    # 예상 이익/손실 계산 (새로운 평단가 및 목표가 기준)
    expected_profit_total = total_quantity * new_target
    expected_loss_total = total_quantity * new_stop_loss
    
    profit_diff = expected_profit_total - total_investment
    loss_diff = total_investment - expected_loss_total
    
    if currency == "원":
        curr_price_str = f"{current_price:,.0f}원"
        old_inv_str = f"{old_investment:,.0f}원"
        add_inv_str = f"{added_investment:,.0f}원"
        tot_inv_str = f"{total_investment:,.0f}원"
        
        old_avg_str = f"{old_avg_price:,.0f}원"
        new_avg_str = f"{new_avg_price:,.0f}원"
        
        old_t_str = f"{old_target:,.0f}원"
        new_t_str = f"{new_target:,.0f}원"
        old_s_str = f"{old_stop_loss:,.0f}원"
        new_s_str = f"{new_stop_loss:,.0f}원"
        
        profit_total_str = f"{expected_profit_total:,.0f}원"
        profit_diff_str = f"+{profit_diff:,.0f}원"
        loss_total_str = f"{expected_loss_total:,.0f}원"
        loss_diff_str = f"-{loss_diff:,.0f}원"
    else:
        curr_price_str = f"${current_price:,.2f}"
        old_inv_str = f"${old_investment:,.2f}"
        add_inv_str = f"${added_investment:,.2f}"
        tot_inv_str = f"${total_investment:,.2f}"
        
        old_avg_str = f"${old_avg_price:,.2f}"
        new_avg_str = f"${new_avg_price:,.2f}"
        
        old_t_str = f"${old_target:,.2f}"
        new_t_str = f"${new_target:,.2f}"
        old_s_str = f"${old_stop_loss:,.2f}"
        new_s_str = f"${new_stop_loss:,.2f}"
        
        profit_total_str = f"${expected_profit_total:,.2f}"
        profit_diff_str = f"+${profit_diff:,.2f}"
        loss_total_str = f"${expected_loss_total:,.2f}"
        loss_diff_str = f"-${loss_diff:,.2f}"

    msg = f"<b>{emoji} 새로운 {market_type} 물타기(추가 매수) 완료!</b>\n\n"
    msg += f"📌 <b>종목</b>: <b>{symbol}</b>\n"
    msg += f"💵 <b>현재 가격</b>: {curr_price_str}\n\n"
    
    msg += f"💡 <b>왜 추가 매수했나요?</b>\n"
    msg += f"<i>\"{ai_comment}\"</i>\n\n"
    
    msg += f"💰 <b>가상 투자 진입 내역</b>\n"
    msg += f"▪️ <b>기존 투자금</b>: {old_inv_str}\n"
    msg += f"▪️ <b>추가 매수금</b>: {add_inv_str} ➕\n"
    msg += f"▪️ <b>총 투자금</b>: {tot_inv_str}\n"
    msg += f"▪️ <b>총 보유수량</b>: {qty_str} 개\n\n"
    
    msg += f"⚖️ <b>평단가 변화 (물타기 효과)</b>\n"
    msg += f"▪️ <b>기존 평단가</b>: {old_avg_str}\n"
    msg += f"▪️ <b>새로운 평단가</b>: {new_avg_str} ({avg_price_change_str})\n\n"
    
    msg += f"🎯 <b>우리의 목표 (재조정됨)</b>\n"
    msg += f"🟢 <b>목표가 (익절)</b>: {old_t_str} ➡️ {new_t_str}\n"
    msg += f"   👉 도달 시 회수: {profit_total_str} (수익 {profit_diff_str})\n"
    msg += f"🔴 <b>안전선 (손절)</b>: {old_s_str} ➡️ {new_s_str}\n"
    msg += f"   👉 도달 시 회수: {loss_total_str} (손실 {loss_diff_str})\n\n"
    
    msg += f"🤖 <i>위험을 낮추고 평단가를 조절하여 성공 확률을 높였습니다!</i>"
    
    return msg

def format_sell_notification(market_type, symbol, buy_price, sell_price, investment_amount, quantity, reason, is_profit, currency="원"):
    """
    매도(익절/손절) 알림 템플릿
    """
    emoji = "📈" if market_type == "주식" else "🚀"
    result_emoji = "🎉" if is_profit else "🛡️"
    result_text = "기분 좋은 익절 완료!" if is_profit else "안전하게 손절 완료!"
    
    pnl_pct = ((sell_price - buy_price) / buy_price) * 100
    sign = "+" if is_profit else ""
    
    final_amount = quantity * sell_price
    diff = final_amount - investment_amount
    diff_sign = "+" if diff > 0 else ""
    
    if currency == "원":
        buy_str = f"{buy_price:,.0f}원"
        sell_str = f"{sell_price:,.0f}원"
        invest_str = f"{investment_amount:,.0f}원"
        final_str = f"{final_amount:,.0f}원"
        diff_str = f"{diff_sign}{diff:,.0f}원"
    else:
        buy_str = f"${buy_price:,.2f}"
        sell_str = f"${sell_price:,.2f}"
        invest_str = f"${investment_amount:,.2f}"
        final_str = f"${final_amount:,.2f}"
        diff_str = f"{diff_sign}${diff:,.2f}"
    
    msg = f"<b>{emoji} {market_type} 매매 결과 안내!</b>\n\n"
    msg += f"<b>{symbol}</b> 종목의 투자가 방금 종료되었어요.\n\n"
    
    msg += f"{result_emoji} <b>결과: {result_text} ({sign}{pnl_pct:.2f}%)</b>\n"
    msg += f"▪️ <b>이유</b>: {reason}\n"
    msg += f"▪️ <b>진입 가격</b>: {buy_str}\n"
    msg += f"▪️ <b>팔린 가격</b>: {sell_str}\n\n"
    
    msg += f"💸 <b>최종 정산</b>\n"
    msg += f"▪️ <b>원금</b>: {invest_str}\n"
    msg += f"▪️ <b>회수 금액</b>: {final_str} ({diff_str})\n\n"
    
    if is_profit:
        msg += f"축하합니다! 우리의 전략이 멋지게 적중했어요. 다음 투자도 기대해주세요! 🥂"
    else:
        msg += f"이번엔 아쉽게도 시장이 안 도와줬지만, 더 큰 손해를 막기 위해 일찍 빠져나왔어요. 다음 투자를 준비할게요! 💪"
        
    return msg
