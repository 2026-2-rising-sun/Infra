#!/usr/bin/env python3
"""run.sh web 으로 띄운 화면 뒤의 API 를 Frontend dev 프록시를 거쳐 확인한다. 표준 라이브러리만 쓴다.

비로그인 홈·카테고리·상품 상세·기획전·선착순 쿠폰·예정 방송(catalog·쿠폰드롭은 모의 서버, 상품 이미지·방송은 실제 서비스),
user@local.test 의 알림(모의)·쿠폰 받기·장바구니 → 주문 직전(실제 commercecore, 담은 항목은 지운다)도 확인한다.

방송 소유자 검사도 한다: 데모 DB 에서 다른(합성) 판매자의 종료 방송을 골라, seller@local.test 의 상세·수정·시작·종료·상품 조회/연결/정렬/해제·
프로모션 조회/생성/열기/닫기·통계 접근이 없는 방송과 같은 404 이고 판매자 목록·통계 목록에 없는지 확인한다. 종료 방송과 닫힌 프로모션만
고르므로 소유자 검사가 없더라도 데이터는 바뀌지 않으며(409 또는 변화 없는 200), 검사 전후의 DB 행도 비교한다.

seller@local.test 로 로그인(Member LocalTestAccounts 의 로컬 전용 계정)한 뒤 CommerceCore 판매자 상품, Live 판매자 방송 상품,
판매자 통계 API, 상품·썸네일 이미지를 호출하고 상태·시간을 출력한다. 하나라도 실패하면 종료 코드 1.
  python3 web_check.py [http://127.0.0.1:5183]
"""
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from check import guard, q  # noqa: E402  데모 postgres 컨테이너 안 psql
from generate import LOCAL_SELLER_ID  # noqa: E402

BASE = (sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:5183').rstrip('/')
if urlsplit(BASE).hostname not in ('127.0.0.1', 'localhost', '::1'):
    sys.exit('오류: 로컬 개발 서버(127.0.0.1·localhost)에서만 실행한다.')
LOCAL_LOGIN = 'seller'   # LocalTestAccounts: <login>@local.test, 비밀번호 = login
FAILED = []


def send(path, token=None, body=None, method=None, extra=None):
    headers = {'Content-Type': 'application/json'} if body is not None else {}
    headers.update(extra or {})
    if token:
        headers['Authorization'] = 'Bearer ' + token
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode() if body is not None else None, headers=headers,
                                 method=method)
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    return status, raw, (time.monotonic() - started) * 1000


def expect(label, ok, detail=''):
    print(f'{"OK " if ok else "ERR"} {label}  {detail}')
    if not ok:
        FAILED.append(label)


def request(label, path, token=None, body=None, binary=False):
    status, raw, elapsed = send(path, token, body)
    data = None
    if not binary:
        try:
            data = json.loads(raw)
        except ValueError:
            pass
    ok = status == 200 and (binary and len(raw) > 0 or isinstance(data, dict) and data.get('success') is True)
    print(f'{"OK " if ok else "ERR"} {status} {elapsed:7.0f}ms {label}  {path}')
    if not ok:
        FAILED.append(label)
        if not binary:
            print(f'      {raw[:400].decode(errors="replace")}')
        return None
    return raw if binary else data['data']


def all_pages(path, token, key):
    """페이지 응답을 끝까지 읽어 (ID 집합, 응답 원문) 을 돌려준다. 실패하면 None."""
    ids, texts, page = set(), [], 0
    while True:
        status, raw, _ = send(f'{path}?page={page}&size=100', token)
        if status != 200:
            expect(f'목록 조회 {path}', False, f'{status} {raw[:200].decode(errors="replace")}')
            return None
        data = json.loads(raw)['data']
        texts.append(raw.decode())
        items = data.get('content', data.get('items'))
        ids |= {item[key] for item in items}
        total = data.get('totalPages', data.get('page', {}).get('totalPages') if isinstance(data.get('page'), dict) else None)
        page += 1
        if page >= (total or 0) or not items:
            return ids, ''.join(texts)


def call(label, path, token=None, body=None, method=None, expect_status=(200,)):
    """상태 코드와 봉투를 확인하고 data 를 돌려준다(본문 없는 응답은 True). 실패하면 None."""
    status, raw, elapsed = send(path, token, body, method)
    data = None
    if raw:
        try:
            parsed = json.loads(raw)
            data = parsed.get('data', parsed) if isinstance(parsed, dict) and 'success' in parsed else parsed
        except ValueError:
            data = raw
    ok = status in expect_status
    print(f'{"OK " if ok else "ERR"} {status} {elapsed:7.0f}ms {label}  {method or ("POST" if body is not None else "GET")} {path}')
    if not ok:
        FAILED.append(label)
        print(f'      {raw[:300].decode(errors="replace")}')
        return None
    return True if data is None else data


def check_storefront():
    """비로그인 홈·카테고리·상품·기획전·쿠폰드롭·예정 방송."""
    print('\n## 비로그인 화면')
    home = call('홈 상품 목록(랭킹순)', '/api/catalog/v1/products?size=12')
    if not home:
        return None
    expect('상품 12개, 실제 상품 이미지 경로', len(home['items']) == 12
           and all(p['mainImageUrl'].startswith('/api/commercecore/v1/product-images/') for p in home['items']))
    category = call('카테고리·세부 분류', '/api/catalog/v1/products?category=FOOD&subcategory=fresh&sort=PRICE_ASC&size=20')
    if category:
        prices = [p['price'] for p in category['items']]
        expect('식품 > 신선식품, 낮은 가격순', bool(prices) and prices == sorted(prices)
               and all(p['category'] == 'FOOD' and p['subcategory'] == 'fresh' for p in category['items']), f'{len(prices)}개')
    page2 = call('커서 다음 페이지', f'/api/catalog/v1/products?size=12&cursor={home["nextCursor"]}')
    if page2:
        expect('다음 페이지가 겹치지 않음', not {p['productId'] for p in page2['items']} & {p['productId'] for p in home['items']})
    found = call('검색', '/api/catalog/v1/products?q=%EB%8B%88%ED%8A%B8&status=ON_SALE')
    if found:
        expect('검색 결과에 검색어', bool(found['items']) and all('니트' in p['name'] for p in found['items']))
    call('잘못된 분류 = 400', '/api/catalog/v1/products?category=NOPE', expect_status=(400,))
    product = next((p for p in home['items'] if p['purchasable'] and p['available'] > 2), home['items'][0])
    pid = product['productId']
    detail = call('상품 상세', f'/api/catalog/v1/products/{pid}')
    if detail:
        real = q('commercecore', f'SELECT p.name, s.price, s.available FROM product p JOIN sku s ON s.product_id = p.id WHERE p.id = {pid}')[0]
        expect('상세의 이름·가격이 Core DB 와 같음', detail['name'] == real[0] and detail['price'] == int(real[1]), f'#{pid}')
        request('상품 이미지(실제 commercecore)', detail['mainImageUrl'], binary=True)
    check = call('purchase-check', f'/api/catalog/v1/products/{pid}/purchase-check?quantity=2')
    if check:
        expect('purchase-check 가 주문 가능', check['orderable'] and check['unitPrice'] == product['price'])
    call('상품 쿠폰', f'/api/catalog/v1/products/{pid}/coupons')
    call('없는 상품 = 404', '/api/catalog/v1/products/999999999', expect_status=(404,))
    exhibitions = call('기획전 목록', '/api/catalog/v1/exhibitions')
    if exhibitions is not None:
        expect('기획전이 있고 대표 상품이 비지 않음', len(exhibitions) >= 3 and all(e['previewProducts'] for e in exhibitions),
               f'{len(exhibitions)}개')
        detail = call('기획전 상세', f'/api/catalog/v1/exhibitions/{exhibitions[0]["id"]}')
        if detail:
            expect('기획전 묶음에 실제 상품', bool(detail['sections']) and all(s['products'] for s in detail['sections']))
    drops = call('선착순 쿠폰(모의)', '/api/commercecore/v1/coupon-drops/today')
    if drops is not None:
        expect('선착순 쿠폰 3종', len(drops) == 3)
    call('진행 중 방송 목록', '/api/live/v1/broadcasts?status=LIVE&size=5')
    upcoming = call('예정 방송 목록', '/api/live/v1/broadcasts?status=PREPARING&size=50')
    if upcoming:
        items = upcoming['content']
        now = time.time()
        times = [dt.datetime.fromisoformat(b['scheduledAt'].replace('Z', '+00:00')).timestamp() for b in items]
        soon = [t for t in times if now - 3600 <= t <= now + 8 * 86400]
        expect('앞으로 7일 예정 방송 14개(썸네일 포함)', len(soon) >= 14 and all(b['thumbnailUrl'] for b in items), f'{len(soon)}개')
        first = items[0]
        call('예정 방송 상세', f'/api/live/v1/broadcasts/{first["id"]}')
        linked = call('예정 방송 소개 상품', f'/api/live/v1/broadcasts/{first["id"]}/products')
        if linked is not None:
            expect('소개 상품이 있음', bool(linked), f'{len(linked)}개')
        request('예정 방송 썸네일', first['thumbnailUrl'], binary=True)
    return pid, upcoming


def check_member(product_id, upcoming):
    """user@local.test: 알림(모의)·쿠폰 받기·장바구니 → 주문 직전."""
    print('\n## 로그인 회원(user@local.test)')
    tokens = call('회원 로그인', '/api/member/v1/auth/login', body={'email': 'user@local.test', 'password': 'user'})
    if not tokens:
        return
    token = tokens['accessToken']
    call('알림 비로그인 = 401', '/api/notification/v1/notifications/unread-count', expect_status=(401,))
    call('안 읽은 알림 수', '/api/notification/v1/notifications/unread-count', token)
    call('알림 목록', '/api/notification/v1/notifications?size=20', token)
    call('재입고 알림 상태', f'/api/notification/v1/restock-alerts/{product_id}', token)
    call('방송 알림 목록', '/api/notification/v1/broadcast-alerts?size=20', token)
    if upcoming and upcoming['content']:
        bid = upcoming['content'][0]['id']
        call('방송 알림 신청', '/api/notification/v1/broadcast-alerts', token, {'broadcastId': bid}, expect_status=(201,))
        state = call('방송 알림 상태', f'/api/notification/v1/broadcast-alerts/{bid}', token)
        if state:
            expect('신청 상태 반영', state['subscribed'] is True)
        call('방송 알림 해제', f'/api/notification/v1/broadcast-alerts/{bid}', token, method='DELETE', expect_status=(204,))
    call('쿠폰 오픈 알림 상태', '/api/notification/v1/coupon-drop-alerts', token)
    drops = call('선착순 쿠폰', '/api/commercecore/v1/coupon-drops/today') or []
    now = time.time()
    open_drop = next((d for d in drops if d['remaining'] > 0
                      and dt.datetime.fromisoformat(d['opensAt'].replace('Z', '+00:00')).timestamp() <= now), None)
    if open_drop:
        path = f'/api/commercecore/v1/coupons/{open_drop["couponId"]}/claims'
        call('선착순 쿠폰 받기(모의)', path, token, method='POST', expect_status=(201, 200))
        call('다시 받기 = 같은 결과', path, token, method='POST')
    call('실제 쿠폰 받기는 commercecore 로(없는 ID = 404)', '/api/commercecore/v1/coupons/00000000-0000-0000-0000-000000000000/claims',
         token, method='POST', expect_status=(404,))
    for label, path in (('받을 수 있는 쿠폰', '/api/commercecore/v1/coupons?page=0&size=20'), ('내 쿠폰', '/api/commercecore/v1/me/coupons?page=0&size=20'),
                        ('주문 내역', '/api/commercecore/v1/orders?page=0&size=10'), ('진행 중 주문서', '/api/commercecore/v1/order-sheets/active'),
                        ('진행 중 결제 묶음', '/api/commercecore/v1/payment-groups/active')):
        call(label, path, token, expect_status=(200, 204))

    cart = call('장바구니', '/api/commercecore/v1/cart/items', token)
    if cart is None:
        return
    cart = [] if cart is True else cart
    in_cart = {g['productId'] for g in cart}
    target = product_id
    if target in in_cart:   # 회원이 직접 담아 둔 상품은 건드리지 않는다
        others = call('장바구니에 없는 상품 찾기', '/api/catalog/v1/products?status=ON_SALE&size=50')
        target = next(p['productId'] for p in others['items'] if p['productId'] not in in_cart and p['available'] > 2)
    added = call('장바구니 담기', '/api/commercecore/v1/cart/items', token, {'productId': target, 'quantity': 1}, expect_status=(200, 201))
    if not added:
        return
    item_id = int(added['id'])
    try:
        cart = call('담은 장바구니', '/api/commercecore/v1/cart/items', token) or []
        item = next((i for g in cart for i in g['items'] if int(i['id']) == item_id), None)
        expect('담은 항목이 보임', item is not None)
        if item:
            quote = call('주문서 확인(주문 직전)', '/api/commercecore/v1/cart/checkout', token,
                         {'items': [{'itemId': item_id, 'version': item['version']}]})
            if quote:
                expect('결제 예정 금액', quote['payableAmount'] > 0, f'{quote["payableAmount"]:,}원')
        call('바로 구매 확인', f'/api/commercecore/v1/orders/checkout?productId={target}&quantity=1', token)
    finally:
        call('담은 항목 삭제', f'/api/commercecore/v1/cart/items/{item_id}', token, method='DELETE', expect_status=(200, 204))


def snapshot(broadcast):
    """대상 방송의 행·편성·프로모션. 검사 앞뒤가 같아야 한다."""
    return q('live', f"""SELECT 'broadcast', title || '|' || status || '|' || version || '|' || COALESCE(ended_at::text, '')
          FROM broadcast WHERE id = {broadcast}
        UNION ALL SELECT 'product', id || '|' || product_id || '|' || position FROM broadcast_product WHERE broadcast_id = {broadcast}
        UNION ALL SELECT 'promotion', id || '|' || status || '|' || version FROM broadcast_promotion WHERE broadcast_id = {broadcast}
        ORDER BY 1, 2""")


def check_ownership(token):
    """seller@local.test 는 다른 판매자의 방송을 보거나 바꿀 수 없다."""
    guard()
    found = q('live', f"""SELECT b.id, b.version, p.id FROM broadcast b JOIN broadcast_promotion p ON p.broadcast_id = b.id
        WHERE b.seller_id IS NOT NULL AND b.seller_id <> '{LOCAL_SELLER_ID}' AND b.status = 'ENDED' AND p.status = 'CLOSED'
        ORDER BY b.started_at DESC LIMIT 1""")
    if not found:
        expect('다른 판매자의 종료 방송 고르기', False, '데모 DB 에 대상이 없다')
        return
    other, version, promotion = (int(v) for v in found[0])
    own = int(q('commercecore', f"SELECT id FROM product WHERE seller_id = '{LOCAL_SELLER_ID}' ORDER BY id LIMIT 1")[0][0])
    links = [int(r[0]) for r in q('live', f'SELECT id FROM broadcast_product WHERE broadcast_id = {other} ORDER BY position')]
    link = links[0]
    before = snapshot(other)
    base = f'/api/live/v1/seller/broadcasts/{other}'
    print(f'\n## 다른 판매자의 방송 #{other} (404 여야 한다)')
    cases = [
        ('방송 상세', 'GET', base, None),
        ('방송 수정', 'PATCH', f'{base}?version={version}', {'title': '[합성] 소유자 검사'}),
        ('방송 시작', 'POST', f'{base}/start?expectedVersion={version}', None),
        ('방송 종료', 'POST', f'{base}/end', None),
        ('연결 상품 조회', 'GET', f'{base}/products', None),
        ('상품 연결', 'POST', f'{base}/products', {'productId': own, 'expectedVersion': version}),
        ('상품 정렬', 'PUT', f'{base}/products/order', {'linkIds': links[::-1], 'expectedVersion': version}),
        ('상품 해제', 'DELETE', f'{base}/products/{link}?expectedVersion={version}', None),
        ('프로모션 조회', 'GET', f'{base}/promotions', None),
        # 쿠폰 유형은 CommerceCore 쿠폰 확인이 먼저라 소유자 검사와 무관한 404 가 날 수 있어 다른 유형을 쓴다.
        ('프로모션 생성', 'POST', f'{base}/promotions',
         {'type': 'OWNER_CHECK', 'title': '[합성] 소유자 검사', 'attributes': {}, 'durationSeconds': 60}),
        ('프로모션 열기', 'POST', f'{base}/promotions/{promotion}/open', None),
        ('프로모션 닫기', 'POST', f'{base}/promotions/{promotion}/close', None),
        ('통계 상세', 'GET', f'/api/live/v1/seller/analytics/broadcasts/{other}', None),
        ('인사이트(broadcastId)', 'GET', f'/api/live/v1/seller/analytics/insights?broadcastId={other}', None),
    ]
    for label, method, path, body in cases:
        extra = {'Idempotency-Key': f'syn-owner-check-{other}'} if label == '프로모션 생성' else None
        status, raw, _ = send(path, token, body, method, extra)
        expect(f'남의 방송 {label} = 404', status == 404, f'{method} {status}' + ('' if status == 404 else ' ' +
                                                                                 raw[:200].decode(errors='replace')))

    expect('남의 방송 데이터 변화 없음', snapshot(other) == before)

    listed = all_pages('/api/live/v1/seller/broadcasts', token, 'id')
    if listed:
        ids, text = listed
        expected = {int(r[0]) for r in q('live', f"SELECT id FROM broadcast WHERE seller_id = '{LOCAL_SELLER_ID}' OR seller_id IS NULL")}
        expect('판매자 목록 = 본인 방송 + 소유자 없는 방송', ids == expected and other not in ids,
               f'응답 {len(ids)}, 기대 {len(expected)}, 남의 방송 포함 {other in ids}')
        expect('판매자 목록에 seller_id 를 노출하지 않음', 'sellerId' not in text and 'seller_id' not in text)
    analytics = all_pages('/api/live/v1/seller/analytics/broadcasts', token, 'broadcastId')
    if analytics:
        ids, text = analytics
        expected = {int(r[0]) for r in q('live', f"""SELECT id FROM broadcast WHERE seller_id = '{LOCAL_SELLER_ID}'
                                                     AND started_at IS NOT NULL""")}
        expect('통계 목록 = 시작한 본인 방송', ids == expected and other not in ids,
               f'응답 {len(ids)}, 기대 {len(expected)}, 남의 방송 포함 {other in ids}')
        expect('통계 목록에 seller_id 를 노출하지 않음', 'sellerId' not in text and 'seller_id' not in text)
    status, raw, _ = send(f'/api/live/v1/broadcasts/{other}')
    expect('공개 방송 상세는 그대로이고 seller_id 를 노출하지 않음',
           status == 200 and b'sellerId' not in raw and b'seller_id' not in raw, f'{status}')


def main():
    tokens = request('로그인', '/api/member/v1/auth/login', body={'email': f'{LOCAL_LOGIN}@local.test', 'password': LOCAL_LOGIN})
    if tokens is None:
        return 1
    token = tokens['accessToken']
    products = request('Core 판매자 상품', '/api/commercecore/v1/seller/products?page=0&size=100', token)
    if products:
        print(f'      상품 {products.get("totalElements")}개, 첫 상품 {products["items"][0]["name"]}')
        request('상품 이미지', products['items'][0]['mainImageUrl'], binary=True)
    broadcasts = request('통계 · 방송 목록', '/api/live/v1/seller/analytics/broadcasts?page=0&size=10', token)
    if broadcasts and broadcasts.get('latest'):
        latest = broadcasts['latest']
        bid = latest['broadcastId']
        m = latest['metrics']
        print(f'      방송 {broadcasts["totalElements"]}개, 최근 #{bid}: 시청수 {m["enterCount"]:,}, 시청자 {m["viewerCount"]:,}, '
              f'거래액 {m["attributedAmount"]:,}, 상품 총 거래액 {m["productAmount"]:,}, 직전 {"있음" if broadcasts.get("previous") else "없음"}')
        if broadcasts['items'] and broadcasts['items'][0].get('thumbnailId'):
            request('방송 썸네일', f'/api/live/v1/broadcast-thumbnails/{broadcasts["items"][0]["thumbnailId"]}', binary=True)
        detail = request('통계 · 방송 상세', f'/api/live/v1/seller/analytics/broadcasts/{bid}', token)
        if detail:
            print(f'      상품 {len(detail["products"])}개, 유지 곡선 {len(detail["retention"])}점')
        request('Live 판매자 방송 상품', f'/api/live/v1/seller/broadcasts/{bid}/products', token)
    elif broadcasts is not None:
        FAILED.append('종료 방송 없음')
    insights = request('통계 · 인사이트(기본 30일)', '/api/live/v1/seller/analytics/insights', token)
    if insights:
        print('      구매 단계 ' + ' → '.join(f'{f["stage"]} {f["viewers"]:,}' for f in insights['funnel']))
    for query in ('groupBy=PRODUCT', 'groupBy=WEEKDAY&viewer=MEMBER', 'groupBy=HOUR&from=2026-08-01&to=2026-11-28'):
        request(f'통계 · 인사이트({query})', f'/api/live/v1/seller/analytics/insights?{query}', token)
    check_ownership(token)
    storefront = check_storefront()
    if storefront:
        check_member(*storefront)
    print(f'\n실패 {len(FAILED)}' + (f': {", ".join(FAILED)}' if FAILED else ''))
    return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
