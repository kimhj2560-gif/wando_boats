"""완도 낚시배 예약 현황 갱신 스크립트 (GitHub Actions에서 매일 실행).

각 선사의 예약 페이지(HTML)를 직접 읽어 날짜별 예약 인원·정원을 숫자로 계산하고
data.csv 를 새로 만든다. "예약마감" 같은 문구가 아니라 숫자로만 판단한다.

사용법:
  python scripts/update.py                # 실제 사이트에서 읽기
  python scripts/update.py --samples DIR  # 저장된 HTML로 시험 (오프라인)
"""
import argparse, csv, datetime as dt, json, os, re, sys, time
from collections import defaultdict
from pathlib import Path

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
KST = dt.timezone(dt.timedelta(hours=9))
WD = '월화수목금토일'
UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/124.0 Safari/537.36')

# 대상 어종 정규화: 페이지 글에서 처음 나오는 어종을 대표 어종으로 쓴다.
SPECIES = [('대방어', '방어'), ('방어', '방어'), ('부시리', '부시리'), ('참돔', '참돔'), ('갈치', '갈치'),
           ('쭈꾸미', '주꾸미'), ('주꾸미', '주꾸미'), ('쭈갑', '주꾸미'), ('갑오징어', '갑오징어'), ('문어', '문어'),
           ('한치', '한치'), ('무늬오징어', '무늬오징어'), ('우럭', '우럭'), ('광어', '광어'), ('감성돔', '감성돔'),
           ('쏨뱅이', '쏨뱅이'), ('열기', '열기'), ('볼락', '볼락'), ('삼치', '삼치'), ('돌돔', '돌돔'),
           ('농어', '농어'), ('민어', '민어'), ('타이라바', '참돔')]


def main_species(text):
    best = None
    for kw, name in SPECIES:
        i = (text or '').find(kw)
        if i >= 0 and (best is None or i < best[0]):
            best = (i, name)
    return best[1] if best else None


WEATHER = ('기상악화', '기상불량', '기상', '풍랑', '주의보', '태풍', '결항', '출항불가', '출조불가', '출항 불가', '출조 불가')
# 공지 글은 "기상악화 시 취소될 수 있습니다" 같은 안내문이 흔해서, 확정 표현만 본다.
STRONG_NOTICE = ('취소합니다', '취소 합니다', '취소되었습니다', '취소 되었습니다', '출항불가입니다', '출조불가입니다',
                 '출항 불가입니다', '출조 불가입니다', '결항합니다', '결항입니다', '휴항합니다')


def cancel_reason(status_text, notice_text=''):
    """예약칸(상태) 글자와 공지 글에서 출항 취소 사유를 찾는다. 없으면 None."""
    t = status_text or ''
    if any(k in t for k in WEATHER):
        return '기상 취소'
    if '점검' in t:
        return '점검'
    if '취소' in t:
        return '출항 취소'
    if any(k in t for k in ('휴무', '휴항', '휴업')):
        return '휴무'
    n = notice_text or ''
    if any(k in n for k in STRONG_NOTICE):
        return '기상 취소' if any(k in n for k in WEATHER) else '출항 취소'
    return None


def norm(s):
    s = re.sub(r'\(.*?\)', '', s or '')
    s = s.replace('협력선박', '')
    return re.sub(r'\s+', '', s)


def ints(text, pat):
    return [int(x) for x in re.findall(pat, text or '')]


# ---------------------------------------------------------------- fetch
class Fetcher:
    def __init__(self, samples=None):
        self.samples = samples
        self.cache = {}
        if not samples:
            import requests
            self.s = requests.Session()
            self.s.headers.update({'User-Agent': UA, 'Accept-Language': 'ko-KR,ko;q=0.9'})

    def get(self, url, encoding=None):
        if url in self.cache:
            return self.cache[url]
        if self.samples:
            html = self.samples.get(url)
        else:
            html = None
            for attempt in range(2):
                try:
                    r = self.s.get(url, timeout=(10, 30))
                    if r.status_code == 200:
                        if encoding:
                            r.encoding = encoding
                        elif not r.encoding or r.encoding.lower() == 'iso-8859-1':
                            r.encoding = r.apparent_encoding
                        html = r.text
                        break
                    print(f'  ! {url} HTTP {r.status_code}', file=sys.stderr)
                except Exception as e:  # noqa
                    print(f'  ! {url} {type(e).__name__}: {e}', file=sys.stderr)
                time.sleep(3 * (attempt + 1))
        self.cache[url] = html
        return html


def month_keys(dates):
    return sorted({(d.year, d.month) for d in dates})


# ---------------------------------------------------------------- parsers
# 각 파서는 {(배이름정규화, 'YYYY-MM-DD'): {booked, capacity, target, no_trip, note}} 를 돌려준다.

TIDES = {}  # 날짜 → 물때 (선상24 달력에 날짜마다 적혀 있음)


def parse_sunsang24(html):
    out = {}
    soup = BeautifulSoup(html, 'html.parser')
    for day in soup.select('table.shipsinfo_daywarp[id^=d]'):
        ds = day['id'][1:]
        td = day.select_one('td.date_info2')
        if td and td.get_text(strip=True):
            TIDES.setdefault(ds, td.get_text(strip=True))
        for unit in day.select('table.ship_unit'):
            t = unit.select_one('td.ship_info .title')
            if not t:
                continue
            name = norm(t.get_text(' ', strip=True))
            fish = unit.select_one('#fish')
            fish = fish.get_text(' ', strip=True) if fish else ''
            remain = unit.select_one('li.remain')
            rtext = remain.get_text(' ', strip=True) if remain else ''
            st = remain.select_one('.shipping_status') if remain else None
            stext = st.get_text(strip=True) if st else ''
            rec = {'target': fish, 'note': rtext[:60], 'no_trip': False, 'booked': None, 'capacity': None}
            m_bk = re.search(r'예약\s*/\s*(\d+)\s*명', rtext)
            m_first = re.search(r'(\d+)\s*명', rtext)
            notice = unit.select_one('.notice, #notice, li.notice')
            why = cancel_reason(stext + ' ' + rtext, notice.get_text(' ', strip=True) if notice else '')
            if why:
                rec.update(no_trip=True, note=why, booked=int(m_bk.group(1)) if m_bk else None)
            elif '마감' in stext and m_bk:
                rec.update(booked=int(m_bk.group(1)), capacity=int(m_first.group(1)) if m_first else int(m_bk.group(1)))
                if rec['capacity'] < rec['booked']:
                    rec['capacity'] = rec['booked']
            elif m_first:
                remaining = int(m_first.group(1))
                bk = int(m_bk.group(1)) if m_bk else 0
                rec.update(booked=bk, capacity=remaining + bk)
            else:
                rec.update(no_trip=True, note=rtext[:40] or '일정 없음')
            out[(name, ds)] = rec
    return out


def parse_thefishing(html):
    out = {}
    soup = BeautifulSoup(html, 'html.parser')
    for div in soup.select('div.new-divs[id^=new-div-]'):
        d = div['id'].split('-')[-1]
        ds = f'{d[:4]}-{d[4:6]}-{d[6:]}'
        for tr in div.select('table.r_mytable > tr, table.r_mytable > tbody > tr'):
            tds = tr.find_all('td', recursive=False)
            if len(tds) != 3:
                continue
            nm = tds[0].find('span')
            if not nm:
                continue
            name = norm(nm.get_text(strip=True))
            booked, kind = 0, ''
            for row in tds[1].select('tr'):
                cells = row.find_all('td', recursive=False)
                if len(cells) < 2:
                    continue
                label = cells[0].get_text(strip=True)
                val = cells[1].get_text(' ', strip=True)
                if label == '낚시종류':
                    kind = val
                elif label in ('예약확정', '입금대기', '예약자'):
                    booked += sum(ints(val, r'님\s*\((\d+)\)'))
            img = tds[2].find('img', src=re.compile(r'r_x_\d+'))
            remaining = int(re.search(r'r_x_(\d+)', img['src']).group(1)) if img else None
            rtext = tds[2].get_text(' ', strip=True) + ' ' + ' '.join(i.get('alt', '') for i in tds[2].find_all('img'))
            notice = ' '.join(c.get_text(' ', strip=True) for row in tds[1].select('tr')
                              for c in row.find_all('td', recursive=False)[1:2]
                              if row.find('td') and row.find('td').get_text(strip=True) == '공지')
            why = None if img else cancel_reason(rtext, notice)
            if remaining is None:
                m = re.search(r'(\d+)\s*명', rtext)
                if m:
                    remaining = int(m.group(1))
                elif '완료' in rtext or '마감' in rtext:
                    remaining = 0
            rec = {'target': kind, 'note': '', 'no_trip': False, 'booked': booked,
                   'capacity': (booked + remaining) if remaining is not None else None}
            if why:
                rec.update(no_trip=True, note=why)
            out[(name, ds)] = rec
    return out


def parse_clubsea(html):
    out = {}
    soup = BeautifulSoup(html, 'html.parser')
    tb = soup.select_one('table.calendar_list tbody')
    if not tb:
        return out
    for tr in tb.find_all('tr', recursive=False):
        ds = tr.get('data-dn_date')
        nm = tr.select_one('p.mt10 strong')
        if not ds or not nm:
            continue
        name = norm(nm.get_text(strip=True))
        booked = 0
        for r in tr.select('div.reservation_row'):
            cls = ' '.join(r.get('class', []))
            if 'status_FINALCOMPLETE' in cls or 'status_COMPLETE' in cls:
                booked += sum(ints(r.get_text(' '), r'\((\d+)\s*명\)'))
        left = tr.select_one('td.left_person')
        ltext = left.get_text(' ', strip=True) if left else ''
        notice = tr.select_one('.notice_title')
        ntext = notice.get_text(' ', strip=True).replace('공지', '', 1).strip() if notice else ''
        rec = {'target': ntext[:40], 'note': ltext, 'no_trip': False, 'booked': booked, 'capacity': None}
        m = re.search(r'(\d+)\s*명', ltext)
        why = cancel_reason(ltext, ntext)
        if why:
            rec.update(no_trip=True, note=why)
        elif m:
            rec['capacity'] = booked + int(m.group(1))
        elif '완료' in ltext or '마감' in ltext:
            rec['capacity'] = booked
        out[(name, ds)] = rec
    return out


def parse_wandosun(html):
    out = {}
    soup = BeautifulSoup(html, 'html.parser')
    for tr in soup.select('tr[id^=prodDate_]'):
        ds = tr['id'].split('_', 1)[1]
        for b in tr.select('tr.bookingTr'):
            tds = b.find_all('td', recursive=False)
            if len(tds) < 3:
                continue
            name = norm(tds[0].get_text(' ', strip=True).replace('예약하기', ''))
            mid = tds[1].get_text(' ', strip=True)
            booked = sum(ints(mid, r'\((\d+)\s*명\)'))
            seats = ints(mid, r'\((\d+)\s*석\)')
            rtext = tds[2].get_text(' ', strip=True)
            m = re.search(r'(\d+)\s*명', rtext)
            rec = {'target': mid[:60], 'note': rtext, 'no_trip': False, 'booked': booked, 'capacity': None}
            why = cancel_reason(rtext, mid)
            if why:
                rec.update(no_trip=True, note=why)
            elif m:
                rec['capacity'] = booked + int(m.group(1))
            elif '마감' in rtext:
                rec['capacity'] = max([booked] + seats)
            out[(name, ds)] = rec
    return out


def parse_skfish(html, year, month):
    out = {}
    soup = BeautifulSoup(html, 'html.parser')
    for tr in soup.find_all('tr'):
        tds = tr.find_all(['td', 'TD'], recursive=False)
        if len(tds) != 5:
            continue
        m = re.match(r'\s*(\d+)\D', tds[0].get_text(strip=True))
        if not m or not tds[0].find('b'):
            continue
        ds = f'{year:04d}-{month:02d}-{int(m.group(1)):02d}'
        names = tds[2].get_text(' ', strip=True)
        listed = sum(ints(names, r'\((\d+)\)'))
        cnt = ints(tds[3].get_text(' ', strip=True), r'(\d+)')
        booked = cnt[0] if cnt else listed
        rec = {'target': names[:60], 'note': '', 'no_trip': False, 'booked': booked, 'capacity': None}
        why = cancel_reason(tds[4].get_text(' ', strip=True), names)
        if why:
            rec.update(no_trip=True, note=why)
        out[('완도서경낚시', ds)] = rec
    return out


def parse_nulbit(html, year, month):
    out = {}
    for m in re.finditer(r"<font size='5pt'><font color=\w+>(\d+)</font></font></b></div>(.*?)</td>", html, re.S):
        day, body = int(m.group(1)), m.group(2)
        ds = f'{year:04d}-{month:02d}-{day:02d}'
        title = re.search(r'<font color=red><b>(.*?)</b></font>', body)
        title = re.sub(r'<.*?>', '', title.group(1)).strip() if title else ''
        bc = re.search(r'예약인원\s*:\s*<b><font color=\w+>(\d+)</b></font>\s*/\s*<b>(\d+)</b>', body)
        rec = {'target': title, 'note': title, 'no_trip': False, 'booked': None, 'capacity': None}
        why = cancel_reason(title)
        if why:
            rec.update(no_trip=True, note=why, booked=int(bc.group(1)) if bc else None)
        elif bc:
            rec.update(booked=int(bc.group(1)), capacity=int(bc.group(2)) or None)
        out[('늘빛호', ds)] = rec
    return out


# ---------------------------------------------------------------- per-site fetch
def collect(master, dates, fx):
    """returns {url: (parsed_dict or None)}"""
    results = {}
    months = month_keys(dates)
    for url in sorted({b['url'] for b in master if b['online'] and not b.get('external')}):
        parsed, ok = {}, False
        try:
            if 'sunsang24.com' in url:
                base = url.split('/ship/')[0] + '/ship/schedule_fleet'
                for (y, mth) in months:
                    u = base if (y, mth) == months[0] else f'{base}/{y:04d}{mth:02d}'
                    h = fx.get(u)
                    if h:
                        parsed.update(parse_sunsang24(h)); ok = True
            elif 'thefishing.kr' in url:
                h = fx.get(url)
                if h:
                    parsed.update(parse_thefishing(h)); ok = True
            elif 'clubseawando' in url:
                h = fx.get(url)
                if h:
                    parsed.update(parse_clubsea(h)); ok = True
            elif 'wandosun' in url:
                for (y, mth) in months:
                    u = url if (y, mth) == months[0] else f'{url}&select={y:04d}-{mth:02d}-01'
                    h = fx.get(u)
                    if h:
                        parsed.update(parse_wandosun(h)); ok = True
            elif 'skfish' in url:
                for (y, mth) in months:
                    u = re.sub(r'year=\d+&month=\d+&month2=\d+', f'year={y:04d}&month={mth:02d}&month2={mth:02d}', url)
                    h = fx.get(u, encoding='euc-kr')
                    if h:
                        parsed.update(parse_skfish(h, y, mth)); ok = True
            elif 'nulbitho' in url:
                for (y, mth) in months:
                    u = url + f'&s={y:04d}-{mth:02d}-01'
                    h = fx.get(u if (y, mth) != months[0] else url)
                    if h:
                        parsed.update(parse_nulbit(h, y, mth)); ok = True
        except Exception as e:  # noqa
            print(f'  ! parse error {url}: {type(e).__name__}: {e}', file=sys.stderr)
            ok = False
        results[url] = parsed if ok and parsed else None
        print(f'  {"OK " if results[url] else "FAIL"} {url} ({len(parsed)} 칸)', file=sys.stderr)
    return results


def pick(parsed, boat, ds):
    """master 의 배 하나에 해당하는 칸 찾기. 이름이 안 맞고 페이지에 배가 1척뿐이면 그 배를 쓴다."""
    names = [norm(n) for n in boat.get('page_names', [boat['boat']])]
    for n in names:
        if (n, ds) in parsed:
            return parsed[(n, ds)]
    page_boats = {k[0] for k in parsed}
    for pb in page_boats:  # 부분 일치 (예: '시미터피싱호' vs '시미터피싱')
        if any(n and (n in pb or pb in n) for n in names):
            if (pb, ds) in parsed:
                return parsed[(pb, ds)]
    if len(page_boats) == 1:
        pb = next(iter(page_boats))
        others = [b for b in MASTER if b['url'] == boat['url'] and b['boat'] != boat['boat']]
        if not others:
            return parsed.get((pb, ds), {'no_trip': True, 'note': '일정 없음', 'booked': None, 'capacity': None, 'target': ''})
    if page_boats:
        return {'no_trip': True, 'note': '일정 없음', 'booked': None, 'capacity': None, 'target': ''}
    return None


MASTER = []
EXTERNAL_RUN = False


def build(master, results, dates, checked_at, prev):
    cols = ['date', 'day', 'boat', 'port', 'target', 'species', 'status', 'sailing', 'booked', 'capacity',
            'note', 'site', 'url', 'phone', 'checked_at']
    rows, problems = [], []
    for b in master:
        parsed = results.get(b['url']) if b['online'] else None
        for d in dates:
            ds = d.isoformat()
            r = {'date': ds, 'day': f'{d.month}/{d.day}({WD[d.weekday()]})', 'boat': b['boat'], 'port': b['port'],
                 'target': b['default_target'], 'species': b['default_species'], 'site': b['site'], 'url': b['url'],
                 'phone': b['phone'], 'booked': '', 'capacity': '', 'note': '', 'checked_at': checked_at}
            if not b['online']:
                r.update(status='전화·밴드 예약', sailing='미확인')
                rows.append(r); continue
            if b.get('external') and not EXTERNAL_RUN:
                p = prev.get((ds, b['boat']))
                if p:
                    rows.append({**r, **{k: p.get(k, '') for k in cols if k in p}}); continue
                r.update(status='확인 전', sailing='미확인', note='매일 아침 별도로 확인해요')
                rows.append(r); continue
            x = pick(parsed, b, ds) if parsed else None
            if x is None:
                p = prev.get((ds, b['boat']))
                if p and p.get('sailing') in ('예', '아니오', '휴항'):
                    r.update({k: p[k] for k in ('target', 'species', 'status', 'sailing', 'booked', 'capacity')})
                    r['checked_at'] = p.get('checked_at', '')
                    r['note'] = '이번 갱신에서 페이지를 못 읽어 직전 값 유지'
                else:
                    r.update(status='확인 실패', sailing='미확인', note='예약 페이지를 읽지 못함')
                problems.append(f"{b['boat']} {ds}: 페이지를 못 읽음")
                rows.append(r); continue
            txt = (x.get('target') or '').strip()
            sp = main_species(txt) or main_species(b['default_species']) or b['default_target']
            r['target'] = sp
            detail = re.sub(r'https?://\S+', '', txt)
            detail = re.sub(r'\s+', ' ', detail).strip()
            detail = re.sub(r'\(\d+\s*석\)|새벽|\d+시|출항', '', detail).strip()
            if detail and len(detail) <= 24 and main_species(detail) and not re.search(r'\(\d+', detail):
                r['species'] = detail
            elif detail in ('지깅', '타이라바', '슬로우지깅', '루어', '찌낚시', '생활낚시'):
                r['species'] = f'{sp} {detail}'
            else:
                r['species'] = sp
            if x.get('no_trip'):
                r['target'], r['species'] = b['default_target'], b['default_species']
                nt = x.get('note') or ''
                lab = cancel_reason(nt) or ('기상 취소' if nt == '기상 취소' else '일정 없음')
                if nt in ('기상 취소', '출항 취소', '점검', '휴무'):
                    lab = nt
                r.update(status=lab, sailing='휴항', note=nt[:60])
                if x.get('booked') is not None:
                    r['booked'] = x['booked']
                    r['capacity'] = '' if x.get('capacity') is None else x['capacity']
                rows.append(r); continue
            bk, cap = x.get('booked'), x.get('capacity')
            if bk is None:
                r.update(status='확인 실패', sailing='미확인', note='숫자를 찾지 못함')
                problems.append(f"{b['boat']} {ds}: 숫자 없음")
                rows.append(r); continue
            if cap is not None and bk > cap:
                problems.append(f"{b['boat']} {ds}: 예약 {bk} > 정원 {cap}")
                cap = bk
            kc = b.get('known_capacity')
            if cap and kc and cap > kc * 2:
                problems.append(f"{b['boat']} {ds}: 정원 {cap} (평소 {kc}) — 행사일 수 있음")
            r['booked'], r['capacity'] = bk, ('' if cap is None else cap)
            if bk == 0:
                r.update(status='예약 없음', sailing='아니오')
            else:
                full = cap is not None and bk >= cap
                r.update(status='만석' if full else (f'{cap - bk}석 남음' if cap is not None else '예약 있음'), sailing='예')
            rows.append(r)
    return cols, rows, problems


def tide_times(dates):
    """완도 앞바다 조위 예보(Open-Meteo, 시간별)에서 날짜별 만조·간조 시각을 구한다. 실패하면 {}."""
    try:
        import requests
        r = requests.get('https://marine-api.open-meteo.com/v1/marine', timeout=30, params={
            'latitude': 34.2, 'longitude': 126.85, 'hourly': 'sea_level_height_msl',
            'timezone': 'Asia/Seoul', 'forecast_days': 10})
        j = r.json()['hourly']
    except Exception as e:  # noqa
        print(f'  ! 조위 예보 실패: {e}', file=sys.stderr)
        return {}
    t, h = j['time'], j['sea_level_height_msl']
    want = {d.isoformat() for d in dates}
    out = {d: {'high': [], 'low': []} for d in sorted(want)}
    for i in range(1, len(h) - 1):
        a, b, c = h[i - 1], h[i], h[i + 1]
        if None in (a, b, c):
            continue
        hi, lo = b >= a and b > c, b <= a and b < c
        if not (hi or lo):
            continue
        den = a - 2 * b + c
        off = 0.5 * (a - c) / den if den else 0
        ts = dt.datetime.fromisoformat(t[i]) + dt.timedelta(minutes=round(off * 60))
        d = ts.date().isoformat()
        if d in out:
            out[d]['high' if hi else 'low'].append(ts.strftime('%H:%M'))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--samples', help='오프라인 시험: url→파일 매핑 json')
    ap.add_argument('--start', help='YYYY-MM-DD (기본: 오늘 KST)')
    ap.add_argument('--out', default=str(ROOT / 'data.csv'))
    a = ap.parse_args()

    global MASTER
    master = json.load(open(ROOT / 'master.json', encoding='utf-8'))
    MASTER = master
    now = dt.datetime.now(KST)
    start = dt.date.fromisoformat(a.start) if a.start else now.date()
    dates = [start + dt.timedelta(days=i) for i in range(7)]
    checked_at = f'{now.month}/{now.day} {now:%H:%M}'

    samples = None
    if a.samples:
        mp = json.load(open(a.samples))
        samples = {u: open(f, encoding='utf-8').read() for u, f in mp.items()}
    fx = Fetcher(samples)

    prev = {}
    if Path(a.out).exists():
        for r in csv.DictReader(open(a.out, encoding='utf-8')):
            prev[(r['date'], r['boat'])] = r

    results = collect(master, dates, fx)
    online_urls = {b['url'] for b in master if b['online'] and not b.get('external')}
    failed = [u for u in online_urls if not results.get(u)]
    cols, rows, problems = build(master, results, dates, checked_at, prev)

    status = {'checked_at': now.isoformat(timespec='minutes'), 'start': start.isoformat(),
              'tides': {d.isoformat(): TIDES[d.isoformat()] for d in dates if d.isoformat() in TIDES},
              'sites_total': len(online_urls), 'sites_failed': failed, 'problems': problems}
    # 안전장치: 절반 넘게 실패하면 data.csv 를 바꾸지 않는다.
    if len(failed) > len(online_urls) / 2:
        status['published'] = False
        print(json.dumps(status, ensure_ascii=False, indent=1))
        json.dump(status, open(ROOT / 'status.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        sys.exit(1)
    with open(a.out, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader(); w.writerows(rows)
    status['published'] = True
    if not a.samples:
        tt = tide_times(dates)
        if tt:
            status['tide_times'] = tt
    try:  # 더피싱(클로드) 갱신 기록은 유지
        old = json.load(open(ROOT / 'status.json', encoding='utf-8'))
        if 'external' in old:
            status['external'] = old['external']
    except Exception:
        pass
    daily = defaultdict(lambda: [0, 0])
    for r in rows:
        if r['sailing'] == '예':
            daily[r['date']][0] += 1; daily[r['date']][1] += int(r['booked'] or 0)
    status['daily'] = {k: {'boats': v[0], 'people': v[1]} for k, v in sorted(daily.items())}
    status['work_sheet'] = sync_work_sheet()
    json.dump(status, open(ROOT / 'status.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print(json.dumps(status, ensure_ascii=False, indent=1))
    if not a.samples:
        import history, forecast
        history.save_snapshot(rows, start.isoformat())
        forecast.main(start)


def sync_work_sheet():
    """config.json 의 work_sheet_csv_url(구글 시트 '웹에 게시' CSV 주소)에서 작업 기록을 받아 work.csv 로 저장."""
    try:
        url = json.load(open(ROOT / 'config.json', encoding='utf-8')).get('work_sheet_csv_url', '')
    except Exception:
        url = ''
    if not url:
        return '시트 주소 없음 (work.csv 그대로 사용)'
    try:
        import requests, work
        r = requests.get(url, timeout=30)
        r.encoding = 'utf-8'
        rows = work.parse_sheet_csv(r.text)
        if len(rows) < 5:
            return f'시트에서 기록을 거의 못 읽음({len(rows)}건) - work.csv 유지'
        work.write_work_csv(rows, ROOT / 'work.csv')
        return f'시트에서 {len(rows)}건 읽음'
    except Exception as e:  # noqa
        return f'시트 읽기 실패: {e}'


if __name__ == '__main__':
    main()
