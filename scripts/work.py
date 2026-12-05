"""작업 기록(구글 시트 '낚시배 생선손질 서비스' 탭) 읽기.

시트 탭을 CSV로 받으면 왼쪽 9칸이 작업 기록이다:
일자, 작업인원, 어종, 중량(kg), 단가(원/kg), 합계금액, 인건비, 개인 순수익, 정산일자
오른쪽의 일자별·월별 집계 칸은 무시한다.
"""
import csv, io, re

COLS = ['date', 'staff', 'species', 'kg', 'price', 'amount', 'labor', 'net', 'settle']


def _num(s):
    s = (s or '').replace(',', '').replace('원', '').strip()
    try:
        return float(s)
    except ValueError:
        return None


def parse_sheet_csv(text):
    rows = []
    for r in csv.reader(io.StringIO(text)):
        if len(r) < 6 or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', (r[0] or '').strip()):
            continue
        sp = (r[2] or '').strip()
        kg, price, amt = _num(r[3]), _num(r[4]), _num(r[5])
        if not sp or kg is None:
            continue
        staff = _num(r[1]) or 1
        if amt is None and price is not None:
            amt = kg * price
        net = _num(r[7]) if len(r) > 7 else None
        if net is None:  # 시트 규칙: 1명이면 전액, 2명 이상이면 매출 ÷ (인원+1)
            net = amt if staff <= 1 else amt / (staff + 1)
        rows.append({'date': r[0].strip(), 'staff': int(staff), 'species': sp, 'kg': round(kg, 2),
                     'price': int(price or 0), 'amount': int(round(amt or 0)),
                     'labor': int(round(_num(r[6]) or 0)) if len(r) > 6 else 0,
                     'net': int(round(net or 0)), 'settle': (r[8].strip() if len(r) > 8 else '')})
    return rows


def write_work_csv(rows, path):
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader(); w.writerows(rows)


def read_work_csv(path):
    out = []
    for r in csv.DictReader(open(path, encoding='utf-8')):
        r['staff'] = int(r['staff']); r['kg'] = float(r['kg'])
        for k in ('price', 'amount', 'labor', 'net'):
            r[k] = int(float(r[k] or 0))
        out.append(r)
    return out
