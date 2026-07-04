import schedule
import time
from bot_crypto import run_crypto_bot
from bot_stock import run_stock_bot

import json
import os

def check_pause():
    if os.path.exists("bot_settings.json"):
        try:
            with open("bot_settings.json", "r", encoding="utf-8") as f:
                settings = json.load(f)
                return settings.get("global_pause", False)
        except:
            pass
    return False

def job_crypto():
    if check_pause():
        print("Bot is globally paused. Skipping Crypto Bot.")
        return
    print("Running Crypto Bot...")
    run_crypto_bot()
    print("Crypto Bot execution finished.")

def job_stock():
    if check_pause():
        print("Bot is globally paused. Skipping Stock Bot.")
        return
    print("Running Stock Bot...")
    run_stock_bot()
    print("Stock Bot execution finished.")

def start_scheduler():
    print("AutoQuant 2.0 Scheduler Started. Waiting for strict timing...")
    
    # 초보자 친화적: 주식은 정각(00분), 코인은 30분에 실행하도록 간격을 두어 겹치지 않게 합니다.
    schedule.every().hour.at(":00").do(job_stock)
    schedule.every().hour.at(":30").do(job_crypto)
    
    # 즉시 테스트 실행이 필요하면 주석 해제 (지금은 대기 모드)
    job_stock()
    job_crypto()

    while True:
        schedule.run_pending()
        time.sleep(1)

if __name__ == "__main__":
    start_scheduler()
