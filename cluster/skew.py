"""How far apart do the shards of one two-phase commit make their writes visible?

A client on m1 updates one row on each worker in one distributed transaction (2PC), RATE times a
second.  On every worker, a local poller reads the row of this worker back to back and records when
each new value appears.  The clock offset between the two workers comes from exchanges with the
shortest round trips, before and after the run, and is interpolated.  The skew of a commit is the
difference between the two times.

usage: python -I skew.py COND N RATE SEED [--tag T]
  COND   idle | both (pgbench on both workers) | one (on worker 1 only) | ckpt (a checkpoint on worker 1
         every 2 s next to a moderate load) | half (both at about a third of their capacity)
Prints one JSON line with quantiles of the skew and writes all skews to res/skew_COND_SEED.txt (in us, worker 2 - worker 1).
"""
import argparse, json, os, random, sys, threading, time
import psycopg2
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agentlib import Agent  # noqa: E402

AUTH = f"host=127.0.0.1 user={os.environ['PGUSER']} dbname={os.environ['PGDATABASE']} sslmode=disable"


def main():
    p = argparse.ArgumentParser()
    p.add_argument('cond'), p.add_argument('n', type=int), p.add_argument('rate', type=float), p.add_argument('seed', type=int)
    p.add_argument('--tag', default='')
    a = p.parse_args()
    c = psycopg2.connect(f'{AUTH} port=56400')
    c.autocommit = True
    cur = c.cursor()
    cur.execute("SELECT to_regclass('tick') IS NOT NULL")
    if not cur.fetchone()[0]:
        cur.execute('CREATE TABLE tick (k bigint PRIMARY KEY, i bigint NOT NULL)')
        cur.execute("SELECT create_distributed_table('tick', 'k')")
    cur.execute('TRUNCATE tick')
    cur.execute("SELECT k, p.nodeport, p.shardid FROM generate_series(1, 200) k JOIN citus_shards p ON p.table_name = 'tick'::regclass "
                "AND p.shardid = get_shard_id_for_distribution_column('tick', k) ORDER BY k")
    key = {}
    for k, port, sh in cur.fetchall():
        key.setdefault(port, (k, sh))
    k1, k2 = key[56401], key[56402]
    cur.execute('INSERT INTO tick VALUES (%s, 0), (%s, 0)', (k1[0], k2[0]))
    cur.execute('VACUUM ANALYZE tick')
    w = {'m2': (56401, k1), 'm3': (56402, k2)}
    ag, pol, ctl = {m: Agent(m) for m in w}, {m: Agent(m) for m in w}, {m: Agent(m) for m in w}
    secs = a.n / a.rate
    if a.cond in ('both', 'one'):
        for m in ('m2', 'm3') if a.cond == 'both' else ('m2',):
            ctl[m].ask('load', secs=int(secs + 12), clients=32)
    elif a.cond == 'half':
        for m in ('m2', 'm3'):
            ctl[m].ask('load', secs=int(secs + 12), clients=16, rate=10000)
    elif a.cond == 'ckpt':
        ctl['m2'].ask('load', secs=int(secs + 12), clients=16, rate=10000)
    time.sleep(3)
    o0, t0 = {m: ag[m].offset() for m in w}, time.time()
    for m, (port, (k, sh)) in w.items():               # the shard table: no planning of a distributed query
        pol[m].send('poll', port=port, sql=f'SELECT i FROM tick_{sh} WHERE k = {k}', n=1, secs=secs + 3)
    time.sleep(1)
    stop = threading.Event()

    def ckpt():
        while not stop.wait(2):
            ctl['m2'].ask('sql', port=56401, sql='CHECKPOINT')
    if a.cond == 'ckpt':
        threading.Thread(target=ckpt, daemon=True).start()
    r, lat = random.Random(a.seed), []
    nxt = time.perf_counter()
    cur.execute('PREPARE u1 AS UPDATE tick SET i = $1 WHERE k = $2')
    for i in range(1, a.n + 1):
        nxt += r.expovariate(a.rate)
        d = nxt - time.perf_counter()
        if d > 0:
            time.sleep(d)
        x, y = (k1[0], k2[0]) if i % 2 else (k2[0], k1[0])
        t = time.perf_counter()
        cur.execute(f'BEGIN; UPDATE tick SET i = {i} WHERE k = {x}; UPDATE tick SET i = {i} WHERE k = {y}; COMMIT')
        lat.append(time.perf_counter() - t)
        if time.perf_counter() - t > 0.5:
            nxt = time.perf_counter()
        if nxt < time.perf_counter() - 0.1:
            nxt = time.perf_counter()
    res = {m: pol[m].recv() for m in w}
    stop.set()
    o1, t1 = {m: ag[m].offset() for m in w}, time.time()
    for m in ('m2', 'm3'):
        if a.cond != 'idle':
            ctl[m].ask('unload')

    def real(m, t):                                    # time of machine m in our clock
        f = min(1, max(0, (t / 1e9 - t0) / (t1 - t0)))
        return t - (o0[m][0] + f * (o1[m][0] - o0[m][0]))
    s1 = {v: real('m2', t) for v, t in res['m2']['seen'] if v}
    s2 = {v: real('m3', t) for v, t in res['m3']['seen'] if v}
    sk = [(s2[v] - s1[v]) / 1e3 for v in s1 if v in s2]
    ab = sorted(abs(x) for x in sk)
    q = lambda f: round(ab[min(len(ab) - 1, int(f * len(ab)))], 1)  # noqa: E731
    with open(f'res/skew_{a.cond}_{a.seed}.txt', 'w') as f:
        f.write('\n'.join(f'{x:.1f}' for x in sk) + '\n')
    lat.sort()
    print(json.dumps(dict(
        exp='skew', **vars(a), start=time.strftime('%Y-%m-%dT%H:%M:%S'), commits=a.n, both_seen=len(sk),
        poll_us={m: round((secs + 3) * 1e6 / res[m]['polls'], 1) for m in w},
        offset_err_us=round(max(o0[m][1] + o1[m][1] for m in w) / 1e3, 1),
        offset_change_us=round(((o1['m3'][0] - o1['m2'][0]) - (o0['m3'][0] - o0['m2'][0])) / 1e3, 1),
        abs_p50=q(.5), abs_p90=q(.9), abs_p99=q(.99), abs_p999=q(.999), abs_max=round(ab[-1], 1),
        over_1ms=sum(x > 1000 for x in ab) / len(ab), over_5ms=sum(x > 5000 for x in ab) / len(ab), over_10ms=sum(x > 10000 for x in ab) / len(ab),
        second_worker_later=sum(x > 0 for x in sk) / len(sk), tx_p50_ms=1e3 * lat[len(lat) // 2], tx_p99_ms=1e3 * lat[int(.99 * len(lat))])), flush=True)


if __name__ == '__main__':
    main()
