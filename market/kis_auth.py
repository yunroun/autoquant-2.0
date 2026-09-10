"""
kis_auth.py
한국투자증권 KIS Open API - 접근 토큰 발급 및 캐싱 모듈

토큰은 24시간 유효하며, 만료 전이라면 로컬 캐시(token.json)에서 재사용합니다.
API 호출 횟수 제한을 방지하기 위한 필수 모듈입니다.
"""

import os
import sys
import json
import requests
from datetime import datetime, timezone, timedelta

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config

# 토큰 캐시 파일 경로 (market 디렉토리 내부)
TOKEN_CACHE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kis_token.json")


def _load_cached_token() -> dict | None:
    """
    로컬에 캐싱된 토큰을 불러옵니다.
    파일이 없거나, 만료되었거나, 파싱 오류 시 None을 반환합니다.
    """
    if not os.path.exists(TOKEN_CACHE_PATH):
        return None
    try:
        with open(TOKEN_CACHE_PATH, "r", encoding="utf-8") as f:
            cached = json.load(f)

        expires_at_str = cached.get("expires_at", "")
        if not expires_at_str:
            return None

        # 만료 시각과 현재 시각을 비교 (5분 여유 두기)
        expires_at = datetime.fromisoformat(expires_at_str)
        if datetime.now(timezone.utc) < expires_at - timedelta(minutes=5):
            print(f"[KIS Auth] 캐싱된 유효 토큰을 재사용합니다. (만료: {expires_at.strftime('%Y-%m-%d %H:%M:%S UTC')})")
            return cached
        else:
            print("[KIS Auth] 캐싱된 토큰이 만료되어 새로 발급합니다.")
            return None
    except Exception as e:
        print(f"[KIS Auth] 캐시 로드 실패, 새로 발급합니다. ({e})")
        return None


def _save_token_cache(access_token: str, expires_in: int):
    """발급받은 토큰과 만료 시각을 로컬 파일에 저장합니다."""
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
    cache_data = {
        "access_token": access_token,
        "expires_at": expires_at.isoformat(),
        "issued_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        with open(TOKEN_CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump(cache_data, f, ensure_ascii=False, indent=2)
        print(f"[KIS Auth] 토큰 캐시 저장 완료. (만료: {expires_at.strftime('%Y-%m-%d %H:%M:%S UTC')})")
    except Exception as e:
        print(f"[KIS Auth] 캐시 저장 실패 (무시됨): {e}")


def get_access_token() -> str | None:
    """
    KIS API 접근 토큰을 반환합니다.
    - 유효한 캐시가 있으면 캐시에서 반환합니다.
    - 캐시가 없거나 만료되면 새로 발급 후 캐시에 저장합니다.
    
    Returns:
        str: access_token (성공 시)
        None: 발급 실패 시
    """
    # 1. 유효한 캐시 토큰 확인
    cached = _load_cached_token()
    if cached:
        return cached["access_token"]

    # 2. API Key 유효성 확인
    if not config.KIS_APP_KEY or not config.KIS_APP_SECRET:
        print("[KIS Auth] 오류: .env 파일에 KIS_APP_KEY, KIS_APP_SECRET이 설정되어 있지 않습니다.")
        return None

    # 3. 새 토큰 발급 요청
    url = f"{config.KIS_URL}/oauth2/tokenP"
    headers = {
        "Content-Type": "application/json",
        "charset": "UTF-8"
    }
    payload = {
        "grant_type": "client_credentials",
        "appkey": config.KIS_APP_KEY,
        "appsecret": config.KIS_APP_SECRET,
    }

    try:
        print(f"[KIS Auth] 새 토큰 발급 요청 중... ({url})")
        res = requests.post(url, headers=headers, json=payload, timeout=10)
        res.raise_for_status()
        data = res.json()

        access_token = data.get("access_token")
        expires_in = data.get("expires_in", 86400)  # 기본 24시간

        if not access_token:
            print(f"[KIS Auth] 토큰 발급 실패: 응답에 access_token이 없습니다. 응답 내용: {data}")
            return None

        print(f"[KIS Auth] 토큰 발급 성공! (유효시간: {expires_in // 3600}시간)")
        _save_token_cache(access_token, expires_in)
        return access_token

    except requests.exceptions.ConnectionError:
        print("[KIS Auth] 연결 오류: KIS 서버에 접속할 수 없습니다. URL 및 네트워크 상태를 확인해주세요.")
        return None
    except requests.exceptions.Timeout:
        print("[KIS Auth] 타임아웃: KIS 서버가 응답하지 않습니다.")
        return None
    except requests.exceptions.HTTPError as e:
        print(f"[KIS Auth] HTTP 오류: {e} | 응답: {res.text[:500]}")
        return None
    except Exception as e:
        print(f"[KIS Auth] 예상치 못한 오류: {e}")
        return None


if __name__ == "__main__":
    print("=" * 50)
    print("  KIS 접근 토큰 발급 테스트")
    print("=" * 50)
    token = get_access_token()
    if token:
        print(f"\n✅ 토큰 앞 20자: {token[:20]}...")
    else:
        print("\n❌ 토큰 발급 실패")
