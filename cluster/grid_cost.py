"""Grid of the cost runs: x7bench.py for every cell that res/cost.jsonl does not hold yet, in random order
within a repetition.  Deletions run last in a repetition, since their preload follows from the throughput
that the same cell reached with insertions.

usage: python -I grid_cost.py citus|tidb|vitess k8|sweep|rounds REPS [WARM DUR]
  k8     updates of eight entities, all methods
  sweep  updates of 3, 32 and 128 entities, the main methods
  rounds insertions of a chain of 2 to 8 entities on alternating machines, which needs one round per entity
"""
import json, os, random, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from agentlib import steady  # noqa: E402
OUT = os.environ.get('COST_OUT', 'res/cost.jsonl')
K8 = {'citus': [('coordinator', m) for m in ('h', 'hA', 'Ls', 'Los', 'RF', 'RS', 'b')] +
               [('direct', m) for m in ('h', 'hA', 'Ls', 'Los', 'Lt', 'Es', 'Ps', 'RF', 'RS', 'Pd', 'Pp', 'b')],
      'tidb': [(None, m) for m in ('h', 'hA', 'ho', 'hAo')],
      'vitess': [(None, m) for m in ('h', 'hA', 'ms', 'Ls', 'Los', 'Es', 'b', 'RF')]}
SWEEP = {'citus': [('coordinator', m) for m in ('h', 'hA', 'Los', 'RF')] + [('direct', m) for m in ('Los', 'Lt', 'RF', 'Pd')],
         'tidb': [(None, m) for m in ('h', 'hA', 'ho', 'hAo')], 'vitess': [(None, m) for m in ('h', 'hA', 'ms', 'Los', 'RF')]}

ROUNDS = {'citus': [('coordinator', m) for m in ('h', 'hA')] + [('direct', m) for m in ('Ls', 'Los', 'Es', 'Pd', 'RF')],
          'vitess': [(None, m) for m in ('h', 'hA', 'Ls', 'Los', 'Es')]}


def load():
    try:
        return [json.loads(x) for x in open(OUT)]
    except OSError:
        return []


def main():
    eng, part, reps = sys.argv[1], sys.argv[2], int(sys.argv[3])
    warm, dur = (float(sys.argv[4]), float(sys.argv[5])) if len(sys.argv) > 5 else (3, 10)
    cells = [(r, m, k) for r, m in dict(k8=K8, sweep=SWEEP, rounds=ROUNDS)[part][eng] for k in dict(k8=(8,), sweep=(3, 32, 128), rounds=(2, 3, 4, 6, 8))[part]]
    for rep in range(1, reps + 1):
        for wls in ((('ins', 'rep'), ('del',)) if part != 'rounds' else (('chain',),)):
            todo = [(wl, r, m, k, C) for wl in wls for r, m, k in cells for C in ((1, 64) if part != 'rounds' else (1,))]
            random.Random(f'{eng}{part}{rep}{wls}').shuffle(todo)
            for wl, r, m, k, C in todo:
                done = load()
                same = [x for x in done if (x['engine'], x['method'], x['k'], x['C'], x['route']) == (eng, m, k, C, r) and not x.get('exhausted')]
                # large updates would use up the fresh keys of a client (64 clients) or the preloaded chains (128 rows) within 13 s: measure them for 1 + 3 s
                w, d = (1.0, 3.0) if (C == 64 and k >= 32) or k >= 128 else (warm, dur)
                if any(x['wl'] == wl and x['rep'] == rep for x in same):
                    continue
                prepop = 0
                if wl == 'del':
                    t = max([x['tput'] for x in same if x['wl'] in ('ins', 'del')] or [20000 / k])
                    prepop = max(40, min(int(3 * t * (w + d) / C) + 20, 900_000 // (k * max(1, C // 8))))
                env = dict(os.environ, X7_AGENTS='1')
                if r:
                    env['X7_ROUTE'] = r
                p = steady([sys.executable, '-I', f'{HERE}/' + 'x7bench.py', eng, wl, m, str(k), str(C), str(rep), str(rep),
                                    str(w), str(d), str(prepop)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600)
                lines = [x for x in p.stdout.decode().splitlines() if x.startswith('{')]
                if p.returncode or not lines:
                    print(time.strftime('%T'), 'FAILED', eng, wl, r, m, k, C, rep, p.stderr.decode()[-300:].replace('\n', ' | '), flush=True)
                    subprocess.run(['bash', os.path.expanduser('~/tstar/clean.sh')], stdout=subprocess.DEVNULL) if eng == 'citus' else None
                    continue
                x = dict(json.loads(lines[-1]), disk=p.disk)
                with open(OUT, 'a') as f:
                    f.write(json.dumps(x) + '\n')
                print(time.strftime('%T'), eng, wl, r, m, 'k', k, 'C', C, 'rep', rep, 'p50', x['p50_ms'] and round(x['p50_ms'], 2), 'p99', x['p99_ms'] and round(x['p99_ms'], 2),
                      'tput', round(x['tput']), 'aborts', x['aborts'], 'EXHAUSTED' if x['exhausted'] else '', x['errors'] or '', flush=True)


if __name__ == '__main__':
    main()
