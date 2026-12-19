"""Grid of the contention runs: contend.py for every cell that res/contend.jsonl does not hold yet, in random
order within a repetition.

usage: python -I grid_contend.py ENGINE PART REPS
  citus   main   all methods, both templates, 200, 1,000 and 3,000 writes/s
          hot    Zipf 1.2, renames, 1,000 writes/s
          size   groups of 3, 31 and 127 projects, renames, 200 writes/s
          pause  leveled commits with pauses of 0 to 2,000 ms and readers that take 0, 10, 100 or 1,000 ms longer
          slot   renames of one single group back to back by 16 writers, with the pause before the last round, or
                 before every round with the locks taken before (all) or after the pause (late); with late, updates
                 that wait for their second round are a matter of the relay and get writers of their own
          report 100 renames/s against two readers that join all projects with their groups in one statement
  tidb    main   pessimistic and optimistic transactions, snapshot and plain readers
  vitess  main   TwoPC, the default Multi mode, RAMP-Fast and leveled commits
"""
import json, os, random, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from agentlib import steady  # noqa: E402
OUT = os.environ.get('CONTEND_OUT', 'res/contend.jsonl')
LOAD = {200: ['--wrate', '200', '--rrate', '4000'], 1000: ['--wrate', '1000', '--rrate', '8000'],
        3000: ['--wrate', '3000', '--rrate', '8000', '--writers', '64']}


def cells(eng, part):
    out = []
    if eng == 'citus':
        M = [('2pc', 'coord', 0), ('2pc', 'direct', 0), ('2pcd', 'direct', 0), ('lev', 'coord', 5), ('lev', 'direct', 5),
             ('RF', 'coord', 0), ('RF', 'direct', 0), ('RS', 'direct', 0), ('colo', 'direct', 0)]
        if part == 'main':
            for m, r, d in M:
                for t in ('rename', 'toggle'):
                    for w in LOAD:
                        out.append([m, t, '--route', r, '--delta', str(d), *LOAD[w]])
            for w in LOAD:
                out.append(['rekey2', 'rename', '--route', 'coord', *LOAD[w]])
        elif part == 'hot':
            out = [[m, 'rename', '--route', r, '--delta', str(d), *LOAD[1000], '--theta', '1.2'] for m, r, d in M]
        elif part == 'size':
            out = [[m, 'rename', '--route', r, '--delta', str(d), *LOAD[200], '--m', str(n)] for m, r, d in M for n in (31, 127)]
        elif part == 'pause':
            rate = {10: '2000', 100: '400', 1000: '40'}
            for d in (0, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000):
                for th in (0, 10, 100, 1000):
                    for t in ('rename', 'toggle'):
                        rd = ['--readers', '32'] if not th else ['--readers', '64', '--rrate', rate[th]]
                        out.append(['lev', t, '--route', 'direct', '--delta', str(d), '--think', str(th), *LOAD[200], *rd])
            for m in ('2pcd', 'RF'):
                for th in (10, 100, 1000):
                    for t in ('rename', 'toggle'):
                        out.append([m, t, '--route', 'direct', '--think', str(th), *LOAD[200], '--readers', '64', '--rrate', rate[th]])
        elif part == 'slot':
            one = ['--slots', '1', '--wrate', '0', '--rrate', '1000', '--writers', '16', '--readers', '8']
            out = [[m, 'rename', '--route', r, *one] for m, r in (('2pc', 'coord'), ('2pc', 'direct'), ('2pcd', 'direct'), ('RF', 'direct'), ('colo', 'direct'))]
            for d in (0, 1, 2, 5, 10, 20, 50, 100):
                for p in ('last', 'all', 'late') if d else ('last',):
                    w = ['--writers', str(16 + d)] if p == 'late' else []
                    out.append(['lev', 'rename', '--route', 'direct', '--delta', str(d), '--pause', p, *one, *w])
        elif part == 'report':
            rep = ['--read', 'report', '--readers', '2', '--rrate', '0', '--wrate', '100', '--dur', '20']
            out = [['2pc', 'rename', '--route', 'coord', *rep, '--writers', '32'], ['2pcd', 'rename', '--route', 'direct', *rep, '--writers', '32']]
            out += [['lev', 'rename', '--route', 'direct', '--delta', str(d), '--pause', p, *rep, '--writers', str(w)]
                    for d, p, w in ((0, 'last', 32), (5, 'last', 32), (10, 'late', 32), (100, 'late', 48), (1000, 'late', 160))]
    elif eng == 'tidb':
        for m in ('pess', 'opt'):
            for t in ('rename', 'toggle'):
                for rd in ('snap', 'plain'):
                    for w in (200, 1000):
                        out.append([m, t, '--reader', rd, *LOAD[w]])
    else:
        for m, d in (('2pc', 0), ('multi', 0), ('lev', 5), ('RF', 0)):
            for t in ('rename', 'toggle'):
                for w in (200, 1000):
                    out.append([m, t, '--delta', str(d), *LOAD[w]])
    return out


def main():
    eng, part, reps = sys.argv[1], sys.argv[2], int(sys.argv[3])
    if eng == 'tidb':
        import tidb_prep
    for rep in range(1, reps + 1):
        todo = cells(eng, part)
        random.Random(f'{eng}{part}{rep}').shuffle(todo)
        for c in todo:
            key = ' '.join([eng, part, *c, 'rep', str(rep)])
            try:
                if any(json.loads(x).get('key') == key for x in open(OUT)):
                    continue
            except OSError:
                pass
            if eng == 'tidb' and tidb_prep.check():
                sys.exit(f'FAILED: {tidb_prep.check()}')
            p = steady([sys.executable, '-I', f'{HERE}/contend.py', eng, *c, '--seed', str(rep), '--tag', part],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)
            lines = [x for x in p.stdout.decode().splitlines() if x.startswith('{')]
            if p.returncode or not lines:
                print(time.strftime('%T'), 'FAILED', key, p.stderr.decode()[-400:].replace('\n', ' | '), flush=True)
                if eng == 'citus':
                    subprocess.run(['bash', os.path.expanduser('~/tstar/clean.sh')], stdout=subprocess.DEVNULL)
                continue
            x = dict(json.loads(lines[-1]), key=key, rep=rep, part=part, disk=p.disk)
            with open(OUT, 'a') as f:
                f.write(json.dumps(x) + '\n')
            r = lambda v: None if v is None else round(v, 2)  # noqa: E731
            print(time.strftime('%T'), key, '| W', x['w_ops'], r(x['w_p50']), r(x['w_p99']), 'done', r(x['d_p50']), '| R', x['r_ops'], r(x['r_p50']), r(x['r_p99']),
                  '| orphan', x['orphan'], 'stale', x['stale'], 'extra', x['extra'], '| locks taken', x['fails'], 'of', x['tries'], x['errors'] or '', flush=True)


if __name__ == '__main__':
    main()
