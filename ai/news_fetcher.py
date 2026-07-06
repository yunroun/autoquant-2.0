import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
import json

def get_latest_news(ticker, market_type, limit=3):
    """
    구글 뉴스 RSS를 통해 특정 종목의 최신 뉴스 헤드라인을 가져옵니다.
    """
    try:
        if market_type == "코인":
            query = f"{ticker} 코인 OR {ticker} crypto"
            url = f"https://news.google.com/rss/search?q={urllib.parse.quote(query)}&hl=ko&gl=KR&ceid=KR:ko"
        elif market_type == "주식":
            query = f"{ticker} 주식 OR {ticker} 실적"
            url = f"https://news.google.com/rss/search?q={urllib.parse.quote(query)}&hl=ko&gl=KR&ceid=KR:ko"
        else:
            query = f"{ticker}"
            url = f"https://news.google.com/rss/search?q={urllib.parse.quote(query)}&hl=ko&gl=KR&ceid=KR:ko"
            
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        html = urllib.request.urlopen(req, timeout=5).read()
        root = ET.fromstring(html)
        
        items = root.findall('.//item')[:limit]
        headlines = [item.find('title').text for item in items if item.find('title') is not None]
        
        if not headlines:
            return ["최근 관련 뉴스가 없습니다."]
        return headlines
        
    except Exception as e:
        print(f"[News Fetch Error] {e}")
        return ["뉴스 데이터를 가져오는 데 실패했습니다."]

def get_crypto_fear_greed_index():
    """
    코인 시장 전체의 공포/탐욕 지수를 가져옵니다. (0~100)
    """
    try:
        url = 'https://api.alternative.me/fng/?limit=1'
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        html = urllib.request.urlopen(req, timeout=5).read()
        data = json.loads(html)
        
        fng_data = data['data'][0]
        value = fng_data['value']
        classification = fng_data['value_classification']
        
        return f"현재 코인 시장 분위기: {value}점 ({classification})"
    except Exception as e:
        print(f"[F&G Index Error] {e}")
        return "시장 지수 파악 불가"

if __name__ == "__main__":
    # 테스트 코드
    print("=== Crypto News Test ===")
    print(get_latest_news("비트코인", "코인"))
    print(get_crypto_fear_greed_index())
    
    print("\n=== Stock News Test ===")
    print(get_latest_news("삼성전자", "주식"))
