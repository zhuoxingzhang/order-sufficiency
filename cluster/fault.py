"""Crashes on the multi-node Citus cluster: what readers see, and what is left of the updates.

Families of one child and two possible parents: the child lies on one worker, both parents on the
other.  An update re-keys the parent: it inserts the new parent, points the child to it and deletes the
old one (the template of the re-keyed rename).  Writers update their own families, readers read a child and, in
the next statement, the parent that it points to.  An absent parent is an orphan.

  METHOD  2pc   one distributed transaction through the coordinator, sent as one message
          2pcd  2PC run by the client straight on the workers: it prepares both transactions, logs the decision
                next to the parents, commits both and deletes the log row.  A resolver finishes transactions that
                stay prepared for more than --age ms: it commits those with a logged decision and rolls back the
                others, after it has made sure that no decision can follow
          lev   leveled commits straight to the workers, three rounds, --delta ms before the last one.
                The first transaction also writes an outbox row, and the last one deletes it.  A relay
                completes updates whose outbox row is older than --age ms after validating what they read
  FAULT   none | worker  all processes of the server of worker 2 are killed, restart after --down s
          coord   the same for the coordinator
          app     all writer processes are killed and start again at once
          relay   the writers and the relay (2pcd: the resolver) are killed, the latter restarts after --down s
          net     the connections of the coordinator and of the writers to worker 2 stall for --down s; the
                  readers and the checker have a connection of their own

usage: python -I fault.py METHOD FAULT SEED [--secs 25 --at 6 --down 4 --writers 32 --readers 8 ...]
Prints one JSON line.
"""
import argparse, glob, json, multiprocessing as mp, os, random, signal, subprocess, sys, time
import psycopg2
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agentlib import Agent  # noqa: E402

AUTH = f"user={os.environ['PGUSER']} dbname={os.environ['PGDATABASE']} sslmode=disable connect_timeout=3"
COORD, DIRECT, READ = 56400, (57401, 57402), (58401, 58402)     # coordinator, workers for the writers, workers for the readers
now = time.time


def dsn(port, lock_ms=1000):
    return f"host=127.0.0.1 port={port} {AUTH} options='-c lock_timeout={lock_ms} -c statement_timeout=20000'"


def connect(port, tries=10 ** 9, stop=None):
    while True:
        try:
            c = psycopg2.connect(dsn(port))
            c.autocommit = True
            return c
        except psycopg2.Error:
            tries -= 1
            if tries <= 0 or (stop is not None and now() > stop.value):
                raise
            time.sleep(0.05)


class Conns:
    """Connections that reconnect after an error."""

    def __init__(self, ports, stop=None):
        self.ports, self.stop, self.c = ports, stop, [None] * len(ports)

    def cur(self, i):
        if self.c[i] is None or self.c[i].closed:
            self.c[i] = connect(self.ports[i], stop=self.stop)
        return self.c[i].cursor()

    def drop(self):
        for i, c in enumerate(self.c):
            try:
                c and c.close()
            except psycopg2.Error:
                pass
            self.c[i] = None


SH, LOG = {}, {}                                       # shard tables of the keys; worker of an outbox key


def setup(a):
    c = connect(COORD, 3)
    cur = c.cursor()
    cur.execute("SELECT to_regclass('f_outbox') IS NOT NULL")
    if not cur.fetchone()[0]:
        cur.execute('CREATE TABLE f_parent (pid bigint PRIMARY KEY, v bigint NOT NULL)')
        cur.execute('CREATE TABLE f_child (cid bigint PRIMARY KEY, pid bigint NOT NULL, v bigint NOT NULL)')
        cur.execute('CREATE INDEX ON f_child (pid)')
        cur.execute('CREATE TABLE f_outbox (oid bigint PRIMARY KEY, d jsonb NOT NULL, ts timestamptz NOT NULL DEFAULT clock_timestamp())')
        for t, k in (('f_parent', 'pid'), ('f_child', 'cid'), ('f_outbox', 'oid')):
            cur.execute(f"SELECT create_distributed_table('{t}', '{k}'" + ('' if t == 'f_parent' else ", colocate_with => 'f_parent'") + ')')
    cur.execute('TRUNCATE f_parent, f_child, f_outbox')
    n = a.writers * a.fams
    cur.execute("SELECT k, p.nodeport FROM generate_series(1, %s) k JOIN citus_shards p ON p.table_name = 'f_parent'::regclass "
                "AND p.shardid = get_shard_id_for_distribution_column('f_parent', k) ORDER BY k", (12 * n,))
    by = [[], []]
    for k, port in cur.fetchall():
        by[port - 56401].append(k)
    fam = []
    for i in range(n):                                 # child node, child, the two parents, outbox key next to the parents
        x = i % 2
        fam.append((x, by[x].pop(), by[1 - x].pop(), by[1 - x].pop(), by[1 - x].pop()))
    from io import StringIO
    cur.copy_expert('COPY f_parent FROM STDIN', StringIO(''.join(f'{f[2]}\t0\n' for f in fam)))
    cur.copy_expert('COPY f_child FROM STDIN', StringIO(''.join(f'{f[1]}\t{f[2]}\t0\n' for f in fam)))
    cur.execute('VACUUM ANALYZE f_parent, f_child, f_outbox')
    keys = [k for f in fam for k in f[1:4]]
    cur.execute("SELECT k, get_shard_id_for_distribution_column('f_parent', k), get_shard_id_for_distribution_column('f_child', k) FROM unnest(%s::bigint[]) k", (keys,))
    for k, u, v in cur.fetchall():
        SH['p', k], SH['c', k] = f'f_parent_{u}', f'f_child_{v}'
    LOG.update({f[4]: 1 - f[0] for f in fam})
    c.close()
    return fam


# ------------------------------------------------------------------ writers
class AConn:
    """Asynchronous connection: send a message, then wait."""

    def __init__(self, port):
        self.c = psycopg2.connect(dsn(port), async_=1)
        self.wait()
        self.cur = self.c.cursor()

    def wait(self):
        import select
        while True:
            s = self.c.poll()
            if s == psycopg2.extensions.POLL_OK:
                return
            if s == psycopg2.extensions.POLL_READ:
                r = select.select([self.c.fileno()], [], [], 25)
            else:
                r = select.select([], [self.c.fileno()], [], 25)
            if not (r[0] or r[1]):
                raise psycopg2.OperationalError('no answer')

    def send(self, sql, args=None):
        self.cur.execute(sql, args)


def writer(a, w, fam, recent, acked, stop, out, first):
    r = random.Random(a.seed * 1000 + w + (0 if first else 777))
    mine = list(range(w * a.fams, (w + 1) * a.fams))
    state = {}                                         # family -> (current parent, v), None if it must be read again
    db, par = None, None
    stat = {}
    log = []                                           # time of every acknowledged update
    rd = Conns(DIRECT, stop)

    def count(k):
        stat[k] = stat.get(k, 0) + 1
    while now() < stop.value:
        time.sleep(r.expovariate(1e3 / a.think))
        i = r.choice(mine)
        x, c, pa, pb, ok = fam[i]
        try:
            if state.get(i) is None:                   # read the family; skip it while an update is unfinished
                cur = rd.cur(x)
                cur.execute('SELECT pid, v FROM f_child WHERE cid = %s', (c,))
                p, v = cur.fetchone()
                cur = rd.cur(1 - x)
                cur.execute('SELECT pid FROM f_parent WHERE pid IN (%s, %s)', (pa, pb))
                if [q for q, in cur.fetchall()] != [p]:
                    count('unfinished')
                    continue
                cur.execute('SELECT 1 FROM f_outbox WHERE oid = %s', (ok,))
                if cur.fetchone():
                    count('unfinished')
                    continue
                state[i] = p, v
        except psycopg2.Error:
            rd.drop()
            count('read error')
            continue
        X, v = state[i]
        Y, v = pb if X == pa else pa, v + 1
        state[i] = None
        recent[w] = i
        try:
            if a.method == '2pc':
                if db is None:
                    db = psycopg2.connect(dsn(COORD))
                    db.autocommit = True
                del db.notices[:]
                db.cursor().execute('BEGIN; INSERT INTO f_parent VALUES (%s, %s); UPDATE f_child SET pid = %s, v = %s WHERE cid = %s; '
                                    'DELETE FROM f_parent WHERE pid = %s; COMMIT', (Y, v, Y, v, c, X))
                acked[i] = v
                log.append(now())
                count('ok, with a warning' if db.notices else 'ok')
                state[i] = Y, v
            elif a.method == '2pcd':
                if par is None:
                    par = [[AConn(DIRECT[n])] for n in (0, 1)]
                    for one in par:                    # the shard tables are hidden otherwise
                        one[0].send('SET citus.override_table_visibility TO off')
                        one[0].wait()
                P, C, g = par[1 - x][0], par[x][0], f'f2_{ok}_{v}_{os.getpid()}'

                def both(p, c):
                    P.send(*p)
                    C.send(*c)
                    err = None
                    for t in (P, C):
                        try:
                            t.wait()
                        except psycopg2.Error as e:
                            err = e
                    if err:
                        raise err
                try:
                    both((f"BEGIN; INSERT INTO {SH['p', Y]} VALUES (%s, %s); DELETE FROM {SH['p', X]} WHERE pid = %s; PREPARE TRANSACTION '{g}_p'", (Y, v, X)),
                         (f"BEGIN; UPDATE {SH['c', c]} SET pid = %s, v = %s WHERE cid = %s; PREPARE TRANSACTION '{g}_c'", (Y, v, c)))
                except psycopg2.Error:
                    for t, k in ((P, 'p'), (C, 'c')):  # a client that still runs rolls back what it has prepared
                        try:
                            t.send('ROLLBACK')
                            t.wait()
                            t.send(f"ROLLBACK PREPARED '{g}_{k}'")
                            t.wait()
                        except psycopg2.Error:
                            pass
                    raise
                P.send('INSERT INTO f_outbox (oid, d) VALUES (%s, %s)', (ok, json.dumps(g)))
                P.wait()
                acked[i] = v                           # the decision is durable
                log.append(now())
                both((f"COMMIT PREPARED '{g}_p'",), (f"COMMIT PREPARED '{g}_c'",))
                P.send('DELETE FROM f_outbox WHERE oid = %s', (ok,))
                P.wait()
                count('ok')
                state[i] = Y, v
            else:
                if par is None:
                    # two connections to the worker of the parents: its two transactions are open at the same time
                    par = [[AConn(DIRECT[n]), AConn(DIRECT[n])] for n in (0, 1)]
                T1, T2, T3 = par[1 - x][0], par[x][0], par[1 - x][1]
                T1.send('BEGIN; INSERT INTO f_parent VALUES (%s, %s); INSERT INTO f_outbox (oid, d) VALUES (%s, %s)',
                        (Y, v, ok, json.dumps([x, c, X, Y, v])))
                T2.send('BEGIN; UPDATE f_child SET pid = %s, v = %s WHERE cid = %s', (Y, v, c))
                T3.send('BEGIN; DELETE FROM f_parent WHERE pid = %s', (X,))
                err = None
                for t in (T1, T2, T3):
                    try:
                        t.wait()
                    except psycopg2.Error as e:
                        err = e
                if err:
                    raise err
                T1.send('COMMIT')
                T1.wait()
                acked[i] = v                           # durable: the relay completes the update from the outbox
                log.append(now())
                T2.send('COMMIT')
                T2.wait()
                time.sleep(a.delta / 1e3)
                T3.send('DELETE FROM f_outbox WHERE oid = %s; COMMIT', (ok,))
                T3.wait()
                count('ok')
                state[i] = Y, v
        except psycopg2.Error as e:
            count(type(e).__name__)
            try:
                db and db.close()
            except psycopg2.Error:
                pass
            for two in par or ():
                for t in two:
                    try:
                        t.c.close()
                    except psycopg2.Error:
                        pass
            db = par = None
            time.sleep(0.05)
            while now() < stop.value:                  # wait until the servers answer again
                try:
                    if a.method == '2pc':
                        db = psycopg2.connect(dsn(COORD))
                        db.autocommit = True
                        db.cursor().execute('SELECT count(*) FROM f_child WHERE cid IN (%s, %s)', (fam[0][1], fam[1][1]))
                    elif a.method == '2pcd':
                        par = [[AConn(DIRECT[n])] for n in (0, 1)]
                        for one in par:
                            one[0].send('SET citus.override_table_visibility TO off')
                            one[0].wait()
                    else:
                        par = [[AConn(DIRECT[n]), AConn(DIRECT[n])] for n in (0, 1)]
                    break
                except psycopg2.Error:
                    db = par = None
                    time.sleep(0.05)
    out.put(('w', stat, log))


# ------------------------------------------------------------------ the relay
def relay(a, stop, out, done):
    """Complete unfinished updates from the outbox.  Every step locks what it changes, checks that it is
    as the previous round left it, and gives up (for now) if a lock is taken."""
    db = [Conns(DIRECT, stop), Conns(DIRECT, stop)]
    st = {}

    def count(k):
        st[k] = st.get(k, 0) + 1
        done.put((k, now()))
    while now() < stop.value + 30:
        time.sleep(0.1)
        for n in (0, 1):
            try:
                cur = db[0].cur(n)
                cur.execute("SELECT oid, d FROM f_outbox WHERE ts < clock_timestamp() - %s * interval '1 ms'", (a.age,))
                rows = cur.fetchall()
            except psycopg2.Error:
                db[0].drop()
                continue
            for oid, (x, c, X, Y, v) in rows:
                try:
                    ch, pa, own = db[0].cur(x), db[0].cur(1 - x), db[1].cur(1 - x)
                    ch.execute('BEGIN; SELECT pid, v FROM f_child WHERE cid = %s FOR UPDATE NOWAIT', (c,))
                    p, v0 = ch.fetchone()
                    pa.execute('BEGIN; SELECT 1 FROM f_parent WHERE pid = %s FOR SHARE NOWAIT', (Y,))
                    there = pa.fetchone()
                    if p == X and there:
                        ch.execute('UPDATE f_child SET pid = %s, v = %s WHERE cid = %s; COMMIT', (Y, v, c))
                    elif p == Y:
                        ch.execute('COMMIT')
                    else:
                        ch.execute('ROLLBACK')
                        pa.execute('ROLLBACK')
                        count('stopped')
                        continue
                    pa.execute('COMMIT')
                    time.sleep(a.delta / 1e3)
                    own.execute('BEGIN; SELECT 1 FROM f_parent WHERE pid = %s FOR UPDATE NOWAIT', (X,))
                    if own.fetchone():
                        kids = 0
                        for m in (0, 1):
                            q = db[0].cur(m)
                            q.execute('SELECT count(*) FROM f_child WHERE pid = %s', (X,))
                            kids += q.fetchone()[0]
                        if kids:
                            own.execute('ROLLBACK')
                            count('stopped')
                            continue
                        own.execute('DELETE FROM f_parent WHERE pid = %s', (X,))
                    own.execute('DELETE FROM f_outbox WHERE oid = %s; COMMIT', (oid,))
                    count('completed')
                except psycopg2.Error as e:
                    count('locked' if isinstance(e, psycopg2.errors.LockNotAvailable) else 'error')
                    db[0].drop()
                    db[1].drop()
                    break
    out.put(('relay', st))


def resolver(a, stop, out, done):
    """Finish the 2PCs that clients left behind (2pcd)."""
    db = Conns(DIRECT, stop)
    st = {}

    def count(k):
        st[k] = st.get(k, 0) + 1
        done.put((k, now()))
    while now() < stop.value + 30:
        time.sleep(0.1)
        try:
            left = {}                                  # oid -> [(node, transaction, old enough)]
            for n in (0, 1):
                cur = db.cur(n)
                cur.execute("SELECT gid, prepared < clock_timestamp() - %s * interval '1 ms' FROM pg_prepared_xacts WHERE gid LIKE 'f2\\_%%'", (a.age,))
                for g, old in cur.fetchall():
                    left.setdefault(int(g.split('_')[1]), []).append((n, g, old))
            for oid, xs in left.items():
                for n, g, old in xs:
                    if not old:
                        continue
                    cur = db.cur(LOG[oid])
                    cur.execute("INSERT INTO f_outbox (oid, d) VALUES (%s, 'null') ON CONFLICT (oid) DO NOTHING", (oid,))
                    cur.execute('SELECT d FROM f_outbox WHERE oid = %s', (oid,))
                    row = cur.fetchone()
                    if row is None:
                        continue                       # the writer has just finished
                    yes = row[0] == g[:-2]             # without the suffix _p or _c
                    db.cur(n).execute(('COMMIT' if yes else 'ROLLBACK') + ' PREPARED %s', (g,))
                    count('completed' if yes else 'rolled back')
            for n in (0, 1):                           # log rows that no prepared transaction needs any more
                cur = db.cur(n)
                cur.execute("SELECT oid FROM f_outbox WHERE ts < clock_timestamp() - %s * interval '1 ms'", (a.age,))
                for oid, in cur.fetchall():
                    if oid not in left:
                        cur.execute('DELETE FROM f_outbox WHERE oid = %s', (oid,))
        except psycopg2.Error:
            db.drop()
            count('error')
    out.put(('relay', st))


# ------------------------------------------------------------------ readers and the checker
def reader(a, k, fam, recent, t0, stop, out):
    r = random.Random(a.seed * 1000 + 500 + k)
    db = Conns(READ, stop)
    B = {}                                             # 100 ms bucket -> [reads, orphans, errors, late]
    spans = []
    while now() < stop.value:
        i = recent[r.randrange(a.writers)] if r.random() < .5 else r.randrange(len(fam))
        if i < 0:
            continue
        x, c = fam[i][0], fam[i][1]
        t = now()
        b = B.setdefault(int((t - t0.value) * 10), [0, 0, 0, 0]) if t0.value else [0, 0, 0, 0]      # not yet counted
        try:
            p0 = time.perf_counter()
            cur = db.cur(x)
            cur.execute('SELECT pid FROM f_child WHERE cid = %s', (c,))
            p, = cur.fetchone()
            cur = db.cur(1 - x)
            cur.execute('SELECT 1 FROM f_parent WHERE pid = %s', (p,))
            ok = cur.fetchone()
            dt = time.perf_counter() - p0
            if dt * 1e3 >= a.delta:                    # the reader knows that it was too slow, and repeats the read
                b[3] += 1
                continue
            b[0] += 1
            b[1] += ok is None
            if t0.value and r.random() < .01:
                spans.append(dt)
        except psycopg2.Error:
            b[2] += 1
            db.drop()
            time.sleep(0.02)
    out.put(('r', B, spans))


def checker(a, fam, t0, stop, out):
    """Every 100 ms: children whose parent is absent in this and in the previous scan, and transactions that
    are prepared in both scans, so that their rows stay locked."""
    db = Conns(READ, stop)
    series, prev = [], set()
    stuck = {}                                         # transaction -> first and last time at which it was seen prepared
    while now() < stop.value + a.tail:
        t = now()
        try:
            ch, pa = {}, set()
            for n in (0, 1):
                cur = db.cur(n)
                cur.execute('SELECT cid, pid FROM f_child')
                ch.update(cur.fetchall())
            for n in (0, 1):
                cur = db.cur(n)
                cur.execute('SELECT pid FROM f_parent')
                pa.update(q for q, in cur.fetchall())
            bad = {(c, p) for c, p in ch.items() if p not in pa}
            t0.value and series.append([round(t - t0.value, 2), len(bad & prev)])
            prev = bad
            for n in (0, 1):
                cur = db.cur(n)
                cur.execute('SELECT gid, extract(epoch FROM clock_timestamp() - prepared)::float FROM pg_prepared_xacts WHERE database = current_database()')
                for g, age in cur.fetchall():
                    if age > 0.1:
                        stuck[n, g] = max(age, stuck.get((n, g), 0))
        except psycopg2.Error:
            db.drop()
            t0.value and series.append([round(t - t0.value, 2), None])
        time.sleep(max(0, 0.1 - (now() - t)))
    out.put(('c', series, sorted(stuck.values())))


def main():
    p = argparse.ArgumentParser()
    p.add_argument('method'), p.add_argument('fault'), p.add_argument('seed', type=int)
    for n, d in (('secs', 25), ('at', 6), ('down', 4), ('think', 20), ('delta', 5), ('age', 1000), ('tail', 3)):
        p.add_argument('--' + n, type=float, default=d)
    for n, d in (('writers', 32), ('readers', 8), ('fams', 32)):
        p.add_argument('--' + n, type=int, default=d)
    p.add_argument('--tag', default='')
    a = p.parse_args()
    fam = setup(a)
    ctx = mp.get_context('fork')
    # no locks around the shared values: a killed process would keep them
    stop, t0 = ctx.Value('d', 1e18, lock=False), ctx.Value('d', 0, lock=False)
    recent, acked = ctx.Array('i', [-1] * a.writers, lock=False), ctx.Array('q', [0] * len(fam), lock=False)
    out, done = ctx.Queue(), ctx.Queue()

    def new(f, *args):
        q = ctx.Process(target=f, args=args, daemon=True)
        q.start()
        return q
    ag = {m: Agent(m) for m in ('m1', 'm3')} if a.fault in ('worker', 'coord') else {}
    ws = [new(writer, a, w, fam, recent, acked, stop, out, True) for w in range(a.writers)]
    rs = [new(reader, a, k, fam, recent, t0, stop, out) for k in range(a.readers)]
    ck = new(checker, a, fam, t0, stop, out)
    helper = {'lev': relay, '2pcd': resolver}.get(a.method)
    rl = new(helper, a, stop, out, done) if helper else None
    time.sleep(2)
    t0.value = now()
    t0v = t0.value
    stop.value = t0v + a.secs
    ev = {}
    time.sleep(a.at + random.Random(a.seed).random() * 0.1)
    ev['fault'] = round(now() - t0v, 3)
    if a.fault == 'worker':
        ag['m3'].ask('crash', port=56402)
        time.sleep(a.down)
        ev['restart'] = round(now() - t0v, 3)
        ev['restart_secs'] = round(ag['m3'].ask('start', port=56402)['secs'], 2)
    elif a.fault == 'coord':
        ag['m1'].ask('crash', port=56400)
        time.sleep(a.down)
        ev['restart'] = round(now() - t0v, 3)
        ev['restart_secs'] = round(ag['m1'].ask('start', port=56400)['secs'], 2)
    elif a.fault in ('app', 'relay'):
        for q in ws:
            os.kill(q.pid, signal.SIGKILL)
        if a.fault == 'relay' and rl:
            os.kill(rl.pid, signal.SIGKILL)
        for q in ws:
            q.join()
        ws = [new(writer, a, w, fam, recent, acked, stop, out, False) for w in range(a.writers)]
        if a.fault == 'relay' and rl:
            time.sleep(a.down)
            ev['restart'] = round(now() - t0v, 3)
            done = ctx.Queue()                         # the old one may be damaged
            rl = new(helper, a, stop, out, done)
    elif a.fault == 'net':
        ssh = []                                       # the ssh processes below the keepers of both links to worker m3
        keepers = [f for n in ('a65', 'c65') for f in glob.glob(os.path.expanduser(f'~/tstar/run/tun_{n}*.pid'))]
        for f in keepers:
            ssh += [int(x) for x in subprocess.run(['pgrep', '-P', open(f).read().strip(), '-x', 'ssh'], stdout=subprocess.PIPE).stdout.split()]
        assert len(ssh) == len(keepers) >= 2, ssh
        for q in ssh:
            os.kill(q, signal.SIGSTOP)
        try:
            time.sleep(a.down)
        finally:
            for q in ssh:
                os.kill(q, signal.SIGCONT)
        ev['restart'] = round(now() - t0v, 3)
    got = []
    while len([g for g in got if g[0] == 'w']) < a.writers or len([g for g in got if g[0] == 'r']) < a.readers or not [g for g in got if g[0] == 'c']:
        got.append(out.get(timeout=a.secs + 120))
    # the final state
    time.sleep(0.5)
    c = connect(COORD, 100)
    cur = c.cursor()
    t = now()
    while True:                                        # wait for the relay, or for the recovery of 2PC
        cur.execute('SELECT count(*) FROM f_outbox')
        left = cur.fetchone()[0]
        n = 0
        for port in DIRECT:
            q = connect(port, 100).cursor()
            q.execute("SELECT count(*) FROM pg_prepared_xacts WHERE database = current_database()")
            n += q.fetchone()[0]
        if (left == 0 and n == 0) or now() - t > 90:
            break
        time.sleep(0.2)
    ev['settled_after'] = round(now() - t0v, 2)
    cur.execute('SELECT cid, pid, v FROM f_child')
    ch = {q[0]: q[1:] for q in cur.fetchall()}
    cur.execute('SELECT pid FROM f_parent')
    pa = {q for q, in cur.fetchall()}
    lost = sum(ch[f[1]][1] < acked[i] for i, f in enumerate(fam))
    orphans = sum(ch[f[1]][0] not in pa for f in fam)
    partial = sum(len({f[2], f[3]} & pa) != 1 for f in fam)
    if rl:
        rl.terminate()
    relayed = {}
    while not done.empty():
        k, tt = done.get()
        relayed.setdefault(k, []).append(round(tt - t0v, 2))
    B = {}
    for g in got:
        if g[0] == 'r':
            for b, v in g[1].items():
                e = B.setdefault(b, [0, 0, 0, 0])
                for j in range(4):
                    e[j] += v[j]
    stat, acks = {}, {}
    for g in got:
        if g[0] == 'w':
            for k, v in g[1].items():
                stat[k] = stat.get(k, 0) + v
            for tt in g[2]:
                b = int((tt - t0v) * 10)
                acks[b] = acks.get(b, 0) + 1
    spans = sorted(x for g in got if g[0] == 'r' for x in g[2])
    series, stuck = next(g[1:] for g in got if g[0] == 'c')
    tot = [sum(v[j] for b, v in B.items()) for j in range(4)]
    print(json.dumps(dict(
        exp='fault', **vars(a), start=time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(t0v)), events=ev, families=len(fam),
        writers_stat=stat, reads=tot[0], orphan_reads=tot[1], read_errors=tot[2], slow_reads=tot[3],
        orphan_reads_by_100ms={b: v[1] for b, v in sorted(B.items()) if v[1]}, reads_by_s={s: sum(v[0] for b, v in B.items() if b // 10 == s) for s in sorted({b // 10 for b in B})},
        acks_by_s={s: sum(v for b, v in acks.items() if b // 10 == s) for s in sorted({b // 10 for b in acks})},
        lasting_orphans=[x for x in series if x[1] is None or x[1]], lasting_max=max([x[1] for x in series if x[1] is not None] or [0]),
        stuck=len(stuck), stuck_max_s=round(stuck[-1], 2) if stuck else 0, stuck_p50_s=round(stuck[len(stuck) // 2], 2) if stuck else 0,
        relayed={k: len(v) for k, v in relayed.items()}, relay_times=sorted(relayed.get('completed', []))[-5:],
        final=dict(outbox=left, prepared=n, lost=lost, orphans=orphans, partial=partial),
        r_p50_ms=1e3 * spans[len(spans) // 2] if spans else None, r_p99_ms=1e3 * spans[int(.99 * len(spans))] if spans else None)), flush=True)
    os._exit(0)


if __name__ == '__main__':
    main()
