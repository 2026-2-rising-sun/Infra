#!/usr/bin/env python3
"""로컬 통합 환경에 샘플 판매자 10곳의 상품·쿠폰·결제 완료 주문을 넣는다.

공개 API(Member 로그인, Catalog 판매자 등록, Core 쿠폰·주문)만 쓰며 DB 에 직접 쓰지 않는다.
상품 표는 같은 폴더의 products.md 다. 서버 목록을 이름으로 대조해 없는 것만 만들고, 멱등 키는 uuid5(고정 namespace, 이름)이라
다시 실행해도 상품·쿠폰·주문이 늘지 않는다. 표준 라이브러리만 쓴다.

    python3 local/sample/seed.py            # 주소를 바꾸려면 MEMBER_URL, CATALOG_URL, CORE_URL
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

MEMBER = os.environ.get('MEMBER_URL', 'http://localhost:8081')
CATALOG = os.environ.get('CATALOG_URL', 'http://localhost:8082')
CORE = os.environ.get('CORE_URL', 'http://localhost:8083')
NAMESPACE = uuid.UUID('5f0c2b8e-1d3a-4c55-9b7e-2a6d4f1e8c01')  # 바꾸면 모든 멱등 키가 바뀌어 중복이 생긴다
TABLE = Path(__file__).with_name('products.md')
# 판매자 로그인 = 브랜드 순서(Backend LocalTestAccounts). 비밀번호는 로그인 앞부분과 같다.
SELLERS = ['소담결', '블러썸노트', '그린팜키친', '로스트앤리프', '모노하우스', '단정한하루', '볼트원', '아틀리에 누아', '몽글키즈', '오브제 스튜디오']
LOGINS = {brand: 'seller' if i == 0 else f'seller{i + 1}' for i, brand in enumerate(SELLERS)}
# 지금 활성인 쿠폰. (판매자, 쿠폰 이름, 정액 할인, 대상 상품 이름들)
COUPONS = [
    ('소담결', '소담결 스킨케어 1,000원 쿠폰', 1000, ['비타민C 브라이트닝 세럼', '시카 수분 크림']),
    ('로스트앤리프', '로스트앤리프 원두 2,000원 쿠폰', 2000, ['싱글오리진 원두 200g']),
    ('모노하우스', '모노하우스 타월 3,000원 쿠폰', 3000, ['호텔식 코튼 타월 3매']),
    ('볼트원', '볼트원 이어버드 5,000원 쿠폰', 5000, ['무선 이어버드 ANC']),
]
# 결제 완료 주문. (라벨, [(판매자, 상품 이름, 옵션 이름, 수량)]). 판매자가 둘 이상인 주문도 넣어 배송비 묶음을 확인한다.
ORDERS = [
    ('skincare', [('소담결', '시카 수분 크림', '50ml', 1), ('소담결', '비타민C 브라이트닝 세럼', '30ml', 1)]),
    ('food', [('로스트앤리프', '싱글오리진 원두 200g', '홀빈', 2), ('그린팜키친', '오트 그래놀라 400g', '오리지널', 1)]),
    ('earbuds', [('볼트원', '무선 이어버드 ANC', '화이트', 1)]),
    ('daily', [('아틀리에 누아', '릴렉스핏 코튼 티셔츠', 'M', 2), ('몽글키즈', '원목 컬러 블록 50pcs', '50pcs', 1), ('오브제 스튜디오', '6공 데일리 다이어리', '크림', 1)]),
    ('home', [('모노하우스', '스페클 세라믹 머그', '2개 세트', 1), ('모노하우스', '소이 왁스 캔들 200g', '시나몬', 1), ('단정한하루', '원목 핸들 도마', '소', 1)]),
    ('gift', [('블러썸노트', '시그니처 오 드 퍼퓸 50ml', '50ml', 1), ('블러썸노트', '벨벳 립스틱 3종 세트', '코랄 핑크', 1)]),
]
COLORS = {'화이트', '그레이', '블랙', '아이보리', '베이지', '차콜', '카멜', '브라운', '오크', '브라스', '옐로우', '블루', '크림'}
SIZE = re.compile(r'^(XS|S|M|L|XL|소|대|\d{2,3}|\d+(ml|g|kg|cm|pcs|P|입|권))$', re.I)


def key(*parts):
    return str(uuid.uuid5(NAMESPACE, ':'.join(parts)))


def call(method, url, token=None, body=None, headers=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(url, data=data, method=method)
    if body is not None:
        req.add_header('Content-Type', 'application/json')
    if token:
        req.add_header('Authorization', f'Bearer {token}')
    for name, value in (headers or {}).items():
        req.add_header(name, value)
    try:
        with urllib.request.urlopen(req, timeout=60) as res:
            text = res.read().decode()
            return res.status, (json.loads(text) if text else None)
    except urllib.error.HTTPError as e:
        text = e.read().decode()
        try:
            return e.code, json.loads(text)
        except ValueError:
            return e.code, text


def ok(status, payload, what):
    if status >= 300:
        sys.exit(f'{what} 실패 {status}: {payload}')
    return payload['data'] if isinstance(payload, dict) and 'data' in payload else payload


def login(email):
    password = email.split('@')[0]
    return ok(*call('POST', f'{MEMBER}/v1/auth/login', body={'email': email, 'password': password}), f'로그인 {email}')['accessToken']


def parse_table():
    products = []
    for line in TABLE.read_text().splitlines():
        cells = [c.strip() for c in line.strip().strip('|').split(' | ')]
        if len(cells) != 9 or not cells[0].isdigit():
            continue
        _, brand, name, category, options, originals, today, image, _source = cells
        opts = [re.fullmatch(r'(.+): ([\d,]+)원 / 재고 (\d+)', o).groups() for o in options.split('<br>')]
        opts = [(n, int(p.replace(',', '')), int(s)) for n, p, s in opts]
        orig = {}
        if originals != '-':
            for o in originals.split('<br>'):
                n, p = re.fullmatch(r'(.+): ([\d,]+)원', o).groups()
                orig[n] = int(p.replace(',', ''))
        products.append({'no': int(cells[0]), 'brand': brand, 'name': name, 'category': category, 'options': opts, 'orig': orig,
                         'today': today == 'O', 'image': re.search(r'\((https?://[^)]+)\)', image).group(1)})
    texts = {}
    section = TABLE.read_text().split('\n## 상품 설명\n')[1]
    for n, title, body in re.findall(r'^### (\d+)\. ([^\n]*)\n(.*?)(?=^##|\Z)', section, re.S | re.M):
        n, text = int(n), '\n'.join(l for l in body.splitlines() if l.strip())
        if n in texts or not text or len(text) > 2000:  # Catalog 계약: description 1~2000자
            sys.exit(f'상품 설명 {n}번: 번호가 중복됐거나 본문이 비었거나 2000자를 넘는다')
        names = [p['name'] for p in products if p['no'] == n]
        if names != [title.strip()]:
            sys.exit(f'상품 설명 {n}번: 제목 "{title}" 이 표의 상품명 {names} 과 다르다')
        texts[n] = text
    for p in products:
        if p['no'] not in texts:
            sys.exit(f'상품 {p["no"]}번 {p["name"]} 의 설명이 없다')
        p['description'] = texts[p['no']]
    return products


def option_type(values):
    kinds = {'COLOR' if v in COLORS else 'SIZE' if SIZE.match(v) else 'OTHER' for v in values}
    return kinds.pop() if len(kinds) == 1 else 'OTHER'  # SKU 마다 옵션 종류가 같아야 한다


def request_body(p):
    kind = option_type([n for n, _, _ in p['options']])
    cheapest = min(p['options'], key=lambda o: o[1])
    body = {'name': p['name'], 'category': p['category'], 'brandName': p['brand'],
            'description': p['description'],
            'skus': [{'options': [{'type': kind, 'value': n}], 'price': price, 'initialStock': stock} for n, price, stock in p['options']]}
    original = p['orig'].get(cheapest[0])  # 대표 가격(가장 싼 옵션)의 정가만 쓴다
    if original and original > cheapest[1]:
        body['originalPrice'] = original
    if p['today']:
        body['deliveryType'] = 'TODAY'
    return body


def download(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'seed/1'}), timeout=60) as res:
        data = res.read()
    if len(data) > 5_000_000:
        sys.exit(f'사진이 5MB 를 넘는다: {url}')
    return data


def multipart(request, image):
    boundary = uuid.uuid4().hex
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="request"\r\nContent-Type: application/json\r\n\r\n'.encode(),
             json.dumps(request, ensure_ascii=False).encode(),
             f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="photo.jpg"\r\nContent-Type: image/jpeg\r\n\r\n'.encode(),
             image, f'\r\n--{boundary}--\r\n'.encode()]
    return b''.join(parts), f'multipart/form-data; boundary={boundary}'


def seller_products(token):
    items, page = [], 0
    while True:
        data = ok(*call('GET', f'{CATALOG}/v1/seller/products?page={page}&size=100', token), '판매자 상품 목록')
        items += data['items']
        if len(items) >= data['totalElements'] or not data['items']:
            return items
        page += 1


def register_products(products, tokens):
    created = []
    for brand in SELLERS:
        token, existing = tokens[brand], {x['name'] for x in seller_products(tokens[brand])}
        for p in (p for p in products if p['brand'] == brand and p['name'] not in existing):
            raw, content_type = multipart(request_body(p), download(p['image']))
            ok(*call('POST', f'{CATALOG}/v1/seller/products/registrations', token, raw=raw,
                     headers={'Content-Type': content_type, 'X-Idempotency-Key': key('product', brand, p['name'])}), f'등록 {p["name"]}')
            created.append(p['name'])
            print(f'등록: {brand} / {p["name"]}')
    return created


def wait_on_sale(tokens, expected, created):
    """READY(Core 등록 중)가 아닐 때까지 기다린다(Catalog 가 1분마다 다시 등록한다). 이번에 새로 등록한 상품은 ON_SALE 이어야 하고,
    이전 실행에서 있던 상품은 판매자가 바꿨을 수 있어 SOLD_OUT·PRIVATE 도 받아들인다."""
    deadline = time.time() + 300
    while True:
        by_name = {x['name']: x for t in tokens.values() for x in seller_products(t)}
        status = {n: by_name.get(n, {}).get('status', 'READY') for n in expected}
        stuck = {n: s for n, s in status.items() if n in created and s not in ('READY', 'ON_SALE')}
        if stuck:
            sys.exit(f'ON_SALE 이 아닌 최종 상태의 상품: {stuck}')
        pending = [n for n, s in status.items() if s == 'READY']
        if not pending:
            return by_name
        if time.time() > deadline:
            sys.exit(f'ON_SALE 이 되지 않은 상품: {pending}')
        time.sleep(3)


def seed_coupons(tokens, by_name):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    iso = lambda d: d.strftime('%Y-%m-%dT%H:%M:%SZ')
    for brand, name, discount, targets in COUPONS:
        token = tokens[brand]
        data = ok(*call('GET', f'{CORE}/v1/seller/coupons?size=100', token), '쿠폰 목록')
        if any(c['name'] == name for c in data['items']):
            continue
        sku_ids = [s['skuId'] for t in targets for s in by_name[t]['skus']]
        ok(*call('POST', f'{CORE}/v1/seller/coupons', token, {
            'name': name, 'fixedDiscount': discount, 'issuanceLimit': 1000, 'startsAt': iso(now - timedelta(hours=1)),
            'endsAt': iso(now + timedelta(days=28)), 'expiresAt': iso(now + timedelta(days=35)), 'skuIds': sku_ids}), f'쿠폰 {name}')  # 발급 기간은 최대 720시간
        print(f'쿠폰: {name}')


def seed_views(by_name, products):
    """상품 상세를 조회해 랭킹에 반영한다. 상품마다 조회 수가 달라 순위가 갈린다. 다시 실행하면 조회 수만 더 쌓이고 상품은 늘지 않는다."""
    for i, p in enumerate(products):
        for _ in range(1 + (i * 5) % 11):
            call('GET', f'{CATALOG}/v1/products/{by_name[p["name"]]["productId"]}')


def seed_orders(by_name, products):
    user = login('user@local.test')
    for label, lines in ORDERS:
        items = []
        for brand, name, option, quantity in lines:
            product = by_name[name]
            sku = next(s for s in product['skus'] if s['options'][0]['value'] == option)
            items.append({'skuId': sku['skuId'], 'productVersion': product['version'], 'quantity': quantity})
        order = ok(*call('POST', f'{CORE}/v1/orders', user, {'cartOrder': False, 'items': items},
                         {'X-Idempotency-Key': key('order', label)}), f'주문 {label}')
        if order['status'] not in ('DRAFT', 'PENDING'):  # PAID 는 이미 끝났고, PROCESSING·EXPIRED 등은 건드리지 않는다
            print(f'주문: {label} {order["orderNumber"]} -> {order["status"]} (건너뜀)')
            continue
        checkout = ok(*call('POST', f'{CORE}/v1/orders/{order["orderNumber"]}/checkout', user, {'amount': order['paymentAmount']}), f'checkout {label}')
        window = checkout['paymentWindow']
        result = ok(*call('POST', f'{CORE}/v1/orders/{order["orderNumber"]}/approval', user,
                          {'paymentKey': f'pk-ok-{key("payment", label)}', 'pgOrderId': window['pgOrderId']}), f'승인 {label}')
        print(f'주문: {label} {order["orderNumber"]} -> {result["status"]}')


def main():
    products = parse_table()
    tokens = {brand: login(f'{LOGINS[brand]}@local.test') for brand in SELLERS}
    created = register_products(products, tokens)
    by_name = wait_on_sale(tokens, [p['name'] for p in products], set(created))
    seed_coupons(tokens, by_name)
    seed_views(by_name, products)
    seed_orders(by_name, products)
    total = sum(len(seller_products(t)) for t in tokens.values())
    print(f'완료: 상품 {total}개 (새로 등록 {len(created)}개)')


if __name__ == '__main__':
    main()
