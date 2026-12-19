"""Key maps of the multi-node runs, one byte per key 0..N_KEYS (index 0 unused).

citus: keymap_citus.bin    node of the key (index into X7_NODES without the coordinator)
       shardmap_citus.bin  index of the shard of table child that holds the key
       both checked against get_shard_id_for_distribution_column on 5,000 random keys
tidb:  keymap_tidb.bin     TiKV node that leads the region of the key; tidb_prep.py splits the tables, places the
       regions, and switches off what would move them, so the map stays valid
vitess: keymap_vitess.bin  shard of the key (0 is -80, 1 is 80-) from the hash vindex, checked on 200 keys
usage: python -I mkmaps.py citus|tidb|vitess      (environment as for x7bench.py; X7_WORK = directory of the maps)
"""
import bisect, os, random, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import x7bench as B  # noqa: E402

N = B.N_KEYS + 1
os.makedirs(B.WORK, exist_ok=True)


def citus():
    import psycopg2
    B.reset('citus')
    c = psycopg2.connect(B.CITUS_DSN)
    c.autocommit = True
    cur = c.cursor()
    cur.execute('SET statement_timeout = 0')
    cur.execute("SELECT s.shardid, s.shardminvalue::int, n.nodeport FROM pg_dist_shard s "
                "JOIN pg_dist_placement p USING (shardid) JOIN pg_dist_node n USING (groupid) "
                "WHERE s.logicalrelid = 'child'::regclass ORDER BY s.shardminvalue::int")
    shards = cur.fetchall()
    ports = list(B.CITUS_NODES[1:])
    assert len(shards) <= 255 and {s[2] for s in shards} == set(ports), shards
    mins = [s[1] for s in shards]
    node = [ports.index(s[2]) for s in shards]
    km, sm = bytearray(N), bytearray(N)
    step = 500_000
    for lo in range(0, N, step):
        hi = min(N, lo + step) - 1
        cur.execute('SELECT worker_hash(k::bigint) FROM generate_series(%s::bigint, %s::bigint) AS k ORDER BY k', (lo, hi))
        for i, (h,) in enumerate(cur.fetchall()):
            j = bisect.bisect_right(mins, h) - 1
            sm[lo + i], km[lo + i] = j, node[j]
    sample = random.Random(1).sample(range(1, N), 5000)
    cur.execute("SELECT k, get_shard_id_for_distribution_column('child', k), get_shard_id_for_distribution_column('parent', k) "
                'FROM unnest(%s::bigint[]) AS k', (sample,))
    cs = {s[0]: i for i, s in enumerate(shards)}
    rows = cur.fetchall()
    assert all(cs[a] == sm[k] for k, a, _ in rows), 'child: keys disagree'
    cur.execute("SELECT shardid FROM pg_dist_shard WHERE logicalrelid = 'parent'::regclass ORDER BY shardminvalue::int")
    ps = {s: i for i, (s,) in enumerate(cur.fetchall())}
    assert all(ps[b] == sm[k] for k, _, b in rows), 'parent: keys disagree'
    open(f'{B.WORK}/keymap_citus.bin', 'wb').write(bytes(km))
    open(f'{B.WORK}/shardmap_citus.bin', 'wb').write(bytes(sm))
    print('citus: %d shards, keys per node %s, 5000 sampled keys agree' % (len(shards), [km.count(i, 1) for i in range(len(ports))]))


def tidb():
    import tidb_prep as P
    rs, out = P.regions(P.cursor(), ('parent', 'child')), {}
    for t, r in rs.items():
        stores = sorted({x[2] for x in r})
        assert len(stores) == 2, (t, stores)
        m = bytearray(N)
        for lo, hi, s, _ in r:
            lo, hi = (int(max(0, min(x, N))) for x in (lo, hi))
            m[lo:hi] = bytes([stores.index(s)]) * (hi - lo)
        out[t] = m
        print(f'tidb: {t} has {len(r)} regions, keys per node {[m.count(i, 1) for i in range(2)]}')
    assert out['parent'] == out['child'], 'parent and child are placed differently'
    open(f'{B.WORK}/keymap_tidb.bin', 'wb').write(bytes(out['parent']))


def vitess():
    import pymysql
    c = pymysql.connect(**B.VT)
    cur = c.cursor()
    out, step = bytearray(N), 5000
    for lo in range(1, N, step):
        ids = range(lo, min(N, lo + step))
        cur.execute('select id, shard from hash where id in (' + ','.join(map(str, ids)) + ')')
        rows = cur.fetchall()
        assert len(rows) == len(ids)
        for i, s in rows:
            out[int(i)] = B.SHARDS.index(s.decode() if isinstance(s, bytes) else s)
    B.reset('vitess')
    sample = random.Random(1).sample(range(1, N), 200)
    for key in sample:
        cur.execute('insert into parent (pid) values (%s)', (key,))
    for n, s in enumerate(B.SHARDS):
        cur.execute(f'use `ks:{s}`')
        cur.execute('select pid from parent')
        assert {int(r[0]) for r in cur.fetchall()} == {key for key in sample if out[key] == n}, s
    cur.execute('use ks')
    B.reset('vitess')
    open(f'{B.WORK}/keymap_vitess.bin', 'wb').write(bytes(out))
    print('vitess: keys per shard', [out.count(i, 1) for i in range(2)], '200 sampled keys agree')


{'citus': citus, 'tidb': tidb, 'vitess': vitess}[sys.argv[1]]()
