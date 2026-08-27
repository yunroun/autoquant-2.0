import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from google import genai
from ai.ai_engine import call_gemini_with_retry

def _get_genai_client():
    api_key = config.GEMINI_API_KEY
    if not api_key:
        return None
    return genai.Client(api_key=api_key)

def translate_to_beginner(symbol, current_price, target_price, reason_data, market_type="stock"):
    """
    퀀트 분석 데이터를 받아서 초보자가 100% 이해할 수 있는 아주 쉬운 말로 번역합니다.
    전문 용어(RSI, EMA, 정배열, 역배열 등)는 절대 사용하지 않습니다.
    """
    client = _get_genai_client()
    if not client:
        return "봇 시스템 점검 중으로 상세 설명은 생략합니다. 하지만 현재 흐름이 좋아 매수를 추천합니다!"

    prompt = f"""
    당신은 주식과 코인을 처음 시작하는 초보자들에게 아주 친절하고 알기 쉽게 설명해주는 투자 조언가입니다.
    절대로 'RSI, 골든크로스, 이동평균선, EMA, 정배열, 거래량 지표' 같은 전문 용어를 사용하지 마세요.
    초보자가 읽고 "아~ 지금 세력들이 사고 있구나", "아~ 지금 바닥을 찍고 올라갈 준비를 하는구나" 라고 단번에 이해할 수 있게 비유를 써서 1~2문장으로 설명해주세요.
    
    [데이터]
    - 종목명: {symbol}
    - 현재가: {current_price}
    - 내부 분석 이유 요약: {reason_data}
    - 시장 종류: {market_type}
    
    초보자가 읽을 수 있는 1~2문장의 아주 쉬운 분석 코멘트만 딱 출력해주세요. 
    말투는 친절하고 밝은 "~해요", "~습니다" 체를 사용해주세요. 이모지도 1개 정도 넣어주세요.
    """

    # [기존 직접 호출 코드 — 유료 전환 시 참고용]
    # try:
    #     from google.genai import types
    #     response = client.models.generate_content(
    #         model='gemini-2.5-flash',
    #         contents=prompt,
    #         config=types.GenerateContentConfig(temperature=0.5)
    #     )
    #     return response.text.strip()
    # except Exception as e:
    #     print(f"AI Translator Error: {e}")
    #     return "최근 사람들의 관심이 많이 몰리고 있어서 지금이 좋은 기회로 보여요! 🚀"

    # [무료 등급 대응] 429 에러 시 30초 대기 후 재시도하는 래퍼 사용
    result = call_gemini_with_retry(prompt, temperature=0.5)
    if result is None:
        return "최근 사람들의 관심이 많이 몰리고 있어서 지금이 좋은 기회로 보여요! 🚀"
    return result

def diagnose_holdings(symbol, current_price, entry_price, pnl_pct):
    """
    보유 중인 종목을 진단할 때 초보자 친화적인 코멘트를 생성합니다.
    """
    client = _get_genai_client()
    if not client:
        if pnl_pct > 0: return "수익이 잘 나고 있어요! 조금 더 지켜봐도 좋겠습니다. 😊"
        else: return "잠시 쉬어가는 구간이네요. 너무 걱정 마세요! 😅"

    prompt = f"""
    당신은 주식과 코인을 처음 시작하는 초보자들에게 아주 친절하게 내 계좌 상태를 진단해주는 조언가입니다.
    전문 용어는 절대 쓰지 말고, 친구나 가족에게 말하듯 편안하고 따뜻하게 1문장으로 코멘트해주세요.
    
    [데이터]
    - 종목명: {symbol}
    - 현재 수익률: {pnl_pct}%
    
    수익률이 양수이면 축하/격려의 말을, 음수이면 위로와 희망적인 말을 해주세요.
    """

    # [기존 직접 호출 코드 — 유료 전환 시 참고용]
    # try:
    #     response = client.models.generate_content(
    #         model='gemini-2.5-flash',
    #         contents=prompt,
    #     )
    #     return response.text.strip()
    # except Exception as e:
    #     return "현재 시장의 흐름을 지켜보며 모니터링 중입니다. 🧐"

    # [무료 등급 대응] 429 에러 시 30초 대기 후 재시도하는 래퍼 사용
    result = call_gemini_with_retry(prompt, temperature=0.7)
    if result is None:
        if pnl_pct > 0:
            return "수익이 잘 나고 있어요! 조금 더 지켜봐도 좋겠습니다. 😊"
        else:
            return "잠시 쉬어가는 구간이네요. 너무 걱정 마세요! 😅"
    return result
