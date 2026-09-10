import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests
import config
# 전역 환율 캐싱
_EXCHANGE_RATE = None

def get_exchange_rate():
    global _EXCHANGE_RATE
    if _EXCHANGE_RATE is None:
        try:
            import yfinance as yf
            _EXCHANGE_RATE = yf.Ticker('KRW=X').fast_info['lastPrice']
        except Exception:
            _EXCHANGE_RATE = 1400.0 # API 실패 시 기본값
    return _EXCHANGE_RATE

def format_money(amount, currency):
    """금액 포맷팅 (달러인 경우 원화 환산 괄호 추가)"""
    if currency == "원":
        return f"{amount:,.0f}원"
    else:
        rate = get_exchange_rate()
        krw_amount = amount * rate
        return f"${amount:,.2f} ({krw_amount:,.0f}원)"

def format_money_diff(diff, currency):
    """수익금 포맷팅 (+/- 기호 추가)"""
    sign = "+" if diff > 0 else ""
    if currency == "원":
        return f"{sign}{diff:,.0f}원"
    else:
        rate = get_exchange_rate()
        krw_diff = diff * rate
        return f"{sign}${diff:,.2f} ({sign}{krw_diff:,.0f}원)"

def format_price_only(price, currency):
    """단순 가격 포맷팅 (원화 환산 없음)"""
    if currency == "원":
        return f"{price:,.0f}원"
    else:
        return f"${price:,.2f}"

def send_telegram_message(message, bot_type="stock"):
    """
    Sends a message via the Telegram Bot API.
    bot_type: 'crypto' or 'stock'
    """
    # 실전/가상 꼬리표 달기
    is_live = getattr(config, 'LIVE_CRYPTO', False) if bot_type == "crypto" else getattr(config, 'LIVE_STOCK', False)
    header = "💰 <b>[실전 투자]</b>\n" if is_live else "🎮 <b>[가상 투자]</b>\n"
    if "<b>[실전 투자]</b>" not in message and "<b>[가상 투자]</b>" not in message:
        message = header + message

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
    """1. 신규 매수 (Buy) 알림 템플릿"""
    
    # 소수점 처리 (수량)
    qty_str = f"{quantity:,.4f}" if quantity < 100 else f"{quantity:,.2f}"
    
    # 예상 이익/손실 계산
    expected_profit_total = quantity * target_price
    expected_loss_total = quantity * stop_loss
    
    profit_diff = expected_profit_total - investment_amount
    loss_diff = expected_loss_total - investment_amount
    
    msg = f"🌱 <b>[신규 진입] {market_type} 매수 완료!</b>\n\n"
    msg += f"📌 <b>종목</b>: {symbol}\n"
    msg += f"💵 <b>진입 가격</b>: {format_money(current_price, currency)}\n\n"
    
    msg += f"💡 <b>왜 진입했나요?</b>\n"
    msg += f"<i>\"{ai_comment}\"</i>\n\n"
    
    msg += f"💰 <b>투자 내역</b>\n"
    msg += f"▪️ <b>투입 금액</b>: {format_money(investment_amount, currency)}\n"
    msg += f"▪️ <b>매수 수량</b>: {qty_str} 개\n\n"
    
    msg += f"🎯 <b>우리의 목표</b>\n"
    msg += f"🟢 <b>목표가 (익절)</b>: {format_money(target_price, currency)}\n"
    msg += f"   👉 도달 시 회수: {format_money(expected_profit_total, currency)} (수익 {format_money_diff(profit_diff, currency)})\n"
    msg += f"🔴 <b>안전선 (손절)</b>: {format_money(stop_loss, currency)}\n"
    msg += f"   👉 도달 시 회수: {format_money(expected_loss_total, currency)} (손실 {format_money_diff(loss_diff, currency)})\n\n"
    
    msg += f"🤖 <i>이 가격에 맞춰서 모의 투자를 자동으로 시작했어요!</i>"
    
    return msg

def format_additional_buy_notification(market_type, symbol, current_price, old_avg_price, new_avg_price, old_target, new_target, old_stop_loss, new_stop_loss, old_investment, added_investment, total_quantity, ai_comment, currency="원"):
    """2. 추가 매수 (Additional Buy) 전용 알림 템플릿"""
    
    # 소수점 처리 (수량)
    qty_str = f"{total_quantity:,.4f}" if total_quantity < 100 else f"{total_quantity:,.2f}"
    
    total_investment = old_investment + added_investment
    
    # 평단가 변화율
    avg_price_change = ((new_avg_price - old_avg_price) / old_avg_price) * 100
    avg_price_change_str = f"🔻 {avg_price_change:.2f}%" if avg_price_change < 0 else f"🔺 {avg_price_change:.2f}%"
    
    # 예상 이익/손실 계산
    expected_profit_total = total_quantity * new_target
    expected_loss_total = total_quantity * new_stop_loss
    
    profit_diff = expected_profit_total - total_investment
    loss_diff = expected_loss_total - total_investment

    msg = f"🔥 <b>[물타기] {market_type} 추가 매수 완료!</b>\n\n"
    msg += f"📌 <b>종목</b>: {symbol}\n"
    msg += f"💵 <b>현재 가격</b>: {format_money(current_price, currency)}\n\n"
    
    msg += f"💡 <b>왜 추가 매수했나요?</b>\n"
    msg += f"<i>\"{ai_comment}\"</i>\n\n"
    
    msg += f"💰 <b>투자 내역 (누적)</b>\n"
    msg += f"▪️ <b>기존 투자금</b>: {format_money(old_investment, currency)}\n"
    msg += f"▪️ <b>추가 매수금</b>: {format_money(added_investment, currency)} ➕\n"
    msg += f"▪️ <b>총 투자금</b>: {format_money(total_investment, currency)}\n"
    msg += f"▪️ <b>총 보유수량</b>: {qty_str} 개\n\n"
    
    msg += f"⚖️ <b>평단가 변화 (물타기 효과)</b>\n"
    msg += f"▪️ <b>기존 평단가</b>: {format_price_only(old_avg_price, currency)}\n"
    msg += f"▪️ <b>새로운 평단가</b>: {format_price_only(new_avg_price, currency)} ({avg_price_change_str})\n\n"
    
    msg += f"🎯 <b>우리의 목표 (재조정됨)</b>\n"
    msg += f"🟢 <b>목표가 (익절)</b>: {format_price_only(old_target, currency)} ➡️ {format_price_only(new_target, currency)}\n"
    msg += f"   👉 도달 시 회수: {format_money(expected_profit_total, currency)} (수익 {format_money_diff(profit_diff, currency)})\n"
    msg += f"🔴 <b>안전선 (손절)</b>: {format_price_only(old_stop_loss, currency)} ➡️ {format_price_only(new_stop_loss, currency)}\n"
    msg += f"   👉 도달 시 회수: {format_money(expected_loss_total, currency)} (손실 {format_money_diff(loss_diff, currency)})\n"
    
    return msg

def format_sell_notification(market_type, symbol, buy_price, sell_price, investment_amount, quantity, reason, is_profit, currency="원"):
    """3. 전량 매도 (Sell) 알림 템플릿"""
    
    result_text = "성공 (익절)" if is_profit else "실패 (손절)"
    pnl_pct = ((sell_price - buy_price) / buy_price) * 100
    sign = "+" if is_profit else ""
    
    final_amount = quantity * sell_price
    diff = final_amount - investment_amount
    
    msg = f"🎉 <b>[전량 매도] {market_type} 투자 종료!</b>\n\n"
    msg += f"📌 <b>종목</b>: {symbol}\n"
    msg += f"⚖️ <b>매도 사유</b>: <i>\"{reason}\"</i>\n\n"
    
    msg += f"📊 <b>매매 결과: {result_text}</b>\n"
    msg += f"▪️ <b>진입 가격</b>: {format_money(buy_price, currency)}\n"
    msg += f"▪️ <b>매도 가격</b>: {format_money(sell_price, currency)}\n"
    msg += f"▪️ <b>최종 수익률</b>: {sign}{pnl_pct:.2f}%\n\n"
    
    msg += f"💸 <b>정산 내역</b>\n"
    msg += f"▪️ <b>총 원금</b>: {format_money(investment_amount, currency)}\n"
    msg += f"▪️ <b>회수 금액</b>: {format_money(final_amount, currency)} (수익 {format_money_diff(diff, currency)})\n\n"
    
    if is_profit:
        msg += f"🤖 <i>우리의 전략이 멋지게 적중했어요. 다음 투자도 기대해주세요! 🥂</i>"
    else:
        msg += f"🤖 <i>이번엔 아쉽게도 잃었지만 더 큰 손해를 막았습니다. 다음엔 꼭 복구할게요! 💪</i>"
        
    return msg

def format_partial_sell_notification(market_type, symbol, buy_price, sell_price, partial_investment, partial_quantity, remaining_investment, remaining_quantity, reason, is_profit, currency="원"):
    """4. 부분 매도 (Partial Sell) 알림 템플릿 - 미래 사용 용도"""
    
    pnl_pct = ((sell_price - buy_price) / buy_price) * 100
    sign = "+" if is_profit else ""
    
    final_amount = partial_quantity * sell_price
    diff = final_amount - partial_investment
    
    qty_str = f"{remaining_quantity:,.4f}" if remaining_quantity < 100 else f"{remaining_quantity:,.2f}"
    
    msg = f"✂️ <b>[부분 매도] {market_type} 수익 실현!</b>\n\n"
    msg += f"📌 <b>종목</b>: {symbol}\n"
    msg += f"⚖️ <b>매도 사유</b>: <i>\"{reason}\"</i>\n\n"
    
    msg += f"📊 <b>매매 결과: 성공 (익절)</b>\n"
    msg += f"▪️ <b>진입 가격</b>: {format_money(buy_price, currency)}\n"
    msg += f"▪️ <b>매도 가격</b>: {format_money(sell_price, currency)}\n"
    msg += f"▪️ <b>매도분 수익률</b>: {sign}{pnl_pct:.2f}%\n\n"
    
    msg += f"💸 <b>정산 내역 (이번 매도분)</b>\n"
    msg += f"▪️ <b>매도 원금</b>: {format_money(partial_investment, currency)}\n"
    msg += f"▪️ <b>회수 금액</b>: {format_money(final_amount, currency)} (수익 {format_money_diff(diff, currency)})\n\n"
    
    msg += f"📦 <b>남은 잔여 물량</b>\n"
    msg += f"▪️ <b>잔여 투자금</b>: {format_money(remaining_investment, currency)}\n"
    msg += f"▪️ <b>잔여 수량</b>: {qty_str} 개\n\n"
    
    msg += f"🤖 <i>남은 물량은 더 큰 수익을 위해 홀딩합니다! 💪</i>"
        
    return msg
