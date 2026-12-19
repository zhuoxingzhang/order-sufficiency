"""Illegal states that readers observe on a multi-node Citus cluster, without any injected delay.

A writer changes a parent and its child (or a source and its copy) that lie on different workers, while
a reader polls them.  Every run uses one of 64 pairs; the reader starts 0 to 2 ms before the writer and
polls until it sees the final state or 250 ms have passed.

usage: python -I anomaly.py OP WRITER READER TRIALS SEED [--think MS] [--delta MS] [--wroute R] [--rroute R] [--tag T]
  OP      ins    insert the parent and the child          del   delete both
          copy   update the source in the parent and its copy in the child
  WRITER  2pc    one distributed transaction, parent first     2pcr  child first
          lev    single-shard transactions in the required order, --delta ms after each other
                 (copy has no required order: the source is written first)
  READER  c2p    the child, then its parent in the next statement    p2c  the parent, then its child
          join   both in one statement (a join on the coordinator; needs --rroute coord)
          rr     c2p inside one REPEATABLE READ transaction
  --wroute, --rroute   coord (default) or direct: statements go to the worker that holds the row
  --rroute replica     both reads go to the streaming replicas of these workers
           mixp, mixc  the parent (mixp) or the child (mixc) comes from a replica, the other row from the worker
                       Replicas are read through the shard tables, since a distributed query would go to the workers.
                       Every run then starts once the replicas have applied the previous one, and may take 2 s
Environment: PGUSER, PGDATABASE, PGPASSFILE; A_COORD, A_DIRECT, A_REPLICA (ports as this machine sees them).
Prints one JSON line.
"""
import argparse, json, multiprocessing as mp, os, queue, random, sys, time
import psycopg2

AUTH = f"host=127.0.0.1 user={os.environ['PGUSER']} dbname={os.environ['PGDATABASE']} sslmode=disable"
COORD = int(os.environ.get('A_COORD', '56400'))
DIRECT = [int(p) for p in os.environ.get('A_DIRECT', '57401,57402').split(',')]
REPLICA = [int(p) for p in os.environ.get('A_REPLICA', '57411,57412').split(',')]
WORKERS = [int(p) for p in os.environ.get('A_WORKERS', '56401,56402').split(',')]
PAIRS = 64


def conn(port, iso=None):
    c = psycopg2.connect(f'{AUTH} port={port}')
    c.autocommit = True
    if iso:
        c.cursor().execute(f"SET default_transaction_isolation = '{iso}'")
    return c


def setup():
    """Tables a_parent(pid, v) and a_child(cid, pid, v) and 64 pairs of keys on different workers."""
    cur = conn(COORD).cursor()
    cur.execute("SELECT to_regclass('a_child') IS NOT NULL")
    if not cur.fetchone()[0]:
        cur.execute('CREATE TABLE a_parent (pid bigint PRIMARY KEY, v bigint NOT NULL)')
        cur.execute('CREATE TABLE a_child (cid bigint PRIMARY KEY, pid bigint NOT NULL, v bigint NOT NULL)')
        cur.execute("SELECT create_distributed_table('a_parent', 'pid')")
        cur.execute("SELECT create_distributed_table('a_child', 'cid', colocate_with => 'a_parent')")
    cur.execute('TRUNCATE a_parent, a_child')
    cur.execute("SELECT k, p.nodeport FROM generate_series(1, 4000) k JOIN citus_shards p ON p.table_name = 'a_parent'::regclass "
                "AND p.shardid = get_shard_id_for_distribution_column('a_parent', k) ORDER BY k")
    node = {k: WORKERS.index(p) for k, p in cur.fetchall()}
    cur.execute("SELECT k, get_shard_id_for_distribution_column('a_parent', k), get_shard_id_for_distribution_column('a_child', k) "
                'FROM generate_series(1, 4000) k')
    global SHARD
    SHARD = {k: (f'a_parent_{x}', f'a_child_{y}') for k, x, y in cur.fetchall()}
    by = [[k for k in node if node[k] == i] for i in range(len(WORKERS))]
    pairs = []
    for j in range(PAIRS):                     # the parent alternates between the workers
        a = j % len(WORKERS)
        b = (a + 1 + (j // len(WORKERS)) % (len(WORKERS) - 1)) % len(WORKERS) if len(WORKERS) > 2 else 1 - a
        pairs.append((by[a][j], by[b][1000 + j], a, b))
    return pairs


SHARD = {}


class Route:
    def __init__(self, kind, iso=None):
        self.kind = kind
        ports = {'coord': [COORD] * len(DIRECT), 'direct': DIRECT, 'replica': REPLICA}[kind]
        uniq = {p: conn(p, iso) for p in set(ports)}
        self.cur = [uniq[p].cursor() for p in ports]

    def x(self, node, sql, args=None):
        self.cur[node].execute(sql, args)
        return self.cur[node]


def caught_up(D, R):
    """Wait until every replica has applied what its worker has committed; returns the longest wait."""
    t = time.perf_counter()
    for n, lsn in [(n, D.x(n, 'SELECT pg_current_wal_lsn()').fetchone()[0]) for n in range(len(DIRECT))]:
        while not R.x(n, 'SELECT pg_last_wal_replay_lsn() >= %s::pg_lsn', (lsn,)).fetchone()[0]:
            if time.perf_counter() - t > 20:
                raise RuntimeError('a replica does not catch up')
            time.sleep(0.0005)
    return time.perf_counter() - t


def writer(a, pairs, bar, go, out):
    r = random.Random(a.seed * 7 + 1)
    W, C = Route(a.wroute), Route('coord')
    copies = a.rroute in ('replica', 'mixp', 'mixc')
    if copies:
        D, R = Route('direct'), Route('replica')
    lag = []
    lat, stamp = [], []
    for i in range(a.trials):
        pid, cid, na, nb = pairs[i % PAIRS]
        if a.op == 'ins':
            C.x(0, 'DELETE FROM a_child WHERE cid = %s', (cid,))
            C.x(0, 'DELETE FROM a_parent WHERE pid = %s', (pid,))
        else:
            C.x(0, 'INSERT INTO a_parent VALUES (%s, %s) ON CONFLICT (pid) DO UPDATE SET v = excluded.v', (pid, i))
            C.x(0, 'INSERT INTO a_child VALUES (%s, %s, %s) ON CONFLICT (cid) DO UPDATE SET v = excluded.v', (cid, pid, i))
        if a.settle:
            time.sleep(a.settle / 1e3)
        if copies:
            lag.append(caught_up(D, R))
        P = {'ins': ('INSERT INTO a_parent VALUES (%s, %s)', (pid, i)), 'del': ('DELETE FROM a_parent WHERE pid = %s', (pid,)),
             'copy': ('UPDATE a_parent SET v = %s WHERE pid = %s', (i + 1, pid))}[a.op]
        Q = {'ins': ('INSERT INTO a_child VALUES (%s, %s, %s)', (cid, pid, i)), 'del': ('DELETE FROM a_child WHERE cid = %s', (cid,)),
             'copy': ('UPDATE a_child SET v = %s WHERE cid = %s', (i + 1, cid))}[a.op]
        bar.wait()
        time.sleep(r.random() * 0.002)
        t = time.perf_counter()
        if a.writer == 'lev':
            order = [(na, P), (nb, Q)] if a.op != 'del' else [(nb, Q), (na, P)]
            for j, (n, (sql, args)) in enumerate(order):
                if j and a.delta:
                    time.sleep(a.delta / 1e3)
                W.x(n, sql, args)
        else:
            (s1, a1), (s2, a2) = (P, Q) if a.writer == '2pc' else (Q, P)
            W.x(na if a.writer == '2pc' else nb, f'BEGIN; {s1}; {s2}; COMMIT', a1 + a2)
        lat.append(time.perf_counter() - t)
        stamp.append(time.time())
        bar.wait()
    lat.sort()
    lag.sort()
    out.put(('w', dict(w_p50_ms=1e3 * lat[len(lat) // 2], w_p99_ms=1e3 * lat[int(.99 * len(lat))],
                       lag_p50_ms=1e3 * lag[len(lag) // 2] if lag else None, lag_p99_ms=1e3 * lag[int(.99 * len(lag))] if lag else None)))


def reader(a, pairs, bar, go, out):
    iso = 'repeatable read' if a.reader == 'rr' else None
    kinds = {'replica': ('replica', 'replica'), 'mixp': ('replica', 'direct'), 'mixc': ('direct', 'replica')}.get(a.rroute)
    if kinds:                                          # (route of the parent, route of the child)
        assert a.reader in ('c2p', 'p2c')
        RP, RC = Route(kinds[0], iso), Route(kinds[1], iso)
    else:
        RP = RC = R = Route(a.rroute, iso)
    runs = hits = reads = bad = timeouts = 0
    span, badspan = [], []
    by_node = {}
    J = ('SELECT c.pid, c.v, p.pid, p.v FROM a_child c FULL JOIN a_parent p ON c.pid = p.pid '
         'WHERE (c.cid = %s OR c.cid IS NULL) AND (p.pid = %s OR p.pid IS NULL)')
    for i in range(a.trials):
        pid, cid, na, nb = pairs[i % PAIRS]
        tp, tc = (SHARD[pid][0], SHARD[cid][1]) if kinds else ('a_parent', 'a_child')
        sp, sc = f'SELECT v FROM {tp} WHERE pid = %s', f'SELECT v FROM {tc} WHERE cid = %s'
        bar.wait()
        t_end = time.perf_counter() + (2 if kinds else 0.25)
        anomaly = done = False
        while not done:
            t0 = time.perf_counter()
            if a.reader == 'join':
                row = R.x(0, 'SELECT (SELECT v FROM a_child WHERE cid = %s), (SELECT v FROM a_parent WHERE pid = %s)', (cid, pid)).fetchone()
                cv, pv = row
            elif a.reader == 'p2c':
                p = RP.x(na, sp, (pid,)).fetchone()
                if a.think:
                    time.sleep(a.think / 1e3)
                c = RC.x(nb, sc, (cid,)).fetchone()
                cv, pv = c and c[0], p and p[0]
            else:
                if a.reader == 'rr':
                    for n in {na, nb} if a.rroute != 'coord' else {0}:
                        R.x(n, 'BEGIN')
                c = RC.x(nb, sc, (cid,)).fetchone()
                if a.think:
                    time.sleep(a.think / 1e3)
                p = RP.x(na, sp, (pid,)).fetchone()
                if a.reader == 'rr':
                    for n in {na, nb} if a.rroute != 'coord' else {0}:
                        R.x(n, 'COMMIT')
                cv, pv = c and c[0], p and p[0]
            dt = time.perf_counter() - t0
            reads += 1
            span.append(dt)
            if a.op == 'copy':
                wrong, done = cv != pv, cv == i + 1 and pv == i + 1
            else:
                wrong = cv is not None and pv is None
                done = (cv is not None and pv is not None) if a.op == 'ins' else (cv is None and pv is None)
            if wrong:
                bad += 1
                anomaly = True
                badspan.append(dt)
            if time.perf_counter() > t_end:
                timeouts += 1
                break
        runs += 1
        hits += anomaly
        k = f'parent on {WORKERS[na]}'
        by_node.setdefault(k, [0, 0])
        by_node[k][0] += 1
        by_node[k][1] += anomaly
        bar.wait()
    span.sort()
    out.put(('r', dict(runs=runs, anomalous_runs=hits, reads=reads, anomalous_reads=bad, timeouts=timeouts, by_node=by_node,
                       r_p50_ms=1e3 * span[len(span) // 2], r_p99_ms=1e3 * span[int(.99 * len(span))],
                       bad_span_min_ms=1e3 * min(badspan) if badspan else None)))


def gather(ps, out):
    """One result per process; stops everything if a process fails."""
    res = []
    while len(res) < len(ps):
        try:
            res.append(out.get(timeout=1))
        except queue.Empty:
            if any(q.exitcode for q in ps):
                for q in ps:
                    q.kill()
                sys.exit('a process failed')
    return res


def main():
    p = argparse.ArgumentParser()
    p.add_argument('op'), p.add_argument('writer'), p.add_argument('reader')
    p.add_argument('trials', type=int), p.add_argument('seed', type=int)
    p.add_argument('--think', type=float, default=0), p.add_argument('--delta', type=float, default=0)
    p.add_argument('--settle', type=float, default=0)
    p.add_argument('--wroute', default='coord'), p.add_argument('--rroute', default='coord'), p.add_argument('--tag', default='')
    a = p.parse_args()
    pairs = setup()
    ctx = mp.get_context('fork')
    bar, out = ctx.Barrier(2), ctx.Queue()
    ps = [ctx.Process(target=f, args=(a, pairs, bar, None, out)) for f in (writer, reader)]
    t = time.time()
    for q in ps:
        q.start()
    res = dict(vars(a), start=time.strftime('%Y-%m-%dT%H:%M:%S'), load=os.getloadavg()[0])
    for _, r in gather(ps, out):
        res.update(r)
    for q in ps:
        q.join()
    res['secs'] = round(time.time() - t, 1)
    print(json.dumps(res), flush=True)


if __name__ == '__main__':
    main()
