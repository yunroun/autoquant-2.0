import time
import os
import sys

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from infra.telegram_ui import send_telegram_message

HEARTBEAT_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".monitor_heartbeat")

def check_health():
    print("====================================")
    print("AutoQuant 2.0 헬스체커 실행")
    print("====================================")
    
    last_alert_time = 0
    last_reported_capital = None
    last_capital_sync = 0
    
    while True:
        try:
            now = time.time()
            if os.path.exists(HEARTBEAT_FILE):
                with open(HEARTBEAT_FILE, "r") as f:
                    content = f.read().strip()
                    if content:
                        last_heartbeat = float(content)
                        
                        # 2분(120초) 이상 하트비트가 없으면 다운으로 간주
                        if now - last_heartbeat > 120:
                            # 알람 도배 방지 (1시간에 1번만 발송)
                            if now - last_alert_time > 3600:
                                msg = "🚨 **[긴급] bot_monitor 다운 감지!** 🚨\n\n"
                                msg += "감시 봇(bot_monitor)의 응답이 2분 이상 없습니다.\n"
                                msg += "서버에 접속하여 PM2 상태(`pm2 logs bot-monitor`)를 즉시 확인하세요.\n"
                                msg += "이 상태에서는 손절/익절이 작동하지 않습니다!"
                                send_telegram_message(msg, bot_type="crypto")
                                send_telegram_message(msg, bot_type="stock")
                                print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 감시 봇 다운 경고 발송!")
                                last_alert_time = now
                                
            # 10초마다 업비트 실시간 자산 조회 (DB 한도 방어를 위해 잔고 변동 시 또는 5분 주기 동기화)
            try:
                import market.upbit_api as upbit_api
                from infra.db_client import update_live_capital
                
                live_cap = upbit_api.get_total_krw_value()
                if live_cap > 0:
                    capital_changed = (last_reported_capital is None) or (abs(live_cap - last_reported_capital) >= 1.0)
                    periodic_sync_due = (now - last_capital_sync >= 300)
                    
                    if capital_changed or periodic_sync_due:
                        update_live_capital(live_cap)
                        last_reported_capital = live_cap
                        last_capital_sync = now
                        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 업비트 자산 동기화 완료: {live_cap:,.0f}원")
            except Exception as e:
                print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 업비트 잔고 업데이트 실패: {e}")
                
        except Exception as e:
            print(f"Health checker error: {e}")
            
        # 10초마다 검사
        time.sleep(10)

if __name__ == "__main__":
    check_health()
