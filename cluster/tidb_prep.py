"""Tables of the TiDB runs: split into regions of equal key ranges, region i of parent and child on TiKV node i mod 2.  Those of cg and cp are
placed so that a group and its three projects take every combination of the two nodes equally often, as with hashing.  The placement
driver must not change this: it merges small regions by default, which moves all rows to one node within an hour, and balances leaders.
Both are switched off here.  TiKV may still split a busy region, which leaves its rows where they are.

usage: python -I tidb_prep.py          create or repair the tables, then mkmaps.py tidb writes the map of the keys
       python -I tidb_prep.py check    exit code 1 unless all rows are where they belong and the map agrees
"""
import json, math, os, sys, time, urllib.error, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import x7bench as B  # noqa: E402

PD = 'http://127.0.0.1:56420/pd/api/v1'
S, M, INF = 2000, 3, math.inf
T = {'parent': ('(pid bigint primary key)', 0, B.N_KEYS, 32), 'child': ('(cid bigint primary key, pid bigint not null)', 0, B.N_KEYS, 32),
     'cg': ('(gid bigint primary key, name varchar(64) not null)', 0, S, 16),
     'cp': ('(pid bigint primary key, gid bigint not null, gname varchar(64) not null, body varchar(255) not null)', 10_000_000, 10_000_000 + S * M, 48)}


def pd(path, data=None, method=None):
    r = urllib.request.Request(PD + path, data=None if data is None else json.dumps(data).encode(), method=method,
                               headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(r, timeout=20) as f:
        s = f.read().decode()
    try:
        return json.loads(s)
    except ValueError:
        return s


def cursor(db=True):
    import pymysql
    p = dict(B.TIDB)
    if not db:
        p.pop('database')
    return pymysql.connect(**p).cursor()


def decode(h):
    """(table, row) of a region border: groups of 8 bytes, each followed by 255 minus the number of padding bytes"""
    b = bytes.fromhex(h)
    k = b''.join(b[i:i + 8][:max(0, b[i + 8] - 247)] for i in range(0, len(b) - 8, 9))
    if not k.startswith(b't'):
        return (-INF if k < b't' else INF), -INF
    num = lambda x: int.from_bytes(x[:8].ljust(8, b'\0'), 'big') - (1 << 63)  # noqa: E731
    rest = k[9:]
    return num(k[1:9]), num(rest[2:]) if rest.startswith(b'_r') else -INF if rest < b'_r' else INF


def regions(cur, names=tuple(T)):
    """{table: [(first row, row after the last, store, region)]} in the order of the rows"""
    cur.execute("select table_name, tidb_table_id from information_schema.tables where table_schema = 'mn'")
    ids = {t: i for t, i in cur.fetchall()}
    out = {t: [] for t in names if t in ids}
    for r in pd('/regions')['regions']:
        a = decode(r.get('start_key') or '')
        b = decode(r['end_key']) if r.get('end_key') else (INF, INF)
        for t in out:
            lo, hi = max(a, (ids[t], -INF)), min(b, (ids[t], INF))
            if lo < hi:
                out[t].append((lo[1], hi[1], (r.get('leader') or {}).get('store_id'), r['id']))
    return {t: sorted(v) for t, v in out.items()}


def starts(t):
    _, lo, hi, n = T[t]
    return [-INF] + [lo + (hi - lo) * i // n for i in range(1, n)] + [INF]


def wanted(t, i):
    return (i % 16 >> i // 16 + 1) & 1 if t == 'cp' else i % 2


def stores():
    s = sorted(x['store']['id'] for x in pd('/stores')['stores'] if x['store']['state_name'] == 'Up')
    assert len(s) == 2, s
    return s


def compare(t, rs, st):
    """(number of regions with rows of both nodes, [(region on the wrong node, store where it belongs)])"""
    b, both, move = starts(t), 0, []
    for lo, hi, at, rid in rs:
        want = {wanted(t, i) for i in range(len(b) - 1) if b[i] < hi and b[i + 1] > lo}
        if len(want) != 1:
            both += 1
        elif at != st[min(want)]:
            move.append((rid, st[min(want)]))
    return both, move


def wrong(cur):
    """what is not where it belongs"""
    st, out, rs = stores(), [], regions(cur)
    for t in T:
        both, move = compare(t, rs[t], st) if rs.get(t) else (1, [])
        if both:
            out.append(f'{t}: {both} of its {len(rs.get(t, []))} regions hold rows of both nodes')
        if move:
            out.append(f'{t}: {len(move)} of its {len(rs[t])} regions are on the other node')
    return out


def check():
    """an empty list if the rows are where they belong and the map of the keys agrees, else the faults"""
    for attempt in range(3):
        out = wrong(cursor())
        if not out:
            break
        time.sleep(3)
    m = B.load_keymap('tidb')
    b = [1] + starts('parent')[1:-1] + [B.N_KEYS]
    if any(m[b[i]] != wanted('parent', i) or m[b[i + 1] - 1] != wanted('parent', i) for i in range(len(b) - 1)):
        out.append('the map of the keys differs')
    return out


def prepare():
    cur = cursor(False)
    cur.execute('create database if not exists mn')
    cur.execute('use mn')
    pd('/config', {'merge-schedule-limit': 0, 'max-merge-region-size': 0, 'max-merge-region-keys': 0})
    for s in pd('/schedulers') or []:
        if s.startswith(('balance', 'hot', 'evict', 'split', 'scatter')):
            pd('/schedulers/' + s, method='DELETE')
    c = pd('/config')['schedule']
    print('schedulers left:', pd('/schedulers'), 'merging:', {k: c.get(k) for k in ('merge-schedule-limit', 'max-merge-region-size', 'max-merge-region-keys')})
    st, rs = stores(), regions(cur)
    for t, (ddl, *_) in T.items():
        if rs.get(t) and not compare(t, rs[t], st)[0]:
            continue
        cur.execute(f'drop table if exists {t}')
        cur.execute(f'create table {t} {ddl}')
        cur.execute(f'split table {t} by ' + ', '.join(f'({k})' for k in starts(t)[1:-1]))
        print(t, 'made anew:', cur.fetchall())
    for _ in range(90):
        rs, todo, refused = regions(cur), 0, ''
        for t in T:
            both, move = compare(t, rs.get(t, []), st)
            todo += both + len(move) + (not rs.get(t))
            for rid, to in move:
                try:
                    pd('/operators', {'name': 'transfer-region', 'region_id': rid, 'to_store_ids': [to], 'peer_roles': ['leader']})
                except urllib.error.HTTPError as e:
                    refused = e.read()[:200]
        if not todo:
            break
        time.sleep(1.5)
    print('wrong:', wrong(cur), refused)
    for t, r in regions(cur).items():
        print(t, len(r), 'regions on nodes', ''.join(str(st.index(x[2])) if x[2] in st else '?' for x in r))


if __name__ == '__main__':
    if sys.argv[1:] == ['check']:
        w = check()
        print('the rows are where they belong' if not w else w)
        sys.exit(bool(w))
    prepare()
