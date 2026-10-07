import time
import os
import sys

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from infra.telegram_ui import send_telegram_message

HEARTBEAT_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".monitor_heartbeat")
HEARTBEAT_TIMEOUT = 240  # 다운 판정 임계값(초). 연속 2회 감지 시 경보

# KIS 자산 메모리 캐시 (API 호출 제한 방어용)
_kis_capital_cache = 0.0
_kis_last_sync = 0
KIS_SYNC_INTERVAL = 600  # 10분마다 KIS 잔고 조회 (API 호출 제한 방어)


def _fetch_kis_total_krw() -> float:
    """
    한국투자증권 실전 계좌의 총 자산(예수금 + 주식 평가금액)을 조회합니다.
    kis_auth.py의 파일 캐싱 토큰을 활용하므로 토큰 재발급 남용 없습니다.
    KIS_APP_KEY가 설정되지 않으면 0을 반환합니다.
    """
    try:
        import config
        if not config.KIS_APP_KEY or not config.KIS_APP_SECRET:
            return 0.0

        from market.kis_auth import get_access_token
        import requests

        access_token = get_access_token()
        if not access_token:
            print("[Health] KIS 토큰 획득 실패 - KIS 자산 0으로 처리")
            return 0.0

        url = f"{config.KIS_URL}/uapi/domestic-stock/v1/trading/inquire-balance"
        headers = {
            "Content-Type": "application/json",
            "authorization": f"Bearer {access_token}",
            "appkey": config.KIS_APP_KEY,
            "appsecret": config.KIS_APP_SECRET,
            "tr_id": "TTTC8434R",
            "custtype": "P",
        }
        params = {
            "CANO": config.KIS_CANO,
            "ACNT_PRDT_CD": config.KIS_ACNT_PRDT_CD,
            "AFHR_FLPR_YN": "N",
            "OFL_YN": "",
            "INQR_DVSN": "02",
            "UNPR_DVSN": "01",
            "FUND_STTL_ICLD_YN": "N",
            "FNCG_AMT_AUTO_RDPT_YN": "N",
            "PRCS_DVSN": "00",
            "CTX_AREA_FK100": "",
            "CTX_AREA_NK100": "",
        }

        res = requests.get(url, headers=headers, params=params, timeout=10)
        data = res.json()

        if data.get("rt_cd") != "0":
            print(f"[Health] KIS 잔고 조회 오류: {data.get('msg1', '알 수 없는 오류')}")
            return 0.0

        # output2: 계좌 요약 (tot_evlu_amt = 예수금 + 주식 평가금액 합계)
        summary_list = data.get("output2", [{}])
        summary = summary_list[0] if summary_list else {}
        total_eval = float(summary.get("tot_evlu_amt", 0))
        return total_eval

    except Exception as e:
        print(f"[Health] KIS 자산 조회 예외: {e}")
        return 0.0


def check_health():
    print("====================================")
    print("AutoQuant 2.0 헬스체커 실행")
    print("====================================")

    last_alert_time = 0
    last_reported_capital = None
    last_capital_sync = 0
    consecutive_stale = 0   # 연속 하트비트 지연 감지 횟수
    is_down = False         # 다운 경보를 발송한 상태인지 (복구 알림용)

    global _kis_capital_cache, _kis_last_sync

    while True:
        try:
            now = time.time()

            # ── 봇 생존 감시 ─────────────────────────────────────────────
            if os.path.exists(HEARTBEAT_FILE):
                with open(HEARTBEAT_FILE, "r") as f:
                    content = f.read().strip()
                    if content:
                        last_heartbeat = float(content)

                        # 4분(240초) 이상 지연이 연속 2회 감지되면 다운으로 간주
                        if now - last_heartbeat > HEARTBEAT_TIMEOUT:
                            consecutive_stale += 1
                        else:
                            if is_down:
                                rec = "✅ **[복구 완료] bot_monitor 정상 응답 재개** ✅\n\n감시 봇의 하트비트가 다시 갱신되고 있습니다. 손절/익절 감시가 정상 동작 중입니다."
                                send_telegram_message(rec, bot_type="crypto")
                                send_telegram_message(rec, bot_type="stock")
                                print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 감시 봇 복구 알림 발송!")
                                is_down = False
                            consecutive_stale = 0

                        if consecutive_stale >= 2:
                            # 알람 도배 방지 (1시간에 1번만 발송)
                            if now - last_alert_time > 3600:
                                msg = "🚨 **[긴급] bot_monitor 다운 감지!** 🚨\n\n"
                                msg += "감시 봇(bot_monitor)의 응답이 4분 이상 없습니다.\n"
                                msg += "서버에 접속하여 PM2 상태(`pm2 logs bot-monitor`)를 즉시 확인하세요.\n"
                                msg += "이 상태에서는 손절/익절이 작동하지 않습니다!"
                                send_telegram_message(msg, bot_type="crypto")
                                send_telegram_message(msg, bot_type="stock")
                                print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 감시 봇 다운 경고 발송!")
                                last_alert_time = now
                                is_down = True

            # ── 업비트 자산 조회 (매 루프, 10초 주기) ────────────────────
            try:
                import market.upbit_api as upbit_api
                from infra.db_client import update_live_capital_breakdown

                upbit_cap = upbit_api.get_total_krw_value()

                # ── KIS 자산 조회 (10분 주기, 토큰 캐싱 활용) ─────────────
                # 호출 횟수 제한 방어: 10분에 1번만 KIS API를 실제로 호출하고,
                # 그 사이에는 메모리 캐시 값(_kis_capital_cache)을 재사용합니다.
                if now - _kis_last_sync >= KIS_SYNC_INTERVAL:
                    _kis_capital_cache = _fetch_kis_total_krw()
                    _kis_last_sync = now
                    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] KIS 자산 동기화: {_kis_capital_cache:,.0f}원")

                total_cap = upbit_cap + _kis_capital_cache

                if total_cap > 0:
                    capital_changed = (last_reported_capital is None) or (abs(total_cap - last_reported_capital) >= 1.0)
                    periodic_sync_due = (now - last_capital_sync >= 300)

                    if capital_changed or periodic_sync_due:
                        update_live_capital_breakdown(
                            total=total_cap,
                            upbit=upbit_cap,
                            kis=_kis_capital_cache,
                        )
                        last_reported_capital = total_cap
                        last_capital_sync = now
                        print(
                            f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 통합 자산 동기화 완료: "
                            f"업비트 {upbit_cap:,.0f}원 + KIS {_kis_capital_cache:,.0f}원 "
                            f"= 합계 {total_cap:,.0f}원"
                        )

            except Exception as e:
                print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 자산 업데이트 실패: {e}")

        except Exception as e:
            print(f"Health checker error: {e}")

        # 10초마다 검사
        time.sleep(10)


if __name__ == "__main__":
    check_health()
