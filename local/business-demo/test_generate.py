"""generate.py 의 결정성·DB 제약·업무 규칙(귀속·방송 시간 내 거래·쿠폰·상태 전이)을 DB 없이 확인한다. python3 -m unittest 로 실행한다."""
import datetime as dt
from datetime import timedelta
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import generate as G  # noqa: E402
import web_data as W  # noqa: E402

# 캠페인 시작(10-15)·대형 방송(10-24, 11-07)·카드사 장애일(11-10)이 모두 들어가는 작은 구간
SMALL = dict(seed=7, start='2026-10-08', end='2026-11-12', members=4000)
_CACHE = {}


def small():
    if 'small' not in _CACHE:
        _CACHE['small'] = G.Generator(**SMALL).run()
    return _CACHE['small']


def medium():
    """전 기간, 회원 10% 규모. 지표 관계·규모 검사에 쓴다."""
    if 'medium' not in _CACHE:
        _CACHE['medium'] = G.Generator(seed=42, members=20_000).run()
    return _CACHE['medium']


def value(text):
    if text == r'\N':
        return None
    if text in ('t', 'f'):
        return text == 't'
    return int(text) if re.fullmatch(r'-?\d+', text) else text


def rows(gen, db, table):
    key = (id(gen), db, table)
    if key not in _CACHE:
        cols = G.TABLES[db][table]
        _CACHE[key] = [dict(zip(cols, map(value, line.split('\t')))) for line in gen.out.text(db, table).splitlines()]
    return _CACHE[key]


def ms(text):
    """generate.ts 형식('YYYY-MM-DD HH:MM:SS.mmm+00')을 epoch ms 로."""
    t = dt.datetime.strptime(text, '%Y-%m-%d %H:%M:%S.%f+00').replace(tzinfo=dt.timezone.utc)
    return round(t.timestamp() * 1000)


def paid_orders(gen):
    groups = {g['id']: g for g in rows(gen, 'commercecore', 'payment_group')}
    relay = {r['payment_group_id']: r for r in rows(gen, 'commercecore', 'order_payment_relay')}
    return [dict(o, group_number=groups[o['payment_group_id']]['group_number'], paid=ms(relay[o['payment_group_id']]['approved_at']))
            for o in rows(gen, 'commercecore', 'orders') if groups[o['payment_group_id']]['status'] in G.PAID_STATUSES]


class DeterminismTest(unittest.TestCase):
    def test_same_seed_same_sql(self):
        a, b = small(), G.Generator(**SMALL).run()
        for db in G.LOAD_ORDER:
            self.assertEqual(G.render_sql(a, db), G.render_sql(b, db), db)

    def test_different_seed_differs(self):
        other = G.Generator(**dict(SMALL, seed=8)).run()
        self.assertNotEqual(G.render_sql(small(), 'live'), G.render_sql(other, 'live'))

    def test_sql_loads_every_table_in_fk_order(self):
        sql = G.render_sql(small(), 'commercecore')
        positions = [sql.index(f'COPY {t} (') for t in G.LOAD_ORDER['commercecore']]
        self.assertEqual(positions, sorted(positions))
        self.assertTrue(sql.rstrip().endswith('COMMIT;'))

    def test_file_output_emits_the_same_rows_as_memory_output(self):
        with tempfile.TemporaryDirectory() as directory:
            G.Generator(**SMALL, out=directory).run()
            for db in ('live', 'payment'):
                buffer = io.BytesIO()
                G.emit_sql(directory, db, G.LOAD_ORDER[db], buffer)
                emitted = buffer.getvalue().decode()
                for table in G.LOAD_ORDER[db]:
                    head = f'COPY {table} ('
                    body = emitted[emitted.index(head):]
                    self.assertEqual(body[body.index('\n') + 1:body.index('\\.\n')], small().out.text(db, table), table)
            image = next((Path(directory) / 'images').glob('syn-product-1.*'))   # 실물 사진(jpg)이 없으면 png
            self.assertTrue(image.stat().st_size > 0)


class AccountTest(unittest.TestCase):
    """Member LocalTestAccounts: UUID.nameUUIDFromBytes("shoppinglive-local-<login>")."""

    def test_local_account_ids_match_java_name_uuid(self):
        self.assertEqual(G.LOCAL_SELLER_ID, 'df9d130a-dbbd-39dd-a454-fac3cc24f3a2')
        self.assertEqual(G.LOCAL_USER_ID, G.name_uuid('shoppinglive-local-user'))
        self.assertRegex(G.LOCAL_USER_ID, r'^[0-9a-f]{8}-[0-9a-f]{4}-3[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$')

    def test_local_accounts_are_left_to_member_service(self):
        ids = {r['id'] for r in rows(small(), 'member', 'members')}
        self.assertFalse(ids & {G.LOCAL_SELLER_ID, G.LOCAL_USER_ID})
        self.assertEqual(len(ids), len(rows(small(), 'member', 'members')))

    def test_local_seller_is_a_brand_manager_with_eleven_broadcasts_and_the_latest_two(self):
        gen = medium()
        own_ids = {b['id'] for b in rows(gen, 'live', 'broadcast') if b['seller_id'] == G.LOCAL_SELLER_ID}
        own = [b for b in gen.broadcasts if b['id'] in own_ids]
        self.assertEqual(len(own), 11)
        self.assertTrue(all(b['slot'][0] >= 17 for b in own))
        products = [p for p in gen.products if p['seller_no'] == 0]
        self.assertTrue(all(p['category'] == 'BEAUTY' and p['name'].startswith(G.LOCAL_BRAND + ' ') for p in products))
        self.assertTrue(all(G.LOCAL_BRAND in b['title'] for b in rows(gen, 'live', 'broadcast') if b['seller_id'] == G.LOCAL_SELLER_ID))
        self.assertEqual(str(G.kst_date(own[-1]['started'])), '2026-11-28')
        self.assertEqual(str(G.kst_date(own[-2]['started'])), '2026-11-26')
        self.assertTrue(any(b['large'] for b in own))

    def test_catalog_has_all_sellers_and_categories(self):
        products = rows(small(), 'commercecore', 'product')
        self.assertEqual(len({p['seller_id'] for p in products}), G.N_SELLERS)
        self.assertEqual({p['category'] for p in products}, set(G.CATEGORIES))


class OwnerTest(unittest.TestCase):
    """Live V12 broadcast.seller_id: 방송 소유자."""

    def setUp(self):
        self.gen = small()
        self.owner = {b['id']: b['seller_id'] for b in rows(self.gen, 'live', 'broadcast')}

    def test_every_broadcast_has_an_owner_with_a_seller_account(self):
        self.assertTrue(self.owner)
        self.assertNotIn(None, self.owner.values())
        accounts = {m['id'] for m in rows(self.gen, 'member', 'members') if m['role'] == 'SELLER'} | {G.LOCAL_SELLER_ID}
        self.assertTrue(set(self.owner.values()) <= accounts)
        self.assertIn(G.LOCAL_SELLER_ID, self.owner.values())
        self.assertTrue(set(self.owner.values()) - {G.LOCAL_SELLER_ID})

    def test_owner_matches_the_host_used_for_simulation(self):
        self.assertEqual(self.owner, {b['id']: b['host'] for b in self.gen.broadcasts})

    def test_linked_products_belong_to_the_owner(self):
        seller = {p['id']: p['seller_id'] for p in rows(self.gen, 'commercecore', 'product')}
        links = rows(self.gen, 'live', 'broadcast_product')
        self.assertEqual({x['broadcast_id'] for x in links}, set(self.owner))
        for link in links:
            self.assertEqual(seller[link['product_id']], self.owner[link['broadcast_id']])

    def test_thumbnail_and_broadcast_coupons_belong_to_the_owner(self):
        thumbnails = {t['id']: t['seller_id'] for t in rows(self.gen, 'live', 'broadcast_thumbnail')}
        for b in rows(self.gen, 'live', 'broadcast'):
            self.assertEqual(thumbnails[b['thumbnail_id']], b['seller_id'])
        coupons = {c['id']: c['seller_id'] for c in rows(self.gen, 'commercecore', 'coupon_definition')}
        for p in rows(self.gen, 'live', 'broadcast_promotion'):
            self.assertEqual(coupons[json.loads(p['attributes'])['couponPolicyId']], self.owner[p['broadcast_id']])


class ConstraintTest(unittest.TestCase):
    """마이그레이션의 CHECK·UNIQUE·패턴 제약을 적재 전에 확인한다."""

    def setUp(self):
        self.gen = small()

    def test_numbers_follow_payment_order_ref_rule(self):
        pattern = re.compile(r'^[A-Za-z0-9_-]{6,50}$')
        groups = rows(self.gen, 'commercecore', 'payment_group')
        self.assertTrue(groups)
        for g in groups:
            self.assertRegex(g['group_number'], pattern)
            self.assertTrue(g['group_number'].startswith('SYN-PG-'))
        numbers = [o['order_number'] for o in rows(self.gen, 'commercecore', 'orders')]
        self.assertEqual(len(numbers), len(set(numbers)))
        self.assertTrue(all(re.fullmatch(r'SYN-OD-\d{8}-\d{6}', n) for n in numbers))
        for table, col in (('payment', 'order_ref'), ('payment', 'pg_order_id'), ('payment', 'pg_payment_key')):
            values = [r[col] for r in rows(self.gen, 'payment', table) if r[col] is not None]
            self.assertEqual(len(values), len(set(values)), col)
        so = [r['seller_order_number'] for r in rows(self.gen, 'commercecore', 'seller_order')]
        self.assertEqual(len(so), len(set(so)))
        self.assertTrue(all(len(x) <= 64 for x in so))

    def test_amounts(self):
        for o in rows(self.gen, 'commercecore', 'orders'):
            self.assertEqual(o['payable_amount'], o['total_amount'] - o['discount_amount'])
            self.assertTrue(0 <= o['discount_amount'] <= o['total_amount'] and o['total_amount'] == o['unit_price'] * o['quantity'])
        for g in rows(self.gen, 'commercecore', 'payment_group'):
            self.assertEqual(g['payable_amount'], g['total_amount'] - g['discount_amount'])
        for s in rows(self.gen, 'commercecore', 'seller_order'):
            self.assertTrue(s['payable_amount'] > 0 and s['payable_amount'] == s['total_amount'] - s['discount_amount'])
        for y in rows(self.gen, 'payment', 'payment'):
            self.assertTrue(0 <= y['refunded_amount'] <= y['amount'])
        for r in rows(self.gen, 'payment', 'refund'):
            self.assertEqual(r['result_version'] == 0, r['result_payload'] is None)
        for k in rows(self.gen, 'commercecore', 'sku'):
            self.assertTrue(k['available'] >= 0 and k['reserved'] >= 0)

    def test_interaction_checks(self):
        product_types = {'PRODUCT_IMPRESSION', 'PRODUCT_DETAIL_CLICK', 'PRODUCT_BUY_CLICK'}
        seen = set()
        ids = []
        for x in rows(self.gen, 'live', 'broadcast_interaction'):
            seen.add(x['type'])
            ids.append(x['id'])
            self.assertEqual(x['type'] in product_types, x['product_id'] is not None)
            self.assertEqual(x['type'].startswith('PROMOTION_'), x['promotion_id'] is not None)
            self.assertTrue(x['viewer_id'] is not None or x['member_id'] is not None)
            if x['type'] == 'PROMOTION_CLAIM':
                self.assertIsNone(x['viewer_id'])
                self.assertIsNotNone(x['member_id'])
            if x['type'].startswith('ALERT_'):
                self.assertIsNotNone(x['member_id'])
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(seen, product_types | {'PROMOTION_IMPRESSION', 'PROMOTION_CLICK', 'PROMOTION_CLOSE', 'PROMOTION_CLAIM',
                                                'BROADCAST_ENTER', 'SHARE', 'ALERT_SUBSCRIBE', 'ALERT_UNSUBSCRIBE'})

    def test_watch_minute_offset_matches_started_at_and_key_is_unique(self):
        started = {b['id']: ms(b['started_at']) for b in rows(self.gen, 'live', 'broadcast')}
        ended = {b['id']: ms(b['ended_at']) for b in rows(self.gen, 'live', 'broadcast')}
        keys = set()
        for w in rows(self.gen, 'live', 'viewer_watch_minute'):
            key = (w['broadcast_id'], w['viewer_id'], w['minute_offset'])
            self.assertNotIn(key, keys)
            keys.add(key)
            at = ms(w['recorded_at'])
            self.assertEqual((at - started[w['broadcast_id']]) // G.MIN, w['minute_offset'])
            self.assertLessEqual(at, ended[w['broadcast_id']])

    def test_every_watcher_has_an_enter_event(self):
        watched = {(w['broadcast_id'], w['viewer_id']) for w in rows(self.gen, 'live', 'viewer_watch_minute')}
        entered = [(x['broadcast_id'], x['viewer_id']) for x in rows(self.gen, 'live', 'broadcast_interaction')
                   if x['type'] == 'BROADCAST_ENTER']
        self.assertEqual(watched, set(entered))
        self.assertGreater(len(entered), len(watched))  # 다시 들어온 시청이 있다

    def test_chat_and_like_rows(self):
        broadcasts = {b['id']: (ms(b['started_at']), ms(b['ended_at'])) for b in rows(self.gen, 'live', 'broadcast')}
        watched = {(w['broadcast_id'], w['member_id']) for w in rows(self.gen, 'live', 'viewer_watch_minute')}
        chats = rows(self.gen, 'live', 'broadcast_chat')
        self.assertTrue(chats)
        for c in chats:
            start, end = broadcasts[c['broadcast_id']]
            self.assertTrue(start <= ms(c['created_at']) <= end)
            self.assertIn((c['broadcast_id'], c['member_id']), watched)
        likes = rows(self.gen, 'live', 'broadcast_member_like')
        self.assertEqual(len(likes), len({(x['broadcast_id'], x['member_id']) for x in likes}))
        self.assertTrue(any(not x['liked'] for x in likes))
        for a in rows(self.gen, 'live', 'broadcast_like_aggregate'):
            self.assertEqual(a['total'], sum(1 for x in likes if x['broadcast_id'] == a['broadcast_id'] and x['liked']))

    def test_one_active_order_sheet_per_member(self):
        active = [g['member_id'] for g in rows(self.gen, 'commercecore', 'payment_group')
                  if g['status'] in ('PENDING_PAYMENT', 'PAYMENT_CONFIRMING')]
        self.assertEqual(len(active), len(set(active)))

    def test_coupon_definition_checks(self):
        claims = rows(self.gen, 'commercecore', 'member_coupon')
        pairs = [(c['coupon_id'], c['member_id']) for c in claims]
        self.assertEqual(len(pairs), len(set(pairs)))
        issued = {}
        for x in claims:
            issued[x['coupon_id']] = issued.get(x['coupon_id'], 0) + 1
        for c in rows(self.gen, 'commercecore', 'coupon_definition'):
            self.assertTrue(0 <= c['issued_count'] <= c['issuance_limit'] <= 10000 and c['fixed_discount'] > 0)
            self.assertTrue(ms(c['starts_at']) < ms(c['ends_at']) <= ms(c['expires_at']))
            self.assertEqual(c['issued_count'], issued.get(c['id'], 0))

    def test_synthetic_markers(self):
        local = {G.LOCAL_USER_ID}
        for g in rows(self.gen, 'commercecore', 'payment_group'):
            self.assertTrue(g['member_id'].startswith('5e5e5e5e-') or g['member_id'] in local)
        for w in rows(self.gen, 'live', 'viewer_watch_minute')[:5000]:
            self.assertTrue(w['viewer_id'].startswith('5e5e5e5e-'))
        for b in rows(self.gen, 'live', 'broadcast'):
            self.assertTrue(b['request_key'].startswith('syn-') and '합성' not in b['title'])
            self.assertTrue(len(b['title']) <= 100)
        for p in rows(self.gen, 'live', 'broadcast_promotion'):
            self.assertTrue(p['request_key'].startswith('syn-'))


class BannerTest(unittest.TestCase):
    def setUp(self):
        self.gen = small()
        self.banners = {b['key']: b for b in rows(self.gen, 'commercecore', 'ad_banner')}
        self.daily = rows(self.gen, 'commercecore', 'ad_banner_daily')
        self.clicks = rows(self.gen, 'commercecore', 'ad_banner_click')

    def test_clicks_match_the_banner_position_of_that_day_and_stay_below_impressions(self):
        shown = {(d['banner_key'], d['day']): d for d in self.daily}
        per_day = {}
        for c in self.clicks:
            key = (c['banner_key'], str(dt.datetime.fromisoformat(c['clicked_at']).astimezone(G.KST).date()))
            self.assertEqual(shown[key]['position'], c['position'])
            per_day[key] = per_day.get(key, 0) + 1
        self.assertTrue(all(n <= shown[key]['impressions'] for key, n in per_day.items()))
        self.assertLessEqual({d['banner_key'] for d in self.daily}, set(self.banners))

    def test_two_brand_ads_swap_positions_weekly_and_top_gets_more_clicks(self):
        brands = {key for key, b in self.banners.items() if b['kind'] == 'BRAND'}
        by_day = {}
        for d in self.daily:
            if d['banner_key'] in brands:
                by_day.setdefault(d['day'], set()).add(d['position'])
        self.assertTrue(all(positions == {'TOP', 'BOTTOM'} for positions in by_day.values()))
        tops = {d['banner_key'] for d in self.daily if d['position'] == 'TOP'}
        self.assertEqual(tops, brands)   # 두 배너 모두 상단에 선 주가 있다
        rate = {}
        for pos in ('TOP', 'BOTTOM'):
            imp = sum(d['impressions'] for d in self.daily if d['position'] == pos)
            rate[pos] = sum(1 for c in self.clicks if c['position'] == pos) / imp
        self.assertGreater(rate['TOP'], rate['BOTTOM'] * 1.4)

    def test_exhibition_cards_fill_pages_of_two_newest_first(self):
        pages = {}
        for d in self.daily:
            if self.banners[d['banner_key']]['kind'] == 'EXHIBITION':
                pages.setdefault(d['day'], []).append(d['position'])
        for positions in pages.values():
            self.assertLessEqual(len(positions), 6)
            self.assertTrue(all(positions.count(p) <= 2 for p in set(positions)))
            self.assertIn('P1', positions)

    def test_some_member_clicks_lead_to_an_order_within_a_day(self):
        orders = {}
        for o in rows(self.gen, 'commercecore', 'orders'):
            orders.setdefault(o['member_id'], []).append(dt.datetime.fromisoformat(o['created_at']))
        converted = sum(1 for c in self.clicks if c['member_id'] and any(
            timedelta(0) <= at - dt.datetime.fromisoformat(c['clicked_at']) <= timedelta(days=1) for at in orders.get(c['member_id'], [])))
        members = sum(1 for c in self.clicks if c['member_id'])
        self.assertTrue(0.02 < converted / members < 0.2, f'{converted}/{members}')


class BusinessRuleTest(unittest.TestCase):
    def setUp(self):
        self.gen = small()
        self.groups = {g['group_number']: g for g in rows(self.gen, 'commercecore', 'payment_group')}
        self.relay = {r['payment_group_id']: r for r in rows(self.gen, 'commercecore', 'order_payment_relay')}

    def test_attribution_table_equals_consumer_rule(self):
        """귀속 행 = 조건을 만족하는 모든 결제 성공 주문(수량·결제 묶음 포함). 별도 구현으로 다시 계산해 비교한다."""
        clicks = {}
        for x in rows(self.gen, 'live', 'broadcast_interaction'):
            if x['type'] in ('PRODUCT_DETAIL_CLICK', 'PRODUCT_BUY_CLICK') and x['member_id'] is not None:
                clicks.setdefault((x['member_id'], x['product_id']), []).append(x)
        expected = {}
        for o in paid_orders(self.gen):
            cand = [c for c in clicks.get((o['member_id'], o['product_id_snapshot']), ())
                    if o['paid'] - 24 * G.HOUR <= ms(c['occurred_at']) <= o['paid']]
            if cand:
                best = max(cand, key=lambda c: (ms(c['occurred_at']), c['id']))
                expected[o['order_number']] = (best['broadcast_id'], o['member_id'], o['product_id_snapshot'], o['payable_amount'],
                                               ms(best['occurred_at']), o['paid'], o['quantity'], o['group_number'])
        actual = {a['order_number']: (a['broadcast_id'], a['member_id'], a['product_id'], a['amount'], ms(a['clicked_at']),
                                      ms(a['paid_at']), a['quantity'], a['payment_group_number'])
                  for a in rows(self.gen, 'live', 'broadcast_attributed_order')}
        self.assertTrue(expected)
        self.assertEqual(actual, expected)

    def test_window_orders_equal_consumer_rule(self):
        """방송 시간 내 거래 = 상품이 연결되고 started_at <= paidAt <= ended_at 인 모든 방송."""
        spans = {b['id']: (ms(b['started_at']), ms(b['ended_at'])) for b in rows(self.gen, 'live', 'broadcast')}
        linked = {}
        for link in rows(self.gen, 'live', 'broadcast_product'):
            linked.setdefault(link['product_id'], []).append(link['broadcast_id'])
        expected = {}
        for o in paid_orders(self.gen):
            for bid in linked.get(o['product_id_snapshot'], ()):
                if spans[bid][0] <= o['paid'] <= spans[bid][1]:
                    expected[(bid, o['order_number'])] = (o['group_number'], o['member_id'], o['product_id_snapshot'],
                                                          o['payable_amount'], o['quantity'], o['paid'])
        actual = {(w['broadcast_id'], w['order_number']): (w['payment_group_number'], w['member_id'], w['product_id'], w['amount'],
                                                           w['quantity'], ms(w['paid_at']))
                  for w in rows(self.gen, 'live', 'broadcast_window_order')}
        self.assertTrue(expected)
        self.assertEqual(actual, expected)
        attributed = {a['order_number'] for a in rows(self.gen, 'live', 'broadcast_attributed_order')}
        self.assertTrue({k[1] for k in actual} - attributed)  # 방송과 무관하게 방송 시간에 산 주문이 있다

    def test_late_purchases_are_attributed_within_24h_only(self):
        delays = [ms(a['paid_at']) - ms(a['clicked_at']) for a in rows(self.gen, 'live', 'broadcast_attributed_order')]
        self.assertTrue(any(d > G.HOUR for d in delays))
        self.assertTrue(all(0 <= d <= 24 * G.HOUR for d in delays))

    def test_anonymous_clicks_exist_and_are_never_attributed(self):
        anon = [x for x in rows(self.gen, 'live', 'broadcast_interaction')
                if x['type'] in ('PRODUCT_DETAIL_CLICK', 'PRODUCT_BUY_CLICK') and x['member_id'] is None]
        self.assertTrue(anon)
        members = {a['member_id'] for a in rows(self.gen, 'live', 'broadcast_attributed_order')}
        self.assertNotIn(None, members)

    def test_coupon_use_has_claim_and_paid_group_with_that_coupon(self):
        coupon_of = {p['id']: p['attributes'] for p in rows(self.gen, 'live', 'broadcast_promotion')}
        claims = {(x['promotion_id'], x['member_id']) for x in rows(self.gen, 'live', 'broadcast_interaction')
                  if x['type'] == 'PROMOTION_CLAIM'}
        uses = rows(self.gen, 'live', 'broadcast_promotion_coupon_use')
        self.assertTrue(uses)
        for u in uses:
            self.assertIn((u['promotion_id'], u['member_id']), claims)
            g = self.groups[u['payment_group_number']]
            self.assertIn(g['status'], G.PAID_STATUSES)
            self.assertEqual(g['member_id'], u['member_id'])
            self.assertIn(g['coupon_id'], coupon_of[u['promotion_id']])

    def test_state_combinations_follow_core_and_payment_rules(self):
        payments = {y['order_ref']: y for y in rows(self.gen, 'payment', 'payment')}
        calls = {}
        for c in rows(self.gen, 'payment', 'pg_call'):
            calls.setdefault(c['payment_id'], []).append(c)
        items = {}
        for o in rows(self.gen, 'commercecore', 'orders'):
            items.setdefault(o['payment_group_id'], set()).add(o['status'])
        allowed = {
            'PAID': ({'PAID'}, 'APPROVED', {'APPROVED'}),
            'PARTIALLY_REFUNDED': ({'PAID', 'REFUNDED'}, 'APPROVED', {'PARTIALLY_REFUNDED'}),
            'REFUNDED': ({'REFUNDED'}, 'APPROVED', {'REFUNDED'}),
            'FAILED': ({'FAILED'}, 'DECLINED', {'CANCELED', 'CREATED'}),
            'EXPIRED': ({'EXPIRED'}, 'CREATED', {'CANCELED'}),
            'PENDING_PAYMENT': ({'PENDING_PAYMENT'}, 'CREATED', {'CREATED'}),
            'PAYMENT_CONFIRMING': ({'PAYMENT_CONFIRMING'}, 'UNKNOWN', {'UNKNOWN'}),
        }
        seen = set()
        for number, g in self.groups.items():
            st, relay, pay_status = allowed[g['status']]
            y = payments[number]
            kinds = [(c['kind'], c['outcome']) for c in calls.get(y['id'], [])]
            self.assertEqual(items[g['id']], st, number)
            self.assertEqual(self.relay[g['id']]['payment_status'], relay, number)
            self.assertIn(y['status'], pay_status, number)
            self.assertEqual(y['amount'], g['payable_amount'])
            confirm_success = sum(1 for k in kinds if k[0] in ('CONFIRM', 'QUERY') and k[1] == 'SUCCESS')
            self.assertEqual(confirm_success, 1 if g['status'] in G.PAID_STATUSES else 0, number)
            if g['status'] == 'FAILED':
                self.assertIn(('CONFIRM', 'DECLINED'), kinds)
                self.assertEqual(g['failure_reason'], 'PAYMENT_FAILED')
            if g['status'] == 'EXPIRED':
                self.assertFalse([k for k in kinds if k[0] == 'CONFIRM'])
                self.assertEqual(g['failure_reason'], 'EXPIRED')
            seen.add(g['status'])
        self.assertTrue({'PAID', 'FAILED', 'EXPIRED', 'PAYMENT_CONFIRMING'} <= seen, seen)

    def test_refunds_match_between_core_and_payment(self):
        core = {r['id']: r for r in rows(self.gen, 'commercecore', 'refund_request')}
        intents = {i['user_request_id']: i for i in rows(self.gen, 'commercecore', 'core_refund_intent')}
        for r in rows(self.gen, 'payment', 'refund'):
            c = core[r['id']]
            self.assertEqual(r['refund_request_id'], intents[c['id']]['refund_request_id'])
            self.assertEqual(r['amount'], c['refund_amount'])
            self.assertEqual(r['status'] == 'SUCCEEDED', c['status'] == 'SUCCESS')


class ScenarioTest(unittest.TestCase):
    """지표에서 관계가 드러나는지(10% 규모). 실제 적재 규모의 같은 검사는 check.py 가 한다."""

    @classmethod
    def setUpClass(cls):
        gen = medium()
        cls.gen = gen
        minutes, members = {}, set()
        for line in gen.out.text('live', 'viewer_watch_minute').splitlines():
            bid, _, _, member, _ = line.split('\t')
            if member != r'\N':
                minutes[(bid, member)] = minutes.get((bid, member), 0) + 1
        cls.minutes = minutes
        cls.chatted = {(c[1], c[2]) for c in (x.split('\t') for x in gen.out.text('live', 'broadcast_chat').splitlines())}
        cls.alerted = {(str(bid), mid) for _, _, mid, bid in cls.alert_events(gen)}
        cls.buyers = {(str(a['broadcast_id']), a['member_id']) for a in rows(gen, 'live', 'broadcast_attributed_order')}

    @staticmethod
    def alert_events(gen):
        for line in gen.out.text('live', 'broadcast_interaction').splitlines():
            if '\tALERT_SUBSCRIBE\t' in line:
                f = line.split('\t')
                yield f[7], f[4], f[3], int(f[1])

    def rate(self, keys):
        keys = list(keys)
        return sum(k in self.buyers for k in keys) / len(keys)

    def test_conversion_rises_with_watch_time(self):
        buckets = [[k for k, m in self.minutes.items() if lo <= m <= hi] for lo, hi in ((1, 1), (2, 5), (6, 15), (16, 999))]
        rates = [self.rate(b) for b in buckets]
        self.assertEqual(rates, sorted(rates), rates)

    def test_chat_and_alert_raise_conversion(self):
        self.assertGreater(self.rate(k for k in self.minutes if k in self.chatted),
                           1.3 * self.rate(k for k in self.minutes if k not in self.chatted))
        self.assertGreater(self.rate(k for k in self.minutes if k in self.alerted),
                           1.3 * self.rate(k for k in self.minutes if k not in self.alerted))

    def test_coupon_orders_have_a_different_basket(self):
        paid = [g for g in rows(self.gen, 'commercecore', 'payment_group') if g['status'] in G.PAID_STATUSES]
        average = lambda xs: sum(g['payable_amount'] for g in xs) / len(xs)
        used, unused = average([g for g in paid if g['coupon_id']]), average([g for g in paid if not g['coupon_id']])
        self.assertGreater(abs(used - unused) / unused, 0.1, (used, unused))

    def test_large_broadcasts_reach_the_team_load_assumption(self):
        """200,000명 기준 최대 동시 시청자 30,000 → 회원 수에 비례한다."""
        summary = self.gen.summary()
        self.assertEqual(len(summary['large_broadcasts']), 7)
        for b in summary['large_broadcasts']:
            self.assertGreaterEqual(b['peak_concurrent'], 30_000 * self.gen.scale, b)
        self.assertTrue(600_000 * self.gen.scale <= summary['view_sessions'] <= 1_000_000 * self.gen.scale, summary['view_sessions'])
        self.assertTrue(150 <= summary['broadcasts'] <= 250, summary['broadcasts'])

    def test_bounced_guests_leave_within_a_minute(self):
        guests = {}
        for line in self.gen.out.text('live', 'viewer_watch_minute').splitlines():
            bid, viewer, _, member, _ = line.split('\t')
            if member == r'\N':
                guests[(bid, viewer)] = guests.get((bid, viewer), 0) + 1
        self.assertGreater(sum(1 for m in guests.values() if m == 1) / len(guests), 0.2)

    def test_anomaly_day_has_lower_first_attempt_approval(self):
        first = {}
        for c in sorted(self.gen.pg_calls, key=lambda c: c['at']):
            if c['kind'] == 'CONFIRM':
                first.setdefault(c['payment'], c)
        on = [c for c in first.values() if G.kst_date(c['at']) == G.ANOMALY_DATE]
        off = [c for c in first.values() if G.kst_date(c['at']) != G.ANOMALY_DATE]
        rate = lambda xs: sum(c['outcome'] == 'SUCCESS' for c in xs) / len(xs)
        self.assertGreater(rate(off), 0.88)
        # 설정은 장애일 승인 70%. 작은 구간이라 장애일 표본이 30건 남짓이어서 고정 기준 대신 평소와의 차이로 본다.
        self.assertLess(rate(on), rate(off) - 0.05, f'{rate(on):.3f} vs {rate(off):.3f} ({len(on)}건)')


class UpcomingBroadcastTest(unittest.TestCase):
    """run.sh web 의 예정 방송: 앞으로 7일, 소유자 상품만, 반복 실행해도 같은 행을 갱신하고 시작한 방송은 건드리지 않는다."""
    NOW = G.kst_ms(dt.date(2026, 11, 29), 16, 0)

    def setUp(self):
        gen = small()
        self.sellers = {}
        for p in gen.products:
            self.sellers.setdefault(p['seller'], []).append({'id': p['id'], 'skuId': p['id'], 'category': p['category']})
        self.plan = W.plan_upcoming(self.NOW, self.sellers)

    def test_slots_are_in_the_next_seven_days(self):
        times = [b['scheduled'] for b in self.plan]
        self.assertEqual(len(times), W.UPCOMING_COUNT)
        self.assertEqual(times, sorted(set(times)))
        self.assertTrue(all(self.NOW < t <= self.NOW + 8 * G.DAY for t in times))
        self.assertEqual(times[0], G.kst_ms(dt.date(2026, 11, 29), 20))

    def test_today_has_a_slot_even_after_the_last_regular_one(self):
        late = W.plan_upcoming(G.kst_ms(dt.date(2026, 11, 29), 21, 10), self.sellers)
        self.assertEqual(late[0]['scheduled'], G.kst_ms(dt.date(2026, 11, 29), 22))
        self.assertEqual(late[1]['scheduled'], G.kst_ms(dt.date(2026, 11, 30), 12))
        midnight = W.plan_upcoming(G.kst_ms(dt.date(2026, 11, 29), 23, 40), self.sellers)
        self.assertEqual(midnight[0]['scheduled'], G.kst_ms(dt.date(2026, 11, 30), 12))
        self.assertEqual(len(late), len(midnight), W.UPCOMING_COUNT)

    def test_owner_and_products(self):
        self.assertEqual([b['key'] for b in self.plan], [f'syn-up-{k}' for k in range(1, 15)])
        self.assertEqual(sum(b['seller'] == G.LOCAL_SELLER_ID for b in self.plan), len(W.LOCAL_SLOTS))
        for b in self.plan:
            own = {p['id'] for p in self.sellers[b['seller']]}
            ids = [p['id'] for p in b['products']]
            self.assertTrue(3 <= len(ids) <= 5 and len(set(ids)) == len(ids) and set(ids) <= own)
            self.assertTrue('합성' not in b['title'] and len(b['title']) <= 100)

    def test_rerun_keeps_keys_owners_and_products_and_only_moves_time(self):
        later = W.plan_upcoming(self.NOW + 2 * G.DAY, self.sellers)
        same = lambda plan: [(b['key'], b['seller'], b['thumbnail'], [p['id'] for p in b['products']]) for b in plan]
        self.assertEqual(same(later), same(self.plan))
        self.assertGreater(later[0]['scheduled'], self.plan[0]['scheduled'])

    def test_sql_upserts_only_unstarted_broadcasts(self):
        sql = W.upcoming_sql(self.plan, self.NOW)
        self.assertEqual(sql.count('ON CONFLICT (request_key) DO UPDATE'), 14)
        self.assertEqual(sql.count("WHERE broadcast.status = 'PREPARING' AND broadcast.seller_id = EXCLUDED.seller_id;"), 14)
        self.assertNotIn('SET seller_id', sql)               # 기존 방송·썸네일의 소유자는 바꾸지 않는다
        self.assertNotIn(', seller_id = EXCLUDED', sql)
        self.assertNotIn('started_at', sql)
        for line in sql.splitlines():
            if line.startswith(('DELETE FROM broadcast_product', 'INSERT INTO broadcast_product')):
                self.assertIn("status = 'PREPARING'", line)
        self.assertTrue(sql.startswith('\\set ON_ERROR_STOP on\nBEGIN;') and sql.rstrip().endswith('COMMIT;'))


class AttributionRuleTest(unittest.TestCase):
    """Live PaymentAttributionService: 같은 회원·같은 상품의 결제 전 24시간 안 마지막 클릭 방송에 귀속한다."""
    H = G.HOUR

    def test_last_click_within_window_wins(self):
        clicks = [(1, 10, 'm', 5, 0), (2, 11, 'm', 5, 3 * self.H), (3, 12, 'm', 5, 5 * self.H)]
        result = G.attribute([('o1', 'm', 5, 1000, 4 * self.H)], clicks)
        self.assertEqual(result, [('o1', 11, 'm', 5, 1000, 3 * self.H, 4 * self.H)])  # 결제 뒤 클릭(#3)은 보지 않는다

    def test_click_older_than_24h_is_not_attributed(self):
        clicks = [(1, 10, 'm', 5, 0)]
        self.assertEqual(G.attribute([('o1', 'm', 5, 1000, 24 * self.H + 1)], clicks), [])
        self.assertEqual(len(G.attribute([('o1', 'm', 5, 1000, 24 * self.H)], clicks)), 1)  # 경계 포함

    def test_other_member_or_product_is_not_attributed(self):
        clicks = [(1, 10, 'other', 5, 0), (2, 10, 'm', 6, 0)]
        self.assertEqual(G.attribute([('o1', 'm', 5, 1000, self.H)], clicks), [])

    def test_same_time_tie_breaks_by_higher_id(self):
        clicks = [(7, 10, 'm', 5, self.H), (9, 11, 'm', 5, self.H)]
        self.assertEqual(G.attribute([('o1', 'm', 5, 1, 2 * self.H)], clicks)[0][1], 11)


if __name__ == '__main__':
    unittest.main()
