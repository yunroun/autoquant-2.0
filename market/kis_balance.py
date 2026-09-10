"""
kis_balance.py
한국투자증권 KIS Open API - 실전 주식 잔고 및 예수금 조회 모듈

엔드포인트: GET /uapi/domestic-stock/v1/trading/inquire-balance
tr_id: TTTC8434R (실전투자 주식 잔고 조회)
"""

import os
import sys
import requests

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from market.kis_auth import get_access_token


def _get_headers(access_token: str) -> dict:
    """KIS API 공통 요청 헤더를 생성합니다."""
    return {
        "Content-Type": "application/json",
        "authorization": f"Bearer {access_token}",
        "appkey": config.KIS_APP_KEY,
        "appsecret": config.KIS_APP_SECRET,
        "tr_id": "TTTC8434R",   # 실전투자 주식 잔고 조회
        "custtype": "P",         # 개인
    }


def _get_params() -> dict:
    """KIS 잔고 조회 Query Parameters를 생성합니다."""
    return {
        "CANO": config.KIS_CANO,
        "ACNT_PRDT_CD": config.KIS_ACNT_PRDT_CD,
        "AFHR_FLPR_YN": "N",      # 시간외단일가여부
        "OFL_YN": "",             # 오프라인여부
        "INQR_DVSN": "02",        # 조회구분 (02: 종목별)
        "UNPR_DVSN": "01",        # 단가구분
        "FUND_STTL_ICLD_YN": "N", # 펀드결제분포함여부
        "FNCG_AMT_AUTO_RDPT_YN": "N",  # 융자금액자동상환여부
        "PRCS_DVSN": "00",        # 처리구분 (00: 전일매매포함)
        "CTX_AREA_FK100": "",     # 연속조회검색조건
        "CTX_AREA_NK100": "",     # 연속조회키
    }


def _format_number(value: str | float, unit: str = "원") -> str:
    """숫자를 보기 좋게 천 단위 콤마와 함께 포맷합니다."""
    try:
        num = float(value)
        if unit == "원":
            return f"{num:,.0f}원"
        elif unit == "%":
            sign = "+" if num >= 0 else ""
            return f"{sign}{num:.2f}%"
        elif unit == "주":
            return f"{num:,.0f}주"
        return f"{num:,.2f}"
    except (ValueError, TypeError):
        return str(value)


def _print_separator(char: str = "─", width: int = 70):
    print(char * width)


def get_balance() -> dict | None:
    """
    실전 주식 잔고 및 예수금을 조회하여 파싱된 딕셔너리를 반환합니다.
    
    Returns:
        dict: {
            "cash": 출금가능금액,
            "total_eval": 총평가금액,
            "total_pnl": 총평가손익,
            "total_return_pct": 총수익률,
            "holdings": [보유종목 리스트]
        }
        None: 조회 실패 시
    """
    # 1. 토큰 획득
    access_token = get_access_token()
    if not access_token:
        print("[KIS Balance] 토큰 획득 실패로 잔고 조회를 중단합니다.")
        return None

    # 2. API 요청
    url = f"{config.KIS_URL}/uapi/domestic-stock/v1/trading/inquire-balance"
    try:
        print(f"[KIS Balance] 잔고 조회 요청 중...")
        res = requests.get(
            url,
            headers=_get_headers(access_token),
            params=_get_params(),
            timeout=10
        )
        res.raise_for_status()
        data = res.json()

    except requests.exceptions.ConnectionError:
        print("[KIS Balance] 연결 오류: KIS 서버에 접속할 수 없습니다.")
        return None
    except requests.exceptions.Timeout:
        print("[KIS Balance] 타임아웃: KIS 서버가 응답하지 않습니다.")
        return None
    except requests.exceptions.HTTPError as e:
        print(f"[KIS Balance] HTTP 오류: {e}")
        return None
    except Exception as e:
        print(f"[KIS Balance] 예상치 못한 오류: {e}")
        return None

    # 3. 응답 코드 확인
    rt_cd = data.get("rt_cd", "")
    msg_cd = data.get("msg_cd", "")
    msg1 = data.get("msg1", "알 수 없는 오류")

    if rt_cd != "0":
        print(f"\n❌ KIS API 오류 발생!")
        print(f"   응답코드(rt_cd): {rt_cd}")
        print(f"   메시지코드(msg_cd): {msg_cd}")
        print(f"   오류메시지(msg1): {msg1}")
        print(f"\n디버깅 힌트:")
        if "접근토큰" in msg1 or "토큰" in msg1:
            print("   → 캐시 파일(kis_token.json)을 삭제하고 다시 시도해보세요.")
        if "계좌" in msg1:
            print("   → .env의 KIS_CANO, KIS_ACNT_PRDT_CD 값을 확인해주세요.")
        return None

    # 4. 결과 파싱
    # output1: 보유종목 리스트
    holdings_raw = data.get("output1", [])
    # output2: 계좌 요약정보 (리스트 형태로 오는 경우 첫 번째 항목)
    summary_raw = data.get("output2", [{}])
    summary = summary_raw[0] if summary_raw else {}

    # 예수금 및 총 평가 금액 파싱
    cash = float(summary.get("dnca_tot_amt", 0))            # 예수금 총액
    withdrawable = float(summary.get("nxdy_excc_amt", 0))   # 익일 출금가능금액  
    total_eval = float(summary.get("tot_evlu_amt", 0))      # 총 평가금액
    total_cost = float(summary.get("pchs_amt_smtl_amt", 0)) # 매입금액 합계
    total_pnl = float(summary.get("evlu_pfls_smtl_amt", 0)) # 평가손익 합계
    total_return_pct = (total_pnl / total_cost * 100) if total_cost > 0 else 0.0

    # 보유종목 파싱
    holdings = []
    for item in holdings_raw:
        hldg_qty = float(item.get("hldg_qty", 0))
        if hldg_qty <= 0:
            continue  # 수량이 0인 항목 스킵

        holdings.append({
            "name": item.get("prdt_name", ""),           # 종목명
            "ticker": item.get("pdno", ""),               # 종목코드
            "qty": hldg_qty,                              # 보유수량
            "avg_price": float(item.get("pchs_avg_pric", 0)),  # 매입평균가
            "current_price": float(item.get("prpr", 0)),       # 현재가
            "pnl": float(item.get("evlu_pfls_amt", 0)),        # 평가손익
            "return_pct": float(item.get("evlu_erng_rt", 0)),  # 수익률(%)
            "eval_amount": float(item.get("evlu_amt", 0)),      # 평가금액
        })

    return {
        "cash": cash,
        "withdrawable": withdrawable,
        "total_eval": total_eval,
        "total_cost": total_cost,
        "total_pnl": total_pnl,
        "total_return_pct": total_return_pct,
        "holdings": holdings,
        "msg": msg1,
    }


def print_balance_report():
    """잔고를 조회하여 보기 좋게 콘솔에 출력합니다."""
    print()
    _print_separator("═")
    print("  📊 한국투자증권 KIS API - 실전 계좌 잔고 조회")
    _print_separator("═")

    result = get_balance()
    if not result:
        print("\n❌ 잔고 조회에 실패했습니다. 위의 오류 메시지를 확인해주세요.")
        return

    # ── 계좌 요약 ──
    print()
    _print_separator()
    print("  💰 계좌 요약")
    _print_separator()
    print(f"  예수금(총)         : {_format_number(result['cash'])}")
    print(f"  익일 출금가능금액  : {_format_number(result['withdrawable'])}")
    print(f"  매입금액 합계      : {_format_number(result['total_cost'])}")
    print(f"  총 평가금액        : {_format_number(result['total_eval'])}")
    
    pnl_icon = "📈" if result['total_pnl'] >= 0 else "📉"
    pnl_str = _format_number(result['total_pnl'])
    ret_str = _format_number(result['total_return_pct'], "%")
    print(f"  총 평가손익        : {pnl_icon} {pnl_str} ({ret_str})")

    # ── 보유종목 리스트 ──
    print()
    _print_separator()
    holdings = result["holdings"]
    if not holdings:
        print("  📭 현재 보유 중인 종목이 없습니다.")
    else:
        print(f"  📋 보유종목 ({len(holdings)}개)")
        _print_separator()
        print(f"  {'종목명':<14} {'코드':<8} {'보유':>5} {'평단가':>10} {'현재가':>10} {'평가손익':>12} {'수익률':>8}")
        _print_separator("─", 78)
        for h in holdings:
            pnl_sign = "+" if h["pnl"] >= 0 else ""
            ret_sign = "+" if h["return_pct"] >= 0 else ""
            print(
                f"  {h['name']:<14} "
                f"{h['ticker']:<8} "
                f"{h['qty']:>5,.0f}주 "
                f"{h['avg_price']:>10,.0f} "
                f"{h['current_price']:>10,.0f} "
                f"{pnl_sign}{h['pnl']:>10,.0f}원 "
                f"{ret_sign}{h['return_pct']:>6.2f}%"
            )

    _print_separator("═")
    print()


if __name__ == "__main__":
    print_balance_report()
