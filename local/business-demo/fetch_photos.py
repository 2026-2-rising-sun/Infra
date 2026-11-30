#!/usr/bin/env python3
"""상품 종류(generate.NOUNS)마다 Pixabay 에서 실물 사진을 받아 photos/ 에 둔다. macOS(sips) 전용.

  PIXABAY_KEY_FILE=~/키파일 python3 fetch_photos.py  키는 로그인 후 https://pixabay.com/api/docs/ 에 보인다(무료)
  PIXABAY_API_KEY=... python3 fetch_photos.py
  ... fetch_photos.py --candidates <폴더> [상품 종류 ...]   고를 후보 시트. 고른 ID 는 photos/picks.json

결과: photos/<번호>-<n>.jpg(정사각 600px, 상품 이미지), photos/<번호>-<n>-wide.jpg(480x270, 방송 썸네일),
photos/index.json(상품 종류 → 파일 목록), photos/CREDITS.md(사진가·원본 주소). Pixabay Content License: 무료 사용, 출처 표기 선택.
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import generate as G  # noqa: E402

PER_NOUN = 3
# 검색어(영어). 쇼핑몰 썸네일처럼 물건이 중심인 사진이 나오게 고른다.
QUERIES = {
    '캐시미어 니트': 'knit sweater folded', '울 코트': 'wool coat', '데님 팬츠': 'denim jeans folded',
    '레더 스니커즈': 'sneakers', '실크 스카프': 'scarf', '패딩 점퍼': 'down jacket', '린넨 셔츠': 'shirt hanger',
    '수분 앰플': 'serum dropper bottle', '비타민 세럼': 'serum bottle', '선크림': 'sunscreen',
    '쿠션 팩트': 'makeup compact', '립 틴트': 'lipstick', '클렌징 오일': 'cosmetic oil bottle', '시카 크림': 'face cream jar',
    '한우 선물세트': 'raw beef steak', '제철 사과': 'red apples', '유기농 그래놀라': 'granola bowl', '콜드브루 원액': 'iced coffee',
    '견과 믹스': 'mixed nuts', '김치 세트': 'kimchi', '수제 잼': 'jam jar',
    '극세사 이불': 'blanket', '무선 청소기 필터': 'vacuum cleaner', '향초': 'scented candle jar',
    '스텐 냄비': 'stainless steel pot', '수납 박스': 'storage basket', '디퓨저': 'reed diffuser', '호텔 수건': 'white towels stack',
    '무선 이어폰': 'wireless earbuds', '태블릿': 'ipad', '스마트워치': 'apple watch', '기계식 키보드': 'computer keyboard',
    '포터블 SSD': 'external hard drive', '블루투스 스피커': 'speaker', '로봇 청소기': 'robot vacuum cleaner',
    '유아 내복': 'baby clothes', '원목 블록': 'wooden blocks', '아기 물티슈': 'wet wipes', '키즈 우비': 'raincoat',
    '그림책 세트': 'picture book', '이유식 용기': 'baby food jars', '보행기': 'baby walker',
    '반려견 간식': 'dog treats', '캠핑 의자': 'camping chair', '요가 매트': 'yoga mat', '여행용 파우치': 'cosmetic bag',
    '문구 세트': 'stationery', '차량용 방향제': 'car air freshener', '화분': 'potted plant',
}
OUT = pathlib.Path(__file__).resolve().parent / 'photos'


def api_key():
    key = os.environ.get('PIXABAY_API_KEY')
    if not key and os.environ.get('PIXABAY_KEY_FILE'):
        key = pathlib.Path(os.path.expanduser(os.environ['PIXABAY_KEY_FILE'])).read_text().strip()
    if not key:
        sys.exit('PIXABAY_API_KEY 또는 PIXABAY_KEY_FILE 이 필요하다.')
    return key


def get(url, headers=None):
    req = urllib.request.Request(url, headers={'User-Agent': 'business-demo-photos/1.0', **(headers or {})})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def size_of(path):
    out = subprocess.run(['sips', '-g', 'pixelWidth', '-g', 'pixelHeight', str(path)], capture_output=True, text=True, check=True).stdout
    values = {k.strip(): v for k, v in (line.split(': ') for line in out.split('\n')[1:] if ': ' in line)}
    return int(values['pixelWidth'].strip()), int(values['pixelHeight'].strip())


def crop(src, dst, ratio_w, ratio_h, out_w, out_h):
    """가운데를 ratio 비율로 잘라 out 크기의 JPEG 로 만든다."""
    w, h = size_of(src)
    cw, ch = (w, w * ratio_h // ratio_w) if w * ratio_h <= h * ratio_w else (h * ratio_w // ratio_h, h)
    subprocess.run(['sips', '-s', 'format', 'jpeg', '-s', 'formatOptions', '82', '--cropToHeightWidth', str(ch), str(cw),
                    '-z', str(out_h), str(out_w), str(src), '--out', str(dst)], capture_output=True, check=True)


def search(key, **params):
    q = urllib.parse.urlencode({'key': key, 'image_type': 'photo', 'safesearch': 'true', **params})
    return json.loads(get(f'https://pixabay.com/api/?{q}'))['hits']


def candidates(key, directory, only):
    """사람이 고르도록 상품 종류마다 후보 미리보기와 시트(sheet.html)를 만든다. 고른 ID 는 photos/picks.json 에 적는다."""
    directory = pathlib.Path(directory)
    sections = []
    for i, noun in enumerate(NOUN_ORDER):
        if only and noun not in only:
            continue
        (directory / f'{i:02d}').mkdir(parents=True, exist_ok=True)
        cells = []
        for photo in search(key, q=QUERIES[noun], per_page=12):
            (directory / f'{i:02d}' / f'{photo["id"]}.jpg').write_bytes(get(photo['webformatURL']))
            cells.append(f'<figure><img src="{i:02d}/{photo["id"]}.jpg"><figcaption>{photo["id"]}</figcaption></figure>')
        sections.append(f'<section data-i="{i}"><h2>{i:02d} {noun} ({QUERIES[noun]})</h2><div>{"".join(cells)}</div></section>')
        print(f'{i:02d} {noun}: 후보 {len(cells)}장', flush=True)
        time.sleep(0.3)
    (directory / 'sheet.html').write_text(
        '<!doctype html><meta charset="utf-8"><style>body{font:12px sans-serif;margin:2px}h2{font-size:12px;margin:2px 0}'
        'div{display:flex;flex-wrap:wrap;gap:2px}figure{margin:0;position:relative}img{width:64px;height:64px;object-fit:cover;display:block}'
        'figcaption{position:absolute;left:0;top:0;background:#000;color:#fff;font-size:9px;padding:0 2px}</style>' + ''.join(sections)
        + '<script>const p=new URLSearchParams(location.search),a=+p.get("a"),b=+(p.get("b")??99);'
        'document.querySelectorAll("section").forEach(s=>{if(+s.dataset.i<a||+s.dataset.i>b)s.remove()})</script>', encoding='utf-8')


NOUN_ORDER = [n for nouns in G.NOUNS.values() for n in nouns]


def main():
    key = api_key()
    missing = [n for n in NOUN_ORDER if n not in QUERIES]
    if missing:
        sys.exit(f'검색어가 없는 상품 종류: {missing}')
    if len(sys.argv) > 2 and sys.argv[1] == '--candidates':
        return candidates(key, sys.argv[2], set(sys.argv[3:]))
    picks_file = OUT / 'picks.json'
    picks = json.loads(picks_file.read_text(encoding='utf-8')) if picks_file.exists() else {}
    OUT.mkdir(exist_ok=True)
    for old in OUT.glob('*.jpg'):
        old.unlink()
    index, credits = {}, []
    with tempfile.TemporaryDirectory() as tmp:
        for i, noun in enumerate(NOUN_ORDER):
            if picks.get(noun):   # 고른 사진. 없으면 검색 상위
                hits = [search(key, id=pid)[0] for pid in picks[noun]]
            else:
                hits = search(key, q=QUERIES[noun], per_page=20)
            names = []
            for photo in hits[:PER_NOUN]:
                raw = pathlib.Path(tmp) / f'{photo["id"]}.jpg'
                raw.write_bytes(get(photo['largeImageURL']))
                name = f'{i:02d}-{len(names) + 1}.jpg'
                crop(raw, OUT / name, 1, 1, 600, 600)
                crop(raw, OUT / name.replace('.jpg', '-wide.jpg'), 16, 9, 480, 270)
                names.append(name)
                credits.append(f'| {name} | {noun} | {photo["user"]} | [Pixabay]({photo["pageURL"]}) |')
            index[noun] = names
            print(f'{i:02d} {noun}: {len(names)}장', flush=True)
            time.sleep(0.3)
    (OUT / 'index.json').write_text(json.dumps(index, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    (OUT / 'CREDITS.md').write_text(
        '# 데모 상품 사진 출처\n\n`fetch_photos.py` 가 [Pixabay](https://pixabay.com) 에서 받았다. '
        '[Pixabay Content License](https://pixabay.com/service/license-summary/): 무료 사용, 출처 표기 선택.\n\n'
        '| 파일 | 상품 종류 | 사진가 | 원본 |\n|---|---|---|---|\n' + '\n'.join(credits) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
