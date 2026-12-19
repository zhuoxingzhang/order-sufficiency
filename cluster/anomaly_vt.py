"""Illegal states that readers observe on Vitess, without any injected delay: anomaly.py for Vitess.

A writer changes a parent and its child (or a source and its copy) that lie on different shards, while a
reader polls them.  Every run uses one of 64 pairs; the reader starts 0 to 2 ms before the writer and polls
until it sees the final state or 250 ms have passed.

usage: python -I anomaly_vt.py OP WRITER READER TRIALS SEED [--rroute primary|replica] [--wait] [--tag T]
  OP      ins    insert the parent and the child     del   delete both     copy   update a source and its copy
  WRITER  2pc    one transaction in the 2PC mode of Vitess that touches the shards in the required order
                 (ins, copy: parent first, del: child first)            2pcr   in the reverse order
          multi, multir   the same in the default mode MULTI
          lev    two single-shard transactions in the required order; with --wait, the second one starts once
                 the replica of the first shard has applied the first one (WAIT_FOR_EXECUTED_GTID_SET)
  READER  c2p    the child, then its parent in the next statement    p2c  the parent, then its child
          join   both in one statement
  --rroute replica   the reader reads the replicas (ks@replica); every run then starts once the replicas have
                 applied the previous one, and may take 2 s
Environment: X6_VT_PORT (port of vtgate).  Prints one JSON line.
"""
import argparse, json, multiprocessing as mp, os, queue, random, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import x7bench as B  # noqa: E402

PAIRS = 64


def conn(mode='multi'):
    import pymysql
    from pymysql.constants import CLIENT
    c = pymysql.connect(**B.VT, client_flag=CLIENT.MULTI_STATEMENTS)
    cur = c.cursor()
    cur.execute(f"set transaction_mode = '{mode}'")
    return cur


def x(cur, sql, args=None):
    cur.execute(sql, args)
    row = cur.fetchone()
    while cur.nextset():
        pass
    return row


class Shards:
    """Sessions that go to the primary and to the replica of every shard."""

    def __init__(self):
        self.p, self.r = [], []
        for s in B.SHARDS:
            for kind, to in (('primary', self.p), ('replica', self.r)):
                to.append(conn())
                to[-1].execute(f'use `ks:{s}@{kind}`')

    def applied(self, nodes=(0, 1)):
        """Wait until the replicas of these shards have applied what their primaries have committed."""
        t = time.perf_counter()
        for n, g in [(n, x(self.p[n], 'select @@global.gtid_executed')[0]) for n in nodes]:
            if x(self.r[n], 'select wait_for_executed_gtid_set(%s, 20)', (g,))[0]:
                raise RuntimeError('a replica does not catch up')
        return time.perf_counter() - t


def setup():
    """64 pairs of keys on different shards; the parent alternates between the shards."""
    cur = conn()
    for t in ('a_parent', 'a_child'):
        while cur.execute(f'delete from {t} limit 5000'):
            pass
    cur.execute('insert into a_parent values ' + ','.join(f'({k},0)' for k in range(1, 1001)))
    node = {}
    for n, s in enumerate(B.SHARDS):
        cur.execute(f'use `ks:{s}`')
        cur.execute('select pid from a_parent')
        node.update({r[0]: n for r in cur.fetchall()})
    cur.execute('use ks')
    cur.execute('delete from a_parent')
    by = [[k for k in sorted(node) if node[k] == n] for n in range(2)]
    return [(by[j % 2][j], by[1 - j % 2][200 + j], j % 2) for j in range(PAIRS)]


def writer(a, pairs, bar, out):
    r = random.Random(a.seed * 7 + 1)
    W, C = conn('twopc' if a.writer.startswith('2pc') else 'multi'), conn()
    if a.writer != 'lev':
        want = 'TWOPC' if a.writer.startswith('2pc') else 'MULTI'
        assert x(W, 'select @@transaction_mode')[0].upper() == want
    S = Shards() if a.rroute == 'replica' or a.wait else None
    lat, lag = [], []
    for i in range(a.trials):
        pid, cid, na = pairs[i % PAIRS]
        if a.op == 'ins':
            x(C, 'delete from a_child where cid = %s', (cid,))
            x(C, 'delete from a_parent where pid = %s', (pid,))
        else:
            x(C, 'insert into a_parent values (%s, %s) on duplicate key update v = values(v)', (pid, i))
            x(C, 'insert into a_child values (%s, %s, %s) on duplicate key update v = values(v)', (cid, pid, i))
        P = {'ins': ('insert into a_parent values (%s, %s)', (pid, i)), 'del': ('delete from a_parent where pid = %s', (pid,)),
             'copy': ('update a_parent set v = %s where pid = %s', (i + 1, pid))}[a.op]
        Q = {'ins': ('insert into a_child values (%s, %s, %s)', (cid, pid, i)), 'del': ('delete from a_child where cid = %s', (cid,)),
             'copy': ('update a_child set v = %s where cid = %s', (i + 1, cid))}[a.op]
        order = [Q, P] if a.op == 'del' else [P, Q]
        if a.writer.endswith('r'):
            order.reverse()
        if S:
            lag.append(S.applied())
        bar.wait()
        time.sleep(r.random() * 0.002)
        t = time.perf_counter()
        if a.writer == 'lev':
            for j, (sql, args) in enumerate(order):
                x(W, sql, args)
                if a.wait and j == 0:
                    S.applied((1 - na if a.op == 'del' else na,))
        else:
            (s1, a1), (s2, a2) = order
            x(W, f'begin; {s1}; {s2}; commit', a1 + a2)
        lat.append(time.perf_counter() - t)
        bar.wait()
    lat.sort(), lag.sort()
    out.put(dict(w_p50_ms=1e3 * lat[len(lat) // 2], w_p99_ms=1e3 * lat[int(.99 * len(lat))],
                 lag_p50_ms=1e3 * lag[len(lag) // 2] if lag else None, lag_p99_ms=1e3 * lag[int(.99 * len(lag))] if lag else None))


def reader(a, pairs, bar, out):
    R = conn()
    if a.rroute == 'replica':
        R.execute('use `ks@replica`')
    runs = hits = reads = bad = timeouts = 0
    span, window = [], []
    by_node = {'0': [0, 0], '1': [0, 0]}
    sp, sc = 'select v from a_parent where pid = %s', 'select v from a_child where cid = %s'
    for i in range(a.trials):
        pid, cid, na = pairs[i % PAIRS]
        bar.wait()
        t_end = time.perf_counter() + (2 if a.rroute == 'replica' else 0.25)
        anomaly = done = False
        first = last = None
        while not done:
            t0 = time.perf_counter()
            if a.reader == 'join':
                cv, pv = x(R, 'select c.v, p.v from a_child c join a_parent p on p.pid = c.pid where c.cid = %s', (cid,)) or (None, None)
            elif a.reader == 'p2c':
                p = x(R, sp, (pid,))
                c = x(R, sc, (cid,))
                cv, pv = c and c[0], p and p[0]
            else:
                c = x(R, sc, (cid,))
                p = x(R, sp, (pid,))
                cv, pv = c and c[0], p and p[0]
            t1 = time.perf_counter()
            reads += 1
            span.append(t1 - t0)
            if a.op == 'copy':
                wrong, done = cv != pv, cv == i + 1 and pv == i + 1
            else:
                wrong = cv is not None and pv is None
                done = (cv is not None and pv is not None) if a.op == 'ins' else (cv is None and pv is None)
            if wrong:
                bad += 1
                anomaly = True
                first, last = first or t0, t1
            if t1 > t_end:
                timeouts += 1
                break
        runs += 1
        hits += anomaly
        if anomaly:
            window.append(last - first)
        by_node[str(na)][0] += 1
        by_node[str(na)][1] += anomaly
        bar.wait()
    span.sort(), window.sort()
    out.put(dict(runs=runs, anomalous_runs=hits, reads=reads, anomalous_reads=bad, timeouts=timeouts, by_node=by_node,
                 r_p50_ms=1e3 * span[len(span) // 2], r_p99_ms=1e3 * span[int(.99 * len(span))],
                 window_p50_ms=1e3 * window[len(window) // 2] if window else None))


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
    p.add_argument('--rroute', default='primary'), p.add_argument('--wait', action='store_true'), p.add_argument('--tag', default='')
    a = p.parse_args()
    pairs = setup()
    ctx = mp.get_context('fork')
    bar, out = ctx.Barrier(2), ctx.Queue()
    ps = [ctx.Process(target=f, args=(a, pairs, bar, out)) for f in (writer, reader)]
    t = time.time()
    for q in ps:
        q.start()
    res = dict(vars(a), engine='vitess', start=time.strftime('%Y-%m-%dT%H:%M:%S'), load=os.getloadavg()[0])
    for r in gather(ps, out):
        res.update(r)
    for q in ps:
        q.join()
    res['secs'] = round(time.time() - t, 1)
    print(json.dumps(res), flush=True)


if __name__ == '__main__':
    main()
