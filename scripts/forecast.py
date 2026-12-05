"""작업량 예측·패턴·실적 계산 → summary.json

예측 방법 (단순하고 설명 가능한 방식):
  어종별 '예약 1명당 작업량(kg)' = 과거에 [그날 아침 기준 출항 예약 인원]과 [그날 실제 작업 kg]이
  둘 다 있는 날들의 합계 비율.  앞으로 7일 예측 kg = 그날 출항 예약 인원 × 이 비율.
  예약 이력이 적을 때는 범위(가장 낮은 날~높은 날 비율)를 같이 보여 준다.
  필요 인원 = 예측 kg ÷ 1인당 하루 처리량(과거 기록의 상위 25% 수준), 올림.
  매출 = 예측 kg × 최근 단가,  1인 순수익 = 매출 ÷ (인원+1)  (시트 계산 규칙과 같음).
"""
import csv, datetime as dt, json, math, statistics as st, sys
from collections import defaultdict, Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tide  # noqa: E402
import work  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
KST = dt.timezone(dt.timedelta(hours=9))
GROUPS = ['참돔', '방어', '기타']
WD = '월화수목금토일'


def group_of(name):
    n = name or ''
    if '참돔' in n or '타이라바' in n:
        return '참돔'
    if '방어' in n or '부시리' in n:
        return '방어'
    return '기타'


def load_bookings():
    """{date: {group: booked}} — 각 날짜에 대해 그날(또는 그 전 가장 가까운 날) 아침 기준 예약."""
    p = ROOT / 'history' / 'bookings.csv'
    snaps = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))  # date -> snap -> group -> booked
    if p.exists():
        for r in csv.DictReader(open(p, encoding='utf-8')):
            if r['snap_date'] <= r['date']:
                snaps[r['date']][r['snap_date']][group_of(r['target'])] += int(r['booked'])
    out = {}
    for d, by_snap in snaps.items():
        latest = max(by_snap)
        out[d] = {g: by_snap[latest].get(g, 0) for g in GROUPS}
    return out


def daterange(a, b):
    d = a
    while d <= b:
        yield d
        d += dt.timedelta(days=1)


def main(today=None):
    today = today or dt.datetime.now(KST).date()
    rows = work.read_work_csv(ROOT / 'work.csv') if (ROOT / 'work.csv').exists() else []
    if not rows:
        print('work.csv 없음', file=sys.stderr)
        return
    # ---- 일별 실적 (기록 없는 날 = 작업 0)
    first = min(dt.date.fromisoformat(r['date']) for r in rows)
    last = max(dt.date.fromisoformat(r['date']) for r in rows)
    day = {d.isoformat(): {'kg': {g: 0.0 for g in GROUPS}, 'amount': 0, 'net': 0, 'staff': 0, 'jobs': 0}
           for d in daterange(first, last)}
    price = {}
    for r in sorted(rows, key=lambda r: r['date']):
        g = group_of(r['species'])
        x = day[r['date']]
        x['kg'][g] += r['kg']; x['amount'] += r['amount']; x['net'] += r['net']; x['jobs'] += 1
        x['staff'] = max(x['staff'], r['staff'])
        if r['price']:
            price[g] = r['price']
    price.setdefault('참돔', 5000); price.setdefault('방어', 4000); price.setdefault('기타', 5000)
    daily = []
    for d, x in day.items():
        dd = dt.date.fromisoformat(d)
        daily.append({'date': d, 'wd': WD[dd.weekday()], 'tide': tide.mulddae(dd),
                      'kg': {g: round(v, 1) for g, v in x['kg'].items()}, 'total_kg': round(sum(x['kg'].values()), 1),
                      'amount': x['amount'], 'net': x['net'], 'staff': x['staff'], 'jobs': x['jobs']})

    # ---- 예약 1명당 kg 비율
    book = load_bookings()
    ratio, ratio_rng, ratio_days = {}, {}, {}
    for g in GROUPS:
        pairs = [(day[d]['kg'][g], b[g]) for d, b in book.items() if d in day and b.get(g, 0) > 0]
        if pairs and sum(p[1] for p in pairs) > 0:
            ratio[g] = sum(p[0] for p in pairs) / sum(p[1] for p in pairs)
            per = [p[0] / p[1] for p in pairs]
            ratio_rng[g] = (min(per), max(per))
            ratio_days[g] = len(pairs)
    # 기타 어종 / 비율을 못 구한 어종: 최근 28일 하루 평균 kg 으로 대신
    recent = [x for x in daily if x['date'] >= (last - dt.timedelta(days=27)).isoformat()]
    avg_kg = {g: (st.mean(x['kg'][g] for x in recent) if recent else 0) for g in GROUPS}

    # ---- 1인당 하루 처리량 (상위 25%)
    # 바쁜 날(100kg 이상)에 실제로 처리한 1인당 kg 의 중앙값 = 1인 하루 처리 가능량
    busy = sorted(x['total_kg'] / x['staff'] for x in daily if x['staff'] and x['total_kg'] >= 100)
    if not busy:
        busy = sorted(x['total_kg'] / x['staff'] for x in daily if x['staff'] and x['total_kg'] > 0)
    cap = round(st.median(busy), 1) if busy else 40
    max_staff = max((x['staff'] for x in daily), default=5)

    # ---- 앞으로 7일 예측 (data.csv 의 오늘 예약 현황 기준)
    cur = defaultdict(lambda: defaultdict(int))
    boats = defaultdict(lambda: defaultdict(int))
    cancelled = defaultdict(int)
    if (ROOT / 'data.csv').exists():
        for r in csv.DictReader(open(ROOT / 'data.csv', encoding='utf-8')):
            g = group_of(r['target'])
            if r['sailing'] == '예':
                cur[r['date']][g] += int(float(r['booked'] or 0)); boats[r['date']][g] += 1
            elif r['sailing'] == '휴항' and '기상' in (r['status'] or ''):
                cancelled[r['date']] += 1
    fc = []
    for d in sorted(cur.keys() | set(cancelled.keys())):
        dd = dt.date.fromisoformat(d)
        if dd < today:
            continue
        kg, lo, hi = {}, 0.0, 0.0
        for g in GROUPS:
            b = cur[d][g]
            if g in ratio:
                kg[g] = b * ratio[g]
                lo += b * ratio_rng[g][0]; hi += b * ratio_rng[g][1]
            else:
                kg[g] = avg_kg[g] if b or g == '기타' else 0.0
                lo += kg[g] * 0.5; hi += kg[g] * 1.5
        total = sum(kg.values())
        staff = max(1, math.ceil(total / cap)) if total >= 1 else 0
        over = staff > max_staff
        amount = sum(kg[g] * price[g] for g in GROUPS)
        fc.append({'date': d, 'wd': WD[dd.weekday()], 'tide': tide.mulddae(dd),
                   'booked': {g: cur[d][g] for g in GROUPS}, 'boats': {g: boats[d][g] for g in GROUPS},
                   'weather_cancel_boats': cancelled[d],
                   'kg': {g: round(v, 1) for g, v in kg.items()}, 'total_kg': round(total, 1),
                   'range_kg': [round(lo, 1), round(hi, 1)], 'staff': staff, 'staff_over_max': over,
                   'amount': int(round(amount, -2)),
                   'net_per_person': int(round(amount / (staff + 1) if staff >= 2 else amount, -2))})

    # ---- 패턴
    def agg(key):
        b = defaultdict(list)
        for x in daily:
            b[key(x)].append(x)
        return b
    by_wd = agg(lambda x: x['wd'])
    pattern_wd = [{'key': w, 'days': len(by_wd[w]), 'avg_kg': round(st.mean(x['total_kg'] for x in by_wd[w]), 1),
                   'avg_amount': int(st.mean(x['amount'] for x in by_wd[w])),
                   'work_days': sum(1 for x in by_wd[w] if x['total_kg'] > 0)} for w in WD if by_wd[w]]
    order = ['조금'] + [f'{i}물' for i in range(1, 15)]
    by_t = agg(lambda x: x['tide'])
    pattern_tide = [{'key': t, 'days': len(by_t[t]), 'avg_kg': round(st.mean(x['total_kg'] for x in by_t[t]), 1),
                     'avg_amount': int(st.mean(x['amount'] for x in by_t[t]))} for t in order if by_t[t]]
    weeks = defaultdict(lambda: {g: 0.0 for g in GROUPS})
    for x in daily:
        dd = dt.date.fromisoformat(x['date'])
        wk = (dd - dt.timedelta(days=dd.weekday())).isoformat()
        for g in GROUPS:
            weeks[wk][g] += x['kg'][g]
    pattern_species = [{'week': k, **{g: round(v, 1) for g, v in w.items()}} for k, w in sorted(weeks.items())]

    # ---- 월별 실적
    months = defaultdict(lambda: {'amount': 0, 'net': 0, 'kg': 0.0, 'work_days': 0, 'jobs': 0})
    for x in daily:
        m = months[x['date'][:7]]
        m['amount'] += x['amount']; m['net'] += x['net']; m['kg'] += x['total_kg']; m['jobs'] += x['jobs']
        m['work_days'] += 1 if x['total_kg'] > 0 else 0
    monthly = [{'month': k, **{kk: (round(v, 1) if isinstance(v, float) else v) for kk, v in m.items()}}
               for k, m in sorted(months.items())]

    out = {'generated_at': dt.datetime.now(KST).isoformat(timespec='minutes'), 'today': today.isoformat(),
           'record_range': [first.isoformat(), last.isoformat()], 'records': len(rows),
           'price': price, 'capacity_kg_per_person': cap, 'max_staff_seen': max_staff,
           'ratio_kg_per_booked': {g: round(v, 3) for g, v in ratio.items()},
           'ratio_range': {g: [round(a, 3), round(b, 3)] for g, (a, b) in ratio_rng.items()},
           'ratio_days': ratio_days, 'avg_kg_fallback': {g: round(v, 1) for g, v in avg_kg.items()},
           'forecast': fc, 'daily': daily, 'monthly': monthly,
           'pattern': {'weekday': pattern_wd, 'tide': pattern_tide, 'species_weekly': pattern_species},
           'totals': {'amount': sum(x['amount'] for x in daily), 'net': sum(x['net'] for x in daily),
                      'kg': round(sum(x['total_kg'] for x in daily), 1)}}
    json.dump(out, open(ROOT / 'summary.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print(json.dumps({k: out[k] for k in ('ratio_kg_per_booked', 'ratio_days', 'capacity_kg_per_person', 'totals')},
                     ensure_ascii=False), file=sys.stderr)


if __name__ == '__main__':
    main()
