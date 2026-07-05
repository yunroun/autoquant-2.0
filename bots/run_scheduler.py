import schedule
import time
from datetime import datetime
import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bots.bot_crypto import run_crypto_bot
from bots.bot_stock import run_stock_bot
from infra import db_client

def job_crypto():
    settings = db_client.get_bot_settings()
    if settings.get("global_pause", False):
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] 봇 전체 가동 중지 상태입니다. (매수 스킵)")
        return
    print("Running Crypto Bot...")
    run_crypto_bot()
    print("Crypto Bot execution finished.")

def job_stock():
    settings = db_client.get_bot_settings()
    if settings.get("global_pause", False):
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] 봇 전체 가동 중지 상태입니다. (매수 스킵)")
        return
    print("Running Stock Bot...")
    run_stock_bot()
    print("Stock Bot execution finished.")

from backtesting.self_learning import run_self_learning

def job_self_learning():
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] 자가 학습(Self-Learning) 파이프라인 시작...")
    try:
        run_self_learning()
    except Exception as e:
        print(f"[Scheduler Error] Self-learning failed: {e}")

def start_scheduler():
    print("AutoQuant 2.0 Scheduler Started. Waiting for strict timing...")
    
    # 초보자 친화적: 주식은 정각(00분), 코인은 30분에 실행하도록 간격을 두어 겹치지 않게 합니다.
    schedule.every().hour.at(":00").do(job_stock)
    schedule.every().hour.at(":30").do(job_crypto)
    
    # 자가 학습 (매일 자정 23:30에 어제 하루동안 쌓인 매매 결과를 피드백)
    schedule.every().day.at("23:30").do(job_self_learning)
    
    # 즉시 테스트 실행이 필요하면 주석 해제 (지금은 대기 모드)
    # job_stock()
    # job_crypto()
    job_self_learning() # 서버 켜질 때 한 번 피드백 루프 돌게 함

    while True:
        schedule.run_pending()
        time.sleep(1)

if __name__ == "__main__":
    start_scheduler()
