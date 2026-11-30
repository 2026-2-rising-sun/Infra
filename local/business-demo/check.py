#!/usr/bin/env python3
"""데모 스택에 적재된 합성 데이터의 불변식(귀속·방송 시간 내 거래·쿠폰·상태 전이·방송 소유자·규모·지표 관계·롤업)을 확인하고
KPI 요약을 출력한다. 표준 라이브러리만 쓴다.

DB 는 데모 compose project(shoppinglive-business-demo)의 postgres 컨테이너 안 psql 로만 읽는다. 불변식이 하나라도 깨지면 종료 코드 1.
"""
import datetime as dt
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from generate import (ANOMALY_DATE, ATTRIBUTION_WINDOW, CAMPAIGN_DATE, DEFAULT_MEMBERS, KST, LARGE_BROADCASTS, LOCAL_SELLER_FIXED_DAYS,
                      LOCAL_SELLER_ID, LOCAL_SELLER_REGULAR,  # noqa: E402
                      LOCAL_USER_ID, PAID_STATUSES, attribute)

PROJECT = 'shoppinglive-business-demo'
COMPOSE = ['docker', 'compose', '-p', PROJECT, '-f', os.path.join(HERE, 'docker-compose.yml')]
SEP, NULL = '\x1f', '<NULL>'
PAID_SQL = "('" + "','".join(PAID_STATUSES) + "')"
EPOCH = "(extract(epoch from {})*1000)::bigint"


def guard():
    cid = subprocess.run(COMPOSE + ['ps', '-q', 'postgres'], capture_output=True, text=True, check=True).stdout.strip()
    if not cid:
        sys.exit('오류: 데모 postgres 컨테이너가 없다. ./run.sh up 을 먼저 실행한다.')
    label = subprocess.run(['docker', 'inspect', '-f', '{{ index .Config.Labels "com.docker.compose.project" }}/'
                            '{{ index .Config.Labels "shoppinglive.demo" }}', cid], capture_output=True, text=True, check=True).stdout.strip()
    if label != f'{PROJECT}/business':
        sys.exit(f'오류: 대상 컨테이너가 데모 스택이 아니다({label}). 실행을 거부한다.')


def execute(db, script):
    """여러 문장 SQL 을 데모 postgres 안 psql 로 실행한다."""
    r = subprocess.run(COMPOSE + ['exec', '-T', 'postgres', 'psql', '-X', '-q', '-U', 'demo', '-d', db, '-v', 'ON_ERROR_STOP=1', '-f', '-'],
                       input=script, capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f'SQL 실행 실패({db}): {r.stderr.strip()}')


def q(db, sql):
    r = subprocess.run(COMPOSE + ['exec', '-T', 'postgres', 'psql', '-X', '-U', 'demo', '-d', db, '-v', 'ON_ERROR_STOP=1', '-At',
                                  '-F', SEP, '-P', f'null={NULL}', '-c', sql], capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f'쿼리 실패({db}): {r.stderr.strip()}\n{sql}')
    rows = []
    for line in r.stdout.splitlines():
        rows.append(tuple(None if v == NULL else v for v in line.split(SEP)))
    return rows


def ms(col):
    return EPOCH.format(col)


def pct(a, b):
    return f'{100.0 * a / b:.1f}%' if b else '-'


def table(title, header, rows):
    print(f'\n### {title}')
    widths = [max(len(str(x)) for x in col) for col in zip(header, *rows)] if rows else [len(h) for h in header]
    print('| ' + ' | '.join(str(h).ljust(w) for h, w in zip(header, widths)) + ' |')
    print('|' + '|'.join('-' * (w + 2) for w in widths) + '|')
    for r in rows:
        print('| ' + ' | '.join(str(x).ljust(w) for x, w in zip(r, widths)) + ' |')


def kst_day(ms_value):
    return dt.datetime.fromtimestamp(int(ms_value) / 1000, KST).date()


class Checker:
    def __init__(self):
        self.failures = []
        self.results = []

    def expect(self, name, ok, detail=''):
        self.results.append((name, 'OK' if ok else 'FAIL', detail))
        if not ok:
            self.failures.append(name)

    # ------------------------------------------------------------ 불변식
    def load(self):
        self.groups = {r[1]: r for r in q('commercecore', f"""
            SELECT g.id, g.group_number, g.member_id, g.status, g.total_amount, g.discount_amount, g.payable_amount, g.coupon_id,
                   g.failure_reason, {ms('g.created_at')}, {ms('r.approved_at')}, r.payment_status, {ms('g.expires_at')}
              FROM payment_group g LEFT JOIN order_payment_relay r ON r.payment_group_id = g.id""")}
        self.orders = q('commercecore', f"""
            SELECT o.order_number, g.group_number, o.member_id, o.product_id_snapshot, o.payable_amount, o.status, o.total_amount,
                   o.discount_amount, o.unit_price, o.quantity, p.category
              FROM orders o JOIN payment_group g ON g.id = o.payment_group_id LEFT JOIN product p ON p.id = o.product_id_snapshot""")
        self.refund_sum = {r[0]: int(r[1]) for r in q('commercecore', """
            SELECT g.group_number, SUM(q.refund_amount) FROM refund_request q JOIN payment_group g ON g.id = q.payment_group_id
             WHERE q.status = 'SUCCESS' GROUP BY 1""")}
        self.payments = {r[0]: r for r in q('payment', f"""
            SELECT y.order_ref, y.status, y.amount, y.refunded_amount, y.buyer_id, y.pg_order_id, {ms('y.expires_at')},
                   COUNT(c.id) FILTER (WHERE c.kind = 'CONFIRM'),
                   COUNT(c.id) FILTER (WHERE c.kind = 'CONFIRM' AND c.outcome = 'DECLINED'),
                   COUNT(c.id) FILTER (WHERE c.kind IN ('CONFIRM','QUERY') AND c.outcome = 'SUCCESS')
              FROM payment y LEFT JOIN pg_call c ON c.payment_id = y.id GROUP BY y.id""")}
        self.as_of = int(q('payment', f"SELECT {ms('MAX(created_at)')} FROM payment")[0][0])
        self.clicks = [(int(r[0]), int(r[1]), r[2], int(r[3]), int(r[4])) for r in q('live', f"""
            SELECT id, broadcast_id, member_id, product_id, {ms('occurred_at')} FROM broadcast_interaction
             WHERE type IN ('PRODUCT_DETAIL_CLICK','PRODUCT_BUY_CLICK') AND member_id IS NOT NULL""")]
        self.attributed = q('live', f"""SELECT order_number, broadcast_id, member_id, product_id, amount, {ms('clicked_at')},
                                               {ms('paid_at')}, quantity, payment_group_number FROM broadcast_attributed_order""")
        self.window = q('live', f"""SELECT broadcast_id, order_number, payment_group_number, member_id, product_id, amount, quantity,
                                           {ms('paid_at')} FROM broadcast_window_order""")
        self.spans = {int(r[0]): (int(r[1]), int(r[2]))
                      for r in q('live', f"SELECT id, {ms('started_at')}, {ms('COALESCE(ended_at, now())')} FROM broadcast WHERE started_at IS NOT NULL")}
        self.links = [(int(r[0]), int(r[1])) for r in q('live', 'SELECT broadcast_id, product_id FROM broadcast_product')]
        self.owners = {int(r[0]): r[1] for r in q('live', 'SELECT id, seller_id FROM broadcast')}
        self.uses = q('live', f"SELECT promotion_id, member_id, payment_group_number, {ms('used_at')} FROM broadcast_promotion_coupon_use")
        self.claims = q('live', f"SELECT id, promotion_id, member_id, {ms('occurred_at')} FROM broadcast_interaction WHERE type = 'PROMOTION_CLAIM'")
        self.promo_coupon = {int(r[0]): json.loads(r[1]).get('couponPolicyId') for r in q('live', 'SELECT id, attributes FROM broadcast_promotion')}

    def check_attribution(self):
        paid = [(o[0], o[2], int(o[3]), int(o[4]), int(self.groups[o[1]][10])) for o in self.orders
                if self.groups[o[1]][3] in PAID_STATUSES]
        detail = {o[0]: (int(o[9]), o[1]) for o in self.orders}  # 주문 번호 -> (수량, 결제 묶음)
        expected = {r[0]: r + detail[r[0]] for r in attribute(paid, self.clicks, ATTRIBUTION_WINDOW)}
        actual = {r[0]: (r[0], int(r[1]), r[2], int(r[3]), int(r[4]), int(r[5]), int(r[6]), int(r[7]), r[8]) for r in self.attributed}
        missing = sorted(set(expected) - set(actual))
        extra = sorted(set(actual) - set(expected))
        wrong = sorted(k for k in set(expected) & set(actual) if expected[k] != actual[k])
        self.expect('귀속: 모든 귀속 행 = 같은 회원·상품의 24시간 이내 마지막 클릭 방송', not extra and not wrong,
                    f'잘못된 행 {len(wrong)}, 근거 없는 행 {len(extra)}')
        self.expect('귀속: 조건을 만족하는 결제 성공 주문은 모두 귀속됨', not missing, f'누락 {len(missing)} / 기대 {len(expected)}')

    def check_window_orders(self):
        linked = {}
        for bid, product in self.links:
            linked.setdefault(product, []).append(bid)
        expected = set()
        for o in self.orders:
            if self.groups[o[1]][3] not in PAID_STATUSES:
                continue
            paid = int(self.groups[o[1]][10])
            for bid in linked.get(int(o[3]), ()):
                if bid in self.spans and self.spans[bid][0] <= paid <= self.spans[bid][1]:   # 시작하지 않은 예정 방송 제외
                    expected.add((bid, o[0], o[1], o[2], int(o[3]), int(o[4]), int(o[9]), paid))
        actual = {(int(r[0]), r[1], r[2], r[3], int(r[4]), int(r[5]), int(r[6]), int(r[7])) for r in self.window}
        self.expect('방송 시간 내 거래: 연결 상품을 started_at <= 결제 <= ended_at 에 산 주문 전부, 그 외 없음', expected == actual,
                    f'누락 {len(expected - actual)}, 초과 {len(actual - expected)}, 행 {len(actual):,}')
        attributed = {r[0] for r in self.attributed}
        outside = len({r[1] for r in self.window} - attributed)
        self.expect('방송 시간 내 거래: 방송과 무관하게 방송 시간에 산 주문(귀속 없음)이 있음', outside > 0, f'{outside:,}건')

    def check_ownership(self):
        owner = {int(r[0]): r[1] for r in q('commercecore', 'SELECT id, seller_id FROM product WHERE deleted_at IS NULL')}
        unowned = sum(1 for seller in self.owners.values() if seller is None)
        self.expect('소유자: 모든 방송에 broadcast.seller_id 가 있음', unowned == 0, f'소유자 없음 {unowned} / {len(self.owners)}')
        foreign = sum(1 for bid, product in self.links if owner.get(product) is None or owner[product] != self.owners[bid])
        self.expect('소유자: 방송에 연결된 상품은 모두 소유 판매자의 (삭제되지 않은) 상품', foreign == 0, f'위반 연결 {foreign} / {len(self.links)}')
        sellers = {r[0] for r in q('member', "SELECT id FROM members WHERE role = 'SELLER'")} | {LOCAL_SELLER_ID}
        unknown = set(self.owners.values()) - sellers
        thumbnails = q('live', """SELECT COUNT(*) FROM broadcast b JOIN broadcast_thumbnail t ON t.id = b.thumbnail_id
                                   WHERE t.seller_id IS DISTINCT FROM b.seller_id""")[0][0]
        coupon_owner = {r[0]: r[1] for r in q('commercecore', 'SELECT id, seller_id FROM coupon_definition')}
        promos = q('live', 'SELECT broadcast_id, attributes FROM broadcast_promotion')
        coupons = sum(1 for bid, attributes in promos
                      if coupon_owner.get(json.loads(attributes).get('couponPolicyId')) != self.owners[int(bid)])
        self.expect('소유자: 판매자 계정이 있고 썸네일·방송 쿠폰의 판매자가 방송 소유자와 같음',
                    not unknown and thumbnails == '0' and coupons == 0,
                    f'계정 없는 소유자 {len(unknown)}, 다른 썸네일 {thumbnails}, 다른 쿠폰 {coupons}')
        # 비중은 시작한 방송 기준(run.sh web 이 넣는 예정 방송 제외)
        started = [self.owners[bid] for bid in self.spans]
        local = sum(1 for seller in started if seller == LOCAL_SELLER_ID)
        expected = len(LOCAL_SELLER_FIXED_DAYS) + LOCAL_SELLER_REGULAR + sum(1 for s in LARGE_BROADCASTS.values() if s == 0)
        self.expect(f'판매자: seller@local.test(수분결 담당자)가 시작한 방송이 {expected}개', local == expected,
                    f'{local} / {len(started)} ({pct(local, len(started))}), 예정 방송 {len(self.owners) - len(started)}, '
                    f'판매자 {len(set(owner.values()))}명, 상품 {len(owner)}')
        taken = q('member', f"""SELECT COUNT(*) FROM members WHERE id IN ('{LOCAL_SELLER_ID}', '{LOCAL_USER_ID}')
                               AND email NOT IN ('user@local.test', 'seller@local.test')""")[0][0]
        self.expect('회원: 로컬 테스트 계정 ID 는 비어 있거나 member-service 가 만든 그 계정', taken == '0', f'위반 {taken}')
        history = [q(db, 'SELECT COUNT(*) FILTER (WHERE success), COUNT(*) FILTER (WHERE NOT success) FROM flyway_schema_history')[0]
                   for db in ('member', 'live', 'commercecore', 'payment')]
        self.expect('스키마: 네 DB 모두 Flyway 이력이 있고 실패 없음', all(int(h[0]) > 0 and h[1] == '0' for h in history),
                    ', '.join(f'{h[0]}개' for h in history))

    def check_engagement(self):
        product_types = "('PRODUCT_IMPRESSION','PRODUCT_DETAIL_CLICK','PRODUCT_BUY_CLICK')"
        bad = q('live', f"""SELECT COUNT(*) FILTER (WHERE (type IN {product_types}) <> (product_id IS NOT NULL)),
                COUNT(*) FILTER (WHERE (type LIKE 'PROMOTION%') <> (promotion_id IS NOT NULL)),
                COUNT(*) FILTER (WHERE type LIKE 'ALERT%' AND member_id IS NULL) FROM broadcast_interaction""")[0]
        self.expect('상호작용: 새 유형은 상품·프로모션 없음, 알림은 회원만', bad == ('0', '0', '0'), f'{bad}')
        missing = q('live', """SELECT COUNT(*) FROM (SELECT DISTINCT broadcast_id, viewer_id FROM viewer_watch_minute
                EXCEPT SELECT broadcast_id, viewer_id FROM broadcast_interaction WHERE type = 'BROADCAST_ENTER') x""")[0][0]
        self.expect('입장: 시청 분이 있는 모든 (방송, 브라우저)에 BROADCAST_ENTER 가 있음', missing == '0', f'누락 {missing}')
        outside = q('live', """SELECT
              (SELECT COUNT(*) FROM broadcast_interaction i JOIN broadcast b ON b.id = i.broadcast_id
                WHERE i.type IN ('BROADCAST_ENTER','SHARE') AND (i.occurred_at < b.started_at OR i.occurred_at > b.ended_at + interval '1 second')),
              (SELECT COUNT(*) FROM broadcast_chat c JOIN broadcast b ON b.id = c.broadcast_id
                WHERE c.created_at < b.started_at OR c.created_at > b.ended_at),
              (SELECT COUNT(*) FROM viewer_watch_minute w JOIN broadcast b ON b.id = w.broadcast_id
                WHERE w.recorded_at < b.started_at OR w.recorded_at > b.ended_at
                   OR floor(extract(epoch FROM w.recorded_at - b.started_at) / 60) <> w.minute_offset),
              (SELECT COUNT(*) FROM (SELECT DISTINCT broadcast_id, member_id::text AS person FROM broadcast_chat) c
                WHERE NOT EXISTS (SELECT 1 FROM bi.viewer v WHERE v.broadcast_id = c.broadcast_id AND v.person = c.person))""")[0]
        self.expect('시각: 입장·공유·채팅·시청 분은 방송 시간 안, 채팅한 회원은 시청자', outside == ('0', '0', '0', '0'), f'{outside}')
        likes = q('live', """SELECT COUNT(*) FROM broadcast_like_aggregate a WHERE a.total <>
                (SELECT COUNT(*) FROM broadcast_member_like l WHERE l.broadcast_id = a.broadcast_id AND l.liked)""")[0][0]
        self.expect('좋아요: 방송별 합계 = liked 회원 수', likes == '0', f'불일치 {likes}')
        rollup = q('live', """SELECT (SELECT SUM(minutes) FROM bi.viewer) = (SELECT COUNT(*) FROM viewer_watch_minute),
              (SELECT SUM(cnt) FROM bi.hourly WHERE type <> 'CHAT') = (SELECT COUNT(*) FROM broadcast_interaction),
              (SELECT SUM(chat_count) FROM bi.broadcast) = (SELECT COUNT(*) FROM broadcast_chat),
              (SELECT SUM(attributed_amount) FROM bi.broadcast) = (SELECT SUM(amount) FROM broadcast_attributed_order),
              (SELECT SUM(window_amount) FROM bi.broadcast) = (SELECT SUM(amount) FROM broadcast_window_order),
              (SELECT COUNT(*) FROM bi.broadcast) = (SELECT COUNT(*) FROM broadcast WHERE started_at IS NOT NULL)""")[0]
        self.expect('롤업: bi 합계가 원본과 같음(시청 분·상호작용·채팅·귀속·방송 시간 내 거래·방송 수)', set(rollup) == {'t'}, f'{rollup}')

    def check_scale(self):
        members = int(q('member', "SELECT COUNT(*) FROM members WHERE role = 'USER' AND email LIKE '%@synthetic.invalid'")[0][0]) + 1
        scale = members / DEFAULT_MEMBERS
        r = q('live', """SELECT COUNT(*), SUM(browsers), MAX(peak_concurrent), COUNT(*) FILTER (WHERE peak_concurrent >= 30000)
                           FROM bi.broadcast""")[0]
        broadcasts, sessions, peak, large = int(r[0]), int(r[1]), int(r[2]), int(r[3])
        detail = f'회원 {members:,}, 방송 {broadcasts}, 시청 세션(방송×브라우저) {sessions:,}, 최대 동시 시청자 {peak:,}, 30,000 이상 방송 {large}'
        if scale < 1:
            self.expect('규모(축소 적재): 최대 동시 시청자가 30,000 × 회원 비율 이상', peak >= 30000 * scale, detail)
            return
        self.expect('규모: 방송 150~250, 시청 세션 60만~100만', 150 <= broadcasts <= 250 and 600_000 <= sessions <= 1_000_000, detail)
        months = q('live', """SELECT to_char(started_at AT TIME ZONE 'Asia/Seoul', 'YYYY-MM'), COUNT(*) FILTER (WHERE peak_concurrent >= 30000)
                                FROM bi.broadcast GROUP BY 1 ORDER BY 1""")
        self.expect('규모: 매월 1~2회 최대 동시 시청자 30,000 이상', all(1 <= int(n) <= 2 for _, n in months),
                    ', '.join(f'{m} {n}회' for m, n in months))

    def check_relations(self):
        def rates(sql):
            return [float(r[1]) for r in q('live', sql)]

        watch = rates("""SELECT CASE WHEN minutes <= 1 THEN 1 WHEN minutes <= 5 THEN 2 WHEN minutes <= 15 THEN 3 ELSE 4 END,
                                AVG(buyer::int) * 100 FROM bi.viewer WHERE member GROUP BY 1 ORDER BY 1""")
        self.expect('관계: 오래 볼수록 전환율이 높음', watch == sorted(watch), ' < '.join(f'{x:.2f}%' for x in watch))
        for name, column in (('채팅', 'chats > 0'), ('알림 신청', 'alert')):
            off, on = rates(f'SELECT {column}, AVG(buyer::int) * 100 FROM bi.viewer WHERE member GROUP BY 1 ORDER BY 1')
            self.expect(f'관계: {name} 회원의 전환율이 높음', on > off * 1.3, f'{on:.2f}% vs {off:.2f}%')
        basket = q('commercecore', f"""SELECT coupon_id IS NOT NULL, AVG(payable_amount) FROM payment_group
                                       WHERE status IN {PAID_SQL} GROUP BY 1 ORDER BY 1""")
        unused, used = float(basket[0][1]), float(basket[1][1])
        self.expect('관계: 쿠폰 사용 주문의 객단가가 다름(10% 이상)', abs(used - unused) / unused > 0.1, f'{used:,.0f}원 vs {unused:,.0f}원')

    def check_coupon_use(self):
        claims_by_member = {}
        for cid, promo, member, at in self.claims:
            claims_by_member.setdefault(member, []).append((int(at), int(cid), int(promo)))
        bad = 0
        for promo, member, number, used in self.uses:
            g = self.groups.get(number)
            has_claim = any(p == int(promo) and at <= int(used) for at, _, p in claims_by_member.get(member, []))
            if not (g and has_claim and g[2] == member and g[3] in PAID_STATUSES and g[7] == self.promo_coupon[int(promo)]
                    and int(g[10]) == int(used)):
                bad += 1
        self.expect('쿠폰 사용: 행마다 그 회원의 PROMOTION_CLAIM 이 있고 결제 성공 주문에 그 쿠폰이 쓰임', bad == 0, f'위반 {bad} / {len(self.uses)}')
        # 역방향: Live 소비자 규칙을 그대로 재현해 빠진 사용 기록이 없는지
        seen, expected = set(), set()
        for g in sorted((g for g in self.groups.values() if g[3] in PAID_STATUSES and g[7]), key=lambda g: (int(g[10]), int(g[0]))):
            for at, cid, promo in sorted((c for c in claims_by_member.get(g[2], []) if c[0] <= int(g[10])), reverse=True):
                if (self.promo_coupon.get(promo) or '').lower() == g[7].lower():
                    if (promo, g[2]) not in seen:
                        seen.add((promo, g[2]))
                        expected.add((promo, g[2], g[1]))
                    break
        actual = {(int(p), m, n) for p, m, n, _ in self.uses}
        self.expect('쿠폰 사용: 방송 쿠폰을 쓴 결제 성공 주문은 모두 기록됨', expected == actual,
                    f'누락 {len(expected - actual)}, 초과 {len(actual - expected)}')

    def check_states(self):
        items = {}
        for o in self.orders:
            items.setdefault(o[1], []).append(o)
        bad = {}
        for number, g in self.groups.items():
            status, payable = g[3], int(g[6])
            y = self.payments.get(number)
            st = {o[5] for o in items.get(number, [])}
            problems = []
            if y is None:
                problems.append('결제 없음')
            else:
                p_status, amount, refunded, buyer, pg_order, expires = y[1], int(y[2]), int(y[3]), y[4], y[5], int(y[6])
                confirms, declined, success = int(y[7]), int(y[8]), int(y[9])
                if amount != payable or buyer != g[2] or pg_order != number + '-1':
                    problems.append('결제 금액·구매자·결제창 불일치')
                if refunded != self.refund_sum.get(number, 0):
                    problems.append('환불액 불일치')
                rule = {
                    'PAID': st == {'PAID'} and g[11] == 'APPROVED' and p_status == 'APPROVED' and success == 1,
                    'PARTIALLY_REFUNDED': st == {'PAID', 'REFUNDED'} and p_status == 'PARTIALLY_REFUNDED' and success == 1,
                    'REFUNDED': st == {'REFUNDED'} and p_status == 'REFUNDED' and refunded == amount and success == 1,
                    'FAILED': st == {'FAILED'} and g[8] == 'PAYMENT_FAILED' and g[11] == 'DECLINED' and declined >= 1 and success == 0
                              and (p_status == 'CANCELED' or (p_status == 'CREATED' and expires > self.as_of)),
                    'EXPIRED': st == {'EXPIRED'} and g[8] == 'EXPIRED' and p_status == 'CANCELED' and confirms == 0,
                    'PENDING_PAYMENT': st == {'PENDING_PAYMENT'} and p_status == 'CREATED' and confirms == 0,
                    'PAYMENT_CONFIRMING': st == {'PAYMENT_CONFIRMING'} and p_status in ('UNKNOWN', 'APPROVING') and success == 0,
                    # run.sh web 으로 commercecore 를 띄우면 처리 기한이 지난 결과 불명 결제(생성기의 2건)를 Core 가 보상 대기로 바꾼다.
                    'COMPENSATION_PENDING': st == {'COMPENSATION_PENDING'} and g[11] == 'UNKNOWN' and p_status == 'UNKNOWN' and success == 0,
                }.get(status, False)
                if not rule:
                    problems.append(f'상태 조합 {status}/{sorted(st)}/{g[11]}/{p_status}')
            for o in items.get(number, []):
                if int(o[4]) != int(o[6]) - int(o[7]):
                    problems.append('주문 payable != total - discount')
            if sum(int(o[6]) for o in items.get(number, [])) != int(g[4]):
                problems.append('묶음 합계 불일치')
            for p in problems:
                bad[p] = bad.get(p, 0) + 1
        self.expect('상태: 주문서·주문 항목·relay·Payment 결제·PG 호출 상태 조합이 Core·Payment 전이 규칙과 맞음', not bad,
                    ', '.join(f'{k} {v}건' for k, v in bad.items()))
        coupons = q('commercecore', f"""SELECT COUNT(*) FILTER (WHERE m.status = 'USED' AND (g.id IS NULL OR g.status NOT IN {PAID_SQL}
                                               OR g.coupon_id <> m.coupon_id)),
                                               COUNT(*) FILTER (WHERE m.status = 'RESERVED' AND NOT EXISTS (SELECT 1 FROM payment_group a
                                               WHERE a.member_id = m.member_id AND a.coupon_id = m.coupon_id
                                               AND a.status IN ('PENDING_PAYMENT','PAYMENT_CONFIRMING')))
                                          FROM member_coupon m LEFT JOIN payment_group g ON g.id = m.used_payment_group_id""")[0]
        self.expect('쿠폰: USED 회원 쿠폰은 결제 완료 묶음에 연결, RESERVED 는 진행 중 묶음에만', coupons == ('0', '0'), f'{coupons}')

    def check_markers(self):
        core = q('commercecore', f"""SELECT
              (SELECT COUNT(*) FROM payment_group WHERE group_number NOT LIKE 'SYN-PG-%'
                 OR (member_id NOT LIKE '5e5e5e5e-%' AND member_id <> '{LOCAL_USER_ID}')),
              (SELECT COUNT(*) FROM orders WHERE order_number NOT LIKE 'SYN-OD-%'),
              (SELECT COUNT(*) FROM product WHERE (seller_id NOT LIKE '5e5e5e5e-%' AND seller_id <> '{LOCAL_SELLER_ID}'))""")[0]
        live = q('live', f"""SELECT (SELECT COUNT(*) FROM broadcast WHERE request_key NOT LIKE 'syn-%'),
              (SELECT COUNT(*) FROM viewer_watch_minute WHERE viewer_id::text NOT LIKE '5e5e5e5e-%'
                 OR (member_id IS NOT NULL AND member_id NOT LIKE '5e5e5e5e-%' AND member_id <> '{LOCAL_USER_ID}'))""")[0]
        pay = q('payment', "SELECT COUNT(*) FROM payment WHERE order_ref NOT LIKE 'SYN-PG-%' OR order_ref !~ '^[A-Za-z0-9_-]{6,50}$'")[0]
        self.expect('표식: 모든 행이 합성 표식(5e5e5e5e-·SYN-·syn-, 로컬 테스트 계정 ID 예외)을 가짐', set(core + live + pay) == {'0'},
                    f'core {core}, live {live}, payment {pay}')

    # ------------------------------------------------------------ KPI
    def kpis(self):
        anomaly = ANOMALY_DATE.isoformat()
        rows = q('payment', f"""
            WITH c AS (SELECT c.*, (c.requested_at AT TIME ZONE 'Asia/Seoul')::date AS d,
                              ROW_NUMBER() OVER (PARTITION BY c.payment_id ORDER BY c.id) AS n
                         FROM pg_call c WHERE c.kind = 'CONFIRM'),
                 y AS (SELECT y.status, (y.created_at AT TIME ZONE 'Asia/Seoul')::date AS d FROM payment y
                        WHERE y.status IN ('APPROVED','PARTIALLY_REFUNDED','REFUNDED','CANCELED'))
            SELECT x.scope,
                   (SELECT COUNT(*) FILTER (WHERE outcome = 'SUCCESS') FROM c WHERE n = 1 AND (d = '{anomaly}') = x.anom),
                   (SELECT COUNT(*) FROM c WHERE n = 1 AND (d = '{anomaly}') = x.anom),
                   (SELECT COUNT(*) FILTER (WHERE outcome = 'SUCCESS') FROM c WHERE (d = '{anomaly}') = x.anom),
                   (SELECT COUNT(*) FROM c WHERE (d = '{anomaly}') = x.anom),
                   (SELECT COUNT(*) FILTER (WHERE status <> 'CANCELED') FROM y WHERE (d = '{anomaly}') = x.anom),
                   (SELECT COUNT(*) FROM y WHERE (d = '{anomaly}') = x.anom)
              FROM (VALUES ('11-10 제외', false), ('11-10 하루', true)) x(scope, anom)""")
        table('결제 승인 성공률', ['구간', '첫 승인 호출 성공(스펙 92%)', '시도 기준(pg_call CONFIRM, 패널 #40)', '결제 기준(패널 #4, 만료 포함)'],
              [(r[0], pct(int(r[1]), int(r[2])), pct(int(r[3]), int(r[4])), pct(int(r[5]), int(r[6]))) for r in rows])
        codes = q('payment', f"""SELECT outcome, COALESCE(result_code, '(코드 없음)'),
                    COUNT(*) FILTER (WHERE (requested_at AT TIME ZONE 'Asia/Seoul')::date = '{anomaly}'),
                    COUNT(*) FILTER (WHERE (requested_at AT TIME ZONE 'Asia/Seoul')::date <> '{anomaly}')
                    FROM pg_call WHERE kind = 'CONFIRM' AND outcome <> 'SUCCESS' GROUP BY 1, 2 ORDER BY 3 DESC, 4 DESC""")
        table('승인 실패 사유 (CONFIRM 호출)', ['결과', '사유 코드', '11-10 하루', '그 외 전체'], codes)

        g = q('commercecore', f"""
            WITH g AS (SELECT g.*, EXISTS (SELECT 1 FROM refund_request q WHERE q.payment_group_id = g.id AND q.status = 'SUCCESS') AS refunded,
                              (g.created_at AT TIME ZONE 'Asia/Seoul')::date >= '{CAMPAIGN_DATE}' AS camp FROM payment_group g)
            SELECT CASE WHEN camp THEN '캠페인 후(10-15~)' ELSE '캠페인 전' END,
                   COUNT(*) FILTER (WHERE status IN {PAID_SQL}),
                   ROUND(AVG(payable_amount) FILTER (WHERE status IN {PAID_SQL})),
                   COUNT(*) FILTER (WHERE status IN {PAID_SQL} AND refunded),
                   COUNT(*) FILTER (WHERE status = 'EXPIRED'),
                   COUNT(*) FILTER (WHERE status NOT IN ('PENDING_PAYMENT','PAYMENT_CONFIRMING','COMPENSATION_PENDING'))
              FROM g GROUP BY camp ORDER BY camp""")
        prem = {r[0]: r for r in q('commercecore', f"""
            SELECT (o.created_at AT TIME ZONE 'Asia/Seoul')::date >= '{CAMPAIGN_DATE}', SUM(o.payable_amount) FILTER (WHERE o.unit_price >= 50000),
                   SUM(o.payable_amount) FROM orders o JOIN payment_group g ON g.id = o.payment_group_id WHERE g.status IN {PAID_SQL} GROUP BY 1""")}
        rows = []
        for r in g:
            key = 't' if r[0].startswith('캠페인 후') else 'f'
            rows.append((r[0], r[1], f'{int(r[2]):,}원', pct(int(prem[key][1]), int(prem[key][2])), pct(int(r[3]), int(r[1])),
                         pct(int(r[4]), int(r[5]))))
        if len(g) == 2:
            uplift = 100.0 * (int(g[1][2]) - int(g[0][2])) / int(g[0][2])
            rows.append(('객단가 변화', '', f'{uplift:+.1f}%', '', '', ''))
        table('캠페인 효과·가드레일 (결제 완료 묶음)', ['구간', '결제 완료', '객단가(쿠폰 후)', '5만원↑ 매출 비중', '취소·환불율(건수)', '만료율'], rows)

        live = {r[0]: r for r in q('live', """
            SELECT to_char(started_at AT TIME ZONE 'Asia/Seoul', 'YYYY-MM'), COUNT(*), SUM(viewers) FROM bi.broadcast GROUP BY 1 ORDER BY 1""")}
        core = q('commercecore', f"""
            SELECT to_char(created_at AT TIME ZONE 'Asia/Seoul', 'YYYY-MM'), COUNT(*) FILTER (WHERE status IN {PAID_SQL}),
                   SUM(payable_amount) FILTER (WHERE status IN {PAID_SQL}), COUNT(DISTINCT (created_at AT TIME ZONE 'Asia/Seoul')::date)
              FROM payment_group GROUP BY 1 ORDER BY 1""")
        rows, prev = [], None
        for m, paid, revenue, days in core:
            b = live.get(m, (m, 0, 0))
            per_day = int(paid) / int(days)
            viewers_per_b = int(b[2]) / int(b[1]) if int(b[1]) else 0
            if prev:
                growth_o = f'{100.0 * (per_day - prev[0]) / prev[0]:+.1f}%'
                growth_v = f'{100.0 * (viewers_per_b - prev[1]) / prev[1]:+.1f}%' if prev[1] else '-'
            else:
                growth_o = growth_v = '-'
            rows.append((m, days, b[1], round(viewers_per_b), growth_v, paid, f'{per_day:.1f}', growth_o, f'{int(revenue):,}'))
            prev = (per_day, viewers_per_b)
        table('월별 성장 (11월은 28일까지라 일평균으로 비교)', ['월', '일수', '방송', '방송당 시청자', '전월 대비', '결제 완료', '일평균',
                                                  '전월 대비(일평균)', '결제 금액'], rows)

        paid_items = [o for o in self.orders if self.groups[o[1]][3] in PAID_STATUSES]
        attributed = {r[0] for r in self.attributed}
        attr_amount = sum(int(r[4]) for r in self.attributed)
        anon_clicks = int(q('live', "SELECT COUNT(*) FROM broadcast_interaction WHERE type IN ('PRODUCT_DETAIL_CLICK','PRODUCT_BUY_CLICK') "
                                    "AND member_id IS NULL")[0][0])
        late = sum(1 for r in self.attributed if int(r[6]) - int(r[5]) > 3600 * 1000)
        table('방송 귀속(L3)', ['항목', '값'], [
            ('결제 완료 주문 항목 중 방송 귀속', f'{len(attributed)} / {len(paid_items)} ({pct(len(attributed), len(paid_items))})'),
            ('귀속 금액 / 결제 완료 금액', pct(attr_amount, sum(int(o[4]) for o in paid_items))),
            ('귀속 중 클릭 후 1시간 넘어 결제', f'{late}건'),
            ('비로그인 상품 클릭(귀속 불가)', f'{anon_clicks}건'),
            ('쿠폰 사용 기록 / 발급(회원×프로모션)', f'{len(self.uses)} / {len(self.claims)} ({pct(len(self.uses), len(self.claims))})'),
        ])

        r = q('live', """SELECT ROUND(AVG(minutes), 1), ROUND(100.0 * COUNT(*) FILTER (WHERE minutes >= 2) / COUNT(*), 1),
                                ROUND(100.0 * COUNT(*) FILTER (WHERE minutes <= 2) / COUNT(*), 1) FROM bi.viewer""")[0]
        sat = q('live', """SELECT EXTRACT(dow FROM started_at AT TIME ZONE 'Asia/Seoul') = 6, ROUND(AVG(viewers))
                             FROM bi.broadcast GROUP BY 1 ORDER BY 1""")
        login = q('live', "SELECT ROUND(100.0 * COUNT(*) FILTER (WHERE NOT member) / COUNT(*), 1) FROM bi.viewer")[0][0]
        ctr = q('live', """SELECT ROUND(100.0 * COUNT(*) FILTER (WHERE type = 'PRODUCT_DETAIL_CLICK') / COUNT(*) FILTER (WHERE type = 'PRODUCT_IMPRESSION'), 2),
                                  ROUND(100.0 * COUNT(*) FILTER (WHERE type = 'PRODUCT_BUY_CLICK') / COUNT(*) FILTER (WHERE type = 'PRODUCT_IMPRESSION'), 2),
                                  ROUND(100.0 * COUNT(*) FILTER (WHERE type = 'PROMOTION_CLOSE') / COUNT(*) FILTER (WHERE type = 'PROMOTION_IMPRESSION'), 1),
                                  ROUND(100.0 * COUNT(*) FILTER (WHERE type = 'PROMOTION_CLICK') / COUNT(*) FILTER (WHERE type = 'PROMOTION_IMPRESSION'), 1)
                             FROM broadcast_interaction""")[0]
        table('시청·반응(L1·L2·L4)', ['항목', '값'], [
            ('평균 시청(분) / 1분 잔존율 / 2분 안 이탈', f'{r[0]} / {r[1]}% / {r[2]}%'),
            ('방송당 시청자 평일 / 토요일', ' / '.join(x[1] for x in sat)),
            ('비로그인 시청자 비중', f'{login}%'),
            ('상세 클릭률 / 바로 구매 클릭률 (노출 대비)', f'{ctr[0]}% / {ctr[1]}%'),
            ('프로모션 X 닫기 / 클릭 (노출 대비)', f'{ctr[2]}% / {ctr[3]}%'),
        ])

        refunds = q('commercecore', f"""
            WITH o AS (SELECT o.*, p.category, EXISTS (SELECT 1 FROM refund_target_order t JOIN refund_request q ON q.id = t.refund_request_id
                         WHERE t.order_id = o.id AND q.status = 'SUCCESS') AS refunded
                         FROM orders o JOIN product p ON p.id = o.product_id_snapshot WHERE o.status IN {PAID_SQL})
            SELECT '전체', COUNT(*), ROUND(100.0 * COUNT(*) FILTER (WHERE refunded) / COUNT(*), 1) FROM o
            UNION ALL SELECT '10만원 이상', COUNT(*), ROUND(100.0 * COUNT(*) FILTER (WHERE refunded) / NULLIF(COUNT(*), 0), 1) FROM o WHERE unit_price >= 100000
            UNION ALL SELECT 'FASHION', COUNT(*), ROUND(100.0 * COUNT(*) FILTER (WHERE refunded) / NULLIF(COUNT(*), 0), 1) FROM o WHERE category = 'FASHION'
            UNION ALL SELECT '그 외', COUNT(*), ROUND(100.0 * COUNT(*) FILTER (WHERE refunded) / NULLIF(COUNT(*), 0), 1) FROM o
                       WHERE unit_price < 100000 AND category <> 'FASHION'""")
        table('환불율 (결제 완료 주문 항목, 결제 1~7일 후 환불)', ['구분', '항목 수', '환불율 %'], refunds)
        bands = q('commercecore', f"""
            SELECT CASE WHEN unit_price < 10000 THEN '1 1만원 미만' WHEN unit_price < 50000 THEN '2 1만~5만원'
                        WHEN unit_price < 100000 THEN '3 5만~10만원' ELSE '4 10만원 이상' END,
                   COUNT(*), SUM(payable_amount) FROM orders WHERE status IN {PAID_SQL} GROUP BY 1 ORDER BY 1""")
        total_n, total_a = sum(int(b[1]) for b in bands), sum(int(b[2]) for b in bands)
        table('가격대별 (결제 완료 주문 항목)', ['가격대', '주문 비중', '매출 비중'],
              [(b[0][2:], pct(int(b[1]), total_n), pct(int(b[2]), total_a)) for b in bands])
        unknown = q('payment', "SELECT (SELECT COUNT(*) FROM pg_call WHERE outcome = 'UNKNOWN'), "
                               "(SELECT COUNT(*) FROM payment WHERE status = 'UNKNOWN'), (SELECT COUNT(*) FROM refund WHERE status = 'UNKNOWN')")[0]
        table('결과 불명(UNKNOWN)', ['PG 호출 UNKNOWN', '지금 UNKNOWN 결제', '지금 UNKNOWN 환불'], [unknown])

    def run(self):
        guard()
        self.load()
        self.check_attribution()
        self.check_window_orders()
        self.check_ownership()
        self.check_engagement()
        self.check_scale()
        self.check_relations()
        self.check_coupon_use()
        self.check_states()
        self.check_markers()
        table('불변식', ['검사', '결과', '내용'], self.results)
        self.kpis()
        print(f'\n불변식 {len(self.results)}개 중 실패 {len(self.failures)}개')
        return 1 if self.failures else 0


if __name__ == '__main__':
    sys.exit(Checker().run())
