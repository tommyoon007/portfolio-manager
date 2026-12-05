"""종목별 최근 종가(prices.json) 생성 스크립트.

- 공개 시세만 담습니다. 보유 수량·평단가·현금·거래내역 같은 개인정보는 절대 넣지 않습니다.
- 티커 목록은 sec_tickers.json(대시보드에서 동기화되는 공개 목록)을 그대로 사용합니다.
- 가격 원천은 Yahoo Finance chart API(키 불필요)이며, 실패한 티커는 결측으로 두고 계속 진행합니다.
- GitHub Actions(.github/workflows/update-prices.yml)가 화~토 07:35(KST)에 실행해 커밋합니다.
"""

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import requests

ROOT = Path(__file__).resolve().parent
TICKERS_FILE = ROOT / 'sec_tickers.json'
OUT = ROOT / 'prices.json'

YAHOO_CHART = 'https://query1.finance.yahoo.com/v8/finance/chart'
YAHOO_UA = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/124.0 Safari/537.36'
)
HEADERS = {
    'User-Agent': YAHOO_UA,
    'Accept': 'application/json',
}
KST = timezone(timedelta(hours=9))
# 종가가 이보다 오래되면 '최근 종가'로 쓰지 않습니다(휴장·거래정지 감지).
MAX_STALE_DAYS = 10


def load_tickers():
    if not TICKERS_FILE.exists():
        raise SystemExit(f'ERROR: {TICKERS_FILE.name} 파일이 없습니다.')
    data = json.loads(TICKERS_FILE.read_text(encoding='utf-8'))
    if isinstance(data, dict):
        data = data.get('tickers') or []
    tickers = []
    for value in data:
        symbol = str(value or '').strip().upper()
        if symbol and symbol not in tickers:
            tickers.append(symbol)
    if not tickers:
        raise SystemExit('ERROR: sec_tickers.json 에서 티커를 찾지 못했습니다.')
    return tickers


def yahoo_symbol(ticker):
    """Yahoo 표기: 클래스주 BRK.B → BRK-B."""
    return str(ticker or '').strip().upper().replace('.', '-')


def fetch_last_close(ticker, timeout=(5, 15)):
    symbol = yahoo_symbol(ticker)
    url = f'{YAHOO_CHART}/{quote(symbol)}?range=1mo&interval=1d'
    last_error = None
    for attempt in range(3):
        try:
            response = requests.get(url, headers=HEADERS, timeout=timeout)
            if response.status_code == 429:
                raise RuntimeError('Yahoo HTTP 429 (요청 제한)')
            if response.status_code != 200:
                raise RuntimeError(f'Yahoo HTTP {response.status_code}')
            payload = response.json()
            chart = payload.get('chart') or {}
            if chart.get('error'):
                raise RuntimeError(f"Yahoo error: {chart.get('error')}")
            results = chart.get('result') or []
            if not results:
                raise RuntimeError('Yahoo 응답에 결과가 없습니다.')
            result = results[0]
            timestamps = result.get('timestamp') or []
            quote_block = ((result.get('indicators') or {}).get('quote') or [{}])[0]
            closes = quote_block.get('close') or []
            meta = result.get('meta') or {}
            currency = meta.get('currency') or 'USD'
            best = None
            for index, value in enumerate(closes):
                if value is None:
                    continue
                try:
                    price = float(value)
                except (TypeError, ValueError):
                    continue
                if price <= 0:
                    continue
                stamp = timestamps[index] if index < len(timestamps) else None
                if stamp is None:
                    continue
                best = (price, stamp)
            if best is None:
                raise RuntimeError('유효한 종가가 없습니다.')
            price, stamp = best
            as_of = datetime.fromtimestamp(int(stamp), tz=timezone.utc)
            return {
                'price': round(price, 4),
                'as_of': as_of.astimezone(KST).strftime('%Y-%m-%d'),
                'currency': currency,
            }
        except Exception as exc:  # noqa: BLE001 - 티커별 실패는 기록만 하고 계속합니다.
            last_error = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(str(last_error) if last_error else '알 수 없는 오류')


def main():
    tickers = load_tickers()
    data = {}
    errors = {}
    for ticker in tickers:
        try:
            row = fetch_last_close(ticker)
        except Exception as exc:  # noqa: BLE001
            errors[ticker] = str(exc)
            print(f'WARNING {ticker}: {exc}', flush=True)
            continue
        as_of = datetime.strptime(row['as_of'], '%Y-%m-%d').replace(tzinfo=KST)
        age_days = (datetime.now(tz=KST) - as_of).days
        if age_days > MAX_STALE_DAYS:
            errors[ticker] = f"종가가 오래되었습니다({row['as_of']})"
            print(f'WARNING {ticker}: 종가가 오래되었습니다({row["as_of"]})', flush=True)
            continue
        data[ticker] = row
        print(f'OK {ticker}: {row["price"]} ({row["as_of"]})', flush=True)
        time.sleep(0.4)

    if not data:
        raise SystemExit('ERROR: 종가를 하나도 받지 못했습니다. prices.json 을 덮어쓰지 않습니다.')

    # 이전 파일에 있던 종가 중 이번에 실패한 티커는 유지합니다(빈 값으로 지우지 않음).
    previous = {}
    if OUT.exists():
        try:
            prev_doc = json.loads(OUT.read_text(encoding='utf-8'))
            previous = prev_doc.get('data') or {}
        except Exception:  # noqa: BLE001
            previous = {}
    for ticker, row in previous.items():
        if ticker not in data and ticker not in errors:
            data[ticker] = row

    now = datetime.now(tz=KST)
    doc = {
        'updated_at': now.strftime('%Y-%m-%dT%H:%M:%S%z'),
        'updated_at_kst': now.strftime('%Y-%m-%d %H:%M KST'),
        'source': 'Yahoo Finance chart API (daily close)',
        'note': '공개 종가만 담습니다. 보유 수량·평단가·현금 등 개인정보는 포함하지 않습니다.',
        'count': len(data),
        'data': dict(sorted(data.items())),
        'errors': dict(sorted(errors.items())),
    }
    OUT.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'prices.json 저장 완료: {len(data)}/{len(tickers)} 종목, 실패 {len(errors)}개')

    if len(data) < max(1, len(tickers) // 3):
        print('WARNING: 성공한 종목이 너무 적습니다. 결과를 그대로 두되 워크플로에서 확인이 필요합니다.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
