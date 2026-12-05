"""더피싱(해외 접속 차단) 페이지를 따로 받아 data.csv 의 해당 배만 갱신한다.

깃허브 서버에서는 더피싱에 접속할 수 없어서, 매일 아침 클로드가 페이지 HTML을
받아 파일로 저장한 뒤 이 스크립트로 숫자를 읽는다. 숫자 읽는 규칙은 update.py 와 같다.

사용법:
  python scripts/merge_external.py URL=파일경로 [URL=파일경로 ...]
  (파일은 HTML 원문이거나 {"content": "<html>..."} 형태의 JSON 둘 다 됨)
"""
import csv, datetime as dt, json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import update as U  # noqa: E402

ROOT = U.ROOT


def load_html(path):
    raw = Path(path).read_text(encoding='utf-8', errors='replace')
    s = raw.lstrip()
    if s.startswith('{') or s.startswith('['):
        try:
            j = json.loads(s)
            if isinstance(j, list):  # [{"type":"text","text":"{...}"}]
                j = json.loads(j[0]['text'])
            return j.get('content', '')
        except Exception:
            pass
    return raw


def main():
    # URL 안에도 '=' 가 있으니 마지막 '=' 뒤를 경로로 본다
    pairs = {}
    for a in sys.argv[1:]:
        url, _, path = a.rpartition('=')
        pairs[url] = path
    master = json.load(open(ROOT / 'master.json', encoding='utf-8'))
    U.MASTER = master
    U.EXTERNAL_RUN = True
    ext = [b for b in master if b.get('external')]

    data_path = ROOT / 'data.csv'
    rows = list(csv.DictReader(open(data_path, encoding='utf-8')))
    cols = list(rows[0].keys())
    prev = {(r['date'], r['boat']): r for r in rows}
    dates = sorted({dt.date.fromisoformat(r['date']) for r in rows})

    results = {}
    for b in ext:
        u = b['url']
        if u in results:
            continue
        html = load_html(pairs[u]) if u in pairs and Path(pairs[u]).exists() else None
        parsed = U.parse_thefishing(html) if html else {}
        results[u] = parsed or None
        print(f'  {"OK " if parsed else "FAIL"} {u} ({len(parsed)} 칸)', file=sys.stderr)

    now = dt.datetime.now(U.KST)
    checked = f'{now.month}/{now.day} {now:%H:%M}'
    _, new_rows, problems = U.build(ext, results, dates, checked, prev)
    new = {(r['date'], r['boat']): r for r in new_rows}
    out = [new.get((r['date'], r['boat']), r) for r in rows]
    with open(data_path, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader(); w.writerows(out)

    st_path = ROOT / 'status.json'
    st = json.load(open(st_path, encoding='utf-8')) if st_path.exists() else {}
    st['external'] = {'checked_at': now.isoformat(timespec='minutes'),
                      'failed': [u for u, v in results.items() if not v], 'problems': problems}
    json.dump(st, open(st_path, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print(json.dumps(st['external'], ensure_ascii=False, indent=1))
    import history, forecast
    history.save_snapshot(out, now.date().isoformat())
    forecast.main(now.date())
    ok = sum(1 for v in results.values() if v)
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
