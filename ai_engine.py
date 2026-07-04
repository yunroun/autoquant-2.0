import config
from google import genai

def get_ai_score(best_candidate, market_type):
    """
    Gemini AI에게 종목의 기술적 지표(Raw Data)를 전달하여 1~10점 사이의 AI 매력도 점수와 짧은 코멘트를 받아옵니다.
    """
    if not config.GEMINI_API_KEY:
        return 0, "AI 엔진이 비활성화되어 있습니다."
        
    ticker = best_candidate.get("name", "Unknown")
    price = best_candidate.get("price", 0)
    score = best_candidate.get("score", 0)
    rsi = best_candidate.get("rsi", 50)
    macd_hist = best_candidate.get("macd_hist", 0)
    ema20 = best_candidate.get("ema20", 0)
    atr = best_candidate.get("atr", 0)
    
    # [AI 자가 학습 (Self-Reflection) 모듈]
    import db_client
    import json
    import os
    from datetime import datetime, timezone, timedelta
    
    recent_sold = db_client.get_sold_trades(limit=10)
    loss_count = 0
    total_count = len(recent_sold)
    for t in recent_sold:
        buy_p = float(t.get("buy_price", 0))
        sell_p = float(t.get("sell_price", 0))
        if sell_p < buy_p:
            loss_count += 1
            
    reflection_prompt = ""
    if total_count > 0:
        loss_rate = (loss_count / total_count) * 100
        reflection_prompt = f"\n[AI 자가 반성 데이터]\n- 최근 {total_count}번의 매매 중 {loss_count}번({loss_rate:.1f}%)이 손실로 마감되었습니다.\n"
        if loss_rate >= 50:
            reflection_prompt += "- 경고: 최근 손실률이 높습니다. 시장이 하락장이거나 변동성이 극심할 수 있습니다. 매수 기준을 매우 엄격하게 잡고, 조금이라도 위험해 보이면 점수를 대폭 낮추세요.\n"
        elif loss_rate <= 20:
            reflection_prompt += "- 긍정적: 최근 승률이 매우 좋습니다. 현재 전략이 시장에 잘 맞으므로 자신감 있게 평가하되 자만하지 마세요.\n"
    
    prompt = f"""
    당신은 월스트리트의 전설적인 퀀트 투자자이자 최고 등급의 AI 트레이더입니다.
    다음 종목의 현재 상태 및 실제 차트 지표를 분석하고, 1점부터 10점 사이의 단기 매수 매력도 점수를 매겨주세요.
    {reflection_prompt}
    [종목 정보 및 실시간 차트 지표]
    - 시장: {market_type}
    - 종목명: {ticker}
    - 현재가: {price}
    - 퀀트 알고리즘 초기 점수: {score}점 (높을수록 좋음)
    - RSI (상대강도지수): {rsi:.2f} (30 이하 과매도, 70 이상 과매수)
    - MACD 히스토그램: {macd_hist:.4f} (양수면 상승 추세, 음수면 하락 추세)
    - 20일 이동평균선(EMA20): {ema20:.2f}
    - ATR (시장 변동성): {atr:.2f}
    
    위의 날것의 차트 지표들과 자가 반성 데이터를 종합적으로 고려하여,
    이 종목이 단기적으로 강하게 상승할 가능성을 1~10점으로 평가하세요.
    
    답변 형식은 반드시 아래와 같이 두 줄로 작성하세요:
    점수: [1~10 사이의 숫자만]
    이유: [왜 그 점수를 주었는지 실제 지표(RSI, MACD 등)를 언급하며 1문장으로 짧고 전문적으로 요약]
    """
    
    try:
        client = genai.Client(api_key=config.GEMINI_API_KEY)
        from google.genai import types
        response = client.models.generate_content(
            model='gemini-2.5-flash',
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=0.5,
            )
        )
        text = response.text.strip().split('\n')
        
        score_str = text[0].replace("점수:", "").strip()
        reason_str = text[1].replace("이유:", "").strip() if len(text) > 1 else "AI 분석 완료"
        
        # 숫자 추출 방어 로직
        score = int(''.join(filter(str.isdigit, score_str)))
        if score > 10: score = 10
        if score < 0: score = 0
        
        # [AI 로그 저장]
        logs_file = "ai_logs.json"
        KST = timezone(timedelta(hours=9))
        
        logs = []
        if os.path.exists(logs_file):
            try:
                with open(logs_file, "r", encoding="utf-8") as f:
                    logs = json.load(f)
            except:
                pass
        
        # Keep recent 50 logs
        logs.append({
            "timestamp": datetime.now(KST).isoformat(),
            "market": market_type,
            "ticker": ticker,
            "decision": f"매수 검토 (AI 점수: {score}점)",
            "reasoning": reason_str
        })
        if len(logs) > 50:
            logs = logs[-50:]
            
        with open(logs_file, "w", encoding="utf-8") as f:
            json.dump(logs, f, ensure_ascii=False)
            
        return score, reason_str
        
    except Exception as e:
        print(f"[AI Engine Error] {e}")
        return 0, "AI 분석 중 오류가 발생했습니다."

if __name__ == "__main__":
    # Test Run
    s, r = get_ai_score("비트코인(BTC)", 85000000, 7, "암호화폐")
    print(f"점수: {s}, 이유: {r}")
