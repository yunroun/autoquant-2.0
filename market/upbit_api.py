import os
import jwt
import uuid
import hashlib
from urllib.parse import urlencode
import requests
import sys
import time
from decimal import Decimal, ROUND_DOWN

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config

def get_auth_headers(query=None):
    access_key = config.UPBIT_ACCESS_KEY
    secret_key = config.UPBIT_SECRET_KEY
    
    if not access_key or not secret_key:
        raise ValueError("Upbit API keys are not set in config.")

    payload = {
        'access_key': access_key,
        'nonce': str(uuid.uuid4()),
    }

    if query:
        query_string = urlencode(query).encode()
        m = hashlib.sha512()
        m.update(query_string)
        query_hash = m.hexdigest()
        payload['query_hash'] = query_hash
        payload['query_hash_alg'] = 'SHA512'

    jwt_token = jwt.encode(payload, secret_key, algorithm='HS256')
    authorization_token = 'Bearer {}'.format(jwt_token)
    return {'Authorization': authorization_token}

def get_balance(currency="KRW"):
    """
    특정 자산의 가용 잔고를 조회합니다.
    """
    if not config.UPBIT_ACCESS_KEY or not config.UPBIT_SECRET_KEY:
        return 0.0

    url = f"{config.UPBIT_API_URL}/accounts"
    try:
        headers = get_auth_headers()
        res = requests.get(url, headers=headers, timeout=5)
        if res.ok:
            accounts = res.json()
            for acc in accounts:
                if acc['currency'] == currency:
                    return float(acc['balance'])
            return 0.0
        else:
            print(f"[Upbit API Error] get_balance failed: {res.text}")
            return 0.0
    except Exception as e:
        print(f"[Upbit API Exception] {e}")
        return 0.0

def get_coin_balance(ticker):
    """
    매도 가능한 코인 수량(balance, 미체결 주문에 묶인 locked 제외)을 반환합니다.
    보유하지 않으면 0.0, 키 미설정·API 오류 등으로 확인할 수 없으면 None 을 반환합니다.
    (None 과 0.0 을 구분해야 '조회 실패'를 '잔고 없음'으로 오판해 DB 를 덮어쓰지 않습니다.)
    """
    if not config.UPBIT_ACCESS_KEY or not config.UPBIT_SECRET_KEY:
        return None
    currency = ticker.split("-", 1)[1] if ticker.startswith("KRW-") else ticker
    url = f"{config.UPBIT_API_URL}/accounts"
    try:
        headers = get_auth_headers()
        res = requests.get(url, headers=headers, timeout=5)
        if not res.ok:
            print(f"[Upbit API Error] get_coin_balance failed: {res.status_code} {res.text}")
            return None
        for acc in res.json():
            if acc.get('currency') == currency:
                return float(acc.get('balance', 0) or 0)
        return 0.0
    except Exception as e:
        print(f"[Upbit API Exception] get_coin_balance: {e}")
        return None


def format_volume(volume):
    """업비트 주문 수량 문자열(소수 8자리, 내림). float 의 '1e-05' 같은 지수 표기와 잔고 초과 반올림을 방지."""
    d = Decimal(str(volume)).quantize(Decimal("0.00000001"), rounding=ROUND_DOWN)
    return format(d, "f")


def get_total_krw_value():
    """
    업비트 계좌의 총 자산 평가액(KRW + 코인 현재가 환산)을 반환합니다.
    """
    if not config.UPBIT_ACCESS_KEY or not config.UPBIT_SECRET_KEY:
        return 0.0

    url = f"{config.UPBIT_API_URL}/accounts"
    try:
        headers = get_auth_headers()
        res = requests.get(url, headers=headers, timeout=5)

        if not res.ok:
            from infra.db_client import get_supabase
            get_supabase().table('bot_settings').update({'last_error': f'Upbit API Error: {res.status_code} {res.text}'}).eq('id', 1).execute()
            return 0.0
        accounts = res.json()
        
        total_krw = 0.0
        markets_to_fetch = []
        balances = {}
        
        for acc in accounts:
            if acc['currency'] == 'KRW':
                total_krw += float(acc['balance']) + float(acc['locked'])
            else:
                ticker = f"KRW-{acc['currency']}"
                markets_to_fetch.append(ticker)
                balances[ticker] = float(acc['balance']) + float(acc['locked'])
                
        if markets_to_fetch:
            # 코인 현재가 조회
            price_url = f"{config.UPBIT_API_URL}/ticker?markets={','.join(markets_to_fetch)}"
            price_res = requests.get(price_url, timeout=5)
            if price_res.ok:
                prices = price_res.json()
                for p in prices:
                    total_krw += balances[p['market']] * float(p['trade_price'])
                    
        return total_krw
    except Exception as e:
        print(f"[Upbit API Exception] get_total_krw_value: {e}")
        return 0.0

def _get_order_status(order_uuid):
    """
    주문 상태를 조회하여 체결 정보를 반환합니다.
    """
    url = f"{config.UPBIT_API_URL}/order"
    query = {'uuid': order_uuid}
    headers = get_auth_headers(query)
    try:
        res = requests.get(url, params=query, headers=headers, timeout=5)
        if res.ok:
            return res.json()
        return None
    except Exception:
        return None

def buy_market_order(ticker, price_krw):
    """
    시장가 매수 (price_krw: 주문할 원화 총액, 수수료 제외)
    반환값: (success, actual_avg_price, executed_volume, message)
    """
    if not config.LIVE_CRYPTO:
        return False, 0.0, 0.0, "가상 투자 모드입니다."

    if not ticker.startswith("KRW-"):
        ticker = f"KRW-{ticker}"

    url = f"{config.UPBIT_API_URL}/orders"
    query = {
        'market': ticker,
        'side': 'bid',
        'price': str(price_krw),
        'ord_type': 'price', # 시장가 매수
    }

    try:
        headers = get_auth_headers(query)
        res = requests.post(url, json=query, headers=headers, timeout=10)
        
        if res.ok:
            order_info = res.json()
            uuid_str = order_info.get('uuid')
            
            # 시장가 체결은 즉시 이뤄지지만, 체결 결과를 받기 위해 0.5초 대기
            time.sleep(0.5)
            final_order = _get_order_status(uuid_str)
            
            if final_order and len(final_order.get('trades', [])) > 0:
                # 평균 체결가 계산
                trades = final_order['trades']
                total_funds = sum(float(t['funds']) for t in trades)
                total_volume = sum(float(t['volume']) for t in trades)
                avg_price = total_funds / total_volume if total_volume > 0 else 0
                return True, avg_price, total_volume, "매수 성공"
            else:
                # 체결 상세를 못 가져왔을 경우 (매우 드묾)
                return True, 0.0, 0.0, "매수 접수 완료 (체결 대기/상세 확인 불가)"
        else:
            msg = f"[Upbit API Error] 매수 실패: {res.text}"
            print(msg)
            return False, 0.0, 0.0, msg
    except Exception as e:
        msg = f"[Upbit API Exception] 매수 중 예외 발생: {e}"
        print(msg)
        return False, 0.0, 0.0, msg

def sell_market_order(ticker, volume):
    """
    시장가 매도 (volume: 매도할 코인 수량)
    반환값: (success, actual_avg_price, message)
    """
    if not config.LIVE_CRYPTO:
        return False, 0.0, "가상 투자 모드입니다."

    if not ticker.startswith("KRW-"):
        ticker = f"KRW-{ticker}"

    url = f"{config.UPBIT_API_URL}/orders"
    volume_str = format_volume(volume)
    if Decimal(volume_str) <= 0:
        return False, 0.0, "매도 수량이 0 입니다."

    query = {
        'market': ticker,
        'side': 'ask',
        'volume': volume_str,
        'ord_type': 'market', # 시장가 매도
    }

    try:
        headers = get_auth_headers(query)
        res = requests.post(url, json=query, headers=headers, timeout=10)
        
        if res.ok:
            order_info = res.json()
            uuid_str = order_info.get('uuid')
            
            # 체결 결과 확인을 위해 대기
            time.sleep(0.5)
            final_order = _get_order_status(uuid_str)
            
            if final_order and len(final_order.get('trades', [])) > 0:
                trades = final_order['trades']
                total_funds = sum(float(t['funds']) for t in trades)
                total_volume = sum(float(t['volume']) for t in trades)
                avg_price = total_funds / total_volume if total_volume > 0 else 0
                return True, avg_price, "매도 성공"
            else:
                return True, 0.0, "매도 접수 완료 (상세 확인 불가)"
        else:
            msg = f"[Upbit API Error] 매도 실패: {res.text}"
            print(msg)
            return False, 0.0, msg
    except Exception as e:
        msg = f"[Upbit API Exception] 매도 중 예외 발생: {e}"
        print(msg)
        return False, 0.0, msg
