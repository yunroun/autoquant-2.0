import torch
import torch.nn as nn
import torch.optim as optim
from torch.utils.data import TensorDataset, DataLoader
import numpy as np
import pandas as pd
import json
import sys
import os

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from infra import db_client
from backtesting.data_loader import fetch_crypto_history, fetch_stock_history
from backtesting.models.price_predictor import PricePredictorLSTM
from market.technical_indicators import calculate_ema, calculate_rsi, calculate_macd, calculate_atr

def save_scaler(scaler, path):
    """스케일러(min/max 값)를 JSON 파일로 저장"""
    with open(path, 'w') as f:
        json.dump(scaler, f, indent=2)
    print(f"[Scaler] Saved to {path}")

def load_scaler(path):
    """저장된 스케일러를 JSON 파일에서 로드"""
    if os.path.exists(path):
        with open(path, 'r') as f:
            return json.load(f)
    return None

def preprocess_data(df, seq_length=14, scaler=None):
    """
    DataFrame에 지표를 추가하고, PyTorch 모델에 넣을 시퀀스 데이터(X)와 정답(y)으로 변환.
    
    Args:
        df: OHLCV DataFrame
        seq_length: LSTM 입력 시퀀스 길이 (기본 14일)
        scaler: None이면 데이터에서 min/max를 새로 계산 (학습 모드),
                dict이면 저장된 값을 사용 (추론 모드)
    Returns:
        (X, y, scaler_dict)
    """
    # 지표 계산
    df = df.copy()
    df['ema20'] = calculate_ema(df['Close'], 20)
    df['rsi'] = calculate_rsi(df['Close'], 14)
    macd, signal, hist = calculate_macd(df['Close'], 12, 26, 9)
    df['macd_hist'] = hist
    df['atr'] = calculate_atr(df['High'], df['Low'], df['Close'], 14)
    
    # 결측치 제거
    df = df.dropna().copy()
    
    # 피처 선택 (입력 변수)
    features = ['Open', 'High', 'Low', 'Close', 'Volume', 'ema20', 'rsi', 'macd_hist', 'atr']
    
    # 정규화 (Min-Max Scaling)
    data_scaled = df[features].copy()
    
    if scaler is None:
        # 학습 모드: 데이터에서 min/max를 새로 계산
        scaler = {}
        for col in features:
            min_val = float(data_scaled[col].min())
            max_val = float(data_scaled[col].max())
            scaler[col] = {"min": min_val, "max": max_val}
            if max_val > min_val:
                data_scaled[col] = (data_scaled[col] - min_val) / (max_val - min_val)
            else:
                data_scaled[col] = 0
    else:
        # 추론 모드: 저장된 min/max 값으로 정규화
        for col in features:
            if col in scaler:
                min_val = scaler[col]["min"]
                max_val = scaler[col]["max"]
                if max_val > min_val:
                    data_scaled[col] = (data_scaled[col] - min_val) / (max_val - min_val)
                else:
                    data_scaled[col] = 0
            
    # 정답 라벨 생성 (다음 날 종가가 오늘 종가보다 오르면 1, 아니면 0)
    df['target'] = (df['Close'].shift(-1) > df['Close']).astype(int)
    targets = df['target'].values
    
    data_values = data_scaled.values
    
    X, y = [], []
    for i in range(len(data_values) - seq_length - 1):
        X.append(data_values[i:(i + seq_length)])
        y.append(targets[i + seq_length])
    
    if len(X) == 0:
        return torch.tensor([]), torch.tensor([]), scaler
        
    return torch.tensor(np.array(X), dtype=torch.float32), torch.tensor(np.array(y), dtype=torch.float32).unsqueeze(1), scaler

def train_model(market_type, ticker, epochs=50, batch_size=32):
    print(f"[{market_type}] Starting Training for {ticker}...")
    
    if market_type == "CRYPTO":
        df = fetch_crypto_history(ticker, count=1000) # 더 많은 데이터 수집 (최대치 권장)
    elif market_type == "KR":
        df = fetch_stock_history(ticker, is_korea=True, period="5y")
    elif market_type == "US":
        df = fetch_stock_history(ticker, is_korea=False, period="5y")
    else:
        return
        
    if df is None or len(df) < 100:
        print("Not enough data to train.")
        return
        
    # 과거 30일치(약 한 달)의 패턴을 보고 다음 날을 예측
    X, y, scaler = preprocess_data(df, seq_length=30)
    
    if len(X) < batch_size:
        print("Not enough sequences to train.")
        return
        
    # 데이터 분할 (Train 80%, Val 20%)
    train_size = int(len(X) * 0.8)
    X_train, y_train = X[:train_size], y[:train_size]
    X_val, y_val = X[train_size:], y[train_size:]
    
    train_dataset = TensorDataset(X_train, y_train)
    train_loader = DataLoader(train_dataset, batch_size=batch_size, shuffle=True)
    
    val_dataset = TensorDataset(X_val, y_val)
    val_loader = DataLoader(val_dataset, batch_size=batch_size, shuffle=False)
    
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    model = PricePredictorLSTM(input_size=X.shape[2]).to(device)
    
    criterion = nn.BCELoss() # 이진 분류 손실 함수
    optimizer = optim.Adam(model.parameters(), lr=0.0005) # 학습 안정성을 위해 lr 낮춤
    
    supabase = db_client.get_supabase()
    
    best_val_loss = float('inf')
    patience = 15 # 5는 너무 빨리 멈출 수 있어 15로 증가
    patience_counter = 0
    
    for epoch in range(epochs):
        model.train()
        train_loss = 0
        for batch_x, batch_y in train_loader:
            batch_x, batch_y = batch_x.to(device), batch_y.to(device)
            
            optimizer.zero_grad()
            outputs = model(batch_x)
            loss = criterion(outputs, batch_y)
            loss.backward()
            optimizer.step()
            train_loss += loss.item() * batch_x.size(0)
            
        train_loss /= len(train_loader.dataset)
        
        # 검증
        model.eval()
        val_loss = 0
        correct = 0
        total = 0
        with torch.no_grad():
            for batch_x, batch_y in val_loader:
                batch_x, batch_y = batch_x.to(device), batch_y.to(device)
                outputs = model(batch_x)
                loss = criterion(outputs, batch_y)
                val_loss += loss.item() * batch_x.size(0)
                
                predicted = (outputs >= 0.5).float()
                total += batch_y.size(0)
                correct += (predicted == batch_y).sum().item()
                
        val_loss /= len(val_loader.dataset)
        val_acc = correct / total * 100 if total > 0 else 0
        
        # 10 에포크마다 혹은 마지막/얼리스타핑 때 출력
        if (epoch + 1) % 10 == 0 or epoch == 0:
            print(f"Epoch {epoch+1:02d}/{epochs} - Loss: {train_loss:.4f} - Val Loss: {val_loss:.4f} - Val Acc: {val_acc:.2f}%")
        
        # Supabase 로깅
        try:
            if supabase:
                supabase.table("training_logs").insert({
                    "market_type": market_type,
                    "epoch": epoch + 1,
                    "train_loss": train_loss,
                    "val_loss": val_loss,
                    "val_accuracy": val_acc,
                    "model_version": f"LSTM_v1_{ticker}"
                }).execute()
        except Exception as e:
            pass
            
        # Early Stopping
        if val_loss < best_val_loss:
            best_val_loss = val_loss
            patience_counter = 0
            # 최고 성능 모델 저장
            torch.save(model.state_dict(), os.path.join(os.path.dirname(__file__), 'models', f'model_{market_type.lower()}_v1.pt'))
        else:
            patience_counter += 1
            if patience_counter >= patience:
                print(f"Epoch {epoch+1:02d}/{epochs} - Loss: {train_loss:.4f} - Val Loss: {val_loss:.4f} - Val Acc: {val_acc:.2f}%")
                print(f"Early stopping triggered for {ticker}.")
                break
                
    print(f"[{market_type}] Training for {ticker} finished. Best Val Loss: {best_val_loss:.4f}")
    
    # 학습에 사용한 스케일러 저장 (추론 시 동일한 정규화 기준 사용)
    scaler_path = os.path.join(os.path.dirname(__file__), 'models', f'scaler_{market_type.lower()}_v1.json')
    save_scaler(scaler, scaler_path)
    print(f"[{market_type}] Training completed.\n")

if __name__ == "__main__":
    print("==================================================")
    print("AutoQuant 2.0 Deep Learning Training Started!")
    print("==================================================\n")
    
    # 대표 종목들 순차 학습
    train_model("CRYPTO", "BTC")
    train_model("KR", "005930") # 삼성전자
    train_model("US", "AAPL") # 애플
    
    print("==================================================")
    print("All Training Completed Successfully!")
    print("==================================================")
