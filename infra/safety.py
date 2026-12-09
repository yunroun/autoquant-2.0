"""
실거래 안전장치 (Emergency Halt)

거래소 주문은 성공했는데 DB 기록이 실패하면, 봇은 다음 사이클에 같은 주문을 반복하거나
(분할 익절 중복 매도) 거래소에 남은 물량을 추적하지 못하게 된다(방치 코인).
이런 상태 불일치가 감지되면 emergency_halt() 를 호출한다.

  1. 텔레그램 긴급 경보 발송
  2. bot_settings.global_pause = True (DB 경유: 대시보드/스케줄러에 즉시 반영)
  3. 로컬 정지 파일(.trading_halt) 기록 - DB 자체가 장애일 때도 같은 서버의 스케줄러가 신규 매수를 멈추도록
  4. 해당 trade_id 를 프로세스 메모리에 격리 - 같은 건에 대한 추가 실주문 차단

해제는 사람이 직접 한다: 업비트 잔고와 DB 를 대조·정리한 뒤 .trading_halt 파일을 지우고
대시보드에서 global_pause 를 해제한다. (자동 해제하지 않음)
"""
import os
import sys
from datetime import datetime, timezone

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

HALT_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".trading_halt")

# 상태 불일치가 발생한 거래 ID (이 프로세스 안에서는 더 이상 실주문을 내지 않음)
_quarantined_trade_ids = set()


def is_halted():
    """로컬 정지 파일이 있으면 True. (신규 매수 차단 판단용)"""
    return os.path.exists(HALT_FILE)


def is_quarantined(trade_id):
    return trade_id is not None and str(trade_id) in _quarantined_trade_ids


def emergency_halt(reason, trade_id=None, bot_type="crypto"):
    """상태 불일치 감지 시 즉시 매매를 정지시킨다. 각 단계는 서로 독립적으로 시도한다."""
    if trade_id is not None:
        _quarantined_trade_ids.add(str(trade_id))

    stamp = datetime.now(timezone.utc).isoformat()
    print(f"[EMERGENCY HALT] {reason} (trade_id={trade_id})")

    # 1) 로컬 정지 파일 (DB 장애와 무관하게 동작)
    try:
        with open(HALT_FILE, "a", encoding="utf-8") as f:
            f.write(f"{stamp}\ttrade_id={trade_id}\t{reason}\n")
    except Exception as e:
        print(f"[EMERGENCY HALT] 정지 파일 기록 실패: {e}")

    # 2) DB global_pause
    paused = False
    try:
        from infra import db_client
        paused = db_client.set_global_pause(True, reason=f"[EMERGENCY HALT] {reason}")
    except Exception as e:
        print(f"[EMERGENCY HALT] global_pause 전환 실패: {e}")

    # 3) 텔레그램 경보
    try:
        from infra import telegram_ui
        msg = (
            "🚨🚨 <b>[긴급 매매 정지]</b> 🚨🚨\n\n"
            f"사유: {reason}\n"
            f"거래 ID: {trade_id}\n"
            f"global_pause 전환: {'성공' if paused else '실패 (로컬 정지 파일로 매수 차단 중)'}\n\n"
            "⚠️ 거래소 주문과 DB 기록이 어긋났을 수 있습니다.\n"
            "업비트 잔고와 대시보드를 대조·정리한 뒤, 서버의 .trading_halt 파일을 삭제하고 "
            "대시보드에서 일시정지를 해제해 주세요."
        )
        telegram_ui.send_telegram_message(msg, bot_type=bot_type)
    except Exception as e:
        print(f"[EMERGENCY HALT] 텔레그램 경보 실패: {e}")

    return paused
