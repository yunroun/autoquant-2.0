import sys
import os
import torch
import torch.nn as nn
import torch.optim as optim
from datetime import datetime
import pandas as pd

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtesting.data_loader import fetch_crypto_history, fetch_stock_history
from backtesting.backtest_engine import BacktestEngine
from backtesting.train import preprocess_data
from backtesting.models.price_predictor import PricePredictorLSTM

def run_simulation_learning(market_type, ticker, is_korea=False, count=1000, period="5y"):
    print("==================================================")
    print(f"Starting Self-Play Simulation for {ticker} ({market_type})")
    print("==================================================")

    # 1. 과거 데이터 수집
    print(f"Fetching historical data for {ticker}...")
    if market_type == "CRYPTO":
        df = fetch_crypto_history(ticker, count=count)
    else:
        df = fetch_stock_history(ticker, is_korea=is_korea, period=period)
        
    if df is None or len(df) < 100:
        print("Not enough data to run simulation.")
        return

    # 2. 백테스트 시뮬레이션 가동
    print("Running Backtest Engine to generate virtual trades...")
    engine = BacktestEngine(df.copy())
    params = {
        'buy_score_threshold': 5, # 모의 거래를 많이 발생시키기 위해 허들 낮춤
        'rsi_oversold': 40,
        'rsi_overbought': 65,
        'stop_loss_pct': 0.03,
        'take_profit_pct': 0.05
    }
    engine.add_indicators(params)
    engine.run(params)

    trades = engine.trades
    if not trades:
        print("No virtual trades generated.")
        return
        
    print(f"Generated {len(trades)} virtual trades. Commencing brain update (Offline RL)...")

    # 3. 모델 준비
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    criterion = nn.BCELoss()
    
    model_name = "crypto" if market_type == "CRYPTO" else "kr" if market_type == "KR" else "us"
    model_path = os.path.join(os.path.dirname(__file__), 'models', f'model_{model_name}_v1.pt')
    
    # 임시 모델 인스턴스 (입력 크기를 알기 위해 첫 번째 데이터를 전처리해봄)
    clean_df = df.dropna()
    X_dummy, _, _ = preprocess_data(clean_df, seq_length=30)
    if len(X_dummy) == 0:
        print("Failed to preprocess dummy data for input size. Skipping.")
        return
        
    model = PricePredictorLSTM(input_size=X_dummy.shape[2]).to(device)
    if os.path.exists(model_path):
        model.load_state_dict(torch.load(model_path, map_location=device))
        
    optimizer = optim.Adam(model.parameters(), lr=0.0005) # 대량 학습이므로 lr을 조금 올림
    model.train()

    success_count = 0
    fail_count = 0
    states_list = []
    labels_list = []

    # 4. 가상 경험 수집
    for trade in trades:
        buy_date = trade['buy_date']
        profit_pct = trade['profit_pct']
        
        # 수익률이 0보다 크면 1.0 (정답), 작으면 0.0 (오답)
        label = 1.0 if profit_pct > 0 else 0.0

        # buy_date 시점까지의 데이터만 잘라내기
        historical_df = df[df['Date'] <= buy_date].copy()
        
        if len(historical_df) < 30:
            continue

        # 피처 엔지니어링 및 시퀀스 추출
        X, _, _ = preprocess_data(historical_df, seq_length=30)
        if len(X) == 0:
            continue
            
        states_list.append(X[-1])
        labels_list.append([label])

        if label == 1.0:
            success_count += 1
        else:
            fail_count += 1

    if not states_list:
        print("No valid states extracted from trades.")
        return

    import numpy as np
    # 일괄 배치 처리 (Batch Processing)
    state_tensor = torch.tensor(np.array(states_list), dtype=torch.float32).to(device)
    label_tensor = torch.tensor(labels_list, dtype=torch.float32).to(device)

    # 미세 조정 (Fine-tuning) 5 에포크 반복
    epochs = 5
    if len(states_list) == 1:
        model.eval()
    else:
        model.train()
        
    for epoch in range(epochs):
        optimizer.zero_grad()
        output = model(state_tensor)
        loss = criterion(output, label_tensor)
        loss.backward()
        optimizer.step()
        
    total_loss = loss.item()
    print(f"Learned {len(trades)} trades across {epochs} epochs... (Final Batch Loss: {total_loss:.4f})")

    # 5. 모델 저장
    torch.save(model.state_dict(), model_path)

    print("==================================================")
    print(f"Simulation Learning Completed for {ticker}!")
    print(f"Total Trades Learned: {len(trades)}")
    print(f"Success/Fail Ratio: {success_count}/{fail_count}")
    print(f"Average Loss: {total_loss/len(trades):.4f}")
    print("==================================================\n")

if __name__ == "__main__":
    print("Initiating Mass Self-Play Simulation...")
    # 예시: 비트코인 1000일치 데이터를 가상으로 수백번 매매하며 학습
    run_simulation_learning("CRYPTO", "BTC", count=1000)
    
    # 예시: 삼성전자 5년치 데이터를 가상으로 수백번 매매하며 학습
    run_simulation_learning("KR", "005930", is_korea=True, period="5y")
    
    # 예시: 애플 5년치 데이터를 가상으로 수백번 매매하며 학습
    run_simulation_learning("US", "AAPL", is_korea=False, period="5y")
