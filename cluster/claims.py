"""Every number of Secs. 1, 6 and App. B.2 and of the letter, from the final result files."""
import csv, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from data import Cost, rows, med, gm, skews, quant, WL, RES

C, RT, RD = Cost(), Cost(('rtt',), ('rtt_added_ms',)), Cost(('rounds',))
PC = ('h', 'hA', 'ho', 'hAo')
def r(x, n=2):
    return '-' if x is None else f'{x:.{n}f}'

def sec(t):
    print(f'\n== {t}')

sec('cost k=8: p50, p99 (1 client), p50, p99, ops/s (64 clients); geometric mean over ins, rep, del; reps')
M = [('2PC coord', 'citus', 'coordinator', ('h', 'hA')), ('lev coord', 'citus', 'coordinator', ('Los',)), ('lev coord no outbox', 'citus', 'coordinator', ('Ls',)), ('RAMP-F coord', 'citus', 'coordinator', ('RF',)),
     ('2PC engine direct', 'citus', 'direct', ('h', 'hA')), ('2PC client', 'citus', 'direct', ('Pd',)), ('2PC client, no decision log', 'citus', 'direct', ('Pp',)),
     ('ordered 2PC', 'citus', 'direct', ('Ps',)), ('lev on shard tables', 'citus', 'direct', ('Lt',)), ('RAMP-F', 'citus', 'direct', ('RF',)), ('RAMP-S', 'citus', 'direct', ('RS',)),
     ('lev', 'citus', 'direct', ('Los',)), ('lev no outbox', 'citus', 'direct', ('Ls',)), ('eager', 'citus', 'direct', ('Es',)), ('per row', 'citus', 'direct', ('b',)), ('per row coord', 'citus', 'coordinator', ('b',)),
     ('vt 2PC', 'vitess', None, ('h', 'hA')), ('vt MULTI', 'vitess', None, ('ms',)), ('vt RAMP', 'vitess', None, ('RF',)), ('vt lev', 'vitess', None, ('Los',)), ('vt lev no outbox', 'vitess', None, ('Ls',)), ('vt eager', 'vitess', None, ('Es',)),
     ('tidb', 'tidb', None, PC)]
V = {}
for k in (8, 3, 32, 128):
    print(f'-- k={k}')
    for name, e, ro, ms in M:
        v = [C.avg(f, e, ro, ms, k, c) for f, c in (('p50_ms', 1), ('p99_ms', 1), ('p50_ms', 64), ('p99_ms', 64), ('tput', 64))]
        n = [C.reps(e, ro, w, m, k, c) for w in WL for m in ms for c in (1, 64)]
        if any(v):
            V[name, k] = v
            print(f'{name:28s}', ' '.join(f'{r(x, 2 if i < 4 else 0):>8s}' for i, x in enumerate(v)), ' reps', min(n), '-', max(n))
def ratio(a, b, i, k=8):
    try:
        return V[a, k][i] / V[b, k][i]
    except (KeyError, TypeError, ZeroDivisionError):
        return None
for k in (8, 3, 32, 128):
    print(f'k={k}: lev/2PC client lat', r(ratio('lev', '2PC client', 0, k)), 'tput', r(ratio('lev', '2PC client', 4, k)), '| lev/RAMP lat', r(ratio('lev', 'RAMP-F', 0, k)), 'tput', r(ratio('lev', 'RAMP-F', 4, k)),
          '| 2PC coord/lev lat', r(ratio('2PC coord', 'lev', 0, k)), 'tput', r(ratio('2PC coord', 'lev', 4, k)), '| lev coord/2PC coord lat', r(ratio('lev coord', '2PC coord', 0, k)), 'tput', r(ratio('lev coord', '2PC coord', 4, k)))
    print('   ordered 2PC/lev', r(ratio('ordered 2PC', 'lev', 0, k)), 'ordered/client 2PC', r(ratio('ordered 2PC', '2PC client', 0, k)), '| outbox lat', r(ratio('lev', 'lev no outbox', 0, k)), 'tput', r(ratio('lev', 'lev no outbox', 4, k)),
          '| eager/lev lat', r(ratio('eager', 'lev', 0, k)), 'tput', r(ratio('eager', 'lev', 4, k)), '| per row/lev', r(ratio('per row', 'lev', 0, k)), '| RAMP-S/F lat', r(ratio('RAMP-S', 'RAMP-F', 0, k)), 'tput', r(ratio('RAMP-S', 'RAMP-F', 4, k)),
          '| vt 2PC/lev', r(ratio('vt 2PC', 'vt lev', 0, k)), 'tput', r(ratio('vt 2PC', 'vt lev', 4, k)), 'MULTI/lev', r(ratio('vt MULTI', 'vt lev', 0, k)), r(ratio('vt MULTI', 'vt lev', 4, k)), 'RAMP/lev', r(ratio('vt RAMP', 'vt lev', 0, k)), r(ratio('vt RAMP', 'vt lev', 4, k)))
    print('   RAMP coord/lev coord lat', r(ratio('RAMP-F coord', 'lev coord', 0, k)), 'tput', r(ratio('RAMP-F coord', 'lev coord', 4, k)), '| engine 2PC at a worker/lev lat', r(ratio('2PC engine direct', 'lev', 0, k)), 'tput', r(ratio('2PC engine direct', 'lev', 4, k)),
          '| engine 2PC at a worker/coordinator lat', r(ratio('2PC engine direct', '2PC coord', 0, k)), 'tput', r(ratio('2PC engine direct', '2PC coord', 4, k)), '| tidb/lev lat', r(ratio('tidb', 'lev', 0, k)), 'tput', r(ratio('tidb', 'lev', 4, k)),
          '| lev on shard tables/2PC client lat', r(ratio('lev on shard tables', '2PC client', 0, k)), 'tput', r(ratio('lev on shard tables', '2PC client', 4, k)))
ex = {}
for x in rows('cost', 'rtt', 'rounds'):
    if x.get('exhausted') or x.get('errors') or x.get('aborts', 0) > .01 * max(1, x['ops']):
        ex.setdefault((x['engine'], x['route'], x['wl'], x['method'], x['k'], x['C']), []).append((x['rep'], x.get('exhausted'), x.get('aborts'), str(x.get('errors'))[:60]))
print('cells with exhausted keys, errors or more than 1% aborts:', ex or 'none')

sec('runs during which a disk stalled and that could not be repeated')
for n in ('cost', 'rtt', 'rounds', 'contend', 'anomaly', 'anomaly_vt', 'skew', 'ref', 'replica', 'replica_vt', 'fault'):
    xs = rows(n)
    bad_ = [x.get('key') or (x.get('engine'), x.get('route'), x.get('wl'), x.get('method'), x.get('k'), x.get('C'), x.get('rep')) for x in xs if x.get('disk')]
    print(f'{n:12s} {len(xs):5d} rows, {sum(1 for x in xs if "disk" not in x)} without the field, {len(bad_)} with a stall', bad_[:6])

sec('contention')
D = {}
for x in rows('contend'):
    D.setdefault((x['part'], x['engine'], x['method'], x['route'] if x['engine'] == 'citus' else '', x['template'], x['reader'] if x['engine'] == 'tidb' else '', int(x['wrate']), x['theta'], x['m'], int(x['delta']), int(x['think']), x['pause'], int(x['rrate']), x.get('read', 'nav')), []).append(x)
for key in sorted(D, key=str):
    xs = D[key]
    bad, n = sum(x['orphan'] + x['stale'] for x in xs), sum(x['r_ops'] for x in xs)
    m = lambda f: med([x[f] for x in xs]) if all(x.get(f) is not None for x in xs) else None  # noqa: E731
    print(' '.join(map(str, key)), '| n', len(xs), '| W', r(m('w_p50')), r(m('w_p99')), 'done', r(m('d_p50')), 'tput', r(m('w_tput'), 0), '| R', r(m('r_p50')), r(m('r_p99')), '| bad', sum(x['orphan'] for x in xs), sum(x['stale'] for x in xs),
          'of', n, f'= {100 * bad / n:.3f}%' if n else '', '| extra', sum(x.get('extra') or 0 for x in xs), '| MB', [x.get('mb') or x.get('size_mb') or x.get('bytes') for x in xs][:1], 'err', sum(len(x.get('errors') or {}) for x in xs),
          f"| locks that failed {sum(x.get('fails') or 0 for x in xs)} of {sum(x.get('tries') or 0 for x in xs)}", f"| reports: {sum(x.get('missing') or 0 for x in xs)} rows missing, {sum(x.get('wrong') or 0 for x in xs)} wrong" if key[-1] == 'report' else '')

sec('contended renames, 200 per second: ratios of the medians')
cell = lambda e, m, ro='', rd='': next(v for k, v in D.items() if k[:7] == ('main', e, m, ro, 'rename', rd, 200) and k[-1] == 'nav')  # noqa: E731
quot = lambda a, b, *fs: [r(med([x[f] for x in a]) / med([x[f] for x in b]), 3) for f in fs]                                      # noqa: E731
print('lev/2PC client', quot(cell('citus', 'lev', 'direct'), cell('citus', '2pcd', 'direct'), 'w_p50', 'w_p99'), '| lev/2PC coord', quot(cell('citus', 'lev', 'direct'), cell('citus', '2pc', 'coord'), 'w_p50', 'w_p99'),
      '| Vitess lev/2PC', quot(cell('vitess', 'lev'), cell('vitess', '2pc'), 'w_p50', 'w_p99'), 'MULTI/lev', quot(cell('vitess', 'multi'), cell('vitess', 'lev'), 'w_p50', 'w_p99'))
for e, ro in (('citus', 'direct'), ('citus', 'coord'), ('vitess', '')):
    print('RAMP/lev', e, ro, 'writers, readers', quot(cell(e, 'RF', ro), cell(e, 'lev', ro), 'w_p50', 'r_p50'))

sec('round trips (RTT sweep): p50 by added round trip')
adds = sorted({x['rtt_added_ms'] for x in rows('rtt')})
print('added', adds)
for name, ro, ms in (('2PC coord', 'coordinator', ('h', 'hA')), ('lev coord', 'coordinator', ('Los',)), ('client 2PC', 'direct', ('Pd',)), ('RAMP', 'direct', ('RF',)), ('lev', 'direct', ('Los',)), ('eager', 'direct', ('Es',)), ('ordered 2PC', 'direct', ('Ps',))):
    v = [RT.avg('p50_ms', 'citus', ro, ms, 8, 1, a) for a in adds]
    sl = [(v[i] - v[0]) / (adds[i] - adds[0]) if v[i] and v[0] and i else None for i in range(len(v))]
    print(f'{name:12s}', [r(x) for x in v], 'round trips', [r(x) for x in sl[1:]])

sec('rounds (chains)')
for name, e, ro, ms in (('2PC coord', 'citus', 'coordinator', ('h',)), ('client 2PC', 'citus', 'direct', ('Pd',)), ('RAMP', 'citus', 'direct', ('RF',)), ('lev', 'citus', 'direct', ('Los',)), ('eager', 'citus', 'direct', ('Es',)),
                        ('vt 2PC', 'vitess', None, ('h',)), ('vt MULTI', 'vitess', None, ('ms',)), ('vt lev', 'vitess', None, ('Los',)), ('vt eager', 'vitess', None, ('Es',))):
    print(f'{name:12s}', {k: r(RD.best('p50_ms', e, ro, 'chain', ms, k, 1)) for k in (2, 3, 4, 6, 8)}, 'reps', RD.reps(e, ro, 'chain', ms[0], 4, 1))

sec('anomalies: runs with an orphan or a wrong copy (%)')
A = {}
for x in rows('anomaly'):
    A.setdefault((x['load_cond'], x['op'], x['writer'], x['reader']), []).append(x)
for key in sorted(A):
    xs = A[key]
    n, h = sum(x['runs'] for x in xs), sum(x['anomalous_runs'] for x in xs)
    print(*key, f'{h} of {n} = {100 * h / n:.2f}%', 'by seed', [round(100 * x['anomalous_runs'] / x['runs'], 2) for x in xs], 'W', r(med([x['w_p50_ms'] for x in xs])), 'R', r(med([x['r_p50_ms'] for x in xs])),
          'shortest span of an anomaly', min([x['bad_span_min_ms'] for x in xs if x['bad_span_min_ms']], default=None))

sec('anomalies on Vitess')
A = {}
for x in rows('anomaly_vt'):
    A.setdefault((x['op'], x['writer'], x['reader']), []).append(x)
for key in sorted(A):
    xs = A[key]
    n, h = sum(x['runs'] for x in xs), sum(x['anomalous_runs'] for x in xs)
    print(*key, f'{h} of {n} = {100 * h / n:.2f}%', 'W', r(med([x['w_p50_ms'] for x in xs])), {k: v for k, v in xs[0].items() if 'span' in k or 'skew' in k or 'bad' in k})

sec('reference tables')
A = {}
for x in rows('ref'):
    A.setdefault((x['load_cond'], x['op'], x['writer'], x['reader']), []).append(x)
for key in sorted(A):
    xs = A[key]
    n, h = sum(x['runs'] for x in xs), sum(x['anomalous_runs'] for x in xs)
    print(*key, f'{h} of {n} = {100 * h / n:.2f}%', 'W', r(med([x['w_p50_ms'] for x in xs])))

sec('skew of the two commits (ms): p50 p90 p99 p99.9 max')
for k, v in skews().items():
    print(k, len(v), [round(quant(v, q), 3) for q in (.5, .9, .99, .999, 1)], f'over a third of a millisecond: {100 * sum(x > 1 / 3 for x in v) / len(v):.1f}%')

for f_, k_ in (('replica', ('mode', 'load_cond', 'op', 'writer', 'rroute')), ('replica_vt', ('load_cond', 'op', 'writer', 'wait', 'rroute'))):
    sec(f_)
    A = {}
    for x in rows(f_):
        A.setdefault(tuple(str(x.get(k)) for k in k_), []).append(x)
    for key in sorted(A):
        xs = A[key]
        h, n = sum(x['anomalous_runs'] for x in xs), sum(x['runs'] for x in xs)
        print(*key, f'{h} of {n} = {100 * h / n:.2f}%', 'W', r(med([x['w_p50_ms'] for x in xs])), r(med([x['w_p99_ms'] for x in xs])), 'lag', r(med([x.get('lag_p50_ms') or 0 for x in xs])), r(med([x.get('lag_p99_ms') or 0 for x in xs])),
              'timeouts', sum(x.get('timeouts') or 0 for x in xs))

sec('failures')
A = {}
for x in rows('fault'):
    A.setdefault((x['method'], x['fault']), []).append(x)
for key in sorted(A):
    xs = A[key]
    n, b = sum(x['reads'] for x in xs), sum(x['orphan_reads'] for x in xs)
    gap = [max([0] + [j for j in [sum(1 for t in range(6, 11) if int(x['acks_by_s'].get(str(t), 0)) == 0)]]) for x in xs]
    late = [round(x['events'].get('settled_after', 0) - x['events'].get('recovered', x['events'].get('fault', 0)), 2) for x in xs if 'settled_after' in x['events']]
    print(*key, 'runs', len(xs), f'orphan reads {b} of {n} = {100 * b / n:.3f}%', 'final', [x.get('final') for x in xs][:2], 'relayed', sum((x.get('relayed') or 0) if not isinstance(x.get('relayed'), dict) else sum(x['relayed'].values()) for x in xs),
          'seconds without commits', sorted(gap)[-3:], 'lasting', max([x.get('lasting_max') or 0 for x in xs]), f"left prepared {sum(x.get('stuck') or 0 for x in xs)}, longest {max(x.get('stuck_max_s') or 0 for x in xs)} s, median {r(med([x.get('stuck_p50_s') or 0 for x in xs]))} s",
          'relayed after', f"{max([t - x['events'].get('restart', x['events'].get('fault', 0)) for x in xs for t in x.get('relay_times') or []] or [0]):.2f} s", 'events', {k: round(v, 2) if isinstance(v, float) else v for k, v in xs[0]['events'].items()})

sec('clocks')
try:
    P = {}
    for x in csv.DictReader(open(f'{RES}/clock.csv')):
        P.setdefault((x['machine'], x['clock']), []).append((float(x['secs']), float(x['offset_ns'])))
    for k, v in P.items():
        h = [(t, o) for t, o in v]
        print(k, 'hours', round(h[-1][0] / 3600, 2), 'rate (ppm) over the whole time', round((h[-1][1] - h[0][1]) / (h[-1][0] - h[0][0]) / 1000, 4))
except OSError:
    print('no clock data')

sec('recovery, fences and locks (w6)')
import os, subprocess
for f in ('w6_rec', 'w6_fence', 'w6_dl'):
    print(f, len(rows(f)), 'lines')
W = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'single-server', 'recovery')
sys.path.insert(0, W)
import w6_analyze as w6
out = []
w6.figure = lambda *a: None
w6.recovery(rows('w6_rec'), out); w6.deadlocks(rows('w6_dl'), out, None)
print('\n'.join(out))
for m in ('a', 'L', 'af', 'Lf'):
    rs = [x for x in rows('w6_fence') if x['method'] == m]
    if rs:
        k, n = sum(x['merges_leaving_orphans'] for x in rs), sum(x['merges']['merges'] for x in rs)
        print(m, 'blocks', len(rs), f'merges leaving orphans {k} of {n} = {100 * k / n:.1f}%', 'merge p50', r(med([x['merge_p50_ms'] for x in rs])), 'add p50', r(med([x['add_p50_ms'] for x in rs])))
