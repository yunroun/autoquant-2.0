"""
테스트 공통 부트스트랩 (각 테스트 모듈 최상단에서 import).

- .env 를 절대 읽지 않도록 dotenv 를 무조건 스텁으로 교체하고, 봇이 읽는 환경변수를 비운다.
- supabase 클라이언트를 스텁으로 교체해 어떤 테스트도 실제 DB 에 접속하지 못하게 한다.
- Gemini/torch 를 쓰는 AI·학습 모듈은 스텁으로 교체한다 (주문·집계 로직 검증과 무관).
- 그 밖에 설치되지 않은 서드파티 모듈만 최소 스텁으로 채운다.
"""
import os
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# 1) .env 차단 + 실거래 관련 환경변수 제거
_dotenv = types.ModuleType("dotenv")
_dotenv.load_dotenv = lambda *a, **k: False
sys.modules["dotenv"] = _dotenv
for _k in ("LIVE_CRYPTO", "LIVE_STOCK", "UPBIT_ACCESS_KEY", "UPBIT_SECRET_KEY", "SUPABASE_URL", "SUPABASE_KEY",
           "KIS_APP_KEY", "KIS_APP_SECRET", "KIS_CANO", "GEMINI_API_KEY",
           "TELEGRAM_STOCK_BOT_TOKEN", "TELEGRAM_CRYPTO_BOT_TOKEN", "STOCK_TELEGRAM_CHAT_ID", "CRYPTO_TELEGRAM_CHAT_ID"):
    os.environ.pop(_k, None)

# 2) supabase 접속 차단
_supabase = types.ModuleType("supabase")


def _no_client(*a, **k):
    raise RuntimeError("tests must not connect to Supabase")


_supabase.create_client = _no_client
_supabase.Client = object
sys.modules["supabase"] = _supabase

# 3) LLM / 학습 모듈 스텁
_ai_pkg = sys.modules.get("ai") or types.ModuleType("ai")
_ai_pkg.__path__ = [os.path.join(ROOT, "ai")]
sys.modules["ai"] = _ai_pkg
_ai_engine = types.ModuleType("ai.ai_engine")
_ai_engine.get_ai_score = lambda *a, **k: (0, "stub", 0.0)
_ai_engine.call_gemini_with_retry = lambda *a, **k: ""
sys.modules["ai.ai_engine"] = _ai_engine
_ai_translator = types.ModuleType("ai.ai_translator")
_ai_translator.translate_to_beginner = lambda **k: "stub"
sys.modules["ai.ai_translator"] = _ai_translator
_ai_pkg.ai_engine = _ai_engine          # mock.patch("ai.ai_engine.x") 가 부모 속성으로 찾을 수 있도록
_ai_pkg.ai_translator = _ai_translator
_self_learning = types.ModuleType("backtesting.self_learning")
_self_learning.run_self_learning = lambda: None
sys.modules["backtesting.self_learning"] = _self_learning

# 4) 미설치 서드파티만 최소 스텁 (설치돼 있으면 실제 모듈 사용, 네트워크 호출은 각 테스트에서 패치)
for _name in ("yfinance", "pytz", "jwt", "schedule", "requests", "pandas"):
    try:
        __import__(_name)
    except ImportError:
        sys.modules[_name] = types.ModuleType(_name)

import config  # noqa: E402  (스텁 적용 후 import)
from infra import safety  # noqa: E402

# 5) 긴급 정지 파일은 임시 폴더로 (프로젝트 루트 .trading_halt 를 만들지 않음)
TEST_TMP = tempfile.mkdtemp(prefix="autoquant_tests_")
safety.HALT_FILE = os.path.join(TEST_TMP, ".trading_halt")


def reset_safety():
    safety._quarantined_trade_ids.clear()
    if os.path.exists(safety.HALT_FILE):
        os.remove(safety.HALT_FILE)


class FakeResult:
    def __init__(self, data):
        self.data = data


class FakeQuery:
    """supabase 쿼리 빌더 흉내: 모든 체이닝 메서드를 기록하고 execute() 에서 지정된 data 를 돌려준다."""

    def __init__(self, client, table):
        self.client = client
        self.table = table
        self.calls = []

    def __getattr__(self, name):
        def method(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            return self
        return method

    def execute(self):
        self.client.executed.append((self.table, self.calls))
        if self.client.fail_tables and self.table in self.client.fail_tables:
            raise RuntimeError(f"fake failure on {self.table}")
        return FakeResult(self.client.data.get(self.table, []))


class FakeSupabase:
    def __init__(self, data=None, fail_tables=None):
        self.data = data or {}
        self.fail_tables = set(fail_tables or [])
        self.executed = []

    def table(self, name):
        return FakeQuery(self, name)

    def payloads(self, table, method):
        out = []
        for t, calls in self.executed:
            if t == table:
                out += [args[0] for (m, args, _k) in calls if m == method]
        return out
