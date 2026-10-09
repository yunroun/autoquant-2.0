import sys
import os
import torch
import torch.nn as nn
import torch.optim as optim
from datetime import datetime

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from infra.db_client import get_unlearned_trades, mark_trade_as_learned
from backtesting.data_loader import fetch_crypto_history, fetch_stock_history
from backtesting.train import preprocess_data, load_scaler
from backtesting.models.price_predictor import PricePredictorLSTM

def run_self_learning():
    print("==================================================")
    print("Starting Self-Learning (Feedback Loop)...")
    print("==================================================")

    trades = get_unlearned_trades()
    if not trades:
        print("No new unlearned trades found. Skip self-learning.")
        return

    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    criterion = nn.BCELoss()

    success_count = 0
    fail_count = 0

    for trade in trades:
        trade_id = trade['id']
        market_type = trade['market']
        ticker = trade['ticker']
        buy_price = float(trade['buy_price'])
        sell_price = float(trade['sell_price'])
        buy_time_str = trade['buy_time']

        # Label: 1 if profitable, 0 if loss
        label = 1.0 if sell_price > buy_price else 0.0

        # Yahoo Finance 과부하 방지를 위한 1초 대기 (다중 학습 시)
        import time
        time.sleep(1)

        try:
            # Parse buy_time
            buy_dt = datetime.fromisoformat(buy_time_str.replace('Z', '+00:00'))
            
            # Fetch historical data ending at buy_time
            if market_type == "CRYPTO":
                end_date_str = buy_dt.strftime("%Y-%m-%d %H:%M:%S")
                df = fetch_crypto_history(ticker, count=60, end_date=end_date_str)
            else:
                end_date_str = buy_dt.strftime("%Y-%m-%d")
                df = fetch_stock_history(ticker, is_korea=(market_type == "KR"), period="3mo", end_date=end_date_str)

            if df is None or len(df) < 30:
                print(f"Not enough historical data for {ticker} at {buy_time_str}. Skipping.")
                continue

            # 저장된 스케일러 로드 (학습과 동일한 정규화 기준)
            model_name = "crypto" if market_type == "CRYPTO" else "kr" if market_type == "KR" else "us"
            scaler_path = os.path.join(os.path.dirname(__file__), 'models', f'scaler_{model_name}_v1.json')
            scaler = load_scaler(scaler_path)

            # Preprocess data (we only need the LAST sequence of 30 days)
            X, _, _ = preprocess_data(df, seq_length=30, scaler=scaler)
            if len(X) == 0:
                continue
                
            # Take the very last sequence as the state at buy_time
            state_tensor = X[-1:].clone().detach().to(dtype=torch.float32).to(device)
            label_tensor = torch.tensor([[label]], dtype=torch.float32).to(device)

            # Load appropriate model
            model_name = "crypto" if market_type == "CRYPTO" else "kr" if market_type == "KR" else "us"
            model_path = os.path.join(os.path.dirname(__file__), 'models', f'model_{model_name}_v1.pt')
            
            model = PricePredictorLSTM(input_size=state_tensor.shape[2]).to(device)
            if os.path.exists(model_path):
                model.load_state_dict(torch.load(model_path, map_location=device))
            else:
                print(f"Model {model_path} not found. Creating new base model.")

            # Fine-tune the model with a very low learning rate (Experience Replay)
            optimizer = optim.Adam(model.parameters(), lr=0.0001)
            model.train()
            # 단일 샘플 학습 시 BatchNorm1d의 'Expected more than 1 value per channel' 에러 방지
            model.bn.eval()
            
            # 1 epoch of reinforcement
            optimizer.zero_grad()
            output = model(state_tensor)
            loss = criterion(output, label_tensor)
            loss.backward()
            optimizer.step()

            # Save updated model
            torch.save(model.state_dict(), model_path)
            
            # Mark as learned
            mark_trade_as_learned(trade_id)
            
            if label == 1.0:
                success_count += 1
            else:
                fail_count += 1
                
            print(f"Learned from {ticker} trade: Label={label}, Loss={loss.item():.4f}")

        except Exception as e:
            pass
            print(f"Error learning from trade {trade_id}: {e}")

    print("==================================================")
    print(f"Self-Learning Completed! (Success learned: {success_count}, Fail learned: {fail_count})")
    print("==================================================")

if __name__ == "__main__":
    run_self_learning()
