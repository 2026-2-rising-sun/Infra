#!/usr/bin/env python3
"""run.sh web 이 띄우기 직전에 실행한다. 표준 라이브러리만 쓴다.

1. 모의 서버(web-mock.mjs)가 쓸 상품·쿠폰 스냅샷을 데모 CommerceCore DB 에서 읽어 out/web/catalog.json 에 쓴다.
2. 앞으로 7일의 예정(PREPARING) 합성 방송을 데모 Live DB 에 멱등하게 넣는다. request_key `syn-up-N` 이 같은 행은 일정·편성을
   갱신하고, 사용자가 이미 시작한 방송은 건드리지 않는다. 시작하지 않은 방송이라 통계·롤업·check.py 수치에 들어가지 않는다.
  python3 web_data.py --out out/web/catalog.json
"""
import argparse
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check  # noqa: E402  데모 postgres 컨테이너 안 psql
import generate as G  # noqa: E402

UPCOMING_COUNT = 14
SLOT_HOURS = (12, 20)                        # 한국 시간
LOCAL_SLOTS = (4, 11)                        # seller@local.test(수분결 담당자)가 여는 편성
WEEKDAY_KO = '월화수목금토일'


def plan_upcoming(now_ms, sellers):
    """sellers: 판매자 ID -> 판매 중 상품 [{id, skuId, category}] (ID 순). now 이후 가장 가까운 14개 편성(12·20시).
    오늘 남은 편성이 없으면 "오늘 라이브" 화면이 비지 않게 다음 정각(23시까지)에 하나를 둔다."""
    slots, day = [], G.kst_date(now_ms)
    if not any(G.kst_ms(day, hour) > now_ms + 30 * G.MIN for hour in SLOT_HOURS):
        next_hour = ((now_ms + 30 * G.MIN) // G.HOUR + 1) * G.HOUR
        if G.kst_date(next_hour) == day:
            slots.append(next_hour)
        day += dt.timedelta(days=1)
    while len(slots) < UPCOMING_COUNT:
        slots += [at for at in (G.kst_ms(day, hour) for hour in SLOT_HOURS) if at > now_ms + 30 * G.MIN]
        day += dt.timedelta(days=1)
    others = sorted(s for s in sellers if s != G.LOCAL_SELLER_ID and sellers[s])
    plan = []
    for k, scheduled in enumerate(slots[:UPCOMING_COUNT], 1):
        seller = G.LOCAL_SELLER_ID if k in LOCAL_SLOTS or not others else others[(k * 5) % len(others)]
        own = sellers.get(seller) or []
        if not own:
            continue
        count = min(len(own), 3 + k % 3)
        products = [own[(k * 7 + i) % len(own)] for i in range(count)]
        category = products[0]['category']
        weekday = WEEKDAY_KO[G.kst_date(scheduled).weekday()]
        plan.append({'k': k, 'key': f'syn-up-{k}', 'seller': seller, 'scheduled': scheduled, 'products': products,
                     'category': category,
                     'title': f'[{G.LOCAL_BRAND if seller == G.LOCAL_SELLER_ID else G.CATEGORY_KO.get(category, "기타")}] {weekday}요일 '
                              + (f'{G.noun_of(products[0]["name"])} ' if products[0].get('name') else '') + '라이브',
                     'host': G.store_name(0 if seller == G.LOCAL_SELLER_ID else int(seller[-12:], 16) - 1),
                     'thumbnail': G.syn_uuid(11, k)})
    return plan


def quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def upcoming_sql(plan, now_ms):
    now = quote(G.ts(now_ms))
    out = ['\\set ON_ERROR_STOP on', 'BEGIN;']
    for b in plan:
        hero = b['products'][0]
        image = G.photo(G.noun_of(hero.get('name', '')), int(hero['id']), wide=True)
        content_type = 'image/jpeg' if image else 'image/png'
        image = (image or G.png(240, 135, G.CATEGORY_COLOR.get(b['category'], G.CATEGORY_COLOR['ETC']))).hex()
        out.append(f"INSERT INTO broadcast_thumbnail (id, seller_id, content_type, content) VALUES ({quote(b['thumbnail'])}, "
                   f"{quote(b['seller'])}, '{content_type}', decode('{image}', 'hex')) "
                   "ON CONFLICT (id) DO UPDATE SET content_type = EXCLUDED.content_type, content = EXCLUDED.content "
                   "WHERE broadcast_thumbnail.seller_id = EXCLUDED.seller_id;")
        out.append(
            "INSERT INTO broadcast (created_at, updated_at, request_key, fingerprint, title, scheduled_at, channel_arn, playback_url, "
            "status, version, host_name, description, thumbnail_id, seller_id) VALUES ("
            f"{now}, {now}, {quote(b['key'])}, {quote(G.sha(b['key']))}, {quote(b['title'])}, {quote(G.ts(b['scheduled']))}, "
            f"'arn:aws:ivs:ap-northeast-2:000000000000:channel/syn-up-{b['k']}', 'https://syn.invalid/live/up-{b['k']}.m3u8', "
            f"'PREPARING', 0, {quote(b['host'])}, '곧 시작하는 라이브 방송입니다.', {quote(b['thumbnail'])}, {quote(b['seller'])}) "
            "ON CONFLICT (request_key) DO UPDATE SET updated_at = EXCLUDED.updated_at, title = EXCLUDED.title, "
            "scheduled_at = EXCLUDED.scheduled_at, host_name = EXCLUDED.host_name, thumbnail_id = EXCLUDED.thumbnail_id, "
            "version = broadcast.version + 1 WHERE broadcast.status = 'PREPARING' AND broadcast.seller_id = EXCLUDED.seller_id;")
        # 소유자는 바꾸지 않는다. 계획의 판매자와 다른 방송은 상품도 건드리지 않는다.
        target = f"FROM broadcast WHERE request_key = {quote(b['key'])} AND status = 'PREPARING' AND seller_id = {quote(b['seller'])}"
        out.append(f"DELETE FROM broadcast_product WHERE broadcast_id IN (SELECT id {target});")
        for position, p in enumerate(b['products']):
            out.append("INSERT INTO broadcast_product (created_at, updated_at, broadcast_id, product_id, sales_id, position) "
                       f"SELECT {now}, {now}, id, {int(p['id'])}, {int(p['skuId'])}, {position} {target};")
    out.append('COMMIT;')
    return '\n'.join(out) + '\n'


def read_catalog():
    """공개 상품 스냅샷. 계약(PublicProductList)처럼 판매 중 SKU 가 있으면 ON_SALE·최저가·재고 합, 아니면 SOLD_OUT."""
    rows = check.q('commercecore', """
        WITH s AS (SELECT product_id, bool_or(sale_status = 'ON_SALE') AS on_sale, bool_or(sale_status = 'SOLD_OUT') AS sold_out,
                          min(price) FILTER (WHERE sale_status = 'ON_SALE') AS on_price,
                          sum(available) FILTER (WHERE sale_status = 'ON_SALE') AS on_stock,
                          min(price) FILTER (WHERE sale_status = 'SOLD_OUT') AS out_price,
                          sum(available) FILTER (WHERE sale_status = 'SOLD_OUT') AS out_stock, min(id) AS sku_id
                     FROM sku WHERE deleted_at IS NULL GROUP BY product_id),
             sold AS (SELECT product_id_snapshot AS product_id, sum(quantity) AS quantity FROM orders
                       WHERE status IN ('PAID','PARTIALLY_REFUNDED','CANCEL_PENDING') GROUP BY 1)
        SELECT json_build_object('productId', p.id, 'name', p.name, 'description', p.description, 'category', p.category,
                 'imageId', p.main_image_id, 'createdAt', to_char(p.created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
                 'saleEnabled', p.sale_enabled, 'sellerId', p.seller_id, 'skuId', s.sku_id,
                 'salesStatus', CASE WHEN s.on_sale THEN 'ON_SALE' ELSE 'SOLD_OUT' END,
                 'price', CASE WHEN s.on_sale THEN s.on_price ELSE s.out_price END,
                 'available', CASE WHEN s.on_sale THEN s.on_stock ELSE s.out_stock END,
                 'sold', COALESCE(sold.quantity, 0))
          FROM product p JOIN s ON s.product_id = p.id LEFT JOIN sold ON sold.product_id = p.id
         WHERE p.deleted_at IS NULL AND (s.on_sale OR s.sold_out) ORDER BY p.id""")
    products = [json.loads(r[0]) for r in rows]
    coupons = [json.loads(r[0]) for r in check.q('commercecore', """
        SELECT json_build_object('couponId', c.id, 'name', c.name, 'fixedDiscount', c.fixed_discount,
                 'startsAt', to_char(c.starts_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
                 'endsAt', to_char(c.ends_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
                 'expiresAt', to_char(c.expires_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
                 'soldOut', c.issued_count >= c.issuance_limit, 'productIds', json_agg(t.product_id ORDER BY t.product_id))
          FROM coupon_definition c JOIN coupon_target t ON t.coupon_id = c.id
         WHERE c.ends_at > now() GROUP BY c.id ORDER BY c.ends_at, c.id""")]
    return {'products': products, 'coupons': coupons}


def main(argv=None):
    ap = argparse.ArgumentParser(description='데모 웹용 상품 스냅샷과 예정 방송을 준비한다.')
    ap.add_argument('--out', required=True, help='상품·쿠폰 스냅샷 JSON 경로')
    args = ap.parse_args(argv)
    check.guard()
    catalog = read_catalog()
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, 'w', encoding='utf-8') as f:
        json.dump(catalog, f, ensure_ascii=False)

    sellers = {}
    for p in catalog['products']:
        if p['salesStatus'] == 'ON_SALE' and p['saleEnabled'] and p['available'] > 0 and p['sellerId']:
            sellers.setdefault(p['sellerId'], []).append({'id': p['productId'], 'skuId': p['skuId'], 'name': p['name'],
                                                    'category': p['category'] or 'ETC'})
    now_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
    plan = plan_upcoming(now_ms, sellers)
    check.execute('live', upcoming_sql(plan, now_ms))
    local = sum(1 for b in plan if b['seller'] == G.LOCAL_SELLER_ID)
    print(f'  상품 스냅샷 {len(catalog["products"])}개 · 유효 쿠폰 {len(catalog["coupons"])}개 · 예정 방송 {len(plan)}개(seller@local.test {local})')
    return 0


if __name__ == '__main__':
    sys.exit(main())
