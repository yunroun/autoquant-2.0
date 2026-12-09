import schedule
import time
from datetime import datetime, timezone, timedelta
import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from bots.bot_crypto import run_crypto_bot
from bots.bot_stock import run_stock_bot
from bots import weekly_briefing
from infra import db_client
from infra import telegram_ui

# 봇(스크립트)이 최초로 실행된 시간 기록 (재부팅 감지용)
BOT_BOOT_TIME = datetime.now()
KST = timezone(timedelta(hours=9))
_last_weekly_key = None

def _buy_paused():
    """신규 매수 중지 여부. DB 설정 조회 실패 시 db_client 가 global_pause=True 를 돌려준다(fail-closed)."""
    settings = db_client.get_bot_settings()
    if settings.get("_fetch_failed"):
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] bot_settings 조회 실패 → 안전을 위해 매수 스킵")
        return True
    if settings.get("global_pause", False):
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] 봇 전체 가동 중지 상태입니다. (매수 스킵)")
        return True
    return False

def job_crypto():
    if _buy_paused():
        return
    print("Running Crypto Bot...")
    run_crypto_bot()
    print("Crypto Bot execution finished.")

def job_stock():
    if _buy_paused():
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

def job_heartbeat():
    try:
        now = datetime.now()
        uptime = now - BOT_BOOT_TIME
        uptime_hours = uptime.total_seconds() / 3600
        
        msg = f"🌅 **AutoQuant 2.0 일일 생존 보고서** 🌅\n\n"
        
        if uptime_hours >= 24:
            msg += f"✅ 지난 24시간 동안 단 한 번의 서버 끊김 없이 100% 정상 가동되었습니다.\n"
        else:
            msg += f"⚠️ 지난 24시간 이내에 비정상적인 봇 꺼짐 및 재부팅이 발생했습니다!\n\n"
            msg += f"🕒 **마지막 복구 시간:** {BOT_BOOT_TIME.strftime('%Y-%m-%d %H:%M:%S')}\n"
            msg += f"💡 **조치 내용:** 클라우드 서버 오류 또는 스크립트 충돌이 있었으나, PM2 무중단 자동 복구 시스템이 즉각 개입하여 봇을 부활시켰으며 현재 감시망이 100% 복구되었습니다.\n"
            
        msg += f"\n🤖 오늘도 사용자님을 위해 시장을 감시하겠습니다!"
        
        telegram_ui.send_telegram_message(msg, bot_type="crypto")
        print(f"[{now.strftime('%Y-%m-%d %H:%M:%S')}] Heartbeat 텔레그램 발송 완료.")
    except Exception as e:
        print(f"[Heartbeat Error] {e}")

def job_weekly_briefing_tick(now=None):
    """10분마다 호출. KST 기준 지정 요일·시각(기본 일요일 21시)이면 주차당 1회 주간 브리핑 실행.
    EC2 서버 시간대(UTC 등)와 무관하게 KST 로 판정하며, DB 의 week_key 중복 검사로 재시작 시 중복 발송도 막는다."""
    global _last_weekly_key
    now_kst = (now or datetime.now(timezone.utc)).astimezone(KST)
    if now_kst.weekday() != getattr(config, 'WEEKLY_BRIEFING_WEEKDAY', 6):
        return False
    if now_kst.hour != getattr(config, 'WEEKLY_BRIEFING_HOUR', 21):
        return False
    key = weekly_briefing.iso_week_key(now_kst)
    if key == _last_weekly_key:
        return False
    _last_weekly_key = key  # 실패해도 같은 시간대에 10분마다 재발송하지 않도록 먼저 기록
    try:
        weekly_briefing.run_weekly_briefing(now=now_kst)
    except Exception as e:
        print(f"[Scheduler Error] Weekly briefing failed: {e}")
    return True

def start_scheduler():
    print("AutoQuant 2.0 Scheduler Started. Waiting for strict timing...")
    
    # 초보자 친화적: 주식은 정각(00분), 코인은 30분에 실행하도록 간격을 두어 겹치지 않게 합니다.
    schedule.every().hour.at(":00").do(job_stock)
    schedule.every().hour.at(":30").do(job_crypto)
    
    # 자가 학습 (매일 자정 23:30에 어제 하루동안 쌓인 매매 결과를 피드백)
    schedule.every().day.at("23:30").do(job_self_learning)
    
    # 일일 생존 신고 (매일 아침 09:00 서버 상태 보고)
    schedule.every().day.at("09:00").do(job_heartbeat)

    # 주간 브리핑 (매주 일요일 21:00 KST, 10분 주기 틱에서 KST 로 판정)
    schedule.every(10).minutes.do(job_weekly_briefing_tick)

    # 즉시 테스트 실행이 필요하면 주석 해제 (지금은 대기 모드)
    # job_stock()
    # job_crypto()
    job_self_learning() # 서버 켜질 때 한 번 피드백 루프 돌게 함

    while True:
        schedule.run_pending()
        time.sleep(1)

if __name__ == "__main__":
    start_scheduler()
