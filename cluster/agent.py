"""Helper on every machine of the cluster: clock readings, crashes and restarts of the PostgreSQL servers
of this cluster, pollers that record when a commit becomes visible, and background load.

It listens on 127.0.0.1:56490 and is reached through the ssh tunnels.  A request is one JSON line with
the token of the file ~/tstar/run/agent.token (mode 600); the answer is one JSON line.

  clock                     real, monotonic and raw clock in ns
  crash  port               kill -9 all processes of the server on this port at once
  start  port               start the server on this port; returns the seconds until it accepts connections
  poll   port sql n secs    run the prepared statement sql back to back until secs have passed and record
                            the first time at which each new value appears; returns [[value, real time in ns], ...]
  load   secs clients       pgbench load in the background (cluster/load.sh)
  sql    port sql           one statement (checkpoint and so on)
  run    script args secs   one of the scripts node.sh, tidb.sh, vt.sh, replica.sh of this directory

Only servers whose data directory is ~/tstar/data/PORT are touched.
usage: python -I agent.py
"""
import json, os, re, signal, socketserver, subprocess, threading, time

T = os.path.expanduser('~/tstar')
TOKEN = open(f'{T}/run/agent.token').read().strip()
PORTS = {'56400', '56401', '56402', '56411', '56412'}


def dsn(port, db=None):
    return f"host=127.0.0.1 port={port} user={os.environ['PGUSER']} dbname={db or os.environ['PGDATABASE']} sslmode=disable"


def children(pid):
    """All descendants of a process."""
    kids = {}
    for p in os.listdir('/proc'):
        if p.isdigit():
            try:
                f = open(f'/proc/{p}/stat').read()
                kids.setdefault(int(f.rsplit(')', 1)[1].split()[1]), []).append(int(p))
            except OSError:
                pass
    out, todo = [], [pid]
    while todo:
        x = todo.pop()
        out.append(x)
        todo += kids.get(x, [])
    return out


def postmaster(port):
    """Pid of the server on the port, checked against its data directory."""
    d = f'{T}/data/{port}'
    pid = int(open(f'{d}/postmaster.pid').readline())
    if os.stat(f'/proc/{pid}').st_uid != os.getuid() or os.path.realpath(f'/proc/{pid}/cwd') != os.path.realpath(d):
        raise RuntimeError(f'{pid} is not the server of {d}')
    return pid


def crash(port):
    pid = postmaster(port)
    t = time.time_ns()
    os.kill(pid, signal.SIGSTOP)                   # no new children while the list is made
    for p in children(pid):
        try:
            os.kill(p, signal.SIGKILL)
        except OSError:
            pass
    return {'t': t, 'pid': pid}


def start(port):
    d, t = f'{T}/data/{port}', time.time()
    r = subprocess.run(['pg_ctl', '-D', d, '-l', f'{T}/log/{port}.log', '-w', '-t', '120', 'start'], stdout=subprocess.DEVNULL)
    return {'rc': r.returncode, 'secs': time.time() - t, 't': time.time_ns()}


def poll(port, sql, n, secs):
    import psycopg2
    c = psycopg2.connect(dsn(port))
    c.autocommit = True
    cur = c.cursor()
    cur.execute(f'PREPARE p AS {sql}')
    last, out, t1, k = [None] * n, [], time.monotonic() + secs, 0
    while time.monotonic() < t1:
        cur.execute('EXECUTE p')
        t = time.time_ns()
        k += 1
        for i, (v,) in enumerate(cur.fetchall()):
            if v != last[i]:
                last[i] = v
                out.append([v, t])
    c.close()
    return {'seen': out, 'polls': k}


def run_script(name, args, secs):
    if name not in ('node.sh', 'tidb.sh', 'vt.sh', 'replica.sh') or not all(re.fullmatch(r'[A-Za-z0-9_.-]{1,40}', x) for x in args):
        raise ValueError('script or arguments')
    r = subprocess.run(['bash', f'{T}/{name}', *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=secs)
    return {'rc': r.returncode, 'out': r.stdout.decode(errors='replace')[-3000:]}


def run_sql(port, sql, db=None):
    import psycopg2
    c = psycopg2.connect(dsn(port, db))
    c.autocommit = True
    cur = c.cursor()
    cur.execute(sql)
    r = cur.fetchall() if cur.description else None
    c.close()
    return {'rows': r, 't': time.time_ns()}


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.setsockopt(6, 1, 1)
        ok = False
        for line in self.rfile:
            t = time.time_ns(), time.monotonic_ns(), time.clock_gettime_ns(time.CLOCK_MONOTONIC_RAW)
            q = json.loads(line)
            if not ok:
                if q.get('token') != TOKEN:
                    return
                ok = True
            try:
                c = q['cmd']
                if c == 'clock':
                    r = {'c': t}
                elif c == 'stat':                  # CPU time (user, nice, system, idle, iowait, irq, softirq) and disk
                    r = {'cpu': [int(x) for x in open('/proc/stat').readline().split()[1:8]],
                         'disk': [x.split()[2:14] for x in open('/proc/diskstats') if x.split()[2] == 'nvme0n1']}
                elif c in ('crash', 'start', 'poll', 'sql') and str(q['port']) not in PORTS:
                    r = {'error': 'port'}
                elif c == 'crash':
                    r = crash(q['port'])
                elif c == 'start':
                    r = start(q['port'])
                elif c == 'poll':
                    r = poll(q['port'], q['sql'], q['n'], q['secs'])
                elif c == 'sql':
                    r = run_sql(q['port'], q['sql'], q.get('db'))
                elif c == 'run':
                    r = run_script(q['script'], q['args'], q.get('secs', 120))
                elif c == 'load':
                    subprocess.run(['bash', f'{T}/load.sh', 'bg', str(q['secs']), str(q['clients'])] + ([str(q['rate'])] if q.get('rate') else []),
                                   stdout=subprocess.DEVNULL)
                    r = {'t': time.time_ns()}
                elif c == 'unload':
                    subprocess.run(['bash', f'{T}/load.sh', 'stop'], stdout=subprocess.DEVNULL)
                    r = {'t': time.time_ns()}
                else:
                    r = {'error': 'command'}
            except Exception as e:  # noqa
                r = {'error': f'{type(e).__name__}: {e}'[:200]}
            self.wfile.write((json.dumps(r) + '\n').encode())
            self.wfile.flush()


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address, daemon_threads = True, True


if __name__ == '__main__':
    s = Server(('127.0.0.1', 56490), Handler)
    threading.current_thread().name = 'agent'
    s.serve_forever()
