import json
import sys

for path in sys.argv[1:]:
    d = json.load(open(path, encoding='utf-8'))
    print('==', path)
    print('  title:', d.get('title'), '| uid:', d.get('uid'), '| version:', d.get('version'),
          '| panels:', len(d.get('panels', [])))
    print('  inputs:', [(i.get('name'), i.get('type')) for i in d.get('__inputs', [])])
    ds = set()

    def walk(panels):
        for p in panels:
            ds.add(json.dumps(p.get('datasource'), ensure_ascii=False))
            if p.get('panels'):
                walk(p['panels'])
            for t in p.get('targets', []) or []:
                ds.add(json.dumps(t.get('datasource'), ensure_ascii=False))

    walk(d.get('panels', []))
    print('  datasource refs:', sorted(ds)[:6])
    print('  templating:', [(v.get('name'), v.get('type'), v.get('query')) for v in d.get('templating', {}).get('list', [])][:8])
