import threading
import os
from run_scheduler import start_scheduler
from bot_monitor import start_monitor
from flask import Flask, request, jsonify
from flask_cors import CORS
import json
import db_client
from datetime import datetime, timezone, timedelta

app = Flask(__name__)
CORS(app)

@app.route("/")
def health_check():
    return "AutoQuant 2.0 Engine is running 24/7!", 200


def run_flask():
    port = int(os.environ.get("PORT", 8080))
    # Render, Heroku 등에서는 0.0.0.0 포트로 바인딩해야 합니다.
    app.run(host="0.0.0.0", port=port, use_reloader=False)


def main():
    print("Starting AutoQuant 2.0 Unified Cloud Engine...")

    # 1. 봇 스케줄러 스레드 시작 (매시간 정각/30분 매수 봇)
    scheduler_thread = threading.Thread(target=start_scheduler, daemon=True)
    scheduler_thread.start()
    print("-> Scheduler thread started.")

    # 2. 봇 모니터 스레드 시작 (1분마다 익절/손절 감시)
    monitor_thread = threading.Thread(target=start_monitor, daemon=True)
    monitor_thread.start()
    print("-> Monitor thread started.")

    # 3. 플라스크 웹 서버 시작 (클라우드 서비스 Port 바인딩 용도)
    print("-> Starting Flask Web Server for Cloud Port Binding...")
    run_flask()


if __name__ == "__main__":
    main()
