"""Grids of the runs on anomalies, commit skew, replicas and failures (Citus cluster).  Every cell appends one
JSON line to res/PART.jsonl; cells that are already there are skipped.

usage: python -I grid_misc.py PART FIRST LAST        repetitions (seeds) FIRST to LAST
  anomaly   what readers see while one writer inserts, deletes or copies: idle, both workers loaded with
            10,000 transactions/s, worker 1 at full load
  anomaly_vt  the same on Vitess (idle), by the order in which a transaction touches the shards
  skew      how far apart the two workers commit one distributed transaction
  replica   readers of the streaming replicas, asynchronous and with remote_apply, idle and with worker 1 at
            full load (the replicas must run: replica.sh init, start)
  replica_vt  the same on Vitess, with readers of ks@replica: leveled commits with and without the wait for the
            replicas, and MULTI in the required order; idle and with the first primary at full load
  ref       updates that write a row of a reference table together with a row that references it
  fault     crashes and a network cut, see fault.py
"""
import json, os, random, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from agentlib import Agent, still_slow, settle, steady  # noqa: E402

LOADS = {'idle': [], 'both': [('m2', 16, 10000), ('m3', 16, 10000)], 'one': [('m2', 32, 0)]}


def cells(part):
    """(program, arguments, load, replication mode), without the seed"""
    out = []
    if part == 'anomaly':
        for ld in LOADS:
            for op, w, r in [(o, w, r) for o in ('ins', 'del') for w in ('2pc', 'lev') for r in ('c2p', 'p2c', 'join')] + [
                    ('ins', '2pc', 'rr'), ('del', '2pc', 'rr'), ('copy', '2pc', 'join'), ('copy', 'lev', 'join')]:
                out.append((['anomaly.py', op, w, r, '10000', 'SEED', '--tag', ld], ld, None))
    elif part == 'anomaly_vt':
        for op, r in (('ins', 'c2p'), ('del', 'p2c')):
            out += [(['anomaly_vt.py', op, w, r, '4000', 'SEED'], None, None) for w in ('2pc', '2pcr', 'multi', 'multir', 'lev')]
        out += [(['anomaly_vt.py', 'copy', w, 'join', '4000', 'SEED'], None, None) for w in ('2pc', 'multi', 'lev')]
    elif part == 'skew':
        out = [(['skew.py', c, '10000', '200', 'SEED'], 'own', None) for c in ('idle', 'half', 'both', 'one', 'ckpt')]
    elif part == 'replica':
        for mode in ('async', 'apply'):
            for ld in ('idle', 'one'):
                for op, r, m in (('ins', 'c2p', 'mixp'), ('del', 'p2c', 'mixc')):
                    for w in ('lev', '2pc'):
                        for rt in ('replica', m):
                            out.append((['anomaly.py', op, w, r, '4000', 'SEED', '--wroute', 'direct', '--rroute', rt, '--tag', f'{ld}_{mode}'], ld, mode))
    elif part == 'replica_vt':
        for ld in ('idle', 'vt'):
            for op, r in (('ins', 'c2p'), ('del', 'p2c')):
                for w in (['lev'], ['lev', '--wait'], ['multi']):
                    out.append((['anomaly_vt.py', op, w[0], r, '2000', 'SEED', '--rroute', 'replica', *w[1:], '--tag', ld], ld, None))
    elif part == 'ref':
        for ld in LOADS:
            out += [(['reftab.py', op, w, r, '10000', 'SEED', '--tag', ld], ld, None) for op in ('ins', 'del') for w in ('2pc', 'lev') for r in ('coord', 'other', 'join')]
    elif part == 'fault':
        for m, fs in (('2pc', ('none', 'worker', 'coord', 'app', 'net')), ('lev', ('none', 'worker', 'coord', 'app', 'relay', 'net')),
                      ('2pcd', ('none', 'worker', 'coord', 'app', 'relay', 'net'))):
            out += [(['fault.py', m, f, 'SEED'], None, None) for f in fs]
    return out


def main():
    part, first, last = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    path = f'res/{part}.jsonl'
    ag = {m: Agent(m) for m in ('m2', 'm3')}
    mode_now = None
    for rep in range(first, last + 1):
        todo = cells(part)
        random.Random(f'{part}{rep}').shuffle(todo)
        todo.sort(key=lambda c: str(c[2]))                       # change the replication mode once per repetition
        for argv, ld, mode in todo:
            argv = [str(rep) if x == 'SEED' else x for x in argv]
            key = ' '.join(argv)
            try:
                if any(json.loads(x).get('key') == key for x in open(path)):
                    continue
            except OSError:
                pass
            if mode and mode != mode_now:
                for m in ag:
                    r = ag[m].ask('run', script='replica.sh', args=['mode', mode], secs=60)
                    print(time.strftime('%T'), m, r['out'].strip(), flush=True)
                mode_now = mode
            on = LOADS.get(ld, [])
            loaded = bool(on) or ld == 'vt' or ld == 'own' and argv[1] != 'idle'
            once = part == 'fault' or 'ckpt' in argv            # crashes and checkpoints slow a disk down by themselves
            for attempt in range(3):
                settle()
                if ld == 'vt':
                    print(ag['m2'].ask('run', script='vt.sh', args=['load', '2', '1500'], secs=60)['out'].strip(), flush=True)
                    time.sleep(3)
                for m, c, rate in on:
                    ag[m].ask('load', secs=1500, clients=c, rate=rate)
                if on:
                    time.sleep(3)
                t, p = time.time(), None
                try:
                    p = steady([sys.executable, '-I', f'{HERE}/{argv[0]}', *argv[1:]], tries=1 if once or loaded else 3, loaded=loaded, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=400)
                    lines, err = [x for x in p.stdout.decode().splitlines() if x.startswith('{')], p.stderr.decode()
                except subprocess.TimeoutExpired as e:
                    lines, err = [], f'timeout {e.timeout} s'
                wall = round(time.time() - t, 1)
                for m, c, rate in on:
                    ag[m].ask('unload')
                if ld == 'vt':
                    ag['m2'].ask('run', script='vt.sh', args=['unload'], secs=60)
                if not lines or once or not loaded:
                    break
                now = still_slow()
                if not p.disk and not now:
                    break
                print(time.strftime('%T'), 'a disk stalled or turned slow:', p.disk, now, 'run again' if attempt < 2 else 'kept', flush=True)
                p.disk = p.disk + now
            if not lines:
                print(time.strftime('%T'), 'FAILED', key, err[-500:].replace('\n', ' | '), flush=True)
                subprocess.run(['bash', os.path.expanduser('~/tstar/clean.sh')], stdout=subprocess.DEVNULL)
                continue
            x = dict(json.loads(lines[-1]), key=key, load_cond=ld, mode=mode, disk=p.disk, wall=wall)
            with open(path, 'a') as f:
                f.write(json.dumps(x) + '\n')
            s = {k: x[k] for k in ('runs', 'anomalous_runs', 'reads', 'anomalous_reads', 'r_p50_ms', 'w_p50_ms', 'timeouts', 'lag_p50_ms', 'lag_p99_ms',
                                   'abs_p50', 'abs_p99', 'abs_p999', 'abs_max', 'orphan_reads', 'lasting_max', 'stuck', 'stuck_max_s', 'final', 'relayed', 'events') if k in x}
            print(time.strftime('%T'), key, json.dumps({k: round(v, 3) if isinstance(v, float) else v for k, v in s.items()}), x['wall'], flush=True)


if __name__ == '__main__':
    main()
