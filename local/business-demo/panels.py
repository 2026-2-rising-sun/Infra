#!/usr/bin/env python3
"""데모 Grafana HTTP API 로 06 · 비즈니스 지표 대시보드의 모든 패널 쿼리를 실행하고 시간을 잰다. 표준 라이브러리만 쓴다.

데이터소스 상태 → 대시보드 프로비저닝 → 템플릿 변수(위에서 아래로, 앞 변수를 끼워 넣는다) → 패널 target 마다 /api/ds/query.
/api/ds/query 는 템플릿 변수를 바꿔 주지 않으므로 Grafana 화면의 치환(:sqlstring, :csv, allValue)을 여기서 흉내 낸다.
변수 선택은 두 가지다: 기본값(All·전체), 좁힌 값(seller@local.test · 회원 · 그 판매자의 최신 대형 방송 / 카테고리 BEAUTY).
기본 구간은 대시보드 기본값(now-30d ~ now). 오류·빈 결과가 있으면 종료 코드 1, 3초를 넘은 쿼리는 표시한다.
  python3 panels.py [--from now-30d] [--to now] [--repeat 1]
"""
import argparse
import base64
import concurrent.futures
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

PORT = os.environ.get('DEMO_GRAFANA_PORT', '13300')
BASE = f'http://127.0.0.1:{PORT}'
AUTH = 'Basic ' + base64.b64encode(f'admin:{os.environ.get("DEMO_GRAFANA_ADMIN_PASSWORD", "demo-admin")}'.encode()).decode()
LOCAL_SELLER = 'df9d130a-dbbd-39dd-a454-fac3cc24f3a2'   # seller@local.test
SLOW_MS = 3000


def call(path, body=None):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={'Authorization': AUTH, 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read() or b'{}')
    except urllib.error.HTTPError as e:
        raw = e.read() or b'{}'
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {'message': raw.decode(errors='replace')}


def query(target, frm, to):
    started = time.monotonic()
    code, body = call('/api/ds/query', {'from': frm, 'to': to, 'queries': [target]})
    elapsed = (time.monotonic() - started) * 1000
    res = body.get('results', {}).get(target['refId'], {})
    error = res.get('error') or (None if code == 200 else body.get('message', body))
    return res.get('frames', []), error, elapsed


def interpolate(sql, variables, selected):
    """Grafana 화면과 같은 규칙: All + allValue 는 그 문자열 그대로, All 은 모든 옵션, :sqlstring 은 따옴표, :csv 는 쉼표."""
    def replace(match):
        name, fmt = match.group(1), match.group(2)
        if name not in variables:
            return match.group(0)
        var = variables[name]
        values = selected.get(name)
        if values is None:                                     # All
            if var.get('allValue') is not None:
                return var['allValue']
            values = var.get('values') if var.get('includeAll') else var.get('values', [])[:1]
        if fmt == 'sqlstring' or (fmt is None and var.get('multi')):
            return ','.join("'" + str(v).replace("'", "''") + "'" for v in values)
        return ','.join(str(v) for v in values)
    return re.sub(r'\$\{(\w+)(?::(\w+))?\}', replace, sql)


def resolve_variables(dashboard, selection, frm, to, verbose):
    variables, selected, fails = {}, {}, 0
    for var in dashboard['templating']['list']:
        name = var['name']
        info = dict(var)
        if var['type'] == 'query':
            sql = interpolate(var['query'], variables, selected)
            frames, error, elapsed = query({'refId': 'V', 'datasource': var['datasource'], 'rawSql': sql, 'format': 'table'}, frm, to)
            columns = frames[0]['data']['values'] if frames and frames[0]['data']['values'] else [[]]
            info['values'] = columns[0]
            if error or not columns[0]:
                fails += 1
            if verbose:
                print(f'  변수 {name}: {len(columns[0])}개 {elapsed:.0f}ms {error or ""}')
        else:
            info['values'] = [o['value'] for o in var['options']]
        variables[name] = info
        if name in selection:
            selected[name] = selection[name](info)
        elif not var.get('includeAll'):
            selected[name] = [info['values'][0]]
        elif name == 'broadcast':
            selected[name] = None
    return variables, selected, fails


def frame_rows(frames):
    rows, preview = 0, []
    for f in frames:
        values = f.get('data', {}).get('values', [])
        names = [x.get('name') for x in f.get('schema', {}).get('fields', [])]
        if values:
            rows += len(values[0])
            if not preview and values[0]:
                preview = [f'{n}={col[0]}' for n, col in zip(names, values)][:3]
    return rows, preview


def latest_large_broadcast(info):
    frames, error, _ = query({'refId': 'L', 'datasource': {'type': 'grafana-postgresql-datasource', 'uid': 'pg-live'}, 'format': 'table',
                              'rawSql': 'SELECT broadcast_id FROM bi.broadcast WHERE peak_concurrent >= 0 AND broadcast_id IN (' +
                                        ','.join(str(v) for v in info['values'][:300]) + ') ORDER BY peak_concurrent DESC, started_at DESC LIMIT 1'},
                             'now-1y', 'now')
    if error:
        sys.exit(f'방송 선택 실패: {error}')
    return [frames[0]['data']['values'][0][0]]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--from', dest='frm', default='now-30d')
    ap.add_argument('--to', default='now')
    ap.add_argument('--repeat', type=int, default=1, help='쿼리마다 반복 횟수(가장 느린 값을 기록)')
    args = ap.parse_args()

    fails = 0
    for uid in ['pg-live', 'pg-commercecore', 'pg-payment']:
        code, body = call(f'/api/datasources/uid/{uid}/health')
        print(f'데이터소스 {uid}: http={code} {body.get("status")} {body.get("message")}')
        fails += body.get('status') != 'OK'
    code, dash = call('/api/dashboards/uid/business')
    if code != 200:
        sys.exit(f'대시보드 uid business 를 찾지 못했다: http={code} {dash}')
    d = dash['dashboard']
    panels = [p for p in d['panels'] if p.get('targets')]
    print(f'대시보드: {d["title"]} · 패널 {len(panels)}개 · 폴더 {dash["meta"].get("folderTitle")} · URL {BASE}{dash["meta"]["url"]}')

    scenarios = [
        ('기본값(전체)', args.frm, args.to, {}),
        ('seller@local.test · 회원 · 최대 방송', 'now-1y', args.to,
         {'seller': lambda i: [LOCAL_SELLER], 'viewer': lambda i: ['MEMBER'], 'broadcast': latest_large_broadcast}),
        ('카테고리 BEAUTY · 비회원 · 전체 기간', '2026-08-01T00:00:00.000Z', args.to,
         {'category': lambda i: ['BEAUTY'], 'viewer': lambda i: ['GUEST']}),
        ('필터 없음 · 전체 기간', '2026-08-01T00:00:00.000Z', args.to, {}),
    ]
    timings, total = [], 0
    for title, frm, to, selection in scenarios:
        print(f'\n## {title} ({frm} ~ {to})')
        variables, selected, var_fails = resolve_variables(d, selection, frm, to, verbose=True)
        fails += var_fails
        targets = []
        for p in panels:
            for t in p['targets']:
                targets.append((p, dict(t, rawSql=interpolate(t['rawSql'], variables, selected))))
        for p, t in targets:
            total += 1
            elapsed = 0
            for _ in range(args.repeat):
                frames, error, once = query(t, frm, to)
                elapsed = max(elapsed, once)
            rows, preview = frame_rows(frames)
            label = f'#{p["id"]} {p["title"]} [{t["refId"]}]'
            status = 'ERR' if error else 'EMPTY' if rows == 0 else 'SLOW' if elapsed > SLOW_MS else 'OK'
            timings.append((elapsed, title, label))
            if status != 'OK' or title == scenarios[0][0]:
                print(f'{status:5} {elapsed:7.0f}ms {label} rows={rows} {error or ""} {" ".join(preview)}')
            # 좁힌 선택에서는 값이 없을 수 있다(예: 비회원의 회원 전용 지표). 기본값에서만 빈 결과를 실패로 본다.
            fails += bool(error) or (rows == 0 and title == scenarios[0][0])
        started = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            list(pool.map(lambda x: query(x[1], frm, to), targets))
        print(f'  패널 {len(targets)}개 동시 요청 전체 시간: {time.monotonic() - started:.1f}초')

    print('\n가장 느린 쿼리 10개')
    for elapsed, title, label in sorted(timings, reverse=True)[:10]:
        print(f'  {elapsed:7.0f}ms  {label}  [{title}]')
    slow = sum(1 for e, _, _ in timings if e > SLOW_MS)
    print(f'\n총 {total} target 실행 · 실패(오류·기본값 빈 결과) {fails} · {SLOW_MS / 1000:.0f}초 초과 {slow}')
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
