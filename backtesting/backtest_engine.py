import pandas as pd
import numpy as np
import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from market.technical_indicators import calculate_ema, calculate_rsi, calculate_macd, calculate_atr

class BacktestEngine:
    def __init__(self, df, initial_balance=1000000, trade_fee=0.0015): # 기본 수수료 0.15%
        self.df = df
        self.initial_balance = initial_balance
        self.balance = initial_balance
        self.trade_fee = trade_fee
        self.position = 0 # 0: None, >0: 샀음 (수량)
        self.buy_price = 0
        self.trades = []
        
    def add_indicators(self, params):
        """params에 따라 지표 계산"""
        ema_fast = params.get('ema_fast', 20)
        ema_mid = params.get('ema_mid', 50)
        ema_slow = params.get('ema_slow', 120)
        rsi_period = params.get('rsi_period', 14)
        macd_fast = params.get('macd_fast', 12)
        macd_slow = params.get('macd_slow', 26)
        macd_signal = params.get('macd_signal', 9)
        atr_period = params.get('atr_period', 14)
        
        self.df['ema_fast'] = calculate_ema(self.df['Close'], ema_fast)
        self.df['ema_mid'] = calculate_ema(self.df['Close'], ema_mid)
        self.df['ema_slow'] = calculate_ema(self.df['Close'], ema_slow)
        self.df['rsi'] = calculate_rsi(self.df['Close'], rsi_period)
        macd, signal, hist = calculate_macd(self.df['Close'], macd_fast, macd_slow, macd_signal)
        self.df['macd_hist'] = hist
        self.df['atr'] = calculate_atr(self.df['High'], self.df['Low'], self.df['Close'], atr_period)
        
    def evaluate_signal(self, row, params):
        """가상의 매수/매도 시그널 생성 (evaluate_score 로직 변형)"""
        buy_score_threshold = params.get('buy_score_threshold', 8)
        rsi_oversold = params.get('rsi_oversold', 35)
        rsi_overbought = params.get('rsi_overbought', 70)
        
        score = 0
        current_price = row['Close']
        
        # 1. EMA
        if current_price > row['ema_fast'] > row['ema_mid'] > row['ema_slow']:
            score += 5
        elif current_price > row['ema_mid']:
            score += 2
        elif current_price < row['ema_slow']:
            score -= 2
            
        # 2. RSI
        if 40 <= row['rsi'] <= 65:
            score += 3
        elif row['rsi'] < rsi_oversold:
            score += 4
        elif row['rsi'] > rsi_overbought:
            score -= 3
            
        # 3. MACD
        if row['macd_hist'] > 0:
            score += 3
        else:
            score -= 1
            
        return score >= buy_score_threshold

    def run(self, params):
        self.balance = self.initial_balance
        self.position = 0
        self.trades = []
        self.max_drawdown = 0
        self.peak_balance = self.initial_balance
        
        self.add_indicators(params)
        
        # Stop loss & target price configs
        sl_atr_mult = params.get('sl_atr_mult', 1.5)
        tp_atr_mult = params.get('tp_atr_mult', 2.0)
        
        # DataFrame 순회 시작 (지표 계산을 위해 처음 일부 데이터는 스킵)
        for i in range(50, len(self.df)):
            row = self.df.iloc[i]
            current_price = row['Close']
            
            # 1. 매도 조건 검사 (보유 중일 때)
            if self.position > 0:
                target_price = self.buy_price + (row['atr'] * tp_atr_mult)
                stop_loss = self.buy_price - (row['atr'] * sl_atr_mult)
                
                sell_reason = None
                sell_price = 0
                
                # 고가/저가가 TP/SL을 건드렸는지 확인
                if row['High'] >= target_price:
                    sell_reason = "Take Profit"
                    sell_price = target_price
                elif row['Low'] <= stop_loss:
                    sell_reason = "Stop Loss"
                    sell_price = stop_loss
                elif self.df.iloc[i-1]['rsi'] > params.get('rsi_overbought', 70) and row['rsi'] <= params.get('rsi_overbought', 70):
                    sell_reason = "RSI Deadcross"
                    sell_price = current_price
                    
                if sell_reason:
                    revenue = (self.position * sell_price) * (1 - self.trade_fee)
                    profit_pct = (sell_price - self.buy_price) / self.buy_price * 100
                    self.balance += revenue
                    self.trades.append({
                        'buy_date': self.buy_date,
                        'sell_date': row['Date'],
                        'buy_price': self.buy_price,
                        'sell_price': sell_price,
                        'profit_pct': profit_pct,
                        'reason': sell_reason
                    })
                    self.position = 0
                    
            # 2. 매수 조건 검사 (미보유 중일 때)
            if self.position == 0:
                is_buy = self.evaluate_signal(row, params)
                if is_buy:
                    # 전액 매수 (단순화)
                    invest_amount = self.balance * 0.99 # 수수료 여유
                    self.buy_price = current_price
                    self.buy_date = row['Date']
                    self.position = (invest_amount * (1 - self.trade_fee)) / self.buy_price
                    self.balance -= invest_amount
                    
            # 3. MDD 추적 (매 틱마다 포트폴리오 가치 계산)
            current_portfolio_value = self.balance + (self.position * current_price if self.position > 0 else 0)
            if current_portfolio_value > self.peak_balance:
                self.peak_balance = current_portfolio_value
            
            drawdown = (self.peak_balance - current_portfolio_value) / self.peak_balance * 100
            if drawdown > self.max_drawdown:
                self.max_drawdown = drawdown
                    
        # 시뮬레이션 종료 시 강제 청산
        if self.position > 0:
            final_price = self.df.iloc[-1]['Close']
            revenue = (self.position * final_price) * (1 - self.trade_fee)
            profit_pct = (final_price - self.buy_price) / self.buy_price * 100
            self.balance += revenue
            self.trades.append({
                'buy_date': self.buy_date,
                'sell_date': self.df.iloc[-1]['Date'],
                'buy_price': self.buy_price,
                'sell_price': final_price,
                'profit_pct': profit_pct,
                'reason': "End of Backtest"
            })
            self.position = 0
            
        return self.get_summary(params)
        
    def get_summary(self, params):
        total_return = (self.balance - self.initial_balance) / self.initial_balance * 100
        win_trades = [t for t in self.trades if t['profit_pct'] > 0]
        win_rate = len(win_trades) / len(self.trades) * 100 if len(self.trades) > 0 else 0
        
        # MDD Calculation
        max_drawdown = getattr(self, 'max_drawdown', 0)
        
        return {
            'params': params,
            'total_return': total_return,
            'win_rate': win_rate,
            'total_trades': len(self.trades),
            'max_drawdown': max_drawdown
        }
