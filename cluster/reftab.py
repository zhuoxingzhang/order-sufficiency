"""Illegal states that readers observe when an update writes a row of a reference table, which Citus stores on every
node, together with a row of a distributed table that references it.  No delay is injected.

Every run uses one of 64 pairs of a reference row and a child; the reader starts 0 to 2 ms before the writer and polls
until it sees the final state or 250 ms have passed (as in anomaly.py).

usage: python -I reftab.py OP WRITER READER TRIALS SEED [--tag T]
  OP      ins    insert the reference row and the child          del   delete both
  WRITER  2pc    one distributed transaction, reference row first
          lev    the reference row in one transaction (Citus commits it on all nodes by 2PC), the child in another,
                 the reference row first for an insertion and last for a deletion
  READER  coord  two statements through the coordinator, which picks the copy of the reference row:
                 the child and then the reference row for an insertion, the other way round for a deletion
          other  the same two statements, but the reference row is read from the worker that does not hold the child
          join   one join on the worker of the child, which uses its local copy of the reference row
Prints one JSON line.
"""
import argparse, json, multiprocessing as mp, os, random, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from anomaly import COORD, DIRECT, PAIRS, WORKERS, Route, conn  # noqa: E402


def setup():
    cur = conn(COORD).cursor()
    cur.execute("SELECT to_regclass('r_child') IS NOT NULL")
    if not cur.fetchone()[0]:
        cur.execute('CREATE TABLE r_ref (pid bigint PRIMARY KEY, v bigint NOT NULL)')
        cur.execute('CREATE TABLE r_child (cid bigint PRIMARY KEY, pid bigint NOT NULL, v bigint NOT NULL)')
        cur.execute("SELECT create_reference_table('r_ref')")
        cur.execute("SELECT create_distributed_table('r_child', 'cid')")
    cur.execute('TRUNCATE r_ref, r_child')
    cur.execute("SELECT k, p.nodeport FROM generate_series(1, 4000) k JOIN citus_shards p ON p.table_name = 'r_child'::regclass "
                "AND p.shardid = get_shard_id_for_distribution_column('r_child', k) ORDER BY k")
    by = [[] for _ in WORKERS]
    for k, port in cur.fetchall():
        by[WORKERS.index(port)].append(k)
    cur.execute("SELECT nodeport FROM pg_dist_placement JOIN pg_dist_node USING (groupid) JOIN pg_dist_shard USING (shardid) "
                "WHERE logicalrelid = 'r_ref'::regclass AND noderole = 'primary' ORDER BY 1")
    copies = [x for x, in cur.fetchall()]
    return [(j + 1, by[j % len(WORKERS)][j], j % len(WORKERS)) for j in range(PAIRS)], copies      # (reference row, child, node of the child)


def writer(a, pairs, bar, out):
    r, C, lat = random.Random(a.seed * 7 + 1), Route('coord'), []
    for i in range(a.trials):
        pid, cid, n = pairs[i % PAIRS]
        if a.op == 'ins':
            C.x(0, 'DELETE FROM r_child WHERE cid = %s', (cid,))
            C.x(0, 'DELETE FROM r_ref WHERE pid = %s', (pid,))
            P, Q = ('INSERT INTO r_ref VALUES (%s, %s)', (pid, i)), ('INSERT INTO r_child VALUES (%s, %s, %s)', (cid, pid, i))
        else:
            C.x(0, 'INSERT INTO r_ref VALUES (%s, %s) ON CONFLICT (pid) DO UPDATE SET v = excluded.v', (pid, i))
            C.x(0, 'INSERT INTO r_child VALUES (%s, %s, %s) ON CONFLICT (cid) DO UPDATE SET v = excluded.v', (cid, pid, i))
            P, Q = ('DELETE FROM r_ref WHERE pid = %s', (pid,)), ('DELETE FROM r_child WHERE cid = %s', (cid,))
        bar.wait()
        time.sleep(r.random() * 0.002)
        t = time.perf_counter()
        if a.writer == '2pc':
            C.x(0, f'BEGIN; {P[0]}; {Q[0]}; COMMIT', P[1] + Q[1])
        else:
            for sql, args in ((P, Q) if a.op == 'ins' else (Q, P)):
                C.x(0, sql, args)
        lat.append(time.perf_counter() - t)
        bar.wait()
    lat.sort()
    out.put(dict(w_p50_ms=1e3 * lat[len(lat) // 2], w_p99_ms=1e3 * lat[int(.99 * len(lat))]))


def reader(a, pairs, bar, out):
    R = Route('coord' if a.reader == 'coord' else 'direct')
    hits = reads = bad = timeouts = 0
    span = []
    sp, sc = 'SELECT v FROM r_ref WHERE pid = %s', 'SELECT v FROM r_child WHERE cid = %s'
    for i in range(a.trials):
        pid, cid, n = pairs[i % PAIRS]
        o = (n + 1) % len(WORKERS)
        bar.wait()
        t_end, seen, done = time.perf_counter() + 0.25, False, False
        while not done:
            t0 = time.perf_counter()
            if a.reader == 'join':
                row = R.x(n, 'SELECT c.v, p.v FROM r_child c LEFT JOIN r_ref p ON p.pid = c.pid WHERE c.cid = %s', (cid,)).fetchone()
                child, ref = row is not None, row is not None and row[1] is not None
                if row is None:                                  # no child: is the reference row there as well?
                    ref = R.x(n, sp, (pid,)).fetchone() is not None
            elif a.op == 'ins':
                child = R.x(n, sc, (cid,)).fetchone() is not None
                ref = R.x(o, sp, (pid,)).fetchone() is not None
            else:
                ref = R.x(o, sp, (pid,)).fetchone() is not None
                child = R.x(n, sc, (cid,)).fetchone() is not None
            span.append(time.perf_counter() - t0)
            reads += 1
            if child and not ref:
                bad += 1
                seen = True
            done = (child and ref) if a.op == 'ins' else not (child or ref)
            if not done and time.perf_counter() > t_end:
                timeouts += 1
                break
        hits += seen
        bar.wait()
    span.sort()
    out.put(dict(runs=a.trials, anomalous_runs=hits, reads=reads, anomalous_reads=bad, timeouts=timeouts,
                 r_p50_ms=1e3 * span[len(span) // 2], r_p99_ms=1e3 * span[int(.99 * len(span))]))


def main():
    p = argparse.ArgumentParser()
    p.add_argument('op'), p.add_argument('writer'), p.add_argument('reader')
    p.add_argument('trials', type=int), p.add_argument('seed', type=int), p.add_argument('--tag', default='')
    a = p.parse_args()
    pairs, copies = setup()
    ctx = mp.get_context('fork')
    bar, out = ctx.Barrier(2), ctx.Queue()
    ps = [ctx.Process(target=f, args=(a, pairs, bar, out)) for f in (writer, reader)]
    res = dict(vars(a), start=time.strftime('%Y-%m-%dT%H:%M:%S'), copies=copies)
    t = time.time()
    for q in ps:
        q.start()
    for _ in ps:
        res.update(out.get(timeout=3600))
    for q in ps:
        q.join()
    print(json.dumps(dict(res, secs=round(time.time() - t, 1))), flush=True)


if __name__ == '__main__':
    main()
