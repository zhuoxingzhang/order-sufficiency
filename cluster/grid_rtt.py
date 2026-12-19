"""Cost of one update of eight entities against the round trip between the machines (Citus, one client).

Relays (x7_proxy.py) on this machine delay every message between it and the two workers, those of the
coordinator and those of clients that enter at the workers, by half of the added round trip in each
direction.  The client runs next to the coordinator, so its messages to the coordinator are not delayed.
Every cell appends one JSON line, with the field rtt_added_ms, to res/rtt.jsonl; cells that are there are skipped.

usage: python -I grid_rtt.py REPS [RTT,RTT,...]      added round trips in ms, default 0,1,2,5,10,20,50
"""
import json, os, random, signal, subprocess, sys, time
import psycopg2

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from agentlib import steady  # noqa: E402
OUT = 'res/rtt.jsonl'
CELLS = [('coordinator', m) for m in ('h', 'hA', 'Los')] + [('direct', m) for m in ('Los', 'Ls', 'Es', 'RF', 'RS', 'Pd')]
NATIVE, RELAYED = {1: 56401, 2: 56402}, {1: 59401, 2: 59402}
AUTH = f"host=127.0.0.1 user={os.environ['PGUSER']} dbname={os.environ['PGDATABASE']} sslmode=disable"


def nodes(ports):
    """Let the coordinator reach worker i at ports[i]."""
    c = psycopg2.connect(f'{AUTH} port=56400')
    c.autocommit = True
    cur = c.cursor()
    cur.execute("SELECT nodeid, nodename, nodeport FROM pg_dist_node WHERE groupid > 0 ORDER BY nodeport % 1000")
    for (i, host, port), want in zip(cur.fetchall(), (ports[1], ports[2])):
        if port != want:
            cur.execute('SELECT citus_update_node(%s, %s, %s)', (i, host, want))
    # citus_update_node leaves the metadata of the workers out of sync until the maintenance daemon resyncs it,
    # and until then every statement that needs the metadata fails; wait for it, and push it after half a minute
    for t in range(240):
        cur.execute("SELECT count(*) FROM pg_dist_node WHERE groupid > 0 AND hasmetadata AND NOT metadatasynced")
        if not cur.fetchone()[0]:
            break
        if t == 60:
            try:
                cur.execute('SELECT start_metadata_sync_to_all_nodes()')
            except psycopg2.Error as e:
                print(time.strftime('%T'), 'metadata sync:', str(e).strip()[:200], flush=True)
        time.sleep(0.5)
    cur.execute("SELECT nodename, nodeport, isactive, metadatasynced FROM pg_dist_node WHERE groupid > 0 ORDER BY nodeport")
    print(time.strftime('%T'), 'workers', cur.fetchall(), flush=True)
    c.close()


def relayed():
    """Do both workers still go through the relays?  sys.sh normal, which every `use citus` runs, resets them."""
    c = psycopg2.connect(f'{AUTH} port=56400')
    cur = c.cursor()
    cur.execute("SELECT nodeport FROM pg_dist_node WHERE groupid > 0 ORDER BY nodeport % 1000")
    ports = [x[0] for x in cur.fetchall()]
    c.close()
    return ports == [RELAYED[1], RELAYED[2]]


def ping(port, n=50):
    c = psycopg2.connect(f'{AUTH} port={port}')
    c.autocommit = True
    cur, xs = c.cursor(), []
    for _ in range(n):
        t = time.perf_counter()
        cur.execute('SELECT 1')
        xs.append(time.perf_counter() - t)
    c.close()
    return round(1e3 * sorted(xs)[n // 2], 3)


def load():
    try:
        return [json.loads(x) for x in open(OUT)]
    except OSError:
        return []


def main():
    reps = int(sys.argv[1])
    rtts = [float(x) for x in (sys.argv[2] if len(sys.argv) > 2 else '0,1,2,5,10,20,50').split(',')]
    for rep in range(1, reps + 1):
        order = rtts[:]
        random.Random(rep).shuffle(order)
        for rtt in order:
            relay, env = None, dict(os.environ, X7_AGENTS='1')
            try:
                if rtt:
                    relay = subprocess.Popen([sys.executable, '-I', f'{HERE}/x7_proxy.py', str(rtt / 2), '59401:56401', '59402:56402',
                                              '59411:57401', '59412:57402'], stdout=subprocess.DEVNULL)
                    time.sleep(1)
                    nodes(RELAYED)
                    env['X7_DIRECT'] = '59411,59412'
                p1 = ping(59411 if rtt else 57401), ping(59412 if rtt else 57402)
                print(time.strftime('%T'), 'added', rtt, 'ms, round trips to the workers', p1, flush=True)
                for wls in (('ins', 'rep'), ('del',)):
                    todo = [(wl, r, m) for wl in wls for r, m in CELLS]
                    random.Random(f'{rep}{rtt}{wls}').shuffle(todo)
                    for wl, r, m in todo:
                        done = [x for x in load() if (x['rtt_added_ms'], x['method'], x['route']) == (rtt, m, r)]
                        if any(x['wl'] == wl and x['rep'] == rep for x in done):
                            continue
                        if rtt and not relayed():
                            print(time.strftime('%T'), 'workers were reset, relaying again', flush=True)
                            nodes(RELAYED)
                        warm, dur, prepop = 2, 8 if rtt <= 5 else 12 if rtt <= 20 else 20, 0
                        if wl == 'del':
                            t = max([x['tput'] for x in done if x['wl'] == 'ins'] or [1000])
                            prepop = max(40, int(1.7 * t * (warm + dur)) + 20)
                        p = steady([sys.executable, '-I', f'{HERE}/x7bench.py', 'citus', wl, m, '8', '1', str(rep), str(rep), str(warm), str(dur),
                                            str(prepop)], env=dict(env, X7_ROUTE=r), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600)
                        lines = [x for x in p.stdout.decode().splitlines() if x.startswith('{')]
                        if p.returncode or not lines:
                            print(time.strftime('%T'), 'FAILED', rtt, wl, r, m, rep, p.stderr.decode()[-300:].replace('\n', ' | '), flush=True)
                            continue
                        if rtt and not relayed():
                            print(time.strftime('%T'), 'FAILED', rtt, wl, r, m, rep, 'workers were reset during the cell, result dropped', flush=True)
                            nodes(RELAYED)
                            continue
                        x = dict(json.loads(lines[-1]), rtt_added_ms=rtt, ping_ms=p1, disk=p.disk)
                        with open(OUT, 'a') as f:
                            f.write(json.dumps(x) + '\n')
                        print(time.strftime('%T'), 'rtt', rtt, wl, r, m, 'rep', rep, 'p50', x['p50_ms'] and round(x['p50_ms'], 2), 'p99', x['p99_ms'] and round(x['p99_ms'], 2),
                              'ops', x.get('ops'), 'aborts', x['aborts'], 'EXHAUSTED' if x['exhausted'] else '', x['errors'] or '', flush=True)
            finally:
                nodes(NATIVE)
                if relay:
                    relay.send_signal(signal.SIGTERM)
                    relay.wait()


if __name__ == '__main__':
    main()
