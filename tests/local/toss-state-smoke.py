import json
import os
import urllib.error
import urllib.request
import uuid

BASE = os.environ.get('TOSS_MOCK_URL', 'http://127.0.0.1:59080').rstrip('/')


def call(method, path, data=None, idempotency_key=None):
    headers = {'Content-Type': 'application/json'}
    if idempotency_key:
        headers['Idempotency-Key'] = idempotency_key
    request = urllib.request.Request(
        BASE + path, json.dumps(data).encode() if data is not None else None,
        headers, method=method,
    )
    try:
        response = urllib.request.urlopen(request)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        status, body = response.status, response.read().decode()
    print(status, body[:600])
    return status, json.loads(body), body


def confirm(key):
    status, payment, _ = call('POST', '/v1/payments/confirm', {
        'paymentKey': key, 'orderId': 'od-test', 'amount': 10000,
    })
    assert status == 200 and payment['status'] == 'DONE'


def cancel(key, reason, amount=None, idem=None):
    data = {'cancelReason': reason}
    if amount is not None:
        data['cancelAmount'] = amount
    return call('POST', f'/v1/payments/{key}/cancel', data, idem)


key = 'pk-smoke-' + uuid.uuid4().hex
other = 'pk-smoke-' + uuid.uuid4().hex
confirm(key)
status, payment, first = cancel(key, 'part', 3000, 'one')
assert status == 200 and payment['status'] == 'PARTIAL_CANCELED'
assert payment['balanceAmount'] == 7000 and len(payment['cancels']) == 1
transaction_key = payment['cancels'][0]['transactionKey']
assert transaction_key and len(transaction_key) <= 64
confirm(other)
status, other_payment, _ = cancel(other, 'part', 3000, 'one')
assert status == 200 and other_payment['cancels'][0]['transactionKey'] != transaction_key
status, payment, _ = cancel(key, 'full', idem='two')
assert status == 200 and payment['status'] == 'CANCELED'
assert payment['cancels'][1]['cancelAmount'] == 7000
status, payment, _ = call('GET', f'/v1/payments/{key}')
assert status == 200 and payment['orderId'] == 'od-test'
assert payment['totalAmount'] == 10000 and len(payment['cancels']) == 2
assert payment['cancels'][0]['transactionKey'] == transaction_key
status, payment, _ = cancel(key, 'again', idem='three')
assert status == 400 and payment['code'] == 'ALREADY_CANCELED_PAYMENT'
status, payment, replay = cancel(key, 'part', 3000, 'one')
assert status == 200 and first == replay
status, payment, _ = call('GET', f'/v1/payments/{key}')
assert payment['balanceAmount'] == 0 and len(payment['cancels']) == 2
status, payment, _ = call('GET', '/v1/payments/missing-' + uuid.uuid4().hex)
assert status == 404 and payment['code'] == 'NOT_FOUND_PAYMENT'
status, payment, _ = call('POST', '/v1/payments/confirm', {
    'paymentKey': 'pk-5xx', 'orderId': 'x', 'amount': 10000,
})
assert status == 500 and payment['code'] == 'FAILED_INTERNAL_SYSTEM_PROCESSING'


def scenario(prefix, amount=4321):
    key = f'{prefix}-{uuid.uuid4().hex}'
    order_id = 'od-' + uuid.uuid4().hex[:8]
    status, payment, _ = call('POST', '/v1/payments/confirm', {
        'paymentKey': key, 'orderId': order_id, 'amount': amount,
    })
    return key, order_id, status, payment


# 시나리오 키는 접두어로 고르고 요청 값을 돌려준다(#122).
# 기본 confirm도 요청 값을 돌려주므로 시나리오 매핑만 내는 고정 approvedAt으로 매핑을 구분한다.
FIXED_APPROVED_AT = '2026-11-16T10:00:00+09:00'


def echoed(prefix, amount=4321):
    key, order_id, status, payment = scenario(prefix, amount)
    assert status == 200 and payment['approvedAt'] == FIXED_APPROVED_AT
    assert (payment['paymentKey'], payment['orderId'], payment['totalAmount']) == (key, order_id, amount)
    status, payment, _ = call('GET', f'/v1/payments/{key}')
    assert status == 200 and (payment['orderId'], payment['totalAmount']) == (order_id, amount)


echoed('pk-ok')
echoed('pk-retry')
if os.environ.get('TOSS_MOCK_SLOW') == '1':  # 12초 지연이라 기본은 건너뛴다
    echoed('pk-slow')
key, order_id, status, payment = scenario('pk-decline')
assert status == 403 and payment['code'] == 'REJECT_CARD_PAYMENT'
status, payment, _ = call('GET', f'/v1/payments/pk-5xx-{uuid.uuid4().hex}')
assert status == 404 and payment['code'] == 'NOT_FOUND_PAYMENT'  # 승인 요청이 없으면 상태도 없다
key, order_id, status, payment = scenario('pk-5xx')
assert status == 500
status, payment, _ = call('GET', f'/v1/payments/{key}')
assert status == 200 and payment['status'] == 'DONE'
assert (payment['orderId'], payment['totalAmount']) == (order_id, 4321)
key, order_id, status, payment = scenario('pk-mismatch')
assert status == 200 and payment['approvedAt'] == FIXED_APPROVED_AT
assert payment['orderId'] == order_id and payment['totalAmount'] == 1
status, payment, _ = call('GET', f'/v1/payments/{key}')
assert status == 200 and payment['orderId'] == order_id and payment['totalAmount'] == 1
key, order_id, status, payment = scenario('pk-okay', 7)
assert status == 200 and payment['approvedAt'] != FIXED_APPROVED_AT  # 기본 confirm

# 고정 키 하위 호환(Backend payment.http 값).
for key, order_id in (('pk-ok', 'OD-LOCAL-OK-1'), ('pk-retry', 'OD-LOCAL-DECLINE-2')):
    status, payment, _ = call('POST', '/v1/payments/confirm', {
        'paymentKey': key, 'orderId': order_id, 'amount': 30000,
    })
    assert status == 200 and payment['paymentKey'] == key and payment['orderId'] == order_id
    status, payment, _ = call('GET', f'/v1/payments/{key}')
    assert status == 200 and payment['orderId'] == order_id
print('PASS')
