import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from market.crypto_market import get_crypto_candidates
from ai.ai_translator import translate_to_beginner
from infra.telegram_ui import send_telegram_message, format_buy_recommendation, format_additional_buy_notification
from infra import db_client


def run_crypto_bot():
    from market.crypto_market import get_btc_trend_multiplier
    btc_multiplier = get_btc_trend_multiplier()
    
    # [고정 비율 포지션 사이징] 총 자산 대비 3%씩 투자
    portfolio_value = db_client.get_portfolio_value()
    if getattr(config, 'LIVE_CRYPTO', False):
        import market.upbit_api as upbit_api
        live_portfolio = upbit_api.get_total_krw_value()
        if live_portfolio > 0:
            portfolio_value = live_portfolio
            print(f"[Crypto] 실전 투자 모드: 업비트 실제 총 자산({live_portfolio:,.0f}원) 연동 완료!")
    
    base_position = portfolio_value * config.POSITION_SIZE_PCT
    print(f"[Portfolio] 현재 기준 총 자산: {portfolio_value:,.0f}원 → 1회 최대 매수금(3%): {base_position:,.0f}원")
    
    if btc_multiplier < 0.5:
        print(f"[Crypto Regime] BTC 강력 하락장/경계선 감지 (배율 {btc_multiplier:.2f}, EMA20 +{getattr(config, 'BTC_REGIME_BUFFER', 0.015)*100:.1f}% 미달). 모든 신규 매수를 전면 차단합니다.")
        return
    elif btc_multiplier < 1.0:
        print(f"[Crypto Regime] 비트코인 역배열 하락장 감지! 리스크 관리를 위해 투자 비중을 {int(btc_multiplier*100)}%로 축소합니다.")
    else:
        print(f"[Crypto Regime] 비트코인 정배열 상승장. 기본 비중(100%)으로 투자를 진행합니다.")

    candidates = get_crypto_candidates()

    if not candidates:
        print("[Crypto] 추천할 만한 상승 코인이 없습니다.")
        return

    candidates.sort(key=lambda x: x["score"], reverse=True)
    from ai.ai_engine import get_ai_score

    # [손절 후 재진입 금지] 최근 7일 내 손절된 종목 목록 로드
    cooldown_tickers = db_client.get_cooldown_tickers()
    recent_sold_tickers = db_client.get_recent_sold_tickers()
    if cooldown_tickers:
        print(f"[Cooldown] 재진입 금지 종목: {cooldown_tickers}")

    # ---------------------------
    # 다중 매수 로직 (최대 10개 슬롯 제한)
    # ---------------------------
    ai_eval_count = 0

    # [일일 신규 코인 진입 상한] 동일 UTC 날짜에 신규 진입한 종목 수를 제한 (물타기는 포함하지 않음)
    max_new_per_day = getattr(config, 'MAX_NEW_CRYPTO_PER_DAY', 2)
    new_entries_today = db_client.count_new_crypto_entries_today()
    print(f"[Crypto] 오늘(UTC) 신규 진입: {new_entries_today}/{max_new_per_day}개")
    for best in candidates:
        active_trades = db_client.get_active_trades()
        crypto_trades = [t for t in active_trades if t.get("market") == "CRYPTO"]
        max_crypto_positions = getattr(config, 'MAX_CRYPTO_POSITIONS', 3)
        if len(crypto_trades) >= max_crypto_positions:
            print(f"[Crypto] 최대 코인 보유 가능 종목 수({max_crypto_positions}개)에 도달하여 추가 매수를 중단합니다.")
            break
            
        if best["score"] < 10:
            print(f"[Crypto] {best['name']} 기술적 점수 미달({best['score']}점). 이후 종목 탐색 종료.")
            break

        ticker_id_check = best["name"].split("(")[-1].replace(")", "").strip() if "(" in best["name"] else best["name"]

        # [7일 급등 종목 진입 차단 필터 (FOMO 방지)]
        gain_7d_pct = best.get("gain_7d_pct", 0.0)
        entry_block_limit = getattr(config, 'ENTRY_BLOCK_7D_GAIN_PCT', 0.25)
        if gain_7d_pct > entry_block_limit:
            print(f"[진입 차단] {ticker_id_check} 최근 7일 상승률 {gain_7d_pct*100:.1f}%로 과열 기준({entry_block_limit*100:.0f}%) 초과")
            continue

        # [동일 종목 재진입 쿨다운 (추세 끝물 재진입 방지)]
        if ticker_id_check in recent_sold_tickers:
            elapsed_hours = recent_sold_tickers[ticker_id_check]
            cooldown_limit = getattr(config, 'RE_ENTRY_COOLDOWN_HOURS', 24)
            print(f"[재진입 차단] {ticker_id_check} 최근 매매 종료 후 쿨다운 진행 중 ({elapsed_hours:.1f}h / {cooldown_limit}h)")
            continue

        # [손절 후 7일 쿨다운] 최근 손절된 종목은 재진입 차단
        if ticker_id_check in cooldown_tickers:
            print(f"[Cooldown] {best['name']} 재진입 금지 기간({config.COOLDOWN_DAYS}일) 중. 스킵합니다.")
            continue

        # [일일 신규 진입 상한 체크] 이미 보유 중인 종목(물타기 후보)은 상한 대상이 아니다
        held_crypto_tickers = {t["ticker"] for t in crypto_trades}
        if ticker_id_check not in held_crypto_tickers and new_entries_today >= max_new_per_day:
            print(f"[Crypto] 일일 신규 진입 상한({max_new_per_day}개) 도달. 오늘(UTC) 추가 신규 매수를 중단합니다.")
            break
            
        print(f"\n[Crypto] 1차 기술적 분석 합격: {best['name']} (점수: {best['score']}점). AI 분석을 시작합니다...")
        
        if ai_eval_count >= 3:
            print(f"[Crypto] 안전망 발동: AI 면접 제한(TOP 3)에 도달하여 {best['name']} 이후 종목의 탐색을 조기 종료합니다.")
            break
            
        ai_eval_count += 1
        # AI 엔진에 raw 지표 통째로 전달
        ai_score, ai_reason, ai_ratio = get_ai_score(best, "코인", "CRYPTO")
        
        print(f" -> AI 점수: {ai_score}점 / 사유: {ai_reason} / 권장비중: {int(ai_ratio*100)}%")
        best['score'] += ai_score
        best['internal_reason'] += f" | [AI 딥러닝 판단] {ai_reason} (+{ai_score}점, 권장비중 {int(ai_ratio*100)}%)"

        if best["score"] < 14 or ai_ratio <= 0.0 or ai_score < 4:
            print(f"[Crypto] 최종 점수 미달({best['score']}점) 또는 AI 투자 거절. {best['name']} 패스합니다.")
            continue

        atr = best.get("atr", best["price"] * 0.05)  
        
        # [AI 가치 기반 포지션 사이징] 
        # 매수 기준금(자산의 10%) × 비트코인 추세 배율 × AI 권장 비중(0.0~1.0)
        # 단 언더사이징 방지 하한(자산의 5% 또는 50만 원) 보장
        investment_amount = db_client.calc_position_krw(portfolio_value, ai_ratio, btc_multiplier)

        # [총 투자 비중 상한] 현재 투자금 + 이번 매수금이 총자산의 MAX_TOTAL_EXPOSURE_PCT 를 넘으면 매수 보류
        invested_krw = db_client.get_invested_krw(active_trades)
        max_total_krw = portfolio_value * getattr(config, 'MAX_TOTAL_EXPOSURE_PCT', 0.70)
        if invested_krw + investment_amount > max_total_krw:
            print(f"[Crypto] 총 투자 비중 상한 도달 (투자 {invested_krw:,.0f}원 + 신규 {investment_amount:,.0f}원 > 한도 {max_total_krw:,.0f}원). 매수를 보류합니다.")
            continue
        quantity = investment_amount / best["price"]

        ticker_id = best["name"].split("(")[-1].replace(")", "").strip() if "(" in best["name"] else best["name"]

        # ---------------------------
        # 중복 매수(물타기) 로직 검사
        # ---------------------------
        existing_trade = next((t for t in active_trades if t["ticker"] == ticker_id and t["market"] == "CRYPTO"), None)

        if existing_trade:
            old_qty = float(existing_trade.get("quantity", 0))
            old_inv = float(existing_trade.get("investment_amount", 0))
            old_avg_price = float(existing_trade.get("buy_price", 0))
            
            # [무한 매수 방지] 현재가가 평단가 대비 최소 3% 하락한 상태가 아니면 매수 보류 (단타 무한 매수 방지)
            if best["price"] > old_avg_price * 0.97:
                print(f"[Crypto] {best['name']} 이미 보유 중. 물타기 조건(-3% 하락)을 만족하지 않아 매수를 보류합니다.")
                continue
                
            # [최대 투자 한도 방어 (블랙홀 방지)]
            max_buys = getattr(config, 'MAX_ADDITIONAL_BUYS', 3)
            max_exposure = config.INVEST_AMOUNT_KRW * (max_buys + 1.05)
            if old_inv + investment_amount > max_exposure:
                print(f"[Crypto] {best['name']} 최대 물타기 허용 한도 도달! 더 이상 물을 타지 않고 존버(Hold) 모드에 돌입합니다.")
                continue
        
        # ---------------------------
        # [실전 매수 처리]
        # ---------------------------
        import market.crypto_market as crypto_market
        current_price = crypto_market.get_current_crypto_price(ticker_id)
        if current_price and current_price > best["price"] * 1.015:
            print(f"[Crypto] AI 대기 중 {best['name']} 가격 1.5% 이상 급등(Slippage). 뇌동매매를 방지하기 위해 추격 매수를 취소합니다.")
            continue
            
        if config.LIVE_CRYPTO:
            import market.upbit_api as upbit_api
            success, actual_price, executed_vol, msg = upbit_api.buy_market_order(ticker_id, investment_amount)
            if not success:
                print(f"[Crypto] 실전 매수 실패로 DB 업데이트 건너뜀: {msg}")
                continue
            
            if actual_price > 0 and executed_vol > 0:
                best["price"] = actual_price
                investment_amount = actual_price * executed_vol
                quantity = executed_vol

        if existing_trade:
            # 이미 보유 중인 경우 -> 추가 매수(물타기) 계산
            new_qty = old_qty + quantity
            new_inv = old_inv + investment_amount
            new_avg_price = new_inv / new_qty
            
            # 새로운 평단가 기준으로 목표가/손절가 재계산
            target_price = new_avg_price + (atr * config.ATR_TAKE_PROFIT_MULT)
            stop_loss_atr = new_avg_price - (atr * config.ATR_STOP_LOSS_MULT)
            stop_loss_cap = new_avg_price * (1 - config.MAX_LOSS_PCT)
            stop_loss = max(stop_loss_atr, stop_loss_cap)  # 둘 중 더 타이트한 쪽 채택
            if stop_loss >= new_avg_price:
                stop_loss = stop_loss_cap
            
            # 기존 거래의 데이터
            old_target = float(existing_trade.get("target_price", 0))
            old_stop_loss = float(existing_trade.get("stop_loss", 0))
            
            db_client.update_trade_add_position(
                trade_id=existing_trade["id"],
                new_quantity=new_qty,
                new_investment=new_inv,
                new_buy_price=new_avg_price,
                new_target=target_price,
                new_stop_loss=stop_loss
            )
            
            format_price = f"{new_avg_price:,.0f}"
            format_target = f"{target_price:,.0f}"

            beginner_reason = translate_to_beginner(
                symbol=best["name"],
                current_price=format_price,
                target_price=format_target,
                reason_data=best["internal_reason"],
                market_type="코인",
            )
            combined_reason = f"🧐 전문가 의견:\n{ai_reason}\n\n🐣 초보자 요약:\n{beginner_reason}"

            msg = format_additional_buy_notification(
                market_type="코인",
                symbol=best["name"],
                current_price=best["price"],
                old_avg_price=old_avg_price,
                new_avg_price=new_avg_price,
                old_target=old_target,
                new_target=target_price,
                old_stop_loss=old_stop_loss,
                new_stop_loss=stop_loss,
                old_investment=old_inv,
                added_investment=investment_amount,
                total_quantity=new_qty,
                ai_comment=combined_reason,
                currency="원"
            )
        else:
            # 신규 매수
            new_avg_price = best["price"]
            target_price = best["price"] + (atr * config.ATR_TAKE_PROFIT_MULT)
            stop_loss_atr = best["price"] - (atr * config.ATR_STOP_LOSS_MULT)
            stop_loss_cap = best["price"] * (1 - config.MAX_LOSS_PCT)
            stop_loss = max(stop_loss_atr, stop_loss_cap)  # 둘 중 더 타이트한 쪽 채택
            if stop_loss >= best["price"]:
                stop_loss = stop_loss_cap
            
            db_client.insert_trade(
                market="CRYPTO",
                ticker=ticker_id,
                name=best["name"],
                buy_price=best["price"],
                target_price=target_price,
                stop_loss=stop_loss,
                investment_amount=investment_amount,
                quantity=quantity,
            )
            new_entries_today += 1
            
            format_price = f"{new_avg_price:,.0f}"
            format_target = f"{target_price:,.0f}"

            beginner_reason = translate_to_beginner(
                symbol=best["name"],
                current_price=format_price,
                target_price=format_target,
                reason_data=best["internal_reason"],
                market_type="코인",
            )
            combined_reason = f"🧐 전문가 의견:\n{ai_reason}\n\n🐣 초보자 요약:\n{beginner_reason}"

            msg = format_buy_recommendation(
                market_type="코인",
                symbol=best["name"],
                current_price=new_avg_price,
                target_price=target_price,
                stop_loss=stop_loss,
                ai_comment=combined_reason,
                investment_amount=investment_amount,
                quantity=quantity,
                currency="원",
            )

        send_telegram_message(msg, bot_type="crypto")
        print(f"[Crypto] {best['name']} 매수 처리 완료.")


if __name__ == "__main__":
    run_crypto_bot()
