#!/usr/bin/env python3
"""비즈니스 지표(06 대시보드·판매자 방송통계)용 대규모 합성 데이터 생성기. Python 3 표준 라이브러리만 쓴다.

같은 --seed·--start·--end·--members 이면 항상 같은 결과가 나온다(결정적). 결과는 테이블별 COPY 본문(out/data/<db>.<table>.tsv)이고
`--emit <db>` 가 그 DB 의 적재 SQL 을 표준 출력으로 이어 붙인다. run.sh 가 데모 스택(compose project shoppinglive-business-demo)에만
적재한다. 모든 행은 합성이며 다음 표식을 단다(로컬 테스트 계정 user@local.test·seller@local.test 의 ID 만 예외).

  회원·판매자·브라우저·쿠폰 UUID  5e5e5e5e- 접두
  결제 묶음 번호               SYN-PG-<uuid>   (Payment order_ref 규칙 ^[A-Za-z0-9_-]{6,50}$ 만족)
  주문 번호                    SYN-OD-yyyyMMdd-NNNNNN
  방송·프로모션 request_key     syn-b-N, syn-p-N
  화면에 보이는 이름(방송 제목·상품명·쿠폰명·닉네임)에는 표식을 달지 않는다.

흐름: 알림 신청 → 입장 → 분 단위 시청 → 상품 노출 → 상세/바로 구매 클릭 → 채팅·좋아요·공유 → 주문서 → 결제 → (환불),
프로모션 노출 → X 닫기 / 클릭 → 발급 → 쿠폰 사용. 결제 결과는 Core·Payment 코드의 상태 전이를 따른다.
페르소나: 알림 충성(시작과 동시 입장)·지나가는 비회원(1분 내 이탈)·쿠폰 대기·채팅/좋아요 참여·여러 상품 비교·일반.
"""
import argparse
import bisect
import datetime as dt
import hashlib
import heapq
import json
import math
import os
import random
import shutil
import struct
import sys
import time
import uuid
import zlib

KST = dt.timezone(dt.timedelta(hours=9))
UTC = dt.timezone.utc
EPOCH = dt.datetime(1970, 1, 1, tzinfo=UTC)
SEC = 1000
MIN = 60 * SEC
HOUR = 60 * MIN
DAY = 24 * HOUR
NULL = r'\N'


def name_uuid(name):
    """Java UUID.nameUUIDFromBytes (MD5, version 3). Member LocalTestAccounts 의 계정 ID 규칙."""
    raw = bytearray(hashlib.md5(name.encode()).digest())
    raw[6] = (raw[6] & 0x0F) | 0x30
    raw[8] = (raw[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(raw)))


LOCAL_USER_ID = name_uuid('shoppinglive-local-user')
LOCAL_SELLER_ID = name_uuid('shoppinglive-local-seller')

CATEGORIES = ['FASHION', 'BEAUTY', 'FOOD', 'LIVING', 'DIGITAL', 'KIDS', 'ETC']
CATEGORY_KO = {'FASHION': '패션', 'BEAUTY': '뷰티', 'FOOD': '식품', 'LIVING': '리빙', 'DIGITAL': '디지털', 'KIDS': '키즈', 'ETC': '기타'}
CATEGORY_COLOR = {'FASHION': (94, 84, 142), 'BEAUTY': (214, 102, 132), 'FOOD': (205, 133, 63), 'LIVING': (72, 136, 115),
                  'DIGITAL': (64, 105, 160), 'KIDS': (226, 170, 60), 'ETC': (120, 120, 128)}
NOUNS = {
    'FASHION': ['캐시미어 니트', '울 코트', '데님 팬츠', '레더 스니커즈', '실크 스카프', '패딩 점퍼', '린넨 셔츠'],
    'BEAUTY': ['수분 앰플', '비타민 세럼', '선크림', '쿠션 팩트', '립 틴트', '클렌징 오일', '시카 크림'],
    'FOOD': ['한우 선물세트', '제철 사과', '유기농 그래놀라', '콜드브루 원액', '견과 믹스', '김치 세트', '수제 잼'],
    'LIVING': ['극세사 이불', '무선 청소기 필터', '향초', '스텐 냄비', '수납 박스', '디퓨저', '호텔 수건'],
    'DIGITAL': ['무선 이어폰', '태블릿', '스마트워치', '기계식 키보드', '포터블 SSD', '블루투스 스피커', '로봇 청소기'],
    'KIDS': ['유아 내복', '원목 블록', '아기 물티슈', '키즈 우비', '그림책 세트', '이유식 용기', '보행기'],
    'ETC': ['반려견 간식', '캠핑 의자', '요가 매트', '여행용 파우치', '문구 세트', '차량용 방향제', '화분'],
}
# 상품 종류별 그럴듯한 가격 범위(원). 실제 가격은 가격대(BANDS)와 겹치는 구간에서 고른다.
NOUN_PRICE = {
    '캐시미어 니트': (59000, 189000), '울 코트': (129000, 399000), '데님 팬츠': (39000, 99000), '레더 스니커즈': (69000, 189000),
    '실크 스카프': (29000, 89000), '패딩 점퍼': (99000, 349000), '린넨 셔츠': (29000, 79000),
    '수분 앰플': (19000, 49000), '비타민 세럼': (15000, 45000), '선크림': (9900, 29000), '쿠션 팩트': (19000, 45000),
    '립 틴트': (8900, 19000), '클렌징 오일': (12000, 32000), '시카 크림': (15000, 38000),
    '한우 선물세트': (89000, 299000), '제철 사과': (19000, 49000), '유기농 그래놀라': (6900, 16900), '콜드브루 원액': (9900, 24900),
    '견과 믹스': (12900, 29900), '김치 세트': (19900, 49900), '수제 잼': (5900, 12900),
    '극세사 이불': (39000, 129000), '무선 청소기 필터': (9900, 29000), '향초': (12000, 39000), '스텐 냄비': (29000, 99000),
    '수납 박스': (5900, 19900), '디퓨저': (15000, 45000), '호텔 수건': (19900, 49900),
    '무선 이어폰': (49000, 299000), '태블릿': (299000, 899000), '스마트워치': (99000, 499000), '기계식 키보드': (59000, 199000),
    '포터블 SSD': (79000, 259000), '블루투스 스피커': (39000, 299000), '로봇 청소기': (199000, 899000),
    '유아 내복': (9900, 29000), '원목 블록': (19000, 59000), '아기 물티슈': (9900, 24900), '키즈 우비': (19000, 49000),
    '그림책 세트': (29000, 89000), '이유식 용기': (9900, 29900), '보행기': (39000, 129000),
    '반려견 간식': (5900, 19900), '캠핑 의자': (29000, 129000), '요가 매트': (19000, 69000), '여행용 파우치': (9900, 29900),
    '문구 세트': (5900, 19900), '차량용 방향제': (6900, 19900), '화분': (9900, 49000),
}
ADJ = ['데일리', '프리미엄', '시그니처', '베이직', '라이트', '오리지널', '에센셜', '스페셜']
# 판매자 1..29 의 상점 이름. 0번(seller@local.test)은 스킨케어 브랜드 '수분결'의 담당자다(LOCAL_BRAND).
STORES = ['어반클로젯', '모던무드', '데일리룩', '글로우랩', '스킨노트', '퓨어포뮬러', '한상차림', '팜투테이블', '오늘의간식',
          '리빙하우스', '살림공방', '홈앤코지', '테크스퀘어', '디지털플러스', '가젯샵', '꼬마숲', '베이비노리', '리틀스텝',
          '펫앤라이프', '캠핑나루', '요가하우스', '트래블킷', '문구상회', '그린가든', '포레스트몰', '블루마켓', '하루상점',
          '라이프셀렉트', '마켓온']


# 홈 브랜드 광고 띠 배너 2개(Frontend brandBanners.ts 의 수분결·코지홈). 홈에는 상단(추천 상품 아래)·하단(Today's Brand 아래)
# 두 자리가 있고, 위치 효과를 브랜드 효과와 나눠 보려고 매주 두 배너의 자리를 맞바꿔 건 것으로 만든다.
BRAND_ADS = [('sugyeol', '수분결 · 단계별 피부 보습', 1.1, 1.15), ('cozyhome', '코지홈 · 포근한 겨울 침실', 0.9, 0.85)]  # (키, 제목, 클릭률 배수, 전환 배수)
AD_POSITIONS = {'TOP': (0.78, 0.015), 'BOTTOM': (0.46, 0.008)}   # 자리: (홈 방문 대비 노출 비율, 기준 클릭률)
# Today's Brand 기획전 배너(Frontend mockPromotions.ts). 한 페이지 2장, 최대 3페이지이고 새로 시작한 기획전이 앞 페이지에 온다.
# 기획전마다 3주씩 걸리고 며칠 간격으로 바뀐다. 소재는 처음에 잘 눌리다가 날이 갈수록 덜 눌린다(피로도).
EXHIBITION_ADS = [
    ('winter-moisture', '겨울 보습 기획전'), ('winter-outer', '겨울 아우터 기획전'), ('strawberry', '딸기 간식 선물전'),
    ('camping', '캠핑 준비 기획전'), ('wireless-audio', '무선 음향 기획전'), ('winter-appliance', '겨울 가전 특가전'),
    ('lip-color', '벨벳 립 컬러전'), ('cleansing-week', '약산성 클렌징 위크'), ('body-care', '포근한 바디케어'),
    ('meat-seafood', '한돈 수산 대전'), ('easy-meal', '든든한 겨울 간편식'), ('home-cafe', '홈카페 위크'),
    ('kitchen-setup', '주방 살림 장만'), ('cozy-home', '포근한 겨울 집꾸미기'), ('clean-house', '연말 대청소 살림템'),
    ('kids-play', '아이와 함께 놀이전'), ('pet-winter', '반려동물 겨울나기'), ('mobile-charge', '충전, 모바일 액세서리'),
    ('desk-setup', '데스크 셋업 기획전'), ('men-daily', '남성 데일리룩'), ('bag-shoes', '출근길 가방, 신발'),
]
EXHIBITION_PAGES = {'P1': 0.62, 'P2': 0.30, 'P3': 0.15}   # 페이지: 홈 방문 대비 카드 노출 비율
EXHIBITION_CTR = 0.025
EXHIBITION_CONVERSION = 0.08
HOME_VISITS = 40_000          # 회원 20만 기준 하루 홈 방문(성장·토요일 배수 전)
AD_CONVERSION = 0.05          # 로그인 클릭자 중 24시간 안 주문 비율의 기준값
AD_MEMBER_SHARE = 0.55        # 클릭 중 로그인 회원 비율


def store_name(seller_no):
    return LOCAL_BRAND if seller_no == 0 else STORES[(seller_no - 1) % len(STORES)]

# 가격대: (하한, 상한, 상품 비중, 반올림 단위)
BANDS = [(3900, 9900, 0.30, 100), (12000, 49000, 0.40, 1000), (52000, 98000, 0.20, 1000), (109000, 399000, 0.10, 1000)]
BAND_CATEGORY_WEIGHTS = [
    {'FOOD': 3, 'BEAUTY': 2, 'KIDS': 2, 'LIVING': 1.5, 'ETC': 1.5, 'FASHION': 0.5, 'DIGITAL': 0.3},
    {'FASHION': 3, 'BEAUTY': 2.5, 'LIVING': 2, 'KIDS': 1.5, 'FOOD': 1.5, 'DIGITAL': 1, 'ETC': 1},
    {'FASHION': 2.5, 'DIGITAL': 2.5, 'LIVING': 2, 'BEAUTY': 1, 'KIDS': 1, 'FOOD': 0.3, 'ETC': 0.5},
    {'DIGITAL': 4, 'FASHION': 2, 'LIVING': 1.5, 'BEAUTY': 0.3, 'ETC': 0.3, 'KIDS': 0.1, 'FOOD': 0.1},
]
PRICE_CLICK = [1.4, 1.0, 0.7, 0.45]          # 가격이 낮을수록 클릭이 많다
CATEGORY_CONVERSION = {'BEAUTY': 1.3, 'FOOD': 1.3, 'DIGITAL': 0.7}  # 일반 주문 가중·전환 배수(없으면 1)
POSITION_FACTOR = [1.0, 0.8, 0.65, 0.55, 0.47, 0.41, 0.36, 0.32, 0.29, 0.26, 0.24, 0.22]

DEFAULT_MEMBERS = 200_000
N_SELLERS = 30                               # 0번이 seller@local.test
N_PRODUCTS = 600
# seller@local.test 페르소나: 스킨케어 브랜드 '수분결' 담당자. 뷰티 상품만 팔고, 기간 동안 라이브를 11번 했다
# (정기 8번은 약 2주 간격 저녁, 11/21 브랜드 데이 대형 1번, 판매자 콘솔 비교용 최근 2번).
LOCAL_BRAND = '수분결'
LOCAL_SELLER_PRODUCTS = 24
LOCAL_SELLER_REGULAR = 8
ORDER_SHEET_TTL = 10 * MIN                   # commerce.order.expiration.duration PT10M
PROCESSING_TTL = 600 * SEC                   # PaymentGroup.beginProcessing +600s
ATTRIBUTION_WINDOW = 24 * HOUR               # live.analytics.attribution-window PT24H
COMMISSION = '0.1000'                        # commerce.commission-rate 0.1
PAID_STATUSES = ('PAID', 'PARTIALLY_REFUNDED', 'REFUNDED', 'CANCEL_PENDING')

# 회원 페르소나(0 일반, 1 알림 충성, 2 채팅·좋아요 참여, 3 쿠폰 대기, 4 비교 구매). GUEST·BOUNCE 는 세션에만 쓴다.
CASUAL, LOYAL, ENGAGED, HUNTER, COMPARER, BOUNCE = range(6)
MEMBER_PERSONA_SHARE = [(LOYAL, 0.09), (ENGAGED, 0.11), (HUNTER, 0.13), (COMPARER, 0.12), (CASUAL, 0.55)]
CHAT_PROB = [0.05, 0.45, 0.85, 0.15, 0.22, 0.0]
CHAT_MEAN = [1.5, 2.8, 4.5, 1.4, 1.8, 1.0]
LIKE_PROB = [0.06, 0.40, 0.55, 0.12, 0.18, 0.0]
SHARE_PROB = [0.006, 0.035, 0.06, 0.008, 0.015, 0.002]
CLICK_MULT = [0.75, 1.25, 1.2, 0.9, 1.7, 0.5]
BUY_MULT = [0.8, 1.15, 1.0, 0.8, 1.5, 0.2]
REENTER_PROB = [0.06, 0.15, 0.15, 0.10, 0.12, 0.02]
CHAT_TEXTS = ['안녕하세요!', '가격 좋네요', '색상 다른 것도 있나요?', '사이즈 추천 부탁해요', '방금 주문했어요', '쿠폰 언제 열려요?', '배송은 언제 되나요',
              '재입고 감사합니다', '지난번에 사서 잘 쓰고 있어요', '실물 보여주세요', '선물용으로 괜찮을까요', '와 할인 대박', '1+1 인가요?',
              '향이 어때요?', '세탁은 어떻게 해요', '구성 다시 알려주세요', '무료배송인가요', '고민되네요', '좋아요 누르고 갑니다', '다음 방송도 알림 했어요']

# 결제 첫 승인 호출 결과 확률. 평소: 승인 92%, 거절 5%, 결과 불명 1%(조회로 복구), PG 미전송 2%(같은 결제창 재시도).
OUTCOME_NORMAL = [('SUCCESS', 0.92), ('DECLINED', 0.05), ('UNKNOWN', 0.01), ('NOT_SENT', 0.02)]
OUTCOME_ANOMALY = [('SUCCESS', 0.70), ('DECLINED', 0.22), ('UNKNOWN', 0.05), ('NOT_SENT', 0.03)]
DECLINE_CODES_NORMAL = [('REJECT_CARD_COMPANY', 403, 0.35), ('EXCEED_MAX_DAILY_PAYMENT_AMOUNT', 400, 0.25),
                        ('REJECT_ACCOUNT_PAYMENT', 400, 0.25), ('INVALID_CARD_NUMBER', 400, 0.15)]
DECLINE_CODES_ANOMALY = [('REJECT_CARD_COMPANY', 403, 0.75), ('EXCEED_MAX_DAILY_PAYMENT_AMOUNT', 400, 0.10),
                         ('REJECT_ACCOUNT_PAYMENT', 400, 0.10), ('INVALID_CARD_NUMBER', 400, 0.05)]
NO_ATTEMPT = 0.08                            # 주문서 만료(결제 시도 없음)
# 캠페인(10-15~) 강도: 5만 원 이상 상품의 방송 편성 가중치·앞자리 편성 비율·클릭 배수·일반 주문 가중치
CAMPAIGN_PRODUCT_WEIGHT, CAMPAIGN_FRONT_SHARE, CAMPAIGN_CLICK_BOOST, CAMPAIGN_GENERAL_PREMIUM = 1.3, 0.3, 1.1, 1.25
HOUR_WEIGHTS = [1, .6, .3, .2, .2, .3, .6, 1, 1.5, 2, 2.2, 2.4, 2.8, 2.4, 2.2, 2.2, 2.3, 2.5, 2.8, 3, 3.2, 3.5, 3, 2]
# 방송 시작 시각(KST): (시, 편성 가중치, 시청자 배수, 전환 배수)
SLOTS = [(11, 1.0, 0.75, 0.85), (14, 0.8, 0.70, 0.90), (17, 0.9, 0.90, 0.95), (20, 1.8, 1.30, 1.20), (21, 1.2, 1.15, 1.12)]
WEEKDAY_CONVERSION = [0.92, 0.90, 0.97, 1.0, 1.08, 1.15, 1.05]   # 월~일
NORMAL_VIEWERS, LARGE_VIEWERS = 1300, 70_000  # 기준 시청 세션(200,000 회원 기준)
LARGE_BROADCASTS = {'2026-08-15': 5, '2026-09-12': 9, '2026-09-26': 21, '2026-10-10': 13, '2026-10-24': 25,
                    '2026-11-07': 17, '2026-11-21': 0}   # 날짜 -> 판매자 번호(0 = seller@local.test). 월 1~2회
LOCAL_SELLER_FIXED_DAYS = ('2026-11-26', '2026-11-28')  # 판매자 콘솔의 "최근 · 직전 방송"이 기간 끝에 있도록

DEFAULT_START, DEFAULT_END = '2026-08-01', '2026-11-28'
CAMPAIGN_DATE = dt.date(2026, 10, 15)       # "프리미엄 집중" 캠페인 시작(KST)
ANOMALY_DATE = dt.date(2026, 11, 10)        # 카드사 장애 가정일(KST)


# ---------------------------------------------------------------- 시각·식별자 도우미
def kst_ms(day, hour=0, minute=0):
    return int((dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=KST) - EPOCH).total_seconds() * 1000)


def kst_date(ms):
    return (EPOCH + dt.timedelta(milliseconds=ms)).astimezone(KST).date()


_SECONDS = {}


def ts(ms):
    seconds, millis = divmod(ms, 1000)
    base = _SECONDS.get(seconds)
    if base is None:
        base = _SECONDS[seconds] = time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(seconds))
    return f'{base}.{millis:03d}+00'


def syn_uuid(kind, n):
    """합성 표식 UUID. kind 별로 겹치지 않는다(1 회원, 2 판매자, 3 비로그인 브라우저, 4 회원 브라우저, 5 쿠폰 정책, 6 회원 쿠폰,
    7 환불 요청 ID, 8 환불 실행 ID, 9 결제 묶음, 10 방송 썸네일)."""
    return f'5e5e5e5e-{kind:04x}-4000-8000-{n:012x}'


def member_id(index):
    """회원 번호(0부터) → 회원 ID. 0번은 로컬 테스트 계정 user@local.test."""
    return LOCAL_USER_ID if index == 0 else syn_uuid(1, index + 1)


def sha(*parts):
    return hashlib.sha256('|'.join(str(p) for p in parts).encode()).hexdigest()


def pick(rng, weighted):
    """[(값, 가중치)] 에서 하나. 순서가 고정이라 결정적이다."""
    total = sum(w for _, w in weighted)
    r = rng.random() * total
    for value, w in weighted:
        r -= w
        if r < 0:
            return value
    return weighted[-1][0]


def band_of(price):
    return 0 if price < 10000 else 1 if price < 50000 else 2 if price < 100000 else 3


def noun_and_price(category, band, i, at):
    """가격대(band)에 맞는 상품 종류와 그 종류다운 가격. at(0~1)은 가격 구간 안의 위치다. 가격대 분포는 BANDS·
    BAND_CATEGORY_WEIGHTS 를 따르고, 그 가격대에 맞는 종류가 카테고리에 없으면(예: 1만원 미만 디지털) 가장 가까운 종류의 가격을 쓴다."""
    lo, hi = BANDS[band][0], BANDS[band][1]
    fits = [n for n in NOUNS[category] if NOUN_PRICE[n][0] <= hi and NOUN_PRICE[n][1] >= lo]
    if fits:
        noun = fits[i % len(fits)]
        nlo, nhi = max(lo, NOUN_PRICE[noun][0]), min(hi, NOUN_PRICE[noun][1])
    else:
        noun = min(NOUNS[category], key=lambda n: min(abs(NOUN_PRICE[n][0] - hi), abs(NOUN_PRICE[n][1] - lo)))
        nlo, nhi = NOUN_PRICE[noun]
    step = 100 if nhi < 10000 else 1000
    first, last = -(-nlo // step), nhi // step
    price = (first + round(at * max(0, last - first))) * step
    if step == 1000 and price - 100 >= nlo:
        price -= 100   # 29,000 → 28,900 처럼 쇼핑몰 가격 끝자리
    return noun, price


PHOTO_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'photos')


def _photo_index():
    path = os.path.join(PHOTO_DIR, 'index.json')
    if not os.path.exists(path):
        return {}
    with open(path, encoding='utf-8') as f:
        return json.load(f)


PHOTOS = _photo_index()   # 상품 종류(NOUNS 의 값) → 사진 파일 이름 목록. 출처·라이선스는 photos/CREDITS.md


def noun_of(name):
    """상품명('데일리 캐시미어 니트', '수분결 데일리 수분 앰플')에서 상품 종류('캐시미어 니트', '수분 앰플')를 꺼낸다."""
    return next((noun for nouns in NOUNS.values() for noun in nouns if name.endswith(' ' + noun)), name)


def photo(noun, n, wide=False):
    """상품 종류의 n 번째 실물 사진(JPEG). 정사각 600px, wide 면 16:9 480x270(방송 썸네일). 사진이 없으면 None."""
    names = PHOTOS.get(noun)
    if not names:
        return None
    name = names[n % len(names)]
    with open(os.path.join(PHOTO_DIR, name.replace('.jpg', '-wide.jpg') if wide else name), 'rb') as f:
        return f.read()


def png(width, height, color):
    """단색 + 대각선 띠 PNG. 실물 사진이 없을 때 상품·방송 썸네일이 깨진 이미지로 보이지 않게 한다."""
    light = tuple(min(255, c + 45) for c in color)
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        row = bytearray()
        for x in range(width):
            row += bytes(light if ((x + y) // 24) % 4 == 0 else color)
        raw += row

    def chunk(kind, body):
        return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body) & 0xFFFFFFFF)

    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(bytes(raw), 6)) + chunk(b'IEND', b''))


def attribute(paid_orders, clicks, window_ms=ATTRIBUTION_WINDOW):
    """Live PaymentAttributionService 와 같은 규칙. paid_orders: (order_number, member_id, product_id, amount, paid_ms),
    clicks: (id, broadcast_id, member_id, product_id, occurred_ms) — member_id 가 있는 상세/바로 구매 클릭만.
    같은 회원·상품, paid-창 <= occurred <= paid 인 가장 최근 클릭(동률이면 id 큰 것)의 방송에 귀속한다."""
    by_key = {}
    for c in clicks:
        by_key.setdefault((c[2], c[3]), []).append(c)
    result = []
    for number, member, product, amount, paid in paid_orders:
        best = None
        for c in by_key.get((member, product), ()):
            if paid - window_ms <= c[4] <= paid and (best is None or (c[4], c[0]) > (best[4], best[0])):
                best = c
        if best is not None:
            result.append((number, best[1], member, product, amount, best[4], paid))
    return result


# ---------------------------------------------------------------- 출력 스키마
TABLES = {
    'member': {
        'members': ['id', 'email', 'password_hash', 'display_name', 'role', 'created_at', 'updated_at', 'version'],
    },
    'live': {
        'broadcast_thumbnail': ['id', 'seller_id', 'content_type', 'content'],
        'broadcast': ['id', 'created_at', 'updated_at', 'request_key', 'fingerprint', 'title', 'scheduled_at', 'channel_arn',
                      'playback_url', 'status', 'started_at', 'ended_at', 'version', 'host_name', 'description', 'thumbnail_id',
                      'seller_id'],
        'broadcast_product': ['id', 'created_at', 'updated_at', 'broadcast_id', 'product_id', 'sales_id', 'position'],
        'broadcast_promotion': ['id', 'broadcast_id', 'request_key', 'fingerprint', 'type', 'title', 'attributes', 'duration_seconds',
                                'status', 'opened_at', 'closes_at', 'closed_at', 'close_reason', 'version', 'created_at', 'updated_at'],
        'viewer_watch_minute': ['broadcast_id', 'viewer_id', 'minute_offset', 'member_id', 'recorded_at'],
        'broadcast_interaction': ['id', 'broadcast_id', 'viewer_id', 'member_id', 'type', 'product_id', 'promotion_id', 'occurred_at'],
        'broadcast_chat': ['id', 'broadcast_id', 'member_id', 'display_name', 'content', 'created_at'],
        'broadcast_member_like': ['broadcast_id', 'member_id', 'liked', 'state_version'],
        'broadcast_like_aggregate': ['broadcast_id', 'total', 'version'],
        'broadcast_attributed_order': ['order_number', 'broadcast_id', 'member_id', 'product_id', 'amount', 'clicked_at', 'paid_at',
                                       'quantity', 'payment_group_number'],
        'broadcast_window_order': ['broadcast_id', 'order_number', 'payment_group_number', 'member_id', 'product_id', 'amount',
                                   'quantity', 'paid_at'],
        'broadcast_promotion_coupon_use': ['promotion_id', 'member_id', 'payment_group_number', 'used_at'],
    },
    'commercecore': {
        'product_image': ['id', 'storage_key', 'content_type', 'size_bytes', 'width', 'height', 'original_filename', 'created_at',
                          'updated_at'],
        'product': ['id', 'name', 'description', 'main_image_id', 'idempotency_key', 'version', 'created_at', 'updated_at', 'seller_id',
                    'category', 'sale_enabled', 'deleted_at', 'initial_sku_count'],
        'sales_info': ['id', 'product_id', 'price', 'status', 'version', 'created_at', 'updated_at', 'snapshot_version',
                       'product_name_snapshot'],
        'sales_stock': ['sales_info_id', 'available', 'reserved', 'created_at', 'updated_at'],
        'sku': ['id', 'product_id', 'price', 'available', 'reserved', 'sale_status', 'snapshot_version', 'product_name_snapshot',
                'created_at', 'updated_at', 'option_label', 'metadata_version', 'metadata_product_version', 'inventory_version',
                'inventory_published_version', 'metadata_updated_at', 'inventory_changed_at', 'deleted_at'],
        'coupon_definition': ['id', 'seller_id', 'name', 'fixed_discount', 'issuance_limit', 'issued_count', 'starts_at', 'ends_at',
                              'expires_at', 'version', 'created_at', 'snapshot_version'],
        'coupon_target': ['coupon_id', 'product_id'],
        'member_coupon': ['id', 'coupon_id', 'member_id', 'status', 'claimed_at', 'used_payment_group_id'],
        'payment_group': ['id', 'group_number', 'member_id', 'request_key', 'fingerprint', 'total_amount', 'status', 'expires_at',
                          'payment_id', 'version', 'created_at', 'updated_at', 'discount_amount', 'payable_amount', 'coupon_id',
                          'policy_version', 'failure_reason', 'coupon_order_item_id', 'processing_expires_at'],
        'orders': ['id', 'order_number', 'sales_info_id', 'quantity', 'unit_price', 'total_amount', 'status', 'buyer_name', 'buyer_phone',
                   'product_name_snapshot', 'idempotency_key', 'expires_at', 'cancelled_at', 'version', 'created_at', 'updated_at',
                   'member_id', 'source_cart_item_id', 'requested_total_amount', 'payment_group_id', 'source_cart_item_version',
                   'discount_amount', 'payable_amount', 'sku_id', 'product_id_snapshot', 'seller_id_snapshot', 'main_image_snapshot',
                   'selected_options_snapshot'],
        'seller_order': ['id', 'payment_group_id', 'seller_order_number', 'seller_id', 'total_amount', 'discount_amount',
                         'payable_amount', 'commission_rate'],
        'order_payment_relay': ['payment_group_id', 'remote_payment_id', 'pg_order_id', 'payment_status', 'approved_at',
                                'approval_send_started_at'],
        'refund_request': ['id', 'payment_group_id', 'member_id', 'idempotency_key', 'request_fingerprint', 'refund_amount', 'status',
                           'requested_at', 'resolved_at', 'result_detail', 'created_at', 'updated_at', 'retry_count', 'next_action_at'],
        'refund_target_order': ['refund_request_id', 'order_id', 'product_id_snapshot', 'seller_id_snapshot', 'refund_amount',
                                'created_at', 'quantity', 'previous_status'],
        'core_refund_intent': ['refund_request_id', 'payment_group_id', 'user_request_id', 'purpose', 'request_payload', 'status',
                               'outcome', 'execution_id', 'result_version', 'result_payload', 'completed_at', 'failure_code'],
        # 홈 광고 배너(데모 전용, banners.sql 이 만든다)
        'ad_banner': ['key', 'kind', 'title'],
        'ad_banner_daily': ['banner_key', 'day', 'position', 'impressions'],
        'ad_banner_click': ['id', 'banner_key', 'position', 'member_id', 'clicked_at'],
    },
    'payment': {
        'payment': ['id', 'order_ref', 'buyer_id', 'amount', 'refunded_amount', 'status', 'expires_at', 'pg_provider', 'pg_order_id',
                    'checkout_seq', 'pg_payment_key', 'pg_status', 'partial_cancelable', 'approved_at', 'approving_at', 'next_check_at',
                    'check_deadline_at', 'created_at', 'updated_at'],
        'payment_seller_amount': ['id', 'payment_id', 'seller_order_number', 'seller_id', 'amount', 'commission_rate'],
        'pg_call': ['id', 'payment_id', 'kind', 'pg_order_id', 'idempotency_key', 'outcome', 'http_status', 'result_code',
                    'requested_at', 'responded_at'],
        'refund': ['id', 'refund_request_id', 'execution_id', 'payment_id', 'purpose', 'amount', 'request_payload', 'status',
                   'failure_code', 'result_version', 'result_payload', 'refunded_amount', 'resolved_at', 'pg_transaction_key',
                   'attempt_count', 'next_attempt_at', 'check_deadline_at', 'created_at', 'updated_at'],
        'refund_item': ['id', 'refund_id', 'seller_order_number', 'amount'],
    },
}
LOAD_ORDER = {db: list(tables) for db, tables in TABLES.items()}   # 위 선언 순서가 외래 키 순서다
IDENTITY = {
    'live': ['broadcast', 'broadcast_product', 'broadcast_promotion', 'broadcast_interaction', 'broadcast_chat'],
    'commercecore': ['product_image', 'product', 'sales_info', 'sku', 'payment_group', 'orders', 'seller_order', 'refund_request'],
    'payment': ['payment', 'payment_seller_amount', 'pg_call', 'refund', 'refund_item'],
}


def copy_value(v):
    if v is None:
        return NULL
    if v is True:
        return 't'
    if v is False:
        return 'f'
    return str(v).replace('\\', '\\\\').replace('\t', '\\t').replace('\n', '\\n').replace('\r', '\\r')


class Output:
    """테이블별 COPY 본문을 파일(directory/data)이나 메모리(directory=None, 테스트용)에 이어 쓴다."""

    def __init__(self, directory=None):
        self.directory = directory
        self.counts = {(db, t): 0 for db, tables in TABLES.items() for t in tables}
        self.chunks = {}
        self.files = {}
        if directory:
            data = os.path.join(directory, 'data')
            shutil.rmtree(data, ignore_errors=True)
            os.makedirs(data)
            os.makedirs(os.path.join(directory, 'images'), exist_ok=True)
            self.files = {key: open(os.path.join(data, f'{key[0]}.{key[1]}.tsv'), 'w', encoding='utf-8') for key in self.counts}
        else:
            self.chunks = {key: [] for key in self.counts}

    def write(self, db, table, lines):
        """lines: 탭으로 이어 붙인 행 문자열(개행 없음) 목록."""
        if not lines:
            return
        text = '\n'.join(lines) + '\n'
        key = (db, table)
        self.counts[key] += text.count('\n')
        if self.directory:
            self.files[key].write(text)
        else:
            self.chunks[key].append(text)

    def rows(self, db, table, rows):
        self.write(db, table, ['\t'.join(copy_value(v) for v in row) for row in rows])

    def text(self, db, table):
        return ''.join(self.chunks[(db, table)])

    def image(self, name, content):
        if self.directory:
            with open(os.path.join(self.directory, 'images', name), 'wb') as f:
                f.write(content)

    def close(self):
        for f in self.files.values():
            f.close()


def sql_statements(db, tables):
    """(앞 SQL, 테이블, 뒤 SQL) 을 만드는 데 쓰는 COPY 머리말과 identity 보정."""
    heads = {t: f'COPY {t} ({", ".join(TABLES[db][t])}) FROM stdin;\n' for t in tables}
    setvals = ''.join(
        f"SELECT setval(pg_get_serial_sequence('{t}', 'id'), COALESCE((SELECT MAX(id) FROM {t}), 0) + 1, false);\n"
        for t in IDENTITY.get(db, ()) if t in tables)
    return heads, setvals


def emit_sql(directory, db, tables, out):
    """파일 출력(directory/data)을 한 트랜잭션의 COPY SQL 로 이어 out(바이너리)에 쓴다."""
    heads, setvals = sql_statements(db, tables)
    out.write(b'\\set ON_ERROR_STOP on\nBEGIN;\nSET LOCAL synchronous_commit = off;\n')
    for t in tables:
        out.write(heads[t].encode())
        with open(os.path.join(directory, 'data', f'{db}.{t}.tsv'), 'rb') as f:
            shutil.copyfileobj(f, out, 1 << 20)
        out.write(b'\\.\n')
    out.write(setvals.encode() + b'COMMIT;\n')


def render_sql(gen, db):
    """메모리 출력의 적재 SQL 전체(테스트·결정성 확인용)."""
    heads, setvals = sql_statements(db, LOAD_ORDER[db])
    body = ''.join(heads[t] + gen.out.text(db, t) + '\\.\n' for t in LOAD_ORDER[db])
    return '\\set ON_ERROR_STOP on\nBEGIN;\n' + body + setvals + 'COMMIT;\n'


# ---------------------------------------------------------------- 생성기
class Generator:
    def __init__(self, seed=42, start=DEFAULT_START, end=DEFAULT_END, members=DEFAULT_MEMBERS, out=None):
        self.rng = random.Random(seed)
        self.seed = seed
        self.start_day = dt.date.fromisoformat(start)
        self.end_day = dt.date.fromisoformat(end)
        if self.end_day < self.start_day:
            raise ValueError('--end 가 --start 보다 빠르다')
        if members < 200:
            raise ValueError('--members 는 200 이상이어야 한다')
        self.start_ms = kst_ms(self.start_day)
        self.end_ms = kst_ms(self.end_day + dt.timedelta(days=1)) - 1
        self.campaign_ms = kst_ms(CAMPAIGN_DATE)
        self.n_members = members
        self.scale = members / DEFAULT_MEMBERS   # 시청 규모는 회원 수에 비례한다
        self.out = Output(out)
        self.counter = {}

    def next_id(self, name):
        self.counter[name] = self.counter.get(name, 0) + 1
        return self.counter[name]

    def growth(self, ms):
        """시청자·주문 월 +12.5% 성장."""
        return 1.125 ** ((ms - self.start_ms) / (30.44 * DAY))

    # ------------------------------------------------------------ 카탈로그
    def build_catalog(self):
        rng = self.rng
        self.sellers = [LOCAL_SELLER_ID] + [syn_uuid(2, i + 1) for i in range(1, N_SELLERS)]
        # 판매자마다 주력 카테고리 2개(80%). seller@local.test(수분결)는 뷰티만 판다.
        mains = [['BEAUTY']]
        mains += [[CATEGORIES[i % 7], CATEGORIES[(i * 3 + 2) % 7]] for i in range(1, N_SELLERS)]
        owners = [0] * LOCAL_SELLER_PRODUCTS + [1 + i % (N_SELLERS - 1) for i in range(N_PRODUCTS - LOCAL_SELLER_PRODUCTS)]
        self.products = []
        for i in range(N_PRODUCTS):
            s = owners[i]
            category = rng.choice(mains[s]) if s == 0 or rng.random() < 0.8 else rng.choice(CATEGORIES)
            if s and i % 7 == 0:
                category = CATEGORIES[s % 7]
            b = pick(rng, [(k, BANDS[k][2] * BAND_CATEGORY_WEIGHTS[k][category]) for k in range(4)])
            lo, hi, _, step = BANDS[b]
            # 난수 소비 순서를 예전과 같게 둔다(편성·시청 결과가 바뀌지 않게). 뽑은 값은 가격대 안 위치로만 쓴다.
            at = (rng.randrange(lo // step, hi // step + 1) * step - lo) / (hi - lo)
            noun, price = noun_and_price(category, b, i, at)
            b = band_of(price)
            self.products.append({
                'id': i + 1, 'name': f'{LOCAL_BRAND + " " if s == 0 else ""}{ADJ[(i * 3) % len(ADJ)]} {noun}', 'noun': noun, 'category': category, 'price': price,
                'band': b, 'seller': self.sellers[s], 'seller_no': s,
                'created_ms': kst_ms(dt.date(2026, 7, 1)) + rng.randrange(0, 24 * DAY),
            })
        self.seller_products = [[p for p in self.products if p['seller_no'] == s] for s in range(N_SELLERS)]
        self.sold = {p['id']: 0 for p in self.products}
        self.reserved = {p['id']: 0 for p in self.products}

    # ------------------------------------------------------------ 회원
    def build_members(self):
        rng = self.rng
        n = self.n_members
        pre = round(n * 0.6)  # 기간 전에 가입한 회원
        span_ms = (self.end_day - self.start_day).days * DAY + DAY - HOUR
        signups = [self.start_ms - rng.randrange(DAY, 365 * DAY) for _ in range(pre)]
        for _ in range(n - pre):
            x = math.sqrt(rng.random() * 0.75 + 0.25) * 2 - 1  # 0~1, 뒤로 갈수록 가입이 많다
            signups.append(self.start_ms + int(x * span_ms))
        signups.sort()
        signups[0] = self.start_ms - 400 * DAY  # user@local.test
        self.signups = signups
        personas = bytearray(n)
        for i in range(n):
            r = rng.random()
            for persona, share in MEMBER_PERSONA_SHARE:
                r -= share
                if r < 0:
                    personas[i] = persona
                    break
        personas[0] = LOYAL
        self.personas = personas
        self.loyal = [i for i in range(n) if personas[i] == LOYAL]

    def eligible(self, ms):
        """ms 시점에 가입해 있던 회원 수. 회원 번호는 가입 순이라 0..k-1 이 대상이다."""
        return bisect.bisect_right(self.signups, ms)

    def random_member(self, ms, exclude=()):
        """일반 주문·로그인 후 구매의 구매자. 알림 충성 회원이 더 자주 산다."""
        rng = self.rng
        k = self.eligible(ms)
        loyal_k = bisect.bisect_left(self.loyal, k)
        for _ in range(20):
            if loyal_k and rng.random() < 0.2:
                i = self.loyal[rng.randrange(loyal_k)]
            else:
                i = rng.randrange(k)
            if i not in exclude:
                return i
        return None

    # ------------------------------------------------------------ 방송 편성
    def build_broadcasts(self):
        rng = self.rng
        plan = []  # (scheduled_ms, slot, seller_no or None, large)
        day = self.start_day
        while day <= self.end_day:
            iso = day.isoformat()
            large = LARGE_BROADCASTS.get(iso)
            if day.weekday() >= 4:
                count = pick(rng, [(1, 0.2), (2, 0.65), (3, 0.15)])
            else:
                count = pick(rng, [(1, 0.55), (2, 0.45)])
            slots = [s for s in SLOTS if not (large is not None and s[0] >= 20)
                     and not (iso in LOCAL_SELLER_FIXED_DAYS and s[0] == 20)]
            chosen = []
            for _ in range(count - (1 if large is not None or iso in LOCAL_SELLER_FIXED_DAYS else 0)):
                s = pick(rng, [(s, s[1]) for s in slots])
                slots.remove(s)
                chosen.append((s, None, False))
            if large is not None:
                chosen.append((SLOTS[3], large, True))
            elif iso in LOCAL_SELLER_FIXED_DAYS:
                chosen.append((SLOTS[3], 0, False))
            for slot, seller, is_large in sorted(chosen, key=lambda c: c[0][0]):
                plan.append((kst_ms(day, slot[0]), slot, seller, is_large))
            day += dt.timedelta(days=1)

        self.broadcasts = []
        other = 0
        # 정기 라이브: 대형·고정 방송 이전 구간을 LOCAL_SELLER_REGULAR 등분한 날 이후 첫 저녁(17시 이후) 방송
        regular_end = kst_ms(min([dt.date.fromisoformat(d) for d, s in LARGE_BROADCASTS.items() if s == 0]
                                 + [dt.date.fromisoformat(d) for d in LOCAL_SELLER_FIXED_DAYS] + [self.end_day]))
        span = max(DAY, regular_end - self.start_ms - 7 * DAY)
        targets = [self.start_ms + 3 * DAY + span * k // LOCAL_SELLER_REGULAR for k in range(LOCAL_SELLER_REGULAR)]
        for scheduled, slot, seller, large in plan:
            started = scheduled + rng.randrange(0, 180) * SEC
            duration = rng.randrange(90, 101) if large else rng.randrange(60, 91)
            if started + duration * MIN > self.end_ms:
                continue
            if seller is None:  # 정기 라이브 날이 되면 seller@local.test, 나머지는 다른 판매자가 돌아가며 맡는다
                if targets and scheduled >= targets[0] and slot[0] >= 17 and scheduled < regular_end:
                    targets.pop(0)
                    seller = 0
                else:
                    other += 1
                    seller = 1 + other % (N_SELLERS - 1)
            day = kst_date(started)
            self.broadcasts.append({
                'id': len(self.broadcasts) + 1, 'scheduled': scheduled, 'started': started, 'duration': duration * 60,
                'ended': started + duration * MIN, 'seller_no': seller, 'host': self.sellers[seller], 'large': large,
                'saturday': day.weekday() == 5, 'weekday': day.weekday(), 'slot': slot, 'campaign': started >= self.campaign_ms,
            })
        for b in self.broadcasts:
            self.choose_products(b)
            self.choose_promotions(b)

    def choose_products(self, b):
        rng = self.rng
        k = rng.randrange(8, 13) if b['large'] else rng.randrange(4, 9)
        own = self.seller_products[b['seller_no']]
        weight = (lambda p: CAMPAIGN_PRODUCT_WEIGHT if b['campaign'] and p['band'] >= 2 else 1.0)
        keyed = sorted(((rng.random() ** (1 / weight(p)), p['id'], p) for p in own), key=lambda x: (-x[0], x[1]))
        chosen = [p for _, _, p in keyed[:min(k, len(own))]]
        if b['campaign'] and rng.random() < CAMPAIGN_FRONT_SHARE:
            chosen.sort(key=lambda p: -p['price'])  # 캠페인: 프리미엄 상품을 앞자리에 노출
        else:
            rng.shuffle(chosen)
        b['products'] = chosen

    def choose_promotions(self, b):
        rng = self.rng
        n = 3 if b['large'] else rng.choice([1, 2, 2, 3, 3] if b['campaign'] else [0, 1, 1, 2, 2, 3])
        b['promos'] = []
        used_offsets = []
        for _ in range(n):
            discount = rng.choice([5000, 5000, 10000] if b['campaign'] else [3000, 3000, 5000])
            targets = [p for p in b['products'] if p['price'] >= 3 * discount]
            if not targets:
                discount = 1000
                targets = b['products']
            open_s = rng.randrange(5 * 60, b['duration'] - 12 * 60)
            if any(abs(open_s - o) < 600 for o in used_offsets):
                continue
            used_offsets.append(open_s)
            pid = self.next_id('promotion')
            dur = rng.choice([300, 420, 600])
            coupon = {'id': syn_uuid(5, pid), 'seller': b['host'], 'discount': discount, 'targets': [p['id'] for p in targets],
                      'starts': b['started'] - DAY, 'ends': b['ended'], 'expires': b['started'] + 7 * DAY, 'issued': 0,
                      'limit': 10000 if b['large'] else 3000, 'created': b['scheduled'] - 2 * DAY, 'promo': pid}
            b['promos'].append({'id': pid, 'open_s': open_s, 'close_s': open_s + dur, 'duration': dur, 'coupon': coupon,
                                'title': f'{discount:,}원 방송 쿠폰'})
        b['promos'].sort(key=lambda p: p['open_s'])

    def viewer_count(self, b):
        rng = self.rng
        if b['large']:
            n = LARGE_VIEWERS * self.scale * rng.lognormvariate(0, 0.04)
            return max(60, round(n))
        n = (NORMAL_VIEWERS * self.scale * self.growth(b['started']) * (1.3 if b['saturday'] else 1.0) * b['slot'][2]
             * rng.lognormvariate(0, 0.6))
        return max(30, min(round(n), max(60, round(9000 * self.scale))))

    # ------------------------------------------------------------ 방송 시청
    def simulate_broadcasts(self):
        self.member_clicks = []       # (interaction_id, broadcast_id, member_index, product_id, at)
        self.claims = []              # (interaction_id, promotion_id, member_index, at)
        self.member_coupons = []      # dict(id, coupon, member, claimed, status, used_group)
        self.intents = []             # 주문 의도(process 가 결제 상태 기계로 돌린다)
        self.peaks = {}               # broadcast_id -> (시청 세션, 최대 동시 시청자)
        for b in self.broadcasts:
            self.simulate_one(b)

    def audience(self, b, n):
        """이 방송의 시청자. (회원 번호 목록, 비회원 브라우저 번호 목록, 알림 신청 미참석 회원 목록)."""
        rng = self.rng
        k = self.eligible(b['started'])
        n_members = min(round(n * (0.66 if b['large'] else 0.62)), int(k * 0.8))
        loyal_k = bisect.bisect_left(self.loyal, k)
        n_loyal = min(round(n_members * 0.17), int(loyal_k * 0.75))
        picked = {self.loyal[j] for j in rng.sample(range(loyal_k), n_loyal)}
        if b['seller_no'] == 0 and rng.random() < 0.7:
            picked.add(0)  # user@local.test 는 seller@local.test 방송의 단골
        while len(picked) < n_members:
            for i in rng.sample(range(k), min(k, n_members - len(picked) + 16)):
                picked.add(i)
                if len(picked) >= n_members:
                    break
        members = sorted(picked)
        n_guests = max(0, n - len(members))
        pool = max(int(600_000 * self.scale), n_guests * 2)
        guests = sorted(rng.sample(range(1, pool + 1), n_guests))
        no_show = []
        for j in rng.sample(range(loyal_k), min(loyal_k, round(n_loyal * 0.25))):
            if self.loyal[j] not in picked:
                no_show.append(self.loyal[j])
        return members, guests, no_show

    def simulate_one(self, b):
        rng = self.rng
        random_ = rng.random
        bid, start, duration = b['id'], b['started'], b['duration']
        large, promos, products = b['large'], b['promos'], b['products']
        members, guests, no_show = self.audience(b, self.viewer_count(b))
        member_set = set(members)
        seconds = [ts(start + s * SEC) for s in range(duration)]
        last_minute = (duration - 1) // 60
        presence = [0] * (last_minute + 2)
        campaign_boost = [CAMPAIGN_CLICK_BOOST if b['campaign'] and p['band'] >= 2 else 1.0 for p in products]
        base_click = [POSITION_FACTOR[pos] * PRICE_CLICK[p['band']] * campaign_boost[pos] for pos, p in enumerate(products)]
        conversion = (b['slot'][3] * WEEKDAY_CONVERSION[b['weekday']] * (0.85 if large else 1.0)
                      * (1.06 if b['campaign'] else 1.0))
        watch, events, chats, likes = [], [], [], []
        liked_total = 0

        def stamp(second):
            return start + second * SEC + int(random_() * SEC)

        # 방송 전 알림 신청(일부는 해제, 해제 뒤 다시 신청)
        def alert(i, attending):
            at = start - rng.randrange(HOUR, 3 * DAY)
            events.append((at, syn_uuid(4, i + 1), member_id(i), 'ALERT_SUBSCRIBE', None, None))
            r = random_()
            if r < (0.06 if attending else 0.15):
                off = at + rng.randrange(MIN, HOUR)
                events.append((min(off, start - SEC), syn_uuid(4, i + 1), member_id(i), 'ALERT_UNSUBSCRIBE', None, None))
                if r < 0.015:
                    events.append((min(off + rng.randrange(MIN, HOUR), start - 1), syn_uuid(4, i + 1), member_id(i), 'ALERT_SUBSCRIBE',
                                   None, None))
                    return True
                return False
            return True

        for i in no_show:
            alert(i, False)

        viewers = [(g, None) for g in guests] + [(None, i) for i in members]  # viewer_id 순(PK 를 순서대로 넣는다)
        for guest, i in viewers:
            if i is None:
                viewer, mid = syn_uuid(3, guest), None
                r = random_()
                persona = BOUNCE if r < 0.45 else (HUNTER if promos and r < 0.55 else CASUAL)
            else:
                viewer, mid = syn_uuid(4, i + 1), member_id(i)
                persona = self.personas[i]
                if persona == LOYAL and random_() < 0.1:
                    persona = CASUAL
                elif persona == CASUAL and random_() < 0.08:
                    persona = BOUNCE
                if persona == HUNTER and not promos:
                    persona = CASUAL

            # 알림
            subscribed = False
            if mid and random_() < (0.92 if persona == LOYAL else 0.18 if persona == ENGAGED else 0.015):
                subscribed = alert(i, True)

            # 입장·체류
            target = None
            if persona == LOYAL:
                enter = int(random_() * 120)
            elif persona == HUNTER:
                target = promos[int(random_() * len(promos))]
                enter = max(0, target['open_s'] - rng.randrange(10, 300))
            elif large and persona != BOUNCE and random_() < 0.62:
                enter = int(random_() * 480)
            else:
                enter = int(duration * random_() ** (1.4 if persona == BOUNCE else 1.9 if persona == CASUAL else 2.4))
            enter = min(enter, duration - 61)
            if persona == BOUNCE:
                stay = 5 + int(random_() * 50)
            elif persona == HUNTER:
                stay = target['open_s'] - enter + 60 + int(random_() * (600 if random_() < 0.8 else 1800))
            elif persona == CASUAL and random_() < 0.25:
                stay = 30 + int(random_() * 90)
            else:
                median = (30 if persona == LOYAL else 22 if persona == ENGAGED else 15 if persona == COMPARER
                          else 11 if large else 8)
                stay = int(rng.lognormvariate(math.log(median), 0.7) * 60) + 30
            leave = min(enter + max(5, stay), duration)
            if persona != BOUNCE:
                for promo in promos:  # 프로모션이 열리면 그때 시청자의 15%가 5분 더 머문다
                    if enter <= promo['open_s'] < leave and random_() < 0.15:
                        leave = min(leave + 300, duration)

            m0, m1 = enter // 60, min((leave - 1) // 60, last_minute)
            watched = m1 - m0 + 1
            presence[m0] += 1
            presence[m1 + 1] -= 1
            phase = enter % 60
            head = f'{bid}\t{viewer}\t'
            tail = f'\t{mid or NULL}\t'
            for m in range(m0, m1 + 1):
                at = m * 60 + phase
                watch.append(f'{head}{m}{tail}{seconds[at if at < duration else duration - 1]}')
            span = leave - enter

            events.append((stamp(enter), viewer, mid, 'BROADCAST_ENTER', None, None))
            if random_() < REENTER_PROB[persona]:  # 나갔다 다시 들어오기·새로고침
                for _ in range(1 if random_() < 0.8 else 2):
                    events.append((stamp(enter + int(random_() * span)), viewer, mid, 'BROADCAST_ENTER', None, None))

            # 상품 노출·클릭
            clicked = {}  # 상품 위치 -> 마지막 클릭 초
            if watched >= 2:
                mult = CLICK_MULT[persona]
                shown = min(3, len(products))
                more = span > 70 and len(products) > 3 and random_() < 0.45
                for pos in range(len(products) if more else shown):
                    if pos >= shown and random_() < 0.5:
                        continue
                    at = enter + (5 + int(random_() * 45) if pos < shown else 60 + int(random_() * max(1, span - 65)))
                    if at >= leave - 7:
                        continue
                    pid = products[pos]['id']
                    events.append((stamp(at), viewer, mid, 'PRODUCT_IMPRESSION', pid, None))
                    chance = base_click[pos] * mult
                    for kind, prob in (('PRODUCT_DETAIL_CLICK', 0.065), ('PRODUCT_BUY_CLICK', 0.022)):
                        if random_() < prob * chance:
                            c = at + 5 + int(random_() * (leave - at - 6))
                            events.append((stamp(c), viewer, mid, kind, pid, None))
                            clicked[pos] = max(c, clicked.get(pos, 0))
                if persona == COMPARER and watched >= 5 and random_() < 0.55:  # 여러 상품을 비교해 본다
                    for pos in rng.sample(range(len(products)), min(len(products), rng.randrange(2, 5))):
                        c = enter + 20 + int(random_() * max(1, span - 30))
                        events.append((stamp(c), viewer, mid, 'PRODUCT_DETAIL_CLICK', products[pos]['id'], None))
                        clicked[pos] = max(c, clicked.get(pos, 0))

            # 프로모션
            claims = []
            for promo in promos:
                vis_from = enter if enter > promo['open_s'] else promo['open_s']
                vis_to = leave if leave < promo['close_s'] else promo['close_s']
                if vis_from >= vis_to - 6:
                    continue
                imp = vis_from + 1 + int(random_() * 2)
                events.append((stamp(imp), viewer, mid, 'PROMOTION_IMPRESSION', None, promo['id']))
                r = random_()
                close = 0.04 if persona == HUNTER else 0.24
                click = 0.78 if persona == HUNTER else (0.24 if mid else 0.12)  # 비로그인은 "로그인하고 쿠폰 받기" 클릭
                if r < close:
                    events.append((stamp(min(imp + 2 + int(random_() * 25), vis_to - 1)), viewer, mid, 'PROMOTION_CLOSE', None,
                                   promo['id']))
                elif r < close + click:
                    c = min(imp + 2 + int(random_() * 55), vis_to - 1)
                    events.append((stamp(c), viewer, mid, 'PROMOTION_CLICK', None, promo['id']))
                    coupon = promo['coupon']
                    if mid and random_() < 0.95 and coupon['issued'] < coupon['limit']:
                        claimed = start + c * SEC + SEC + int(random_() * 400)  # 서버 기록이라 viewer_id 가 없다
                        events.append((claimed, None, mid, 'PROMOTION_CLAIM', None, promo['id']))
                        mc = {'id': syn_uuid(6, len(self.member_coupons) + 1), 'coupon': coupon, 'member': mid, 'claimed': claimed,
                              'status': 'AVAILABLE', 'used_group': None}
                        coupon['issued'] += 1
                        self.member_coupons.append(mc)
                        claims.append((promo, mc))

            if random_() < SHARE_PROB[persona]:
                events.append((stamp(enter + int(random_() * span)), viewer, mid, 'SHARE', None, None))

            chatted = liked = False
            if mid:
                if random_() < CHAT_PROB[persona] * min(1.0, watched / 5):
                    chatted = True
                    count = 1 + int(rng.expovariate(1 / CHAT_MEAN[persona]))
                    for _ in range(count):
                        at = stamp(enter + int(random_() * span))
                        chats.append((at, mid, i, CHAT_TEXTS[int(random_() * len(CHAT_TEXTS))]))
                if random_() < LIKE_PROB[persona] * min(1.0, watched / 4):
                    liked = random_() >= 0.05  # 일부는 눌렀다 취소한다
                    likes.append(f'{bid}\t{mid}\t{"t" if liked else "f"}\t{1 if liked else 2}')
                    liked_total += liked

            # 구매 의도
            session_intents = []
            if mid:
                base = 0.0015 if watched <= 1 else 0.010 if watched <= 5 else 0.028 if watched <= 15 else 0.052
                prob = (base * BUY_MULT[persona] * conversion * (1.7 if chatted else 1.0) * (1.2 if liked else 1.0)
                        * (1.5 if subscribed else 1.0) * (1.5 if clicked else 1.0))
                if random_() < prob:
                    if clicked:
                        pos = max(clicked, key=lambda p: (clicked[p], p))
                    else:  # 바로 구매로 들어간다
                        pos = pick(rng, [(p, base_click[p]) for p in range(len(products))])
                        c = enter + int(random_() * span)
                        events.append((stamp(c), viewer, mid, 'PRODUCT_BUY_CLICK', products[pos]['id'], None))
                        clicked[pos] = c
                    items = [(products[pos], self.qty(products[pos]))]
                    if len(clicked) > 1 and random_() < 0.15:
                        other = min(p for p in clicked if p != pos)
                        items.append((products[other], self.qty(products[other])))
                    click_ms = start + max(clicked.values()) * SEC + SEC
                    r = random_()
                    if r < 0.78:
                        delay = min(HOUR, int(30 * SEC + rng.expovariate(1 / (7 * MIN))))
                    elif r < 0.94:  # 방송 뒤 24시간 안에 늦게 구매
                        delay = rng.randrange(HOUR, 23 * HOUR)
                    else:           # 24시간이 지나 귀속되지 않는다
                        delay = rng.randrange(25 * HOUR, 48 * HOUR)
                    it = self.intent(i, items, click_ms + delay, 'broadcast')
                    if it:
                        session_intents.append(it)
            elif clicked and random_() < 0.05:  # 비로그인 클릭 → 로그인 후 구매(클릭이 비회원이라 귀속되지 않음)
                pos = min(clicked)
                at = start + clicked[pos] * SEC + rng.randrange(2 * MIN, 40 * MIN)
                buyer = self.random_member(at, member_set) if at <= self.end_ms else None
                if buyer is not None:
                    self.intent(buyer, [(products[pos], self.qty(products[pos]))], at, 'anon_login')

            # 받은 쿠폰의 사용
            for promo, mc in claims:
                if random_() >= (0.34 if persona == HUNTER else 0.14):
                    continue
                coupon = promo['coupon']
                match = [it for it in session_intents if it['coupon'] is None and it['created'] >= mc['claimed']
                         and it['items'][0][0]['id'] in coupon['targets']]
                if match:
                    match[0]['coupon'] = mc
                    continue
                if random_() < 0.65:
                    at = mc['claimed'] + rng.randrange(MIN, 2 * HOUR)
                else:
                    at = mc['claimed'] + rng.randrange(2 * HOUR, int(6.5 * DAY))
                target_positions = [p for p, x in enumerate(products) if x['id'] in coupon['targets']]
                seen = [p for p in clicked if p in target_positions]
                pos = rng.choice(seen or target_positions)
                if not seen and random_() < 0.8:  # 쿠폰 대상 상품을 눌러 보고 산다(24시간 안이면 방송에 귀속)
                    c = (mc['claimed'] - start) // SEC + 2
                    events.append((start + c * SEC + int(random_() * SEC), viewer, mid, 'PRODUCT_DETAIL_CLICK', products[pos]['id'], None))
                p = products[pos]
                quantity = 2 if random_() < 0.35 else 1  # 쿠폰을 쓰는 주문은 더 많이 담는다
                it = self.intent(i, [(p, quantity)], at, 'coupon')
                if it:
                    it['coupon'] = mc

        self.window_shoppers(b, member_set, len(members) + len(guests))
        self.flush_broadcast(b, watch, events, chats, likes, liked_total)
        running = peak = 0
        for delta in presence:
            running += delta
            peak = max(peak, running)
        self.peaks[bid] = (len(members) + len(guests), peak)

    def window_shoppers(self, b, viewers, n):
        """방송을 보지 않고 방송 시간에 방송 상품을 산 회원(상품 총 거래에만 잡힌다)."""
        rng = self.rng
        weights = [(p, POSITION_FACTOR[pos] * PRICE_CLICK[p['band']]) for pos, p in enumerate(b['products'])]
        for _ in range(max(1, round(n * 0.005))):
            at = b['started'] + rng.randrange(MIN, b['duration'] * SEC - 6 * MIN)
            buyer = self.random_member(at, viewers)
            if buyer is not None:
                p = pick(rng, weights)
                self.intent(buyer, [(p, self.qty(p))], at, 'window')

    def flush_broadcast(self, b, watch, events, chats, likes, liked_total):
        """한 방송의 행을 시각 순으로 번호를 매겨 내보낸다."""
        bid = b['id']
        self.out.write('live', 'viewer_watch_minute', watch)
        events.sort(key=lambda e: e[0])
        lines = []
        for at, viewer, mid, kind, product, promotion in events:
            iid = self.next_id('interaction')
            lines.append(f'{iid}\t{bid}\t{viewer or NULL}\t{mid or NULL}\t{kind}\t{product or NULL}\t{promotion or NULL}\t{ts(at)}')
            if mid is not None:
                if kind == 'PRODUCT_DETAIL_CLICK' or kind == 'PRODUCT_BUY_CLICK':
                    self.member_clicks.append((iid, bid, mid, product, at))
                elif kind == 'PROMOTION_CLAIM':
                    self.claims.append((iid, promotion, mid, at))
        self.out.write('live', 'broadcast_interaction', lines)
        chats.sort(key=lambda c: c[0])
        self.out.write('live', 'broadcast_chat', [
            f'{self.next_id("chat")}\t{bid}\t{mid}\t{"테스트 유저" if i == 0 else f"회원{i + 1:06d}"}\t{text}\t{ts(at)}'
            for at, mid, i, text in chats])
        self.out.write('live', 'broadcast_member_like', likes)
        self.out.rows('live', 'broadcast_like_aggregate', [(bid, liked_total, len(likes))])

    def qty(self, p):
        if p['band'] >= 2:
            return 1
        return pick(self.rng, [(1, 0.88), (2, 0.10), (3, 0.02)])

    def intent(self, member, items, created, source, retry=0, coupon=None):
        if created > self.end_ms:
            return None
        it = {'member': member, 'items': items, 'created': created, 'source': source, 'retry': retry, 'coupon': coupon,
              'seq': len(self.intents)}
        self.intents.append(it)
        return it

    # ------------------------------------------------------------ 일반(비방송) 주문
    def build_general_orders(self):
        rng = self.rng
        target = round(sum(1 for it in self.intents if it['source'] != 'window') * 0.4)
        days = []
        d = self.start_day
        while d <= self.end_day:
            ms = kst_ms(d, 12)
            days.append((d, self.growth(ms) * (1.1 if d.weekday() >= 5 else 1.0) * rng.lognormvariate(0, 0.12)))
            d += dt.timedelta(days=1)
        total_w = sum(w for _, w in days)
        weights = {}
        for campaign in (False, True):
            acc, total = [], 0.0
            for p in self.products:
                total += ([3.0, 2.0, 1.0, 0.6][p['band']] * CATEGORY_CONVERSION.get(p['category'], 1.0)
                          * (CAMPAIGN_GENERAL_PREMIUM if campaign and p['band'] >= 2 else 1.0))
                acc.append(total)
            weights[campaign] = acc
        hours = list(range(24))
        carry = 0.0
        for d, w in days:
            carry += target * w / total_w  # 일별 기대 건수를 누적해 정수로 나눠 월별 성장 곡선이 흔들리지 않게 한다
            count = int(carry)
            carry -= count
            campaign = kst_ms(d) >= self.campaign_ms
            for _ in range(count):
                at = kst_ms(d, rng.choices(hours, weights=HOUR_WEIGHTS)[0]) + rng.randrange(0, HOUR)
                buyer = self.random_member(at)
                items = []
                for p in rng.choices(self.products, cum_weights=weights[campaign], k=pick(rng, [(1, 0.75), (2, 0.20), (3, 0.05)])):
                    if all(p['id'] != q['id'] for q, _ in items):
                        items.append((p, self.qty(p)))
                self.intent(buyer, items, at, 'general')

    def add_stuck(self):
        """지금도 결과 불명(UNKNOWN)인 결제 2건. 기간 마지막 몇 분에 승인 호출이 응답 없이 끝났다."""
        for minutes in (9, 7):
            at = self.end_ms - minutes * MIN
            p = self.products[(minutes * 7) % N_PRODUCTS]
            self.intent(self.random_member(at), [(p, 1)], at, 'stuck')

    # ------------------------------------------------------------ 결제 상태 기계
    def process_all(self):
        self.groups, self.orders, self.payments, self.pg_calls = [], [], [], []
        self.refund_requests, self.refunds = [], []
        busy = {}
        heap = [(it['created'], it['seq'], it) for it in self.intents]
        heapq.heapify(heap)
        while heap:
            created, _, it = heapq.heappop(heap)
            if created < busy.get(it['member'], 0):  # 회원당 진행 중 주문서는 하나(uk_payment_group_active_member)
                if it['source'] == 'stuck':
                    continue
                it['created'] = busy[it['member']] + self.rng.randrange(30 * SEC, 3 * MIN)
                if it['created'] <= self.end_ms:
                    heapq.heappush(heap, (it['created'], it['seq'], it))
                continue
            retry = self.process(it)
            busy[it['member']] = self.groups[-1]['closed']
            if retry:
                heapq.heappush(heap, (retry['created'], retry['seq'], retry))

    def outcome_table(self, ms):
        anomaly = kst_date(ms) == ANOMALY_DATE
        return (OUTCOME_ANOMALY, DECLINE_CODES_ANOMALY) if anomaly else (OUTCOME_NORMAL, DECLINE_CODES_NORMAL)

    def process(self, it):
        rng = self.rng
        t0 = it['created']
        gid = self.next_id('group')
        number = 'SYN-PG-' + syn_uuid(9, gid)
        member = member_id(it['member'])
        mc = it['coupon']
        if mc is not None and (mc['status'] != 'AVAILABLE' or t0 > mc['coupon']['expires'] or t0 < mc['claimed']):
            mc = None
        lines = []
        for p, q in it['items']:
            lines.append({'product': p, 'qty': q, 'total': p['price'] * q, 'discount': 0})
        coupon_line = None
        if mc is not None:
            for ln in lines:
                if ln['product']['id'] in mc['coupon']['targets'] and ln['total'] > mc['coupon']['discount']:
                    ln['discount'] = mc['coupon']['discount']
                    coupon_line = ln
                    break
            if coupon_line is None:
                mc = None
        total = sum(ln['total'] for ln in lines)
        discount = sum(ln['discount'] for ln in lines)
        expires = t0 + ORDER_SHEET_TTL
        g = {'id': gid, 'number': number, 'member': member, 'member_index': it['member'], 'request_key': f'single:syn-{gid}',
             'total': total, 'discount': discount, 'payable': total - discount, 'expires': expires, 'created': t0, 'coupon': mc,
             'status': 'PENDING_PAYMENT', 'failure': None, 'processing_expires': None, 'updated': t0, 'source': it['source'],
             'relay_status': 'CREATED', 'approved': None, 'lines': lines, 'closed': expires}
        day = kst_date(t0).strftime('%Y%m%d')
        for ln in lines:
            ln.update({'id': self.next_id('order'), 'number': f'SYN-OD-{day}-{self.next_id("ord-" + day):06d}',
                       'status': 'PENDING_PAYMENT'})
        if coupon_line is not None:
            g['coupon_line'] = coupon_line['id']
            mc['status'] = 'RESERVED'
        pay = {'id': gid, 'order_ref': number, 'buyer': member, 'amount': g['payable'], 'refunded': 0, 'status': 'CREATED',
               'expires': expires, 'pg_order_id': number + '-1', 'pg_payment_key': None, 'pg_status': None,
               'partial_cancelable': None, 'approved': None, 'approving': None, 'next_check': None, 'check_deadline': None,
               'created': t0 + rng.randrange(200, 900), 'updated': t0}
        g['payment'] = pay
        self.groups.append(g)
        self.payments.append(pay)
        for ln in lines:
            self.reserved[ln['product']['id']] += ln['qty']

        retry = None
        stuck = it['source'] == 'stuck'
        if stuck:
            result = 'STUCK'
        elif rng.random() < NO_ATTEMPT:
            result = 'NO_ATTEMPT'
        else:
            result = None
        if result == 'NO_ATTEMPT' or (result is None and t0 + 15 * SEC > self.end_ms):
            if expires <= self.end_ms:
                self.close_group(g, 'EXPIRED', expires)
                pay.update(status='CANCELED', updated=expires + rng.randrange(1, 30) * SEC)
            return None
        t_a = t0 + (30 * SEC if stuck else rng.randrange(15 * SEC, 5 * MIN))
        if t_a > self.end_ms:
            return None
        outcomes, codes = self.outcome_table(t_a)
        first = 'STUCK' if stuck else pick(rng, outcomes)
        g.update(status='PAYMENT_CONFIRMING', processing_expires=t_a + PROCESSING_TTL, relay_status='APPROVING', updated=t_a)
        for ln in lines:
            ln['status'] = 'PAYMENT_CONFIRMING'
        pay.update(status='APPROVING', approving=t_a, pg_payment_key=f'syn_pk_{sha(self.seed, number)[:40]}', updated=t_a)
        key = 'confirm-' + pay['pg_order_id']

        def call(kind, at, outcome, http=None, code=None, responded=True, idem=key):
            self.pg_calls.append({'payment': pay['id'], 'kind': kind, 'pg_order_id': pay['pg_order_id'], 'key': idem,
                                  'outcome': outcome, 'http': http, 'code': code, 'at': at,
                                  'responded': at + rng.randrange(300, 2500) if responded else None})

        if first == 'SUCCESS':
            call('CONFIRM', t_a, 'SUCCESS', 200)
            self.approve(g, t_a + rng.randrange(400, 3000))
        elif first == 'NOT_SENT':
            call('CONFIRM', t_a, 'NOT_SENT', responded=False)
            t_b = t_a + rng.randrange(20 * SEC, 2 * MIN)  # PG 미전송: 결제 CREATED 로 되돌아가고 같은 결제창으로 다시 승인
            pay.update(status='CREATED', approving=None)
            second = pick(rng, [('SUCCESS', 0.95), ('DECLINED', 0.05)])
            pay.update(status='APPROVING', approving=t_b)
            if second == 'SUCCESS':
                call('CONFIRM', t_b, 'SUCCESS', 200)
                self.approve(g, t_b + rng.randrange(400, 3000))
            else:
                code, http = self.decline_code(codes)
                call('CONFIRM', t_b, 'DECLINED', http, code)
                retry = self.decline(g, t_b + rng.randrange(400, 2000), it)
        elif first == 'DECLINED':
            code, http = self.decline_code(codes)
            call('CONFIRM', t_a, 'DECLINED', http, code)
            retry = self.decline(g, t_a + rng.randrange(400, 2000), it)
        elif first == 'UNKNOWN':
            # 같은 멱등 키로 1번 더(PAY-CONFIRM-10). 그래도 불명이면 결제 UNKNOWN → 조회(QUERY)로 복구
            call('CONFIRM', t_a, 'UNKNOWN', responded=False)
            t_b = t_a + rng.randrange(8 * SEC, 12 * SEC)
            if rng.random() < 0.5:
                call('CONFIRM', t_b, 'SUCCESS', 200)
                self.approve(g, t_b + rng.randrange(400, 3000))
            else:
                call('CONFIRM', t_b, 'UNKNOWN', 504, responded=True)
                pay.update(status='UNKNOWN', updated=t_b + 10 * SEC)
                g['relay_status'] = 'UNKNOWN'
                t_q = t_b + rng.randrange(1 * MIN, 3 * MIN)
                if rng.random() < 0.3:
                    call('QUERY', t_q, 'UNKNOWN', responded=False, idem=None)
                    t_q += rng.randrange(1 * MIN, 3 * MIN)
                call('QUERY', t_q, 'SUCCESS', 200, idem=None)
                self.approve(g, t_q + rng.randrange(400, 2000))
        else:  # STUCK: 기간 끝 시점에도 결과 불명
            call('CONFIRM', t_a, 'UNKNOWN', responded=False)
            t_b = t_a + 10 * SEC
            call('CONFIRM', t_b, 'UNKNOWN', 504)
            t_q = t_b + 2 * MIN
            call('QUERY', t_q, 'UNKNOWN', responded=False, idem=None)
            pay.update(status='UNKNOWN', next_check=t_q + 3 * MIN, check_deadline=t_a + 24 * HOUR, updated=t_q)
            g.update(relay_status='UNKNOWN', updated=t_b, closed=self.end_ms + HOUR)
        return retry

    def decline_code(self, codes):
        code, http = pick(self.rng, [((c, h), w) for c, h, w in codes])
        return code, http

    def close_group(self, g, status, at):
        g.update(status=status, updated=at, closed=at, failure='EXPIRED' if status == 'EXPIRED' else 'PAYMENT_FAILED')
        for ln in g['lines']:
            ln['status'] = status
            self.reserved[ln['product']['id']] -= ln['qty']
        if g['coupon'] is not None:
            g['coupon']['status'] = 'AVAILABLE'

    def decline(self, g, at, it):
        """거절: Core 주문서 FAILED(PAYMENT_FAILED), Payment 는 CREATED 로 돌아갔다가 기한에 CANCELED. 일부는 새 주문서로 재시도."""
        rng = self.rng
        self.close_group(g, 'FAILED', at)
        g['relay_status'] = 'DECLINED'
        pay = g['payment']
        pay.update(status='CANCELED' if g['expires'] <= self.end_ms else 'CREATED', approving=None,
                   updated=max(at, g['expires']) + rng.randrange(1, 30) * SEC if g['expires'] <= self.end_ms else at)
        anomaly = kst_date(at) == ANOMALY_DATE
        if it['retry'] == 0 and rng.random() < (0.6 if anomaly else 0.45):
            nxt = {'member': it['member'], 'items': it['items'], 'created': at + rng.randrange(1 * MIN, 6 * MIN),
                   'source': 'retry', 'retry': 1, 'coupon': it['coupon'], 'seq': len(self.intents), 'origin': it['source']}
            if nxt['created'] <= self.end_ms:
                self.intents.append(nxt)
                return nxt
        return None

    def approve(self, g, at):
        rng = self.rng
        pay = g['payment']
        pay.update(status='APPROVED', approved=at, pg_status='DONE', partial_cancelable=True, updated=at, next_check=None)
        g.update(status='PAID', approved=at, relay_status='APPROVED', updated=at + rng.randrange(50, 800), closed=at)
        for ln in g['lines']:
            ln['status'] = 'PAID'
            self.reserved[ln['product']['id']] -= ln['qty']
            self.sold[ln['product']['id']] += ln['qty']
        if g['coupon'] is not None:
            g['coupon'].update(status='USED', used_group=g['id'])
        # 환불: 결제 성공의 4%(10만 원 이상 7%, FASHION 6%), 결제 1~7일 후. 묶음당 최대 1건(항목 1개 전량)
        for ln in g['lines']:
            p = ln['product']
            prob = max(0.04, 0.07 if p['band'] == 3 else 0, 0.06 if p['category'] == 'FASHION' else 0)
            if rng.random() < prob:
                when = at + rng.randrange(DAY, 7 * DAY)
                if when <= self.end_ms:
                    self.refund(g, ln, when, rng.randrange(2 * SEC, 30 * SEC))
                break

    def refund(self, g, ln, at, took, unknown=False):
        rng = self.rng
        rid = self.next_id('refund')
        amount = ln['total'] - ln['discount']
        req = {'id': rid, 'group': g, 'line': ln, 'amount': amount, 'requested': at, 'resolved': None if unknown else at + took,
               'status': 'UNKNOWN' if unknown else 'SUCCESS', 'intent_id': syn_uuid(7, rid), 'execution': syn_uuid(8, rid)}
        self.refund_requests.append(req)
        pay = g['payment']
        call_at = at + rng.randrange(500, 1500)
        self.pg_calls.append({'payment': pay['id'], 'kind': 'CANCEL', 'pg_order_id': pay['pg_order_id'],
                              'key': 'cancel-' + req['execution'], 'outcome': 'UNKNOWN' if unknown else 'SUCCESS',
                              'http': None if unknown else 200, 'code': None, 'at': call_at,
                              'responded': None if unknown else call_at + rng.randrange(300, 1500)})
        if unknown:
            return
        ln['status'] = 'REFUNDED'
        self.sold[ln['product']['id']] -= ln['qty']
        full = all(x['status'] == 'REFUNDED' for x in g['lines'])
        g.update(status='REFUNDED' if full else 'PARTIALLY_REFUNDED', updated=req['resolved'])
        pay['refunded'] += amount
        pay.update(status='REFUNDED' if pay['refunded'] == pay['amount'] else 'PARTIALLY_REFUNDED', updated=req['resolved'])
        if full and g['coupon'] is not None and g['coupon']['used_group'] == g['id']:
            g['coupon'].update(status='AVAILABLE', used_group=None)  # 전액 환불이면 쿠폰 복구(restoreForOrder)

    def add_unknown_refund(self):
        """지금도 결과 불명(UNKNOWN)인 환불 1건."""
        cands = [g for g in self.groups if g['status'] == 'PAID' and len(g['lines']) == 1
                 and self.end_ms - 6 * DAY <= g['approved'] <= self.end_ms - DAY]
        if cands:
            g = cands[-1]
            self.refund(g, g['lines'][0], self.end_ms - 150 * MIN, 0, unknown=True)

    # ------------------------------------------------------------ 귀속·방송 시간 내 거래
    def build_attribution(self):
        """Live PaymentSucceeded 소비자가 남길 행: 귀속(+수량·묶음), 쿠폰 사용, 방송 시간 내 거래."""
        paid = [g for g in self.groups if g['approved'] is not None]
        buyers = {g['member'] for g in paid}
        clicks = [c for c in self.member_clicks if c[2] in buyers]
        orders, detail = [], {}
        for g in paid:
            for ln in g['lines']:
                orders.append((ln['number'], g['member'], ln['product']['id'], ln['total'] - ln['discount'], g['approved']))
                detail[ln['number']] = (ln['qty'], g['number'])
        self.attributed = [row + detail[row[0]] for row in attribute(orders, clicks)]

        intervals = {}
        for b in self.broadcasts:
            for p in b['products']:
                intervals.setdefault(p['id'], []).append((b['started'], b['ended'], b['id']))
        window = []
        for number, member, product, amount, paid_at in orders:
            for started, ended, bid in intervals.get(product, ()):
                if started <= paid_at <= ended:
                    qty, group = detail[number]
                    window.append((bid, number, group, member, product, amount, qty, paid_at))
        self.window_orders = window

        # 쿠폰 사용: 같은 회원의 PROMOTION_CLAIM 중 결제 시각 이전 가장 최근 것부터, 그 프로모션 쿠폰이 결제 쿠폰과 같으면 기록
        promo_coupon = {pr['id']: pr['coupon']['id'] for b in self.broadcasts for pr in b['promos']}
        claims = {}
        for iid, promo, member, at in self.claims:
            claims.setdefault(member, []).append((at, iid, promo))
        uses, seen = [], set()
        for g in sorted(paid, key=lambda g: (g['approved'], g['id'])):
            if g['coupon'] is None:
                continue
            coupon_id = g['coupon']['coupon']['id']
            for at, _, promo in sorted((c for c in claims.get(g['member'], []) if c[0] <= g['approved']), reverse=True):
                if promo_coupon[promo] == coupon_id:
                    if (promo, g['member']) not in seen:
                        seen.add((promo, g['member']))
                        uses.append((promo, g['member'], g['number'], g['approved']))
                    break
        self.coupon_uses = uses

    # ------------------------------------------------------------ 테이블 조립
    def assemble(self):
        out = self.out
        # Member: 로컬 테스트 계정 2개는 member-service(local 프로필)가 기동하며 같은 ID 로 만든다. 합성 계정은 로그인할 수 없다.
        def account(identifier, n, name, role, created):
            return (identifier, f'syn-{n:06d}@synthetic.invalid', '!synthetic-no-login', name, role, ts(created), ts(created), 0)

        accounts = [account(member_id(i), i + 1, f'회원{i + 1:06d}', 'USER', self.signups[i]) for i in range(1, self.n_members)]
        accounts += [account(self.sellers[s], self.n_members + s, store_name(s), 'SELLER', self.start_ms - 200 * DAY)
                     for s in range(1, N_SELLERS)]
        out.rows('member', 'members', accounts)

        # Live 방송·편성·프로모션 (시청·상호작용·채팅·좋아요는 simulate 에서 이미 내보냈다)
        thumbs = []
        for b in self.broadcasts:
            b['thumbnail'] = syn_uuid(10, b['id'])
            hero = b['products'][0]
            content = photo(hero['noun'], hero['id'], wide=True)
            kind = 'image/jpeg' if content else 'image/png'
            content = content or png(240, 135, CATEGORY_COLOR[self.main_category(b)])
            thumbs.append((b['thumbnail'], b['host'], kind, '\\x' + content.hex()))
        out.rows('live', 'broadcast_thumbnail', thumbs)
        out.rows('live', 'broadcast', [
            (b['id'], ts(b['scheduled'] - 3 * DAY), ts(b['ended']), f'syn-b-{b["id"]}', sha('b', b['id']), self.broadcast_title(b),
             ts(b['scheduled']), f'arn:aws:ivs:ap-northeast-2:000000000000:channel/syn-{b["seller_no"] + 1}',
             f'https://syn.invalid/live/{b["id"]}.m3u8', 'ENDED', ts(b['started']), ts(b['ended']), 2,
             store_name(b['seller_no']), f'{store_name(b["seller_no"])}의 라이브 방송입니다.',
             b['thumbnail'], b['host']) for b in self.broadcasts])   # seller_id: 방송 소유자(Live V12)
        links = []
        for b in self.broadcasts:
            for pos, p in enumerate(b['products']):
                links.append((len(links) + 1, ts(b['scheduled'] - 2 * DAY), ts(b['scheduled'] - 2 * DAY), b['id'], p['id'], p['id'], pos))
        out.rows('live', 'broadcast_product', links)
        promos = []
        for b in self.broadcasts:
            for pr in b['promos']:
                o, c = b['started'] + pr['open_s'] * SEC, b['started'] + pr['close_s'] * SEC
                promos.append((pr['id'], b['id'], f'syn-p-{pr["id"]}', sha('p', pr['id']), 'COUPON_DROP', pr['title'],
                               json.dumps({'couponPolicyId': pr['coupon']['id']}), pr['duration'], 'CLOSED', ts(o), ts(c), ts(c),
                               'EXPIRED', 2, ts(b['scheduled'] - 2 * DAY), ts(c)))
        out.rows('live', 'broadcast_promotion', promos)
        out.rows('live', 'broadcast_attributed_order',
                 [(n, b, m, p, a, ts(c), ts(pd), q, g) for n, b, m, p, a, c, pd, q, g in self.attributed])
        out.rows('live', 'broadcast_window_order', [row[:7] + (ts(row[7]),) for row in self.window_orders])
        out.rows('live', 'broadcast_promotion_coupon_use', [(pr, m, n, ts(at)) for pr, m, n, at in self.coupon_uses])

        self.assemble_catalog()
        self.assemble_orders()

    def assemble_catalog(self):
        out = self.out
        images = {}
        for p in self.products:
            content = photo(p['noun'], p['id'])
            if content:
                ext, kind, side = 'jpg', 'image/jpeg', 600
            else:
                ext, kind, side = 'png', 'image/png', 240
                content = png(240, 240, tuple(max(0, min(255, c + (p['id'] % 5 - 2) * 14)) for c in CATEGORY_COLOR[p['category']]))
            images[p['id']] = (f'syn-product-{p["id"]}.{ext}', kind, len(content), side)
            out.image(images[p['id']][0], content)
        out.rows('commercecore', 'product_image',
                 [(p['id'], name, kind, size, side, side, f'syn-{p["id"]}.{name.rsplit(".", 1)[1]}', ts(p['created_ms']),
                   ts(p['created_ms'])) for p in self.products for name, kind, size, side in [images[p['id']]]])
        out.rows('commercecore', 'product',
                 [(p['id'], p['name'], f'{p["name"]}. {CATEGORY_KO[p["category"]]} 카테고리 상품입니다.', p['id'], f'syn-product-{p["id"]}', 1, ts(p['created_ms']),
                   ts(p['created_ms']), p['seller'], p['category'], True, None, 1) for p in self.products])
        out.rows('commercecore', 'sales_info',
                 [(p['id'], p['id'], p['price'], 'ON_SALE', 1, ts(p['created_ms']), ts(p['created_ms']), 1, p['name'])
                  for p in self.products])
        out.rows('commercecore', 'sales_stock', [(p['id'], 0, 0, ts(p['created_ms']), ts(p['created_ms'])) for p in self.products])
        out.rows('commercecore', 'sku',
                 [(p['id'], p['id'], p['price'], 200 + (p['id'] * 37) % 1800, self.reserved[p['id']], 'ON_SALE', 1, p['name'],
                   ts(p['created_ms']), ts(self.end_ms), None, 1, 1, 1, 1, ts(p['created_ms']), ts(self.end_ms), None)
                  for p in self.products])
        coupons = [pr['coupon'] for b in self.broadcasts for pr in b['promos']]
        out.rows('commercecore', 'coupon_definition',
                 [(c['id'], c['seller'], f'방송 쿠폰 {c["discount"]:,}원', c['discount'], c['limit'], c['issued'],
                   ts(c['starts']), ts(c['ends']), ts(c['expires']), c['issued'], ts(c['created']), 1) for c in coupons])
        out.rows('commercecore', 'coupon_target', [(c['id'], t) for c in coupons for t in c['targets']])
        out.rows('commercecore', 'member_coupon',
                 [(m['id'], m['coupon']['id'], m['member'], m['status'], ts(m['claimed']), m['used_group']) for m in self.member_coupons])

    def assemble_orders(self):
        out = self.out
        out.rows('commercecore', 'payment_group',
                 [(g['id'], g['number'], g['member'], g['request_key'], sha('g', g['id']), g['total'], g['status'], ts(g['expires']),
                   g['payment']['id'], 1, ts(g['created']), ts(g['updated']), g['discount'], g['payable'],
                   g['coupon']['coupon']['id'] if g['coupon'] else None, 1, g['failure'], g.get('coupon_line'),
                   ts(g['processing_expires']) if g['processing_expires'] else None) for g in self.groups])
        order_rows, seller_rows, relay_rows = [], [], []
        for g in self.groups:
            n = g['member_index'] + 1
            buyer_name = '테스트 유저' if n == 1 else f'회원{n:06d}'
            for ln in g['lines']:
                p = ln['product']
                order_rows.append((ln['id'], ln['number'], None, ln['qty'], p['price'], ln['total'], ln['status'], buyer_name,
                                   f'010-0000-{n % 10000:04d}', p['name'], f'syn-o-{ln["id"]}', ts(g['expires']), None, 1,
                                   ts(g['created']), ts(g['updated']), g['member'], None, g['total'], g['id'], None, ln['discount'],
                                   ln['total'] - ln['discount'], p['id'], p['id'], p['seller'], None, None))
            by_seller = {}
            for ln in g['lines']:
                s = by_seller.setdefault(ln['product']['seller'], [0, 0])
                s[0] += ln['total']
                s[1] += ln['discount']
            g['seller_orders'] = []
            for i, seller in enumerate(sorted(by_seller), 1):
                t, d = by_seller[seller]
                so = (self.next_id('seller_order'), g['id'], f'{g["number"]}-S{i}', seller, t, d, t - d, COMMISSION)
                seller_rows.append(so)
                g['seller_orders'].append(so)
            relay_rows.append((g['id'], g['payment']['id'], g['payment']['pg_order_id'], g['relay_status'],
                               ts(g['approved']) if g['approved'] else None,
                               ts(g['payment']['approving']) if g['payment']['approving'] else None))
        out.rows('commercecore', 'orders', order_rows)
        out.rows('commercecore', 'seller_order', seller_rows)
        out.rows('commercecore', 'order_payment_relay', relay_rows)
        rr_rows, rt_rows, intent_rows, p_refund_rows, p_item_rows = [], [], [], [], []
        for r in self.refund_requests:
            g, ln = r['group'], r['line']
            done = r['status'] == 'SUCCESS'
            rr_rows.append((r['id'], g['id'], g['member'], f'syn-r-{r["id"]}', sha('r', r['id']), r['amount'], r['status'],
                            ts(r['requested']), ts(r['resolved']) if done else None, None, ts(r['requested']),
                            ts(r['resolved'] if done else r['requested']), 0,
                            ts(r['resolved'] if done else self.end_ms + 5 * MIN)))
            rt_rows.append((r['id'], ln['id'], ln['product']['id'], ln['product']['seller'], r['amount'], ts(r['requested']), ln['qty'],
                            'PAID'))
            so = next(s for s in g['seller_orders'] if s[3] == ln['product']['seller'])
            request = json.dumps({'refundRequestId': r['intent_id'], 'orderRef': g['number'], 'purpose': 'USER_REFUND',
                                  'reason': 'CUSTOMER_REQUEST', 'amount': r['amount'],
                                  'items': [{'sellerOrderNumber': so[2], 'amount': r['amount']}]}, ensure_ascii=False)
            result = json.dumps({'refundRequestId': r['intent_id'], 'status': 'SUCCEEDED', 'amount': r['amount'],
                                 'resolvedAt': ts(r['resolved']) if done else None}) if done else None
            intent_rows.append((r['intent_id'], g['id'], r['id'], 'USER_REFUND', request, 'COMPLETED' if done else 'UNKNOWN',
                                'SUCCEEDED' if done else None, r['execution'], 1 if done else 0, result,
                                ts(r['resolved']) if done else None, None))
            p_refund_rows.append((r['id'], r['intent_id'], r['execution'], g['payment']['id'], 'USER_REFUND', r['amount'], request,
                                  'SUCCEEDED' if done else 'UNKNOWN', None, 1 if done else 0, result, r['amount'] if done else 0,
                                  ts(r['resolved']) if done else None, f'syn_tx_{sha("tx", r["id"])[:32]}' if done else None, 1,
                                  None if done else ts(self.end_ms + 5 * MIN), None if done else ts(r['requested'] + DAY),
                                  ts(r['requested']), ts(r['resolved'] if done else r['requested'] + 2 * SEC)))
            p_item_rows.append((r['id'], r['id'], so[2], r['amount']))
        out.rows('commercecore', 'refund_request', rr_rows)
        out.rows('commercecore', 'refund_target_order', rt_rows)
        out.rows('commercecore', 'core_refund_intent', intent_rows)

        out.rows('payment', 'payment',
                 [(y['id'], y['order_ref'], y['buyer'], y['amount'], y['refunded'], y['status'], ts(y['expires']), 'TOSS',
                   y['pg_order_id'], 1, y['pg_payment_key'], y['pg_status'], y['partial_cancelable'],
                   ts(y['approved']) if y['approved'] else None, ts(y['approving']) if y['approving'] else None,
                   ts(y['next_check']) if y['next_check'] else None, ts(y['check_deadline']) if y['check_deadline'] else None,
                   ts(y['created']), ts(max(y['updated'], y['created']))) for y in self.payments])
        out.rows('payment', 'payment_seller_amount',
                 [(so[0], g['payment']['id'], so[2], so[3], so[6], COMMISSION) for g in self.groups for so in g['seller_orders']])
        calls = sorted(self.pg_calls, key=lambda c: (c['at'], c['payment']))
        out.rows('payment', 'pg_call',
                 [(i, c['payment'], c['kind'], c['pg_order_id'], c['key'], c['outcome'], c['http'], c['code'], ts(c['at']),
                   ts(c['responded']) if c['responded'] else None) for i, c in enumerate(calls, 1)])
        out.rows('payment', 'refund', p_refund_rows)
        out.rows('payment', 'refund_item', p_item_rows)

    def main_category(self, b):
        cats = [p['category'] for p in b['products']]
        return max(CATEGORIES, key=lambda c: (cats.count(c), -CATEGORIES.index(c)))

    def broadcast_title(self, b):
        name = CATEGORY_KO[self.main_category(b)]
        hero = b['products'][0]['noun']
        if b['seller_no'] == 0:
            return f'{LOCAL_BRAND} 브랜드 데이 · {hero} 특가' if b['large'] else f'{LOCAL_BRAND} 라이브 · {hero}'
        if b['large']:
            return f'초대형 {name} 페스타 · {hero} 특가'
        theme = '프리미엄 집중 · ' if b['campaign'] else ''
        return f'{theme}{name} 라이브 · {hero}'

    def build_banners(self):
        """홈 브랜드 광고·기획전 배너의 일별·자리별 노출과 클릭. 별도 난수를 써서 다른 데이터의 결과를 바꾸지 않는다.
        구매는 만들지 않는다. 그날 결제한 회원 일부를 주문 몇 분~몇 시간 전 클릭자로 두고, 대시보드가 실제 주문과 이어 전환을 계산한다."""
        rng = random.Random(f'banner-{self.seed}')
        days = (self.end_day - self.start_day).days + 1
        pool = {}   # 날짜 번호 → 그날 결제한 (주문 시각, 회원)
        for g in self.groups:
            if g['approved'] is not None and g['member'] != LOCAL_USER_ID:
                pool.setdefault((kst_date(g['created']) - self.start_day).days, []).append((g['created'], g['member']))
        scale = self.n_members / DEFAULT_MEMBERS
        daily, clicks = [], []
        step = max(1, (days - 21) / max(1, len(EXHIBITION_ADS) - 1))
        exhibitions = [(f'exhibition-{key}', min(days - 1, round(i * step)), rng.uniform(0.6, 1.6), rng.uniform(0.6, 1.6))
                       for i, (key, _) in enumerate(EXHIBITION_ADS)]   # (키, 시작일 번호, 클릭률 배수, 전환 배수), 21일간

        def add(key, position, impressions, ctr, conversion, start, buyers):
            n = round(impressions * ctr * rng.uniform(0.85, 1.15))
            members = sum(rng.random() < AD_MEMBER_SHARE for _ in range(n))
            bought = min(len(buyers), sum(rng.random() < conversion for _ in range(members)))
            daily.append((key, str(self.start_day + dt.timedelta(days=(start - kst_ms(self.start_day)) // DAY)), position, impressions))
            for k in range(n):
                if k < bought:
                    created, member = buyers.pop()
                    at = max(start, created - rng.randrange(5 * MIN, 6 * 60 * MIN))
                else:
                    member = member_id(rng.randrange(1, self.n_members)) if k < members else None
                    at = start + rng.randrange(7 * 60 * MIN, 24 * 60 * MIN)
                clicks.append((key, position, member, at))
        for d in range(days):
            day = self.start_day + dt.timedelta(days=d)
            start = kst_ms(day)
            visits = HOME_VISITS * scale * self.growth(start) * (1.3 if day.weekday() == 5 else 1.0)
            buyers = pool.get(d, [])
            rng.shuffle(buyers)
            top = (d // 7) % 2   # 주마다 상단 배너를 바꾼다
            for i, (key, _, ctr_x, conv_x) in enumerate(BRAND_ADS):
                position = 'TOP' if i == top else 'BOTTOM'
                share, ctr = AD_POSITIONS[position]
                add(key, position, round(visits * share * rng.uniform(0.9, 1.1)), ctr * ctr_x, AD_CONVERSION * conv_x, start, buyers)
            live = sorted((e for e in exhibitions if e[1] <= d < e[1] + 21), key=lambda e: -e[1])[:6]   # 새 기획전이 앞 페이지
            for index, (key, first, ctr_x, conv_x) in enumerate(live):
                position = f'P{index // 2 + 1}'
                fatigue = max(0.55, 1 - 0.025 * (d - first))
                add(key, position, round(visits * EXHIBITION_PAGES[position] * rng.uniform(0.9, 1.1)),
                    EXHIBITION_CTR * ctr_x * fatigue, EXHIBITION_CONVERSION * conv_x, start, buyers)
        clicks.sort(key=lambda c: (c[3], c[0]))
        out = self.out
        out.rows('commercecore', 'ad_banner', [(key, 'BRAND', title) for key, title, _, _ in BRAND_ADS]
                 + [(f'exhibition-{key}', 'EXHIBITION', title) for key, title in EXHIBITION_ADS])
        out.rows('commercecore', 'ad_banner_daily', daily)
        out.rows('commercecore', 'ad_banner_click', [(i + 1, key, position, member, ts(at)) for i, (key, position, member, at) in enumerate(clicks)])

    def run(self):
        self.build_catalog()
        self.build_members()
        self.build_broadcasts()
        self.simulate_broadcasts()
        self.build_general_orders()
        self.add_stuck()
        self.process_all()
        self.build_banners()
        self.add_unknown_refund()
        self.build_attribution()
        self.assemble()
        self.out.close()
        return self

    def summary(self):
        tables = {db: {t: self.out.counts[(db, t)] for t in LOAD_ORDER[db]} for db in LOAD_ORDER}
        large = [b['id'] for b in self.broadcasts if b['large']]
        return {
            'args': {'seed': self.seed, 'start': str(self.start_day), 'end': str(self.end_day), 'members': self.n_members},
            'tables': tables,
            'broadcasts': len(self.broadcasts),
            'local_seller_broadcasts': sum(1 for b in self.broadcasts if b['seller_no'] == 0),
            'view_sessions': sum(n for n, _ in self.peaks.values()),
            'peak_concurrent': max((p for _, p in self.peaks.values()), default=0),
            'large_broadcasts': [{'id': i, 'sessions': self.peaks[i][0], 'peak_concurrent': self.peaks[i][1]} for i in large],
        }


def main(argv=None):
    ap = argparse.ArgumentParser(description='비즈니스 지표용 대규모 합성 데이터를 테이블별 COPY 파일로 만든다.')
    ap.add_argument('--seed', type=int, default=42)
    ap.add_argument('--start', default=DEFAULT_START, help='KST 시작일 YYYY-MM-DD (포함)')
    ap.add_argument('--end', default=DEFAULT_END, help='KST 종료일 YYYY-MM-DD (포함, 23:59:59 까지)')
    ap.add_argument('--members', type=int, default=DEFAULT_MEMBERS, help='회원 수. 시청 규모도 이 값에 비례한다(최소 200)')
    ap.add_argument('--out', default=os.path.join(os.path.dirname(os.path.abspath(__file__)), 'out'))
    ap.add_argument('--emit', choices=list(LOAD_ORDER), help='생성하지 않고 --out 의 파일을 그 DB 의 적재 SQL 로 표준 출력에 쓴다')
    ap.add_argument('--tables', help='--emit 에서 내보낼 테이블(쉼표 구분). 생략하면 DB 전체')
    args = ap.parse_args(argv)
    if args.emit:
        tables = args.tables.split(',') if args.tables else LOAD_ORDER[args.emit]
        emit_sql(args.out, args.emit, tables, sys.stdout.buffer)
        return 0
    started = time.time()
    gen = Generator(args.seed, args.start, args.end, args.members, out=args.out).run()
    summary = gen.summary()
    with open(os.path.join(args.out, 'summary.json'), 'w', encoding='utf-8') as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    for db, tables in summary['tables'].items():
        print(f'  {db}: ' + ', '.join(f'{k}={v:,}' for k, v in tables.items()))
    print(f'  방송 {summary["broadcasts"]}개(seller@local.test {summary["local_seller_broadcasts"]}), '
          f'시청 세션 {summary["view_sessions"]:,}, 최대 동시 시청자 {summary["peak_concurrent"]:,}, 생성 {time.time() - started:.0f}초')
    return 0


if __name__ == '__main__':
    sys.exit(main())
