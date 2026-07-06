import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from google import genai
from infra import db_client
from ai.news_fetcher import get_latest_news, get_crypto_fear_greed_index

def get_ai_score(best_candidate, market_type):
    """
    Gemini AI에게 종목의 기술적 지표(Raw Data)를 전달하여 1~10점 사이의 AI 매력도 점수와 짧은 코멘트를 받아옵니다.
    """
    if not config.GEMINI_API_KEY:
        return 0, "AI 엔진이 비활성화되어 있습니다.", 0.5
        
    ticker = best_candidate.get("name", "Unknown")
    price = best_candidate.get("price", 0)
    score = best_candidate.get("score", 0)
    rsi = best_candidate.get("rsi", 50)
    macd_hist = best_candidate.get("macd_hist", 0)
    ema20 = best_candidate.get("ema20", 0)
    atr = best_candidate.get("atr", 0)
    
    # [Phase 3: 딥러닝 모델 앙상블 로직]
    dl_score = 0
    dl_reason = ""
    try:
        import torch
        import os
        from backtesting.models.price_predictor import PricePredictorLSTM
        from backtesting.data_loader import fetch_crypto_history, fetch_stock_history
        from backtesting.train import preprocess_data, load_scaler
        
        # 모델 및 스케일러 경로 확인
        model_name = "crypto" if market_type == "코인" else "kr" if market_type == "주식" and best_candidate.get("market") == "KR" else "us"
        base_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backtesting', 'models')
        model_path = os.path.join(base_dir, f'model_{model_name}_v1.pt')
        scaler_path = os.path.join(base_dir, f'scaler_{model_name}_v1.json')
        
        if os.path.exists(model_path):
            # 1. 실제 과거 데이터 수집 (30일 시퀀스 + 지표 계산에 필요한 여유분)
            raw_ticker = best_candidate.get("name", "")
            if "(" in raw_ticker:
                raw_ticker = raw_ticker.split("(")[-1].replace(")", "").strip()
            
            if market_type == "코인":
                df = fetch_crypto_history(raw_ticker, count=60)
            else:
                is_kr = best_candidate.get("market") == "KR"
                df = fetch_stock_history(raw_ticker, is_korea=is_kr, period="3mo")
            
            if df is not None and len(df) >= 45:
                # 2. 저장된 스케일러 로드 (학습 시와 동일한 정규화 기준 적용)
                scaler_data = load_scaler(scaler_path)
                
                # 3. 학습과 동일한 전처리 파이프라인 적용
                X, _, _ = preprocess_data(df, seq_length=30, scaler=scaler_data)
                
                if len(X) > 0:
                    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
                    model = PricePredictorLSTM(input_size=X.shape[2]).to(device)
                    model.load_state_dict(torch.load(model_path, map_location=device))
                    model.eval()
                    
                    # 4. 가장 최근 30일 시퀀스로 내일 상승 확률 예측
                    last_seq = X[-1:].to(device)
                    
                    with torch.no_grad():
                        prob = model(last_seq).item()
                    
                    dl_score = int(prob * 10)
                    dl_reason = f"\n[딥러닝 예측 확률: {prob*100:.1f}% -> {dl_score}점]"
                else:
                    print(f"[DL] 전처리 후 시퀀스 부족: {raw_ticker}")
            else:
                print(f"[DL] 과거 데이터 부족: {raw_ticker}")
    except Exception as e:
        print(f"[Deep Learning Error] {e}")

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
    - 딥러닝 예측 점수: {dl_score}점 (0~10, 높을수록 상승 확률 높음)
    - RSI (상대강도지수): {rsi:.2f} (30 이하 과매도, 70 이상 과매수)
    - MACD 히스토그램: {macd_hist:.4f} (양수면 상승 추세, 음수면 하락 추세)
    - 20일 이동평균선(EMA20): {ema20:.2f}
    - ATR (시장 변동성): {atr:.2f}
    """
    
    # [Phase 4: 실시간 뉴스 및 감성 데이터 통합]
    try:
        raw_ticker = ticker.split("(")[-1].replace(")", "").strip() if "(" in ticker else ticker
        recent_news = get_latest_news(raw_ticker, market_type)
        news_str = "\n    ".join([f"{idx+1}. {n}" for idx, n in enumerate(recent_news)])
        
        prompt += f"\n    [실시간 시장 및 뉴스 정보]\n"
        if market_type == "코인":
            fng = get_crypto_fear_greed_index()
            prompt += f"    - {fng}\n"
        prompt += f"    - 최근 뉴스 헤드라인:\n    {news_str}\n"
        prompt += f"    \n    *주의사항*: 위 뉴스에 상장폐지, 해킹, 유의종목 지정, 대형 악재(블랙스완)가 포함되어 있다면 기술적 지표가 아무리 좋아도 비중을 0%로 거절하고 사유에 뉴스 악재를 명시하세요.\n"
    except Exception as e:
        print(f"[News Injection Error] {e}")

    prompt += f"""
    위의 날것의 차트 지표, 딥러닝 예측 점수, 자가 반성 데이터, 실시간 뉴스 정보를 종합적으로 고려하여,
    이 종목이 단기적으로 강하게 상승할 가능성을 1~10점으로 평가하세요.
    또한 해당 리스크를 반영하여 10~100 사이의 숫자로 투자 권장 비중을 산정하세요.
    
    답변 형식은 반드시 아래와 같이 세 줄로 작성하세요:
    점수: [1~10 사이의 숫자만]
    비중: [10~100 사이의 숫자만, % 단위 생략]
    이유: [왜 그 점수를 주었는지 1문장으로 짧고 전문적으로 요약 (뉴스나 지표 내용 포함)]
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
        
        # 파싱 방어 로직 (빈 줄 무시)
        text = [line for line in text if line.strip() != ""]
        
        score_str = text[0].replace("점수:", "").strip() if len(text) > 0 else "0"
        ratio_str = text[1].replace("비중:", "").strip() if len(text) > 1 else "50"
        reason_str = text[2].replace("이유:", "").strip() if len(text) > 2 else "AI 분석 완료"
        reason_str += dl_reason # 딥러닝 정보 덧붙이기

        
        # 숫자 추출 방어 로직
        score_digits = ''.join(filter(str.isdigit, score_str))
        score = int(score_digits) if score_digits else 0
        if score > 10: score = 10
        if score < 0: score = 0
        
        ratio_digits = ''.join(filter(str.isdigit, ratio_str))
        ai_ratio = float(ratio_digits) / 100.0 if ratio_digits else 0.5
        if ai_ratio > 1.0: ai_ratio = 1.0
        if ai_ratio < 0.0: ai_ratio = 0.0
        
        # [AI 로그 저장]
        decision = "BUY" if score >= 7 else "HOLD" if score >= 4 else "SKIP"
        db_client.insert_ai_log(ticker, reason_str, score, decision)
            
        return score, reason_str, ai_ratio
        
    except Exception as e:
        print(f"[AI Engine Error] {e}")
        return 0, "AI 분석 중 오류가 발생했습니다. (방어적 매수 50% 전환)", 0.5

if __name__ == "__main__":
    # Test Run
    test_candidate = {
        "name": "BTC", "price": 85000000, "score": 7,
        "rsi": 55, "macd_hist": 100, "ema20": 84000000, "atr": 2000000
    }
    s, r, rat = get_ai_score(test_candidate, "암호화폐")
    print(f"점수: {s}, 비중: {rat*100}%, 이유: {r}")
