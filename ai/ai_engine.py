import sys
import os
import time
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from google import genai
from infra import db_client
# [뉴스 비활성화] 자동 손절/트레일링이 리스크 관리를 대체하므로 뉴스 크롤링 중단
# from ai.news_fetcher import get_latest_news, get_crypto_fear_greed_index

# ==========================================
# Gemini API 공통 호출 래퍼 (429 Rate Limit 방어)
# ==========================================
# [무료 등급] 30초에 1회 호출 제한
# [기존 방식] 429 에러 발생 후 35초 대기 → 재시도 (주식 봇처럼 연속 호출 시 실패 가능)
# [유료 전환 (Tier 1 종량제)] 분당 수천 회 허용되므로 대기 간격을 2초로 대폭 단축
MIN_CALL_INTERVAL = 2  # Tier 1 종량제 기준
MAX_RETRIES = 2
LOCK_FILE = os.path.join(os.path.dirname(__file__), "gemini_lock.txt")

def _get_last_call_time():
    if os.path.exists(LOCK_FILE):
        try:
            with open(LOCK_FILE, "r") as f:
                return float(f.read().strip())
        except:
            return 0
    return 0

def _set_last_call_time():
    try:
        with open(LOCK_FILE, "w") as f:
            f.write(str(time.time()))
    except:
        pass

def call_gemini_with_retry(prompt, temperature=0.5):
    """
    Gemini API를 호출하되, 무료 등급 속도 제한(30초/1회)을 사전에 방어합니다.
    - 독립된 프로세스(주식/코인 봇) 간 공유되는 LOCK_FILE로 마지막 호출 시간 확인
    """
    client = genai.Client(api_key=config.GEMINI_API_KEY)
    from google.genai import types

    # [사전 대기] 마지막 호출 이후 충분한 시간이 지나지 않았으면 기다림
    last_call = _get_last_call_time()
    elapsed = time.time() - last_call
    if elapsed < MIN_CALL_INTERVAL:
        wait_time = MIN_CALL_INTERVAL - elapsed
        print(f"[Gemini Rate Limit] 타 프로세스 호출 감지. {wait_time:.0f}초 대기 중...")
        time.sleep(wait_time)

    for attempt in range(MAX_RETRIES + 1):
        try:
            _set_last_call_time()
            response = client.models.generate_content(
                model='gemini-2.5-flash',
                contents=prompt,
                config=types.GenerateContentConfig(temperature=temperature)
            )
            return response.text.strip()
        except Exception as e:
            error_str = str(e)
            if '429' in error_str and attempt < MAX_RETRIES:
                print(f"[Gemini Rate Limit] 429 에러 감지. {MIN_CALL_INTERVAL}초 대기 후 재시도... (시도 {attempt+1}/{MAX_RETRIES})")
                time.sleep(MIN_CALL_INTERVAL)
                _set_last_call_time()
            else:
                print(f"[Gemini API Error] {e}")
                return None
    return None

def get_ai_score(best_candidate, market_type, db_market=None):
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

    recent_sold = db_client.get_sold_trades(limit=10, market=db_market)
    loss_count = 0
    total_count = len(recent_sold)
    for t in recent_sold:
        buy_p = float(t.get("buy_price", 0))
        sell_p = float(t.get("sell_price", 0))
        if sell_p < buy_p:
            loss_count += 1
            
    reflection_prompt = ""
    # 최소 3개 이상의 매매 기록이 쌓였을 때만 자가 반성 로직 발동 (표본 부족으로 인한 조기 쫄보 모드 방지)
    if total_count >= 3:
        loss_rate = (loss_count / total_count) * 100
        reflection_prompt = f"\n[AI 자가 반성 데이터]\n- 최근 {total_count}번의 {market_type} 매매 중 {loss_count}번({loss_rate:.1f}%)이 손실로 마감되었습니다.\n"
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
    
    # [Phase 4: 실시간 뉴스 및 감성 데이터 통합 — 비활성화]
    # 자동 손절(-7%)과 트레일링 스탑이 리스크를 관리하므로 뉴스 크롤링 중단.
    # 뉴스 API 호출을 제거하여 Gemini 429 에러 방지 및 시스템 단순화.
    # 재활성화 시 아래 주석을 해제하면 됩니다.
    # try:
    #     raw_ticker = ticker.split("(")[-1].replace(")", "").strip() if "(" in ticker else ticker
    #     recent_news = get_latest_news(raw_ticker, market_type)
    #     news_str = "\n    ".join([f"{idx+1}. {n}" for idx, n in enumerate(recent_news)])
    #     prompt += f"\n    [실시간 시장 및 뉴스 정보]\n"
    #     if market_type == "코인":
    #         fng = get_crypto_fear_greed_index()
    #         prompt += f"    - {fng}\n"
    #     prompt += f"    - 최근 뉴스 헤드라인:\n    {news_str}\n"
    #     prompt += f"    \n    *주의사항*: 위 뉴스에 상장폐지, 해킹, 유의종목 지정, 대형 악재(블랙스완)가 포함되어 있다면 기술적 지표가 아무리 좋아도 비중을 0%로 거절하고 사유에 뉴스 악재를 명시하세요.\n"
    # except Exception as e:
    #     print(f"[News Injection Error] {e}")

    prompt += f"""
    위의 날것의 차트 지표, 딥러닝 예측 점수, 자가 반성 데이터를 종합적으로 고려하여,
    이 종목이 단기적으로 강하게 상승할 가능성을 1~10점으로 평가하세요.
    또한 해당 리스크를 반영하여 10~100 사이의 숫자로 투자 권장 비중을 산정하세요.
    
    답변 형식은 반드시 아래와 같이 세 줄로 작성하세요:
    점수: [1~10 사이의 숫자만]
    비중: [0~100 사이의 숫자만, % 단위 생략. 매수를 절대 피해야 할 경우 0]
    이유: [왜 그 점수를 주었는지 1문장으로 짧고 전문적으로 요약]
    """
    
    # [기존 직접 호출 코드 — 유료 전환 시 참고용]
    # try:
    #     client = genai.Client(api_key=config.GEMINI_API_KEY)
    #     from google.genai import types
    #     response = client.models.generate_content(
    #         model='gemini-2.5-flash',
    #         contents=prompt,
    #         config=types.GenerateContentConfig(temperature=0.5)
    #     )
    #     text = response.text.strip().split('\n')
    # except Exception as e:
    #     print(f"[AI Engine Error] {e}")
    #     return 0, "AI 분석 중 오류가 발생했습니다.", 0.5

    # [무료 등급 대응] 429 에러 시 30초 대기 후 재시도하는 래퍼 사용
    raw_response = call_gemini_with_retry(prompt, temperature=0.5)
    if raw_response is None:
        return 0, "AI 분석 중 오류가 발생했습니다. (방어적 매수 50% 전환)", 0.5
    
    text = raw_response.split('\n')
    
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
    
    # [AI 로그 저장] decision·기술점수·권장 비중·청산 프로필까지 기록 (sql/v8). 게이트 결과는 봇이 나중에 채운다.
    actual_market = db_market if db_market else "CRYPTO"
    log_ai_decision(best_candidate, ticker, reason_str, score, ai_ratio, actual_market)

    return score, reason_str, ai_ratio


# 마지막으로 기록한 AI 로그 id (종목명 → id). 봇이 매수 판단 후 update_ai_log_gate 로 게이트 결과를 연결할 때 사용.
_last_log_ids = {}


def decision_from_score(score):
    return "BUY" if score >= 7 else "HOLD" if score >= 4 else "SKIP"


def log_ai_decision(best_candidate, ticker, reason_str, score, ai_ratio, market):
    try:
        from strategy.exit_rules import params_from_config
        exit_profile = params_from_config(config, market).profile
    except Exception:
        exit_profile = None
    log_id = db_client.insert_ai_log(
        ticker, reason_str, score, decision_from_score(score), market=market,
        tech_score=best_candidate.get("score"), ai_ratio=ai_ratio, exit_profile=exit_profile)
    if log_id:
        _last_log_ids[ticker] = log_id
    else:
        _last_log_ids.pop(ticker, None)
    return log_id


def pop_last_log_id(ticker):
    """get_ai_score 가 남긴 해당 종목(이름)의 AI 로그 id 를 꺼낸다 (없으면 None)."""
    return _last_log_ids.pop(ticker, None)

def evaluate_breaking_news(ticker, news_headlines):
    """
    뉴스 헤드라인 목록을 분석하여 치명적 악재나 대형 호재(긴급 속보)인지 판별합니다.
    """
    if not config.GEMINI_API_KEY:
        return False, ""
        
    if not news_headlines or len(news_headlines) == 0:
        return False, ""
        
    news_text = "\n".join([f"- {n}" for n in news_headlines])
    
    prompt = f"""
    당신은 금융 시장 분석 전문가입니다.
    현재 보유 중인 종목 '{ticker}'에 대한 최신 뉴스 헤드라인들이 들어왔습니다.
    
    [최신 뉴스]
    {news_text}
    
    위 뉴스 중에 주가에 심각한 타격을 줄 초대형 악재(상장폐지, 횡령, 배임, 대형 해킹, 유의종목 지정, 폭락 등)나 
    주가를 크게 띄울 초대형 호재가 포함되어 있는지 판별하세요.
    단순한 시황 뉴스나 일상적인 뉴스는 무시해야 합니다.
    
    답변 형식은 반드시 아래 두 줄로 작성하세요:
    긴급: [YES 또는 NO]
    이유: [왜 긴급 속보인지 1문장으로 요약]
    """
    
    # [기존 직접 호출 코드 — 유료 전환 시 참고용]
    # try:
    #     client = genai.Client(api_key=config.GEMINI_API_KEY)
    #     from google.genai import types
    #     response = client.models.generate_content(
    #         model='gemini-2.5-flash',
    #         contents=prompt,
    #         config=types.GenerateContentConfig(temperature=0.1)
    #     )
    #     text = response.text.strip().split('\n')
    # except Exception as e:
    #     print(f"[News Evaluation Error] {e}")
    #     return False, ""

    # [무료 등급 대응] 429 에러 시 30초 대기 후 재시도하는 래퍼 사용
    raw_response = call_gemini_with_retry(prompt, temperature=0.1)
    if raw_response is None:
        return False, ""
    
    text = raw_response.split('\n')
    text = [line for line in text if line.strip() != ""]
    
    is_urgent_str = text[0].replace("긴급:", "").strip().upper() if len(text) > 0 else "NO"
    reason = text[1].replace("이유:", "").strip() if len(text) > 1 else ""
    
    is_urgent = "YES" in is_urgent_str
    return is_urgent, reason

if __name__ == "__main__":
    # Test Run
    test_candidate = {
        "name": "BTC", "price": 85000000, "score": 7,
        "rsi": 55, "macd_hist": 100, "ema20": 84000000, "atr": 2000000
    }
    s, r, rat = get_ai_score(test_candidate, "암호화폐")
    print(f"점수: {s}, 비중: {rat*100}%, 이유: {r}")
