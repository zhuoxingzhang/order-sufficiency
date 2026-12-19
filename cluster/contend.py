"""Writers and readers that meet on hot rows: the price of atomic visibility and of write order.

Every slot s has a group cg(gid, name) and M projects cp(pid, gid, gname, body), which carry the key
and a copy of the name of their group.  The shard keys are gid and pid, so that a slot spans nodes.
Writers pick a slot by a Zipf distribution; readers pick a project of a slot by the same distribution,
read it, and read its group in the next statement.  An anomaly is a project whose group is missing
(orphan) or has another name (stale).

  TEMPLATE  toggle   create a group with its projects / delete them again; every slot belongs to one writer
            rename   give the group of a slot a new name; any writer may rename any slot
  METHOD (Citus)
    2pc     rename in place (or create, delete) in one distributed transaction, sent as one message
    2pcd    the same, but the client runs the two phases itself on the workers (--route direct)
    rekey2  rename by re-keying (a new group, moved projects, the old group deleted) in one 2PC
    lev     leveled commits with an outbox in every transaction of the first round; a rename re-keys
            the group.  The deletion of a group follows --delta ms after the commit of its projects, on
            a connection of its own (the part of the relay), and the outbox rows go a second later
    RF, RS  rename in place as a RAMP-Fast or RAMP-Small transaction, readers run the RAMP read
    colo    rename in place with projects sharded by gid: one single-shard transaction; readers read
            project and group in one statement
  METHOD (TiDB)  pess, opt: in place, pessimistic or optimistic transactions; readers use a read
            transaction (--reader snap) or two autocommit statements (--reader plain)
  METHOD (Vitess) 2pc, multi: in place in TwoPC or the default Multi mode; lev, RF and RS as above

--lock nowait (lev, rename; default): the lock on the first project of a slot, under which a rename reads
the old group and moves the projects, fails if another rename holds it, and the writer tries again after
a random time.  --lock wait: writers of a slot queue up at this lock, the first one that each of them takes.
--pause all (Citus, lev, rename): the pause --delta also separates the new group from the move of the
projects.  The client gets its answer after the first round, from which the relay would go on.  The lock
on the first project stays until the second round, so that later updates of the slot find it taken;
--pause late takes it only after the pause, so that no transaction stays open meanwhile.
--think MS: a reader waits that long between its two reads.
--read report (Citus, rename): readers join all projects with their groups in one statement through the
coordinator, back to back; every project must be there, with the name of its group.

Open loop: writers and readers get Poisson arrivals with the total rates --wrate and --rrate, and a
latency counts from the arrival.  --wrate 0 or --rrate 0 runs them back to back (closed loop).

usage: python -I contend.py ENGINE METHOD TEMPLATE [--route coord|direct] [--delta MS] [--theta T] [--slots S]
       [--m M] [--writers W] [--readers R] [--wrate X] [--rrate X] [--warm S] [--dur S] [--seed N] [--reader snap|plain]
       [--pause last|all|late] [--think MS] [--lock nowait|wait] [--read nav|report]
prints one JSON line.  w_*: from the arrival to the answer; d_*: until all rounds but the final deletion are visible;
tries, fails: attempts to take the lock of a rename, and how many of them found it taken.
"""
import argparse, bisect, json, multiprocessing as mp, os, random, select, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import x7bench as B  # noqa: E402

PID0, FRESH0, POOL = 10_000_000, 1_000_000_000, 40_000
BODY = 'x' * 200
DELG = 'DELETE FROM cg '
pc = time.perf_counter


# ------------------------------------------------------------------ asynchronous connections
class Par:
    """Asynchronous connections that accept several statements per message.  run() sends one message
    per listed connection before it waits for any; results of the last statement in self.rows."""

    def __init__(self, dsns):
        import psycopg2
        import psycopg2.extensions as ext
        self.err, self.ext = psycopg2.Error, ext
        self.cs = [psycopg2.connect(d, async_=1) for d in dsns]
        self.wait(range(len(dsns)))
        self.cur = [c.cursor() for c in self.cs]
        self.rows = {}

    def wait(self, idx):
        pend, errs = list(idx), {}
        while pend:
            rd, wr = [], []
            for i in pend[:]:
                try:
                    st = self.cs[i].poll()
                except self.err as e:
                    errs[i] = e
                    pend.remove(i)
                    continue
                if st == self.ext.POLL_OK:
                    pend.remove(i)
                elif st == self.ext.POLL_READ:
                    rd.append(self.cs[i].fileno())
                else:
                    wr.append(self.cs[i].fileno())
            if rd or wr:
                select.select(rd, wr, [], 5.0)
        return errs

    def send(self, i, body):
        self.cur[i].execute('; '.join(s for s, _ in body), tuple(x for _, a in body if a for x in a) or None)

    def run(self, jobs, fetch=False):
        for i, body in jobs:
            self.send(i, body)
        errs = self.wait([i for i, _ in jobs])
        if errs:
            raise next(iter(errs.values()))
        if fetch:
            return {i: self.cur[i].fetchall() for i, _ in jobs}

    def one(self, i, sql, args):
        self.cur[i].execute(sql, args)
        e = self.wait([i])
        if e:
            raise e[i]
        return self.cur[i].fetchone()


class MyPar:
    """The same for the MySQL protocol (TiDB, Vitess)."""

    def __init__(self, params, n, init=()):
        import pymysql
        from pymysql.constants import CLIENT, COMMAND
        self.err, self.Q = pymysql.Error, COMMAND.COM_QUERY
        self.cs = [pymysql.connect(**params, client_flag=CLIENT.MULTI_STATEMENTS) for _ in range(n)]
        self.cur = [c.cursor() for c in self.cs]
        for c in self.cur:
            for q in init:
                c.execute(q)

    def send(self, i, body):
        self.cs[i]._execute_command(self.Q, '; '.join(self.cur[i].mogrify(s, a) if a else s for s, a in body))

    def recv(self, i):
        c, rows = self.cs[i], None
        c._read_query_result()
        if c._result.rows is not None:
            rows = c._result.rows
        while c._result.has_next:
            c.next_result()
            if c._result.rows is not None:
                rows = c._result.rows
        return rows

    def run(self, jobs, fetch=False):
        for i, body in jobs:
            self.send(i, body)
        out, err = {}, None
        for i, _ in jobs:
            try:
                out[i] = self.recv(i)
            except self.err as e:
                err = e
        if err:
            raise err
        return out

    def one(self, i, sql, args):
        self.send(i, [(sql, args)])
        r = self.recv(i)
        return r[0] if r else None


# ------------------------------------------------------------------ placement
def citus_dsn(port, extra=''):
    return f"host=127.0.0.1 port={port} {B.CITUS_AUTH} options='-c statement_timeout=30000 {extra}'"


def connect():
    import psycopg2
    c = psycopg2.connect(citus_dsn(B.CITUS_PORT, '-c statement_timeout=0'))
    c.autocommit = True
    return c


DDL = """
CREATE TABLE cg (gid bigint PRIMARY KEY, name text NOT NULL);
CREATE TABLE cp (pid bigint PRIMARY KEY, gid bigint NOT NULL, gname text NOT NULL, body text NOT NULL);
CREATE TABLE cg_v (gid bigint, ts bigint, del boolean NOT NULL, name text, md bigint[], PRIMARY KEY (gid, ts));
CREATE TABLE cg_l (gid bigint PRIMARY KEY, ts bigint NOT NULL, del boolean NOT NULL, name text, md bigint[]);
CREATE TABLE cp_v (pid bigint, ts bigint, del boolean NOT NULL, gid bigint, gname text, body text, md bigint[], PRIMARY KEY (pid, ts));
CREATE TABLE cp_l (pid bigint PRIMARY KEY, ts bigint NOT NULL, del boolean NOT NULL, gid bigint, gname text, body text, md bigint[]);
CREATE TABLE cq (gid bigint, pid bigint, gname text NOT NULL, body text NOT NULL, PRIMARY KEY (gid, pid));
CREATE TABLE ob (gid bigint, id text, x text, PRIMARY KEY (gid, id))"""
KEYS = {'cg': 'gid', 'cp': 'pid', 'cg_v': 'gid', 'cg_l': 'gid', 'cp_v': 'pid', 'cp_l': 'pid', 'cq': 'gid', 'ob': 'gid'}


def citus_setup(a):
    """Create and fill the tables; return {key: (node, shard index)} and the shard-table names."""
    import io
    c = connect()
    cur = c.cursor()
    cur.execute('DROP TABLE IF EXISTS cd')
    for q in DDL.split(';'):
        t = q.split()[2]
        cur.execute('SELECT to_regclass(%s) IS NOT NULL', (t,))
        if not cur.fetchone()[0]:
            cur.execute(q)
            cur.execute(f"SELECT create_distributed_table('{t}', '{KEYS[t]}'" + ('' if t == 'cg' else ", colocate_with => 'cg'") + ')')
    cur.execute('TRUNCATE ' + ', '.join(KEYS))
    cur.execute("SELECT s.shardid, s.shardminvalue::int, n.nodeport FROM pg_dist_shard s JOIN pg_dist_placement p USING (shardid) "
                "JOIN pg_dist_node n USING (groupid) WHERE s.logicalrelid = 'cg'::regclass ORDER BY s.shardminvalue::int")
    sh = cur.fetchall()
    mins, node = [s[1] for s in sh], [B.CITUS_NODES[1:].index(s[2]) for s in sh]
    names = {}
    for t in KEYS:
        cur.execute("SELECT shard_name(logicalrelid, shardid) FROM pg_dist_shard WHERE logicalrelid = %s::regclass "
                    'ORDER BY shardminvalue::int', (t,))
        names[t] = [r[0] for r in cur.fetchall()]
    place = {}
    S, M = a.slots, a.m
    rng = [(1, S), (PID0, PID0 + S * M - 1)] + [(FRESH0 + w * 1_000_000, FRESH0 + w * 1_000_000 + POOL - 1) for w in range(a.writers)]
    for lo, hi in rng:
        cur.execute('SELECT k, worker_hash(k) FROM generate_series(%s::bigint, %s::bigint) k', (lo, hi))
        for k, h in cur.fetchall():
            j = bisect.bisect_right(mins, h) - 1
            place[k] = (node[j], j)
    groups = [(s + 1, f'n{s}') for s in range(S)]
    projects = [(PID0 + j * S + s, s + 1, f'n{s}') for s in range(S) for j in range(M)]
    if a.method in ('RF', 'RS'):
        load = {'cg_l (gid, ts, del, name)': ''.join(f'{g}\t1\tf\t{n}\n' for g, n in groups),
                'cp_l (pid, ts, del, gid, gname, body)': ''.join(f'{p}\t{2 + (p - PID0) // S}\tf\t{g}\t{n}\t{BODY}\n' for p, g, n in projects)}
    elif a.method == 'colo':
        load = {'cg': ''.join(f'{g}\t{n}\n' for g, n in groups),
                'cq (gid, pid, gname, body)': ''.join(f'{g}\t{p}\t{n}\t{BODY}\n' for p, g, n in projects)}
    else:
        load = {'cg': ''.join(f'{g}\t{n}\n' for g, n in groups),
                'cp': ''.join(f'{p}\t{g}\t{n}\t{BODY}\n' for p, g, n in projects)}
    for t, rows in load.items():
        cur.copy_expert(f'COPY {t} FROM STDIN', io.StringIO(rows))
    cur.execute('ANALYZE ' + ', '.join(KEYS))
    c.close()
    B.checkpoint('citus')
    return place, names


def mysql_setup(a, params, shards):
    import pymysql
    c = pymysql.connect(**params)
    cur = c.cursor()
    S, M = a.slots, a.m
    ramp = a.method in ('RF', 'RS')
    for t in ('cg', 'cp') + (('ob',) if a.engine == 'vitess' else ()) + (('cg_v', 'cg_l', 'cp_v', 'cp_l') if ramp else ()):
        while cur.execute(f'delete from {t} limit 10000'):
            pass
    for i in range(0, S, 500):
        cur.execute('insert into cg values ' + ','.join(f"({s + 1},'n{s}')" for s in range(i, min(S, i + 500))))
        cur.execute('insert into cp values ' + ','.join(f"({PID0 + j * S + s},{s + 1},'n{s}','{BODY}')"
                                                        for s in range(i, min(S, i + 500)) for j in range(M)))
        if ramp:
            cur.execute('insert into cg_l (gid, ts, del, name) values ' + ','.join(f"({s + 1},1,0,'n{s}')" for s in range(i, min(S, i + 500))))
            cur.execute('insert into cp_l (pid, ts, del, gid, gname, body) values ' + ','.join(
                f"({PID0 + j * S + s},{2 + j},0,{s + 1},'n{s}','{BODY}')" for s in range(i, min(S, i + 500)) for j in range(M)))
    place = {}
    if a.engine == 'vitess':                          # which shard holds a key: ask the shards themselves
        w = [k for i in range(a.writers) for k in range(FRESH0 + i * 1_000_000, FRESH0 + i * 1_000_000 + 4000)]
        for i in range(0, len(w), 2000):
            cur.execute('insert into cg values ' + ','.join(f"({k},'f')" for k in w[i:i + 2000]))
        for n, s in enumerate(shards):
            cur.execute(f'use `ks:{s}`')
            for t, k in (('cg', 'gid'), ('cp', 'pid')):
                last = 0                               # Vitess returns at most 10,000 rows
                while cur.execute(f'select {k} from {t} where {k} > {last} order by {k} limit 5000'):
                    rows = cur.fetchall()
                    place.update({r[0]: (n, 0) for r in rows})
                    last = rows[-1][0]
        cur.execute('use ks')
        while cur.execute(f'delete from cg where gid >= {FRESH0} limit 10000'):
            pass
    c.close()
    return place


# ------------------------------------------------------------------ transactions as lists of rows
class Slot:
    """Row-level view of a template: rows are ('g', gid, name) and ('p', pid, gid, gname)."""

    def __init__(self, a, s):
        self.s, self.gid = s, s + 1
        self.pids = [PID0 + j * a.slots + s for j in range(a.m)]


def ins(rows, colo=False):
    out = []
    g = [r for r in rows if r[0] == 'g']
    p = [r for r in rows if r[0] == 'p']
    if g:
        out.append(('INSERT INTO cg (gid, name) VALUES ' + ', '.join(['(%s, %s)'] * len(g)), tuple(x for r in g for x in r[1:3])))
    if p:
        out.append((f"INSERT INTO {'cq' if colo else 'cp'} (pid, gid, gname, body) VALUES " + ', '.join(['(%s, %s, %s, %s)'] * len(p)),
                    tuple(x for r in p for x in (r[1], r[2], r[3], BODY))))
    return out


def keys(md):
    """The keys of the metadata of RAMP-Fast: an array on PostgreSQL, JSON text on MySQL."""
    return json.loads(md) if isinstance(md, str) else md or ()


class DB:
    def think(self):
        if self.a.think:
            time.sleep(self.a.think / 1e3)

    def node(self, k):
        return self.place[k][0]

    # -- the RAMP read
    def version(self, t, c, key, ts, st, must):
        """Version ts of a row: prepared, or meanwhile the last committed one.  RAMP-Fast knows from the
        metadata that it exists (must), RAMP-Small asks for it whenever the timestamps differ."""
        st['extra'] += 1
        cols = 'ts, del, name, md' if t == 'cg' else 'ts, del, gid, gname, md, body'
        while True:
            r = self.par.one(self.node(key), f'SELECT {cols} FROM {t}_v WHERE {c} = %s AND ts = %s', (key, ts))
            if r or not must:
                return r
            r = self.par.one(self.node(key), f'SELECT {cols} FROM {t}_l WHERE {c} = %s AND ts >= %s', (key, ts))
            if r:
                return r
            st['again'] += 1

    def read_ramp(self, pid, st):
        full = self.a.method == 'RF'
        p = self.par.one(self.node(pid), 'SELECT ts, del, gid, gname, md, body FROM cp_l WHERE pid = %s', (pid,))
        if p is None or p[1]:
            return None
        gid = p[2]
        self.think()
        g = self.par.one(self.node(gid), 'SELECT ts, del, name, md FROM cg_l WHERE gid = %s', (gid,))
        tp, tg = p[0], g[0] if g else 0
        if tp > tg and (not full or -gid in keys(p[4])):
            g = self.version('cg', 'gid', gid, tp, st, full) or g
        elif tg > tp and (not full or pid in keys(g[3])):
            p = self.version('cp', 'pid', pid, tg, st, full) or p
            if p[1]:
                return None
        return p[3], None if g is None or g[1] else g[2]


class CitusDB(DB):
    def __init__(self, a, place, names):
        self.a, self.place, self.names = a, place, names
        ports = list(B.DIRECT) if a.route == 'direct' else [B.CITUS_PORT] * len(B.DIRECT)
        self.par = Par([citus_dsn(p) for p in ports])
        self.late = None                               # connections of the deferred deletions
        self.ports = ports
        self.N = len(ports)
        self.n2 = 0
        if a.method == '2pcd':
            assert a.route == 'direct'
            self.par.run([(i, [('SET citus.override_table_visibility TO off', None)]) for i in range(self.N)])

    def by_shard(self, keys):
        """{node: {shard: [keys]}}: one statement per shard keeps a transaction on one connection."""
        out = {}
        for k in keys:
            n, j = self.place[k]
            out.setdefault(n, {}).setdefault(j, []).append(k)
        return out

    # -- statements per shard
    def upd(self, pids, gid, name):
        return {n: [('UPDATE cp SET gid = %s, gname = %s WHERE pid IN (' + ', '.join(['%s'] * len(ks)) + ')', (gid, name) + tuple(ks))
                    for ks in by.values()] for n, by in self.by_shard(pids).items()}

    def insp(self, pids, gid, name):
        return {n: [x for ks in by.values() for x in ins([('p', k, gid, name) for k in ks])] for n, by in self.by_shard(pids).items()}

    def delp(self, pids):
        return {n: [('DELETE FROM cp WHERE pid IN (' + ', '.join(['%s'] * len(ks)) + ')', tuple(ks)) for ks in by.values()]
                for n, by in self.by_shard(pids).items()}

    @staticmethod
    def merge(*maps):
        out = {}
        for m in maps:
            for n, b in m.items():
                out.setdefault(n, []).extend(b)
        return out

    def rounds(self, levels):
        """Leveled commits: execute everything in parallel, then commit level by level.  levels: list of
        {node: statements}.  A node with transactions in two levels gets the second one as a message
        after the commit of the first, which is the same number of rounds on this cluster."""
        seen, first, later = set(), [], []
        for li, lvl in enumerate(levels):
            for n, body in lvl.items():
                (later if n in seen else first).append((li, n, body))
                seen.add(n)
        self.par.run([(n, [('BEGIN', None)] + body) for _, n, body in first])
        for li in range(len(levels)):
            jobs = [(n, [('COMMIT', None)]) for l, n, _ in first if l == li]
            jobs += [(n, [('BEGIN', None)] + body + [('COMMIT', None)]) for l, n, body in later if l == li]
            self.par.run(jobs)

    def two_phase(self, maps, wid, gid, first=None):
        """2PC run by the client on the shard tables: prepare on all nodes, log the decision next to the
        group gid, then commit on all nodes.  The log row is deleted a second later.
        first: the node that is written before the others, so that updates of one slot queue up at its
        group instead of deadlocking across nodes, which no node would notice."""
        self.n2 += 1
        x = f'mn_{os.getpid()}_{self.n2}'
        jobs = []
        for n, body in maps.items():
            out = []
            for sql, args in body:
                t = 'cg' if ' cg ' in sql + ' ' else 'cp'
                key = self.key_of(sql, args)
                out.append((sql.replace(f' {t} ', f' {self.names[t][self.place[key][1]]} ', 1), args))
            if n == first and len(maps) > 1:
                self.par.run([(n, [('BEGIN', None)] + out[:1])])
                jobs.append((n, out[1:] + [(f"PREPARE TRANSACTION '{x}_{n}'", None)]))
            else:
                jobs.append((n, [('BEGIN', None)] + out + [(f"PREPARE TRANSACTION '{x}_{n}'", None)]))
        self.par.run(jobs)
        self.par.run([(self.node(gid), [('INSERT INTO ob VALUES (%s, %s)', (gid, x))])])
        self.par.run([(n, [(f"COMMIT PREPARED '{x}_{n}'", None)]) for n in maps])
        self.defer(pc() + 1, 'DELETE FROM ob WHERE gid = %s AND id = %s', (gid, x), self.node(gid))

    def locked(self, na, anchor, nn=None, new=None):
        """Lock the first project of a slot on node na and return its group; the message that commits the new
        group on node nn goes along.  A lock that is taken fails the attempt, and the next one follows after a
        random time of at most 0.5, 1, 2, 4 and then 8 ms (--lock nowait)."""
        wait = self.a.lock == 'wait'
        lock = [('BEGIN', None), ('SELECT gid FROM cp WHERE pid = %s FOR UPDATE' + ('' if wait else ' NOWAIT'), (anchor,))]
        jobs = [(na, lock)] if new is None else [(na, new + lock)] if nn == na else [(nn, new), (na, lock)]
        for k in range(10 ** 6):
            for i, body in jobs:
                self.par.send(i, body)
            errs = self.par.wait([i for i, _ in jobs])
            self.a.tries += 1
            if not errs:
                return self.par.cur[na].fetchone()[0]
            if wait or set(errs) != {na} or errs[na].pgcode != '55P03':
                raise next(iter(errs.values()))
            self.a.fails += 1
            self.par.run([(na, [('ROLLBACK', None)])])
            time.sleep(random.random() * min(8, 0.5 * 2 ** min(k, 4)) / 1e3)
            jobs = [(na, lock)]

    def note(self, key, what):
        """An outbox row on the shard of the row key, from which the relay completes the update after a crash."""
        self.n2 += 1
        x = f'ob_{os.getpid()}_{self.n2}'
        self.defer(pc() + 1 + self.a.delta / 1e3, 'DELETE FROM ob WHERE gid = %s AND id = %s', (key, x), self.node(key))
        return 'INSERT INTO ob VALUES (%s, %s, %s)', (key, x, json.dumps(what))

    @staticmethod
    def key_of(sql, args):
        return args[-1] if sql.startswith('UPDATE') else args[0]

    def defer(self, due, sql, args, node):
        self.queue.append((due, sql, args, node))

    queue = None
    busy = None
    answer = None
    flying = {}

    def background(self):
        """Run due work (deferred deletions, garbage collection) on connections of its own."""
        if self.queue is None:
            self.queue, self.busy, self.flying = [], set(), {}
        if self.late is None:
            self.late = Par([citus_dsn(p) for p in self.ports])
        for n in list(self.busy):
            if self.done(n):
                self.busy.discard(n)
                self.flying[n] = ()
        now = pc()
        for n in range(self.N):
            if n in self.busy:
                continue
            due = sorted([q for q in self.queue if q[3] == n and q[0] <= now][:8], key=lambda q: (q[1], q[2]))
            if due:
                self.queue = [q for q in self.queue if q not in due]
                self.late.send(n, [(q[1], q[2]) for q in due])
                self.busy.add(n)
                self.flying[n] = [q[2][0] for q in due if q[1].startswith(DELG)]

    def pending(self, gid):
        return any(q[2][0] == gid for q in self.queue or () if q[1].startswith(DELG)) or any(gid in g for g in self.flying.values())

    def done(self, n):
        try:
            return self.late.cs[n].poll() == self.late.ext.POLL_OK
        except self.late.err as e:                     # garbage collection lost a deadlock: later versions collect it
            if self.a.method not in ('RF', 'RS'):
                raise
            k = 'gc: ' + str(e).splitlines()[0][:60]
            self.a.errors[k] = self.a.errors.get(k, 0) + 1
            return True

    def settle(self):
        for n in list(self.busy):
            if self.done(n):
                self.busy.discard(n)
                self.flying[n] = ()

    # -- writers.  Return the time at which the client may go on.
    def create(self, sl, name, wid, newgid=None):
        m, a = self.a.method, self.a
        g = [('INSERT INTO cg (gid, name) VALUES (%s, %s)', (sl.gid, name))]
        if m in ('RF', 'RS'):
            return self.ramp([('g', sl.gid, name, False)] + [('p', p, sl.gid, name, False) for p in sl.pids], wid)
        if m == 'colo':
            return self.par.run([(self.node(sl.gid), [('BEGIN', None)] + g + ins([('p', p, sl.gid, name) for p in sl.pids], True) + [('COMMIT', None)])])
        ps = self.insp(sl.pids, sl.gid, name)
        if m == '2pc':
            return self.par.run([(self.node(sl.gid), [('BEGIN', None)] + g + [x for b in ps.values() for x in b] + [('COMMIT', None)])])
        if m == '2pcd':
            return self.two_phase(self.merge({self.node(sl.gid): g}, ps), wid, sl.gid)
        n = self.node(sl.gid)
        first = g + ps.pop(n, [])
        self.rounds([{n: first + [self.note(sl.gid, ['create', name] + sl.pids)]}, ps] if ps else [{n: first}])

    def delete(self, sl, wid):
        m, a = self.a.method, self.a
        g = [('DELETE FROM cg WHERE gid = %s', (sl.gid,))]
        n = self.node(sl.gid)
        if m in ('RF', 'RS'):
            return self.ramp([('g', sl.gid, None, True)] + [('p', p, None, None, True) for p in sl.pids], wid)
        if m == 'colo':
            return self.par.run([(n, [('BEGIN', None), ('DELETE FROM cq WHERE gid = %s', (sl.gid,))] + g + [('COMMIT', None)])])
        ps = self.delp(sl.pids)
        if m == '2pc':
            return self.par.run([(n, [('BEGIN', None)] + [x for b in ps.values() for x in b] + g + [('COMMIT', None)])])
        if m == '2pcd':
            return self.two_phase(self.merge(ps, {n: g}), wid, sl.gid)
        same = [] if a.delta else ps.pop(n, [])
        keys = {k: next(iter(by.values()))[0] for k, by in self.by_shard(sl.pids).items()}
        ps = {k: b + [self.note(keys[k], ['delete', sl.gid] + sl.pids)] for k, b in ps.items()}
        if not a.delta:
            return self.rounds(([ps] if ps else []) + [{n: same + g}])
        self.rounds([ps])
        self.defer(pc() + a.delta / 1e3, *g[0], n)      # the group goes --delta ms after its projects

    def rename(self, sl, name, wid, fresh):
        m, a = self.a.method, self.a
        if m in ('RF', 'RS'):
            return self.ramp([('g', sl.gid, name, False)] + [('p', p, sl.gid, name, False) for p in sl.pids], wid)
        ng = self.node(sl.gid)
        if m == 'colo':
            return self.par.run([(ng, [('BEGIN', None), ('UPDATE cg SET name = %s WHERE gid = %s', (name, sl.gid)),
                                       ('UPDATE cq SET gname = %s WHERE gid = %s', (name, sl.gid)), ('COMMIT', None)])])
        if m in ('2pc', '2pcd'):
            g = [('UPDATE cg SET name = %s WHERE gid = %s', (name, sl.gid))]
            ps = {n: [('UPDATE cp SET gname = %s WHERE pid IN (' + ', '.join(['%s'] * len(ks)) + ')', (name,) + tuple(ks))
                      for ks in by.values()] for n, by in self.by_shard(sl.pids).items()}
            if m == '2pc':
                return self.par.run([(ng, [('BEGIN', None)] + g + [x for b in ps.values() for x in b] + [('COMMIT', None)])])
            return self.two_phase(self.merge({ng: g}, ps), wid, sl.gid, ng)
        # re-keying: lock the first project of the slot and read which group it has now
        anchor = sl.pids[0]
        na = self.node(anchor)
        gid = fresh()
        if m == 'rekey2':
            old, = self.par.run([(na, [('BEGIN', None), ('SELECT gid FROM cp WHERE pid = %s FOR UPDATE', (anchor,))])], True)[na][0]
            body = [('INSERT INTO cg (gid, name) VALUES (%s, %s)', (gid, name))]
            body += [x for b in self.upd(sl.pids, gid, name).values() for x in b]
            return self.par.run([(na, body + [('DELETE FROM cg WHERE gid = %s', (old,)), ('COMMIT', None)])])
        ps = self.upd(sl.pids, gid, name)
        nn = self.node(gid)
        new = [('BEGIN', None), ('INSERT INTO cg (gid, name) VALUES (%s, %s)', (gid, name)), self.note(gid, ['rename', name] + sl.pids), ('COMMIT', None)]
        # round 1 commits the new group: its key is fresh, so nothing can fail later that would have to undo it
        # (without projects it is just an empty group)
        if a.pause == 'late':
            self.par.run([(nn, new)])
            self.answer = pc()
            time.sleep(a.delta / 1e3)
            old = self.locked(na, anchor)
        else:
            old = self.locked(na, anchor, nn, new)
        ps[na] = ps[na] + [self.note(anchor, ['drop', old])]                # the relay has to know which group goes last
        if a.pause == 'all':
            self.answer = pc()
            time.sleep(a.delta / 1e3)
        if set(ps) == {na}:
            self.par.run([(na, ps[na] + [('COMMIT', None)])])               # round 2: the projects
        else:
            self.par.run([(n, ([] if n == na else [('BEGIN', None)]) + b) for n, b in ps.items()])
            self.par.run([(n, [('COMMIT', None)]) for n in ps])
        self.defer(pc() + a.delta / 1e3, 'DELETE FROM cg WHERE gid = %s', (old,), self.node(old))

    # -- RAMP.  R_l holds the last committed version of every row, so that a read without a race costs one
    #    lookup; R_v holds the versions that a write transaction has prepared, for readers that meet a race
    def ramp(self, rows, wid):
        ts = (time.time_ns() // 1000) << 8 | (wid & 255)
        md = [(-r[1] if r[0] == 'g' else r[1]) for r in rows] if self.a.method == 'RF' else None
        by = {}
        for r in rows:
            n, j = self.place[r[1]]
            by.setdefault(n, {}).setdefault((r[0], j), []).append(r)
        prep, comm = [], []
        for n, gs in by.items():
            pb, cb = [], []
            for (k, _), rs in gs.items():
                if k == 'g':
                    t, key, cols = 'cg', 'gid', ('gid', 'ts', 'del', 'name', 'md')
                    vals = tuple(x for r in rs for x in (r[1], ts, r[3], r[2], md))
                else:
                    t, key, cols = 'cp', 'pid', ('pid', 'ts', 'del', 'gid', 'gname', 'body', 'md')
                    vals = tuple(x for r in rs for x in (r[1], ts, r[4], r[2], r[3], None if r[4] else BODY, md))
                v = f"({', '.join(cols)}) VALUES " + ', '.join(['(' + ', '.join(['%s'] * len(cols)) + ')'] * len(rs))
                pb.append((f'INSERT INTO {t}_v {v}', vals))
                cb.append((f'INSERT INTO {t}_l {v} ON CONFLICT ({key}) DO UPDATE SET ' + ', '.join(f'{c} = excluded.{c}' for c in cols[1:]) +
                           f' WHERE {t}_l.ts < excluded.ts', vals))
            for b, out in ((pb, prep), (cb, comm)):
                out.append((n, b if len(b) == 1 else [('BEGIN', None)] + b + [('COMMIT', None)]))
        self.par.run(prep)
        self.par.run(comm)
        due = pc() + self.a.gc / 1e3                    # drop the prepared versions and the tombstones after a grace period
        for r in rows:
            t, c = ('cg', 'gid') if r[0] == 'g' else ('cp', 'pid')
            n = self.place[r[1]][0]
            self.defer(due, f'DELETE FROM {t}_v WHERE {c} = %s AND ts <= %s', (r[1], ts), n)
            if r[-1]:
                self.defer(due, f'DELETE FROM {t}_l WHERE {c} = %s AND del AND ts <= %s', (r[1], ts), n)

    def report(self, st):
        """Join all projects with their groups in one statement on the coordinator."""
        if not hasattr(self, 'co'):
            self.co = Par([citus_dsn(B.CITUS_PORT, '-c citus.enable_repartition_joins=on')])
        n, bad = self.co.one(0, 'SELECT count(*), count(*) FILTER (WHERE p.gname <> g.name) FROM cp p JOIN cg g ON g.gid = p.gid', None)
        st['missing'] = st.get('missing', 0) + self.a.slots * self.a.m - n
        st['wrong'] = st.get('wrong', 0) + bad
        return (0, None) if n != self.a.slots * self.a.m else (0, 1) if bad else (0, 0)

    def read(self, pid, st):
        if self.a.read == 'report':
            return self.report(st)
        if self.a.method in ('RF', 'RS'):
            return self.read_ramp(pid, st)
        if self.a.method == 'colo':
            gid = (pid - PID0) % self.a.slots + 1
            r = self.par.one(self.node(gid), 'SELECT p.gname, g.name, p.body FROM cq p LEFT JOIN cg g ON g.gid = p.gid '
                             'WHERE p.gid = %s AND p.pid = %s', (gid, pid))
            return r and (r[0], r[1])
        p = self.par.one(self.node(pid), 'SELECT gid, gname, body FROM cp WHERE pid = %s', (pid,))
        if p is None:
            return None
        self.think()
        g = self.par.one(self.node(p[0]), 'SELECT name FROM cg WHERE gid = %s', (p[0],))
        return p[1], g and g[0]


class MyDB(DB):
    """TiDB (one connection) and Vitess (one connection per shard for leveled commits)."""

    def __init__(self, a, place, names):
        self.a, self.place = a, place
        if a.engine == 'tidb':
            self.par = MyPar(B.TIDB, 1, [f"set tidb_txn_mode = '{'optimistic' if a.method == 'opt' else 'pessimistic'}'"])
        else:
            mode = 'twopc' if a.method == '2pc' else 'multi'
            self.par = MyPar(B.VT, 2, [f"set transaction_mode = '{mode}'"])
        self.late, self.queue, self.busy, self.n2, self.answer = None, [], [], 0, None

    def retry(self, jobs):
        while True:
            try:
                return self.par.run(jobs)
            except self.par.err as e:
                self.par.run([(i, [('rollback', None)]) for i, _ in jobs])
                self.a.errors[str(e)[:80]] = self.a.errors.get(str(e)[:80], 0) + 1

    def tx(self, body):
        return self.retry([(0, [('begin', None)] + body + [('commit', None)])])

    def background(self):
        if self.a.method not in ('lev', 'RF', 'RS'):
            return
        if self.late is None:
            self.late = MyPar(B.VT, 1)
        if self.busy:
            if not select.select([self.late.cs[0]._sock], [], [], 0)[0]:
                return
            try:
                self.late.recv(0)
            except self.late.err as e:                 # garbage collection lost a deadlock: run it again
                if self.a.method == 'lev':
                    raise
                k = 'gc: ' + str(e)[:60]
                self.a.errors[k] = self.a.errors.get(k, 0) + 1
                self.queue += self.busy
            self.busy = []
        now = pc()
        due = [q for q in self.queue if q[0] <= now][:8]
        if due:
            self.queue = [q for q in self.queue if q not in due]
            self.late.send(0, [(q[1], q[2]) for q in due])
            self.busy = due

    def pending(self, gid):
        return any(q[2][0] == gid for q in self.queue + (self.busy or []) if q[1].upper().startswith(DELG.upper()))

    def settle(self):
        self.background()

    def note(self, key, what):
        self.n2 += 1
        x = f'ob_{os.getpid()}_{self.n2}'
        self.queue.append((pc() + 1 + self.a.delta / 1e3, 'delete from ob where gid = %s and id = %s', (key, x)))
        return 'insert into ob values (%s, %s, %s)', (key, x, json.dumps(what))

    def split(self, pids):
        out = {}
        for p in pids:
            out.setdefault(self.place[p][0], []).append(p)
        return out

    def rounds(self, levels):
        levels = [l for l in levels if l]
        conn, jobs, fin = 0, [], []
        seen = {}
        for lvl in levels:
            f = []
            for n, body in lvl.items():
                if n in seen:
                    f.append((n, [('begin', None)] + body + [('commit', None)]))
                else:
                    seen[n] = 1
                    jobs.append((n, [('begin', None)] + body))
                    f.append((n, [('commit', None)]))
            fin.append(f)
        self.retry(jobs)
        for f in fin:
            self.par.run(f)

    def each(self, jobs):
        """Single-shard transactions in parallel; one that loses a deadlock runs again."""
        for _ in range(100):
            for i, body in jobs:
                self.par.send(i, body)
            again = []
            for i, body in jobs:
                try:
                    self.par.recv(i)
                except self.par.err as e:
                    self.a.errors[str(e)[:80]] = self.a.errors.get(str(e)[:80], 0) + 1
                    again.append((i, body))
            for i, _ in again:
                self.par.run([(i, [('rollback', None)])])
            jobs = again
            if not jobs:
                return
        raise RuntimeError('a single-shard transaction keeps failing')

    def ramp(self, rows, wid):
        """As CitusDB.ramp, in the SQL of MySQL; every shard is one node."""
        ts = (time.time_ns() // 1000) << 8 | (wid & 255)
        md = json.dumps([(-r[1] if r[0] == 'g' else r[1]) for r in rows]) if self.a.method == 'RF' else None
        by = {}
        for r in rows:
            by.setdefault(self.node(r[1]), {}).setdefault(r[0], []).append(r)
        prep, comm = [], []
        for n, gs in by.items():
            pb, cb = [], []
            for k, rs in gs.items():
                if k == 'g':
                    t, cols = 'cg', ('gid', 'ts', 'del', 'name', 'md')
                    vals = tuple(x for r in rs for x in (r[1], ts, int(r[3]), r[2], md))
                else:
                    t, cols = 'cp', ('pid', 'ts', 'del', 'gid', 'gname', 'body', 'md')
                    vals = tuple(x for r in rs for x in (r[1], ts, int(r[4]), r[2], r[3], None if r[4] else BODY, md))
                v = f"({', '.join(cols)}) values " + ', '.join(['(' + ', '.join(['%s'] * len(cols)) + ')'] * len(rs))
                pb.append((f'insert into {t}_v {v}', vals))
                cb.append((f'insert into {t}_l {v} on duplicate key update ' +
                           ', '.join(f'{c} = if(values(ts) > ts, values({c}), {c})' for c in cols[2:]) + ', ts = greatest(ts, values(ts))', vals))
            for b, out in ((pb, prep), (cb, comm)):
                out.append((n, b if len(b) == 1 else [('begin', None)] + b + [('commit', None)]))
        self.each(prep)
        self.each(comm)
        due = pc() + self.a.gc / 1e3
        for r in rows:
            t, c = ('cg', 'gid') if r[0] == 'g' else ('cp', 'pid')
            self.queue.append((due, f'delete from {t}_v where {c} = %s and ts = %s', (r[1], ts)))
            if r[-1]:
                self.queue.append((due, f'delete from {t}_l where {c} = %s and del = 1 and ts <= %s', (r[1], ts)))

    def create(self, sl, name, wid, newgid=None):
        if self.a.method in ('RF', 'RS'):
            return self.ramp([('g', sl.gid, name, False)] + [('p', p, sl.gid, name, False) for p in sl.pids], wid)
        g = [('insert into cg (gid, name) values (%s, %s)', (sl.gid, name))]
        if self.a.method != 'lev':
            return self.tx(g + ins([('p', p, sl.gid, name) for p in sl.pids]))
        ps = {n: ins([('p', p, sl.gid, name) for p in ks]) for n, ks in self.split(sl.pids).items()}
        n = self.place[sl.gid][0]
        first = g + ps.pop(n, [])
        self.rounds([{n: first + [self.note(sl.gid, ['create', name] + sl.pids)]}, ps] if ps else [{n: first}])

    def delete(self, sl, wid):
        if self.a.method in ('RF', 'RS'):
            return self.ramp([('g', sl.gid, None, True)] + [('p', p, None, None, True) for p in sl.pids], wid)
        g = [('delete from cg where gid = %s', (sl.gid,))]
        d = lambda ks: [('delete from cp where pid in (' + ', '.join(['%s'] * len(ks)) + ')', tuple(ks))]  # noqa: E731
        if self.a.method != 'lev':
            return self.tx(d(sl.pids) + g)
        self.rounds([{n: d(ks) + [self.note(ks[0], ['delete', sl.gid] + sl.pids)] for n, ks in self.split(sl.pids).items()}])
        self.queue.append((pc() + self.a.delta / 1e3, *g[0]))

    def locked(self, na, anchor, nn, new):
        """As CitusDB.locked."""
        wait = self.a.lock == 'wait'
        lock = [('begin', None), ('select gid from cp where pid = %s for update' + ('' if wait else ' nowait'), (anchor,))]
        jobs = [(na, new + lock)] if nn == na else [(nn, new), (na, lock)]
        for k in range(10 ** 6):
            for i, body in jobs:
                self.par.send(i, body)
            errs, out = {}, {}
            for i, _ in jobs:
                try:
                    out[i] = self.par.recv(i)
                except self.par.err as e:
                    errs[i] = e
            self.a.tries += 1
            if not errs:
                return out[na][0][0]
            if wait or set(errs) != {na} or 'NOWAIT' not in str(errs[na]).upper():
                raise next(iter(errs.values()))
            self.a.fails += 1
            self.par.run([(na, [('rollback', None)])])
            time.sleep(random.random() * min(8, 0.5 * 2 ** min(k, 4)) / 1e3)
            jobs = [(na, lock)]

    def rename(self, sl, name, wid, fresh):
        if self.a.method in ('RF', 'RS'):
            return self.ramp([('g', sl.gid, name, False)] + [('p', p, sl.gid, name, False) for p in sl.pids], wid)
        if self.a.method != 'lev':
            return self.tx([('update cg set name = %s where gid = %s', (name, sl.gid)),
                            ('update cp set gname = %s where pid in (' + ', '.join(['%s'] * len(sl.pids)) + ')', (name,) + tuple(sl.pids))])
        anchor = sl.pids[0]
        na = self.place[anchor][0]
        gid = fresh()
        nn = self.place[gid][0]
        new = [('begin', None), ('insert into cg (gid, name) values (%s, %s)', (gid, name)), self.note(gid, ['rename', name] + sl.pids), ('commit', None)]
        old = self.locked(na, anchor, nn, new)
        ps = {n: [('update cp set gid = %s, gname = %s where pid in (' + ', '.join(['%s'] * len(ks)) + ')', (gid, name) + tuple(ks))]
              for n, ks in self.split(sl.pids).items()}
        ps[na] = ps[na] + [self.note(anchor, ['drop', old])]
        if set(ps) == {na}:
            self.par.run([(na, ps[na] + [('commit', None)])])
        else:
            self.par.run([(n, ([] if n == na else [('begin', None)]) + b) for n, b in ps.items()])
            self.par.run([(n, [('commit', None)]) for n in ps])
        self.queue.append((pc() + self.a.delta / 1e3, 'delete from cg where gid = %s', (old,)))

    def read(self, pid, st):
        if self.a.method in ('RF', 'RS'):
            return self.read_ramp(pid, st)
        snap = self.a.engine == 'tidb' and self.a.reader == 'snap'
        q = [('select gid, gname, body from cp where pid = %s', (pid,))]
        r = self.par.run([(0, ([('begin', None)] if snap else []) + q)])[0]
        if not r:
            if snap:
                self.par.run([(0, [('commit', None)])])
            return None
        gid, gname = r[0][0], r[0][1]
        self.think()
        g = self.par.run([(0, [('select name from cg where gid = %s', (gid,))] + ([('commit', None)] if snap else []))])[0]
        return gname, g[0][0] if g else None


# ------------------------------------------------------------------ processes
class Zipf:
    def __init__(self, n, theta, seed):
        self.r, w = random.Random(seed), [1 / (i + 1) ** theta for i in range(n)]
        t, self.c = 0.0, []
        for x in w:
            t += x
            self.c.append(t)
        self.perm = list(range(n))
        random.Random(7).shuffle(self.perm)            # the hot slots are the same for everybody

    def next(self):
        return self.perm[min(len(self.perm) - 1, bisect.bisect_left(self.c, self.r.random() * self.c[-1]))]


def arrivals(rate, r):
    """Waiting function of one client: returns the arrival time of its next request."""
    t = [None]

    def nxt(bg=None):
        now = pc()
        if not rate:
            return now
        t[0] = (t[0] if t[0] is not None else now) + r.expovariate(rate)
        while True:
            d = t[0] - pc()
            if d <= 0:
                return t[0]
            if bg:
                bg()
            time.sleep(min(d, 0.0005) if bg else d)
    return nxt


def writer(a, wid, place, names, bar, times, out):
    r = random.Random(a.seed * 1000 + wid)
    random.seed(a.seed * 1000 + wid)
    a.errors, a.tries, a.fails = {}, 0, 0
    db = (CitusDB if a.engine == 'citus' else MyDB)(a, place, names)
    db.background()
    z = Zipf(a.slots, a.theta, a.seed * 1000 + wid)
    slots = [Slot(a, s) for s in range(a.slots)]
    on = {s: True for s in range(a.slots) if s % a.writers == wid}
    n = [0]

    def fresh():
        n[0] += 1
        if n[0] > (4000 if a.engine == 'vitess' else POOL):
            raise RuntimeError('fresh keys used up')
        return FRESH0 + wid * 1_000_000 + n[0] - 1
    wait = arrivals(a.wrate / a.writers, r)
    lat, svc, comp, ops = [], [], [], 0
    bar.wait()
    t0, t1 = times[0], times[1]
    i = 0
    while True:
        arr = wait(db.background)
        if arr >= t1 or pc() >= t1 + 2:
            break
        i += 1
        s = z.next()
        if a.template == 'toggle':                     # a slot of this writer with the same rank
            s = s - s % a.writers + wid
            if s >= a.slots:
                s = wid
            if not on[s] and a.delta and db.pending(slots[s].gid):
                db.settle()                            # the group of this slot is still to be deleted
                if db.pending(slots[s].gid):
                    s = next(x for x in on if on[x])   # take a slot that exists instead
        ts = pc()
        db.answer = None
        name = f'w{wid}_{i}'
        if a.template == 'rename':
            db.rename(slots[s], name, wid, fresh)
        elif on[s]:
            db.delete(slots[s], wid)
            on[s] = False
        else:
            db.create(slots[s], name, wid)
            on[s] = True
        te = pc()
        if arr >= t0:
            lat.append((db.answer or te) - arr)
            svc.append((db.answer or te) - ts)
            comp.append(te - arr)
            ops += 1
        if not a.wrate:
            db.background()
    out.put(('w', lat, svc, ops, a.errors, comp, (a.tries, a.fails)))


def reader(a, rid, place, names, bar, times, out):
    r = random.Random(a.seed * 1000 + 500 + rid)
    a.errors = {}
    db = (CitusDB if a.engine == 'citus' else MyDB)(a, place, names)
    z = Zipf(a.slots, a.theta, a.seed * 1000 + 500 + rid)
    st = {'extra': 0, 'again': 0, 'orphan': 0, 'stale': 0, 'absent': 0}
    wait = arrivals(a.rrate / a.readers, r)
    lat, svc = [], []
    bar.wait()
    t0, t1 = times[0], times[1]
    while True:
        arr = wait()
        if arr >= t1 or pc() >= t1 + 2:
            break
        s = z.next()
        if a.template == 'toggle':
            w = r.randrange(a.writers)
            s = s - s % a.writers + w
            if s >= a.slots:
                s = w
        pid = PID0 + r.randrange(a.m) * a.slots + s
        ts = pc()
        got = db.read(pid, st)
        te = pc()
        if arr >= t0:
            lat.append(te - arr)
            svc.append(te - ts)
            if got is None:
                st['absent'] += 1
            elif got[1] is None:
                st['orphan'] += 1
            elif got[0] != got[1]:
                st['stale'] += 1
    out.put(('r', lat, svc, st, a.errors))


def q(v, p):
    return 1e3 * v[min(len(v) - 1, int(p * len(v)))] if v else None


def main():
    p = argparse.ArgumentParser()
    for x in ('engine', 'method', 'template'):
        p.add_argument(x)
    p.add_argument('--route', default='coord'), p.add_argument('--reader', default='snap')
    for n, d in (('delta', 0), ('theta', 0.99), ('wrate', 200), ('rrate', 4000), ('warm', 2), ('dur', 10), ('gc', 1000), ('think', 0)):
        p.add_argument('--' + n, type=float, default=d)
    for n, d in (('slots', 2000), ('m', 3), ('writers', 16), ('readers', 32), ('seed', 1)):
        p.add_argument('--' + n, type=int, default=d)
    p.add_argument('--tag', default=''), p.add_argument('--pause', default='last'), p.add_argument('--lock', default='nowait'), p.add_argument('--read', default='nav')
    a = p.parse_args()
    assert a.pause == 'last' or (a.engine, a.method, a.template) == ('citus', 'lev', 'rename')
    assert a.read == 'nav' or (a.engine, a.template) == ('citus', 'rename') and a.method in ('lev', '2pc', '2pcd')
    names = None
    if a.engine == 'citus':
        place, names = citus_setup(a)
    else:
        place = mysql_setup(a, B.TIDB if a.engine == 'tidb' else B.VT, B.SHARDS)
    ctx = mp.get_context('fork')
    bar, out = ctx.Barrier(a.writers + a.readers + 1), ctx.Queue()
    times = ctx.Array('d', 2)
    ps = [ctx.Process(target=writer, args=(a, w, place, names, bar, times, out)) for w in range(a.writers)]
    ps += [ctx.Process(target=reader, args=(a, w, place, names, bar, times, out)) for w in range(a.readers)]
    for x in ps:
        x.start()
    load0 = os.getloadavg()[0]
    times[0] = pc() + 1.0 + a.warm
    while bar.n_waiting < a.writers + a.readers:
        if any(x.exitcode for x in ps):
            raise SystemExit('a client failed')
        time.sleep(0.05)
    times[0], times[1] = pc() + a.warm, pc() + a.warm + a.dur
    cpu0 = open('/proc/stat').readline().split()[1:8]
    bar.wait()
    W, R = [], []
    for _ in ps:
        while True:
            try:
                m = out.get(timeout=1)
                break
            except Exception:  # noqa
                if any(x.exitcode for x in ps):
                    for x in ps:
                        x.kill()
                    raise SystemExit('a client failed')
        (W if m[0] == 'w' else R).append(m)
    cpu1 = open('/proc/stat').readline().split()[1:8]
    for x in ps:
        x.join()
    d = [int(y) - int(x) for x, y in zip(cpu0, cpu1)]
    wl, rl = sorted(x for m in W for x in m[1]), sorted(x for m in R for x in m[1])
    ws, rs, wc = sorted(x for m in W for x in m[2]), sorted(x for m in R for x in m[2]), sorted(x for m in W for x in m[5])
    st = {k: sum(m[3].get(k, 0) for m in R) for k in {x for m in R for x in m[3]}} if R else {}
    st.update(tries=sum(m[6][0] for m in W), fails=sum(m[6][1] for m in W))
    errors = {}
    for m in W + R:
        for k, v in m[4].items():
            errors[k] = errors.get(k, 0) + v
    size = None
    if a.engine == 'citus':
        cur = connect().cursor()
        cur.execute("SELECT sum(citus_total_relation_size(t::regclass)) FROM unnest(%s) t", (list(KEYS),))
        size = int(cur.fetchone()[0])
    res = {k: v for k, v in vars(a).items() if k != 'errors'}
    res.update(start=time.strftime('%Y-%m-%dT%H:%M:%S'), load=load0, cpu_busy=round(1 - d[3] / max(1, sum(d)), 3),
               w_ops=len(wl), w_tput=len(wl) / a.dur, w_p50=q(wl, .5), w_p95=q(wl, .95), w_p99=q(wl, .99), w_p999=q(wl, .999), w_svc50=q(ws, .5), w_svc99=q(ws, .99),
               d_p50=q(wc, .5), d_p99=q(wc, .99),
               r_ops=len(rl), r_tput=len(rl) / a.dur, r_p50=q(rl, .5), r_p95=q(rl, .95), r_p99=q(rl, .99), r_p999=q(rl, .999), r_svc50=q(rs, .5), r_svc99=q(rs, .99),
               r_svc999=q(rs, .999), r_max=1e3 * rs[-1] if rs else None, bytes=size, errors=errors, **st)
    print(json.dumps(res), flush=True)


if __name__ == '__main__':
    main()
