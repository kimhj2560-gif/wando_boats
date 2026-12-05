"""예약 현황 이력: 갱신할 때마다 '그날 아침 기준 날짜·어종별 출항 예약 인원'을 history/bookings.csv 에 쌓는다.
같은 기준일(snap_date)로 다시 저장하면 그 기준일 기록만 바꾼다."""
import csv
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATH = ROOT / 'history' / 'bookings.csv'
COLS = ['snap_date', 'date', 'target', 'boats', 'booked']


def save_snapshot(rows, snap_date):
    agg = defaultdict(lambda: [0, 0])
    for r in rows:
        if r.get('sailing') != '예':
            continue
        k = (r['date'], r.get('target') or '기타')
        agg[k][0] += 1
        agg[k][1] += int(float(r.get('booked') or 0))
    keep = []
    if PATH.exists():
        keep = [r for r in csv.DictReader(open(PATH, encoding='utf-8')) if r['snap_date'] != snap_date]
    new = [{'snap_date': snap_date, 'date': d, 'target': t, 'boats': v[0], 'booked': v[1]} for (d, t), v in sorted(agg.items())]
    PATH.parent.mkdir(exist_ok=True)
    with open(PATH, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader(); w.writerows(sorted(keep + new, key=lambda r: (r['snap_date'], r['date'], r['target'])))
