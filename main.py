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

SETTINGS_FILE = "bot_settings.json"
LOGS_FILE = "ai_logs.json"
KST = timezone(timedelta(hours=9))

def load_json(filepath, default):
    if not os.path.exists(filepath):
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(default, f, ensure_ascii=False)
        return default
    with open(filepath, "r", encoding="utf-8") as f:
        try:
            return json.load(f)
        except:
            return default

def save_json(filepath, data):
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)

@app.route("/")
def health_check():
    return "AutoQuant 2.0 Engine is running 24/7!", 200

@app.route("/api/logs", methods=["GET"])
def get_logs():
    logs = load_json(LOGS_FILE, [])
    # Return last 50 logs
    return jsonify(logs[-50:])

@app.route("/api/settings", methods=["GET", "POST"])
def manage_settings():
    if request.method == "POST":
        data = request.json
        save_json(SETTINGS_FILE, data)
        return jsonify({"status": "success", "data": data})
    settings = load_json(SETTINGS_FILE, {"global_pause": False, "paused_tickers": []})
    return jsonify(settings)

@app.route("/api/active_trades", methods=["GET"])
def get_active_trades_api():
    return jsonify(db_client.get_active_trades())

@app.route("/api/history", methods=["GET"])
def get_history_api():
    return jsonify(db_client.get_sold_trades())

@app.route("/api/emergency_sell", methods=["POST"])
def emergency_sell():
    data = request.json
    ticker = data.get("ticker")
    if not ticker:
        return jsonify({"status": "error", "message": "Ticker required"}), 400
        
    active_trades = db_client.get_active_trades()
    sold_count = 0
    for t in active_trades:
        if t["ticker"] == ticker or ticker == "ALL":
            current_price = t.get("current_price", t["buy_price"])
            # Update DB to mark as sold
            db_client.update_trade_sold(t["id"], current_price, "긴급 사용자 원격 매도 (Panic Sell)")
            
            # Log this action
            logs = load_json(LOGS_FILE, [])
            logs.append({
                "timestamp": datetime.now(KST).isoformat(),
                "market": t["market"],
                "ticker": t["ticker"],
                "decision": "EMERGENCY_SELL",
                "reasoning": "사용자 원격 명령에 의한 긴급 즉시 매도 실행"
            })
            save_json(LOGS_FILE, logs)
            sold_count += 1
            
    return jsonify({"status": "success", "sold_count": sold_count})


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
