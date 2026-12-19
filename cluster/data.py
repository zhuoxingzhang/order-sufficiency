"""Reads the results of the runs and reduces it to the numbers of the figures and the text."""
import glob, json, math, os, statistics as st, sys

RES = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), 'results')
WL = ('ins', 'rep', 'del')


def rows(*names):
    out = []
    for n in names:
        p = f'{RES}/{n}.jsonl'
        if os.path.exists(p):
            out += [json.loads(x) for x in open(p, encoding='utf-8') if x.startswith('{')]
    return out


med = st.median
mean = st.mean


def gm(xs):
    return math.exp(sum(map(math.log, xs)) / len(xs))


class Cost:
    """The runs of the benchmark client, by cell"""

    def __init__(self, files=('cost',), key=()):
        self.c, self.key = {}, key
        for r in rows(*files):
            self.c.setdefault(self.k(r['engine'], r['route'], r['wl'], r['method'], r['k'], r['C'], *[r.get(x) for x in key]), []).append(r)

    @staticmethod
    def k(eng, route, wl, m, k, C, *more):
        return (eng, route if eng == 'citus' else None, wl, m, k, C, *more)

    def cell(self, field, eng, route, wl, m, k, C, *more):
        key = self.k(eng, route, wl, m, k, C, *more)
        r = self.c.get(key, [])
        r = [x for x in r if not x.get('exhausted')]
        return med([x[field] for x in r]) if r else None

    def reps(self, eng, route, wl, m, k, C, *more):
        return len(self.c.get(self.k(eng, route, wl, m, k, C, *more), []))

    def best(self, field, eng, route, wl, ms, k, C, *more):
        xs = [x for x in (self.cell(field, eng, route, wl, m, k, C, *more) for m in ms) if x is not None]
        return (max if field == 'tput' else min)(xs) if xs else None

    def avg(self, field, eng, route, ms, k, C, *more, wls=WL):
        xs = [self.best(field, eng, route, wl, ms, k, C, *more) for wl in wls]
        xs = [x for x in xs if x is not None]
        return gm(xs) if xs else None


def skews():
    out = {}
    for p in glob.glob(f'{RES}/skew_*_*.txt'):
        c = os.path.basename(p).split('_')[1]
        out.setdefault(c, []).extend(abs(float(x)) / 1000 for x in open(p) if x.strip())
    return {c: sorted(v) for c, v in out.items()}


def quant(xs, q):
    i = min(len(xs) - 1, max(0, math.ceil(q * len(xs)) - 1))
    return xs[i]


def sig(x, n=3):
    """n significant digits, without an exponent"""
    if x == 0:
        return '0'
    d = max(0, n - 1 - math.floor(math.log10(abs(x))))
    s = f'{x:.{d}f}'
    return s


if __name__ == '__main__':
    c = Cost()
    for name, args in (('2PC coord', ('citus', 'coordinator', ('h', 'hA'))), ('lev coord', ('citus', 'coordinator', ('Los',))),
                       ('RF coord', ('citus', 'coordinator', ('RF',))),
                       ('2PC direct engine', ('citus', 'direct', ('h', 'hA'))), ('client 2PC', ('citus', 'direct', ('Pd',))), ('Pp', ('citus', 'direct', ('Pp',))),
                       ('ordered 2PC', ('citus', 'direct', ('Ps',))),
                       ('RF direct', ('citus', 'direct', ('RF',))), ('RS direct', ('citus', 'direct', ('RS',))),
                       ('lev direct', ('citus', 'direct', ('Los',))), ('lev no outbox', ('citus', 'direct', ('Ls',))), ('eager', ('citus', 'direct', ('Es',))),
                       ('per row', ('citus', 'direct', ('b',))),
                       ('vt 2PC', ('vitess', None, ('h', 'hA'))), ('vt MULTI', ('vitess', None, ('ms',))), ('vt lev', ('vitess', None, ('Los',))),
                       ('tidb', ('tidb', None, ('h', 'hA', 'ho', 'hAo')))):
        for C in (1, 64):
            print(f'{name:18s} C={C:2d}', ' '.join('%s %s/%s' % (w, *(sig(x) if x else '-' for x in (c.best('p50_ms', *args[:2], w, args[2], 8, C), c.best('tput', *args[:2], w, args[2], 8, C)))) for w in WL),
                  '| mean', *(sig(x) if x else '-' for x in (c.avg('p50_ms', *args, 8, C), c.avg('p99_ms', *args, 8, C), c.avg('tput', *args, 8, C))))
    for k, v in skews().items():
        print('skew', k, len(v), [round(quant(v, q), 3) for q in (.5, .9, .99, .999, 1)])
