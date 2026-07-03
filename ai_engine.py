import config
from google import genai

def get_ai_score(ticker, price, technical_score, market_type):
    """
    Gemini AI에게 종목 데이터를 전달하여 1~10점 사이의 AI 매력도 점수와 짧은 코멘트를 받아옵니다.
    """
    if not config.GEMINI_API_KEY:
        return 0, "AI 엔진이 비활성화되어 있습니다."
        
    prompt = f"""
    당신은 월스트리트의 전설적인 퀀트 투자자이자 최고 등급의 AI 트레이더입니다.
    다음 종목의 현재 상태를 분석하고, 1점부터 10점 사이의 매수 매력도 점수를 매겨주세요.
    
    [종목 정보]
    - 시장: {market_type}
    - 종목명: {ticker}
    - 현재가: {price}
    - 기술적 분석(알고리즘) 초기 점수: {technical_score}점 (높을수록 좋음)
    
    이 종목의 최근 글로벌 거시 경제 상황이나 일반적인 시장의 모멘텀을 고려하여,
    이 종목이 단기적으로 상승할 가능성을 1~10점으로 평가하세요.
    
    답변 형식은 반드시 아래와 같이 두 줄로 작성하세요:
    점수: [1~10 사이의 숫자만]
    이유: [왜 그 점수를 주었는지 1문장으로 짧게 요약]
    """
    
    try:
        client = genai.Client(api_key=config.GEMINI_API_KEY)
        response = client.models.generate_content(
            model='gemini-2.5-flash',
            contents=prompt,
        )
        text = response.text.strip().split('\n')
        
        score_str = text[0].replace("점수:", "").strip()
        reason_str = text[1].replace("이유:", "").strip() if len(text) > 1 else "AI 분석 완료"
        
        # 숫자 추출 방어 로직
        score = int(''.join(filter(str.isdigit, score_str)))
        if score > 10: score = 10
        if score < 0: score = 0
        
        return score, reason_str
        
    except Exception as e:
        print(f"[AI Engine Error] {e}")
        return 0, "AI 분석 중 오류가 발생했습니다."

if __name__ == "__main__":
    # Test Run
    s, r = get_ai_score("비트코인(BTC)", 85000000, 7, "암호화폐")
    print(f"점수: {s}, 이유: {r}")
