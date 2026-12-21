r"""Draws the figures of Sec. 6 as TikZ code from the result files (see data.py)."""
import math, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from data import Cost, rows, med, gm, sig, skews, quant

COST, RTT, ROUNDS = Cost(), Cost(('rtt',), ('rtt_added_ms',)), Cost(('rounds',))
def stand_in(what, *args):
    """a cell without a measurement"""
    raise LookupError(f'no measurement for {what}')


# ------------------------------------------------------------------ contention
CONT = {}
for r in rows('contend'):
    CONT.setdefault((r['engine'], r['method'], r['route'] if r['engine'] == 'citus' else None, r['template'], r['reader'] if r['engine'] == 'tidb' else None,
                     int(r['wrate']), r['part']), []).append(r)
def cont(field, eng, m, route, tpl, wrate, part='main', reader=None):
    rs = CONT.get((eng, m, route if eng == 'citus' else None, tpl, reader if eng == 'tidb' else None, wrate, part))
    if not rs:
        rs = stand_in(f'contend {eng} {m} {route} {tpl}', 'contend', eng, m, route if eng == 'citus' else None, tpl, reader if eng == 'tidb' else None)
        if not rs:
            return None
    if field == 'bad':
        return 100 * sum(r['stale'] + r['orphan'] for r in rs) / sum(r['r_ops'] for r in rs)
    return med([r[field] for r in rs])


# ------------------------------------------------------------------ helpers
def lin(lo, hi, x0, w):
    return lambda v: x0 + w * (v - lo) / (hi - lo)


def log(lo, hi, x0, w):
    return lambda v: x0 + w * (math.log(v) - math.log(lo)) / (math.log(hi) - math.log(lo))


f = lambda v: f'{v:.3f}'.rstrip('0').rstrip('.')  # noqa: E731


class Pic:
    def __init__(self, opts):
        self.o = [r'\begin{tikzpicture}[%s]' % opts]

    def __call__(self, s):
        self.o.append(s)

    def end(self):
        return '\n'.join(self.o + [r'\end{tikzpicture}'])


# ------------------------------------------------------------------ Fig. 4: what applications need
def fig_corpus():
    """shares in percent of the templates that maintain constraints: GitLab and Sentry by our labels, the ten applications by the blind labels"""
    data = [(r'GitLab', (28, 0, 0, 3)), (r'Sentry', (48, 0, 0, 13)), (r'Ten applications', (22.4, 18.3, 20.2, 13.4))]
    fills = ['fill=cOrder', 'fill=cMany', 'fill=cAtomic!35', 'fill=cAtomic']
    t = Pic(r'x=1cm,y=1cm,font=\scriptsize')
    W, H, gap = 5.9, .34, .13
    for i, (name, v) in enumerate(data):
        y = -i * (H + gap)
        t(r'\node[anchor=east] at (-0.08,%s) {%s};' % (f(y - H / 2), name))
        x = 0
        tot = sum(v)
        for k, s in enumerate(v):
            w = W * s / tot
            if s:
                t(r'\fill[%s] (%s,%s) rectangle (%s,%s);' % (fills[k][5:], f(x), f(y), f(x + w), f(y - H)))
                if k < 3:
                    t(r'\node[%sinner sep=0pt] at (%s,%s) {%s};' % ('text=white,' if k == 0 else '', f(x + w / 2), f(y - H / 2), round(100 * s / tot)))
                else:
                    t(r'\node[anchor=west,inner sep=2pt] at (%s,%s) {%s};' % (f(x + w), f(y - H / 2), round(100 * s / tot)))
            x += w
    y = -3 * (H + gap) - .05
    leg = [(0, 0, 'need only order'), (1, 3.35, 'order, as derived value already lags'), (2, 0, 'order if derived value may lag'), (3, 3.35, 'need atomic visibility')]  # 18 Dec: legend matches the 82% of the text
    for k, x, s in leg:
        yy = y - (.0 if k < 2 else .32)
        x += .75
        t(r'\fill[%s] (%s,%s) rectangle +(0.2,0.18);' % (fills[k][5:], f(x - 1.2), f(yy - .18)))
        t(r'\node[anchor=base west,inner sep=2pt] at (%s,%s) {%s};' % (f(x - 1.0), f(yy - .16), s))
    return t.end()


# ------------------------------------------------------------------ Fig. 5: the cost of atomic visibility and of write order
ROWS = [  # group, label, class, engine, route, methods in cost, method in contend
    ('Citus, through\\\\the coordinator', '2PC', 'pc', 'citus', 'coordinator', ('h', 'hA'), ('2pc', 'coord', None)),
    (None, 'RAMP', 'av', 'citus', 'coordinator', ('RF',), ('RF', 'coord', None)),
    (None, r'\textsf{leveled commits}', 'lev', 'citus', 'coordinator', ('Los',), ('lev', 'coord', None)),
    ('Citus, straight\\\\to the shards', '2PC by the client', 'pc', 'citus', 'direct', ('Pd',), ('2pcd', 'direct', None)),
    (None, 'RAMP', 'av', 'citus', 'direct', ('RF',), ('RF', 'direct', None)),
    (None, r'\textsf{leveled commits}', 'lev', 'citus', 'direct', ('Los',), ('lev', 'direct', None)),
    ('Vitess', '2PC', 'pc', 'vitess', None, ('h', 'hA'), ('2pc', None, None)),
    (None, 'MULTI (default)', 'pc', 'vitess', None, ('ms',), ('multi', None, None)),
    (None, 'RAMP', 'av', 'vitess', None, ('RF',), ('RF', None, None)),
    (None, r'\textsf{leveled commits}', 'lev', 'vitess', None, ('Los',), ('lev', None, None)),
    ('TiDB', 'transaction', 'av', 'tidb', None, ('h', 'hA', 'ho', 'hAo'), ('pess', None, 'snap'))]
COL = dict(pc='black!55', av='cAtomic', lev='cOrder')


BASE = r'text height=4.5pt,text depth=0pt'          # one baseline for all labels and numbers of a row, 4.5pt is the height of a digit


def fig_cost(wrate=200):
    t = Pic(r'x=1cm,y=1cm,font=\scriptsize,b/.style={%s}' % BASE)
    pitch, ggap, ys, y = .27, .13, [], 0
    for i, r in enumerate(ROWS):
        if r[0] and i:
            y -= ggap
        ys.append(y)
        y -= pitch
    bot = ys[-1] - .2
    for i, r in enumerate(ROWS):
        if r[2] == 'lev':
            t(r'\fill[cOrder!10] (2.4,%s) rectangle (17.75,%s);' % (f(ys[i] - pitch / 2), f(ys[i] + pitch / 2)))
    for i, r in enumerate(ROWS):
        if r[0]:
            j = i
            while j + 1 < len(ROWS) and not ROWS[j + 1][0]:
                j += 1
            t(r'\node[anchor=west,align=left,inner sep=0pt] at (0,%s) {%s};' % (f((ys[i] + ys[j]) / 2), r[0]))
            if i:
                t(r'\draw[black!25] (0,%s) -- (17.75,%s);' % (f(ys[i] + pitch / 2 + ggap / 2), f(ys[i] + pitch / 2 + ggap / 2)))
        t(r'\node[b,anchor=east,inner sep=0pt] at (4.05,%s) {%s};' % (f(ys[i]), r[1]))
    X0, PW, GAP = 4.25, 2.45, .31
    panels = [('(a) One client:\\\\latency (ms)', 'lat', (.5, 32), [1, 2, 4, 8, 16, 32]), ('(b) 64 clients:\\\\throughput (1,000/s)', 'tput', (0, 26), [0, 10, 20]),
              ('(c) Contended renames:\\\\writer latency (ms)', 'w', (1, 64), [1, 4, 16]), ('(d) Contended renames:\\\\reader latency (ms)', 'r', (.5, 8), [.5, 1, 2, 4, 8]),
              ('(e) Contended renames:\\\\illegal reads (\\%)', 'bad', (0, 1.2), [0, .5, 1])]
    for p, (title, kind, (lo, hi), ticks) in enumerate(panels):
        x0 = X0 + p * (PW + GAP)
        s = (log if kind in ('lat', 'w', 'r') else lin)(lo, hi, x0, PW)
        for v in ticks:
            t(r'\draw[black!12] (%s,0.2) -- (%s,%s);' % (f(s(v)), f(s(v)), f(bot)))
            t(r'\node[anchor=north,inner sep=1.5pt] at (%s,%s) {%s};' % (f(s(v)), f(bot), sig(v, 1) if v < 1 and v else v))
        t(r'\draw[black!60] (%s,%s) -- (%s,%s);' % (f(x0), f(bot), f(x0 + PW), f(bot)))
        t(r'\node[anchor=south,align=center,font=\scriptsize\bfseries,inner sep=0pt] at (%s,0.28) {%s};' % (f(x0 + PW / 2), title))
        for i, r in enumerate(ROWS):
            c, yy = COL[r[2]], f(ys[i])
            if kind in ('lat', 'tput'):
                C = 1 if kind == 'lat' else 64
                a = COST.avg('p50_ms' if kind == 'lat' else 'tput', r[3], r[4], r[5], 8, C)
                b = COST.avg('p99_ms', r[3], r[4], r[5], 8, C)
                if a is None:
                    a, b = stand_in(f'cost {r[3]} {r[1]} C={C}', 'cost', r[3], kind)
                if a is None:
                    continue
                a, b = (a, b) if kind == 'lat' else (a / 1000, None)
            elif kind == 'bad':
                a, b = cont('bad', r[3], r[6][0], r[6][1], 'rename', wrate, reader=r[6][2]), None
            else:
                a, b = (cont(f'{kind}_{q}', r[3], r[6][0], r[6][1], 'rename', wrate, reader=r[6][2]) for q in ('p50', 'p99'))
            if a is None:
                PILOT.add(f'contend {r[3]} {r[1]}')
                continue
            if b:
                t(r'\draw[%s,line width=0.9pt] (%s,%s) -- (%s,%s);' % (c, f(s(a)), yy, f(s(b)), yy))
                t(r'\draw[%s,line width=0.9pt] (%s,%s) -- +(0,0.12);' % (c, f(s(b)), f(ys[i] - .06)))
                t(r'\fill[%s] (%s,%s) circle (1.6pt);' % (c, f(s(a)), yy))
                if kind == 'lat':
                    t(r'\node[b,anchor=east,inner sep=2.8pt] at (%s,%s) {%s};' % (f(s(a)), yy, f'{a:.2f}' if a < 10 else f'{a:.1f}'))
            else:
                if a:
                    t(r'\fill[%s] (%s,%s) rectangle (%s,%s);' % (c, f(x0), f(ys[i] - .08), f(s(a)), f(ys[i] + .08)))
                t(r'\node[b,anchor=west,inner sep=1.5pt] at (%s,%s) {%s};' % (f(s(a)), yy, ('0' if not a else f'{a:.2f}' if a < 1 else sig(a, 2)) if kind == 'bad' else f'{a:.1f}'))
    return t.end()


# ------------------------------------------------------------------ Fig. 6: round trips and rounds
def lines_panel(t, x0, y0, w, h, xs, ys, xticks, yticks, xlab, ylab, title, series, xlog, ylog, dy=.42, lines=None, marks=None):
    """series: list of (style, mark, [(x, y)])"""
    sx = (log if xlog else lin)(*xs, x0, w)
    sy = (log if ylog else lin)(*ys, y0, h)
    for v in yticks:
        t(r'\draw[black!12] (%s,%s) -- (%s,%s);' % (f(x0), f(sy(v)), f(x0 + w), f(sy(v))))
        t(r'\node[anchor=east,inner sep=2pt] at (%s,%s) {%s};' % (f(x0), f(sy(v)), f'{v:,}'))
    for v, lab in xticks:
        t(r'\draw[black!60] (%s,%s) -- +(0,-0.05);' % (f(sx(v)), f(y0)))
        t(r'\node[anchor=north,inner sep=2.5pt] at (%s,%s) {%s};' % (f(sx(v)), f(y0), lab))
    t(r'\draw[black!60] (%s,%s) -- (%s,%s);' % (f(x0), f(y0), f(x0 + w), f(y0)))
    t(r'\node[anchor=north,inner sep=0pt] at (%s,%s) {%s};' % (f(x0 + w / 2), f(y0 - .33), xlab))
    if ylab:
        t(r'\node[anchor=south,rotate=90,inner sep=0pt,align=center] at (%s,%s) {%s};' % (f(x0 - dy), f(y0 + h / 2), ylab))
    t(r'\node[anchor=base,font=\scriptsize\bfseries,inner sep=0pt] at (%s,%s) {%s};' % (f(x0 + w / 2), f(y0 + h + .17), title))
    P = [(style, mark, [(sx(a), sy(b)) for a, b in pts if b is not None]) for style, mark, pts in series]
    for i in lines or range(len(P)):
        t(r'\draw[%s] %s;' % (P[i][0], ' -- '.join('(%s,%s)' % (f(a), f(b)) for a, b in P[i][2])))
    for i in marks or range(len(P)):
        for a, b in P[i][2]:
            t(P[i][1] % (f(a), f(b)))


DOT = r'\fill[%s] (%%s,%%s) circle (1.3pt);'
RING = r'\draw[%s,fill=white,line width=0.7pt] (%%s,%%s) circle (1.3pt);'
SQ = r'\fill[%s] (%%s,%%s) +(-1.3pt,-1.3pt) rectangle +(1.3pt,1.3pt);'
OSQ = r'\draw[%s,fill=white,line width=0.6pt] (%%s,%%s) +(-1.5pt,-1.5pt) rectangle +(1.5pt,1.5pt);'
TRI = r'\fill[%s] (%%s,%%s) +(90:1.9pt) -- +(210:1.9pt) -- +(330:1.9pt) -- cycle;'
LS = dict(pc=('black!55,line width=0.9pt', SQ % 'black!55'), pd=('black!55,densely dashed,line width=0.9pt', OSQ % 'black!55'),
          av=('cAtomic,line width=0.9pt', TRI % 'cAtomic'), lev=('cOrder,line width=0.9pt', DOT % 'cOrder'), es=('cOrder,densely dashed,line width=0.9pt', RING % 'cOrder'))


def fig_sweeps():
    t = Pic(r'x=1cm,y=1cm,font=\scriptsize')
    M = [('pc', 'coordinator', ('h', 'hA')), ('pd', 'direct', ('Pd',)), ('av', 'direct', ('RF',)), ('lev', 'direct', ('Los',)), ('es', 'direct', ('Es',))]
    adds = [0, 1, 2, 5, 10, 20, 50]
    have = [a for a in adds if RTT.avg('p50_ms', 'citus', 'direct', ('Los',), 8, 1, float(a))]
    S = []
    for k, route, ms in M:
        pts = []
        for a in adds:
            v = RTT.avg('p50_ms', 'citus', route, ms, 8, 1, float(a))
            if v is None:
                v = stand_in(f'rtt +{a} ms', 'rtt', COST.avg('p50_ms', 'citus', route, ms, 8, 1), a, k)
            pts.append((a + .2, v))
        S.append((*LS[k], pts))
    lines_panel(t, 0, 0, 3.15, 2.0, (.2, 60), (1, 700), [(.2, 0), (1.2, 1), (2.2, 2), (5.2, 5), (10.2, 10), (20.2, 20), (50.2, 50)], [1, 10, 100], 'Added round trip (ms)', 'Latency (ms)',
                '(a) Distance', S, 1, 1, lines=(0, 3, 1, 2, 4), marks=(0, 1, 3, 4, 2))
    S = []
    for k, route, ms in M:
        pts = []
        for n in (2, 3, 4, 6, 8):
            xs = [x for x in (ROUNDS.cell('p50_ms', 'citus', route, 'chain', m, n, 1) for m in ms) if x]
            if not xs:
                continue
            if not ROUNDS.reps('citus', route, 'chain', ms[0], n, 1):
                stand_in(f'rounds {k}', 'ok')
            pts.append((n, min(xs)))
        S.append((*LS[k], pts))
    lines_panel(t, 4.2, 0, 3.15, 2.0, (1.8, 8.2), (0, 4.6), [(n, n) for n in (2, 3, 4, 6, 8)], [0, 1, 2, 3, 4], 'Rounds of \\textsf{leveled commits}', 'Latency (ms)', '(b) Rounds', S, 0, 0, lines=(0, 1, 2, 3, 4), marks=(0, 1, 3, 4, 2))
    leg = [('pc', 0, 0, '2PC of Citus'), ('pd', 2.2, 0, '2PC by the client'), ('av', 4.75, 0, 'RAMP'), ('lev', 0, 1, r'\textsf{leveled commits}'), ('es', 2.2, 1, r'\textsf{leveled commits}, eager first round')]
    for k, x, r, s in leg:
        x, y = x - .35, -.78 - .3 * r
        t(r'\draw[%s] (%s,%s) -- +(0.42,0);' % (LS[k][0], f(x), f(y)))
        t(LS[k][1] % (f(x + .21), f(y)))
        t(r'\node[anchor=base west,inner sep=2pt] at (%s,%s) {%s};' % (f(x + .44), f(y - .075), s))
    return t.end()


# ------------------------------------------------------------------ Fig. 7: anomalies, readers and failures
ANOM = {}
for r in rows('anomaly'):
    ANOM.setdefault((r['op'], r['writer'], r['reader'], r['load_cond']), []).append(r)


def anom(op, w, reader, load):
    rs = ANOM.get((op, w, reader, load))
    if not rs:
        return stand_in('anomaly', 'anom', op, w, load)
    return 100 * sum(r['anomalous_runs'] for r in rs) / sum(r['runs'] for r in rs)


PAUSE = {}
for r in rows('contend'):
    if r['part'] == 'pause' and r['method'] == 'lev':
        PAUSE.setdefault((r['template'], int(r['delta']), int(r['think'])), []).append(r)


def pause(tpl, d, th):
    rs = PAUSE.get((tpl, d, th))
    if not rs:
        return stand_in('pause', 'pause', d, th)
    return 100 * sum(r['orphan'] + r['stale'] for r in rs) / sum(r['r_ops'] for r in rs)


SLOT = {}
for r in rows('contend'):
    if r['part'] == 'slot':
        SLOT.setdefault((r['method'], r['route'], int(r['delta']), r['pause']), []).append(r['w_tput'])


def slot(m, route, d, p):
    v = SLOT.get((m, route, d, p))
    if v:
        return med(v)
    return stand_in('slot', 'slot', m, d, p)


FAULT = {}
for r in rows('fault'):
    FAULT.setdefault((r['method'], r['fault']), []).append(r)
FNAMES = [('none', 'none'), ('app', 'clients'), ('relay', 'relay'), ('worker', 'worker'), ('coord', 'coordi-\\\\nator'), ('net', 'network')]


def fault(m, fl):
    rs = FAULT.get((m, fl))
    if not rs:
        return stand_in('fault', 'fault', m, fl)
    return 100 * sum(r['orphan_reads'] for r in rs) / sum(r['reads'] for r in rs)


XC, XD = 7.6, 11.35
LABELS_C = [(XC + 0.15, 1.7, 'cDeep', r'1\,s between reads'), (XC + 0.15, 1.14, 'cDeep', r'100\,ms'), (XC + 0.08, 0.4, 'cOrder!60!cDeep', r'10\,ms'), (XC + 1.93, 0.15, 'cOrder', r'0\,ms')]   # just below each curve (log axis)
LABELS_D = [(XD + .02, 1.87, 'cOrder', 'locks taken after the pause'), (XD + 1.02, .62, 'cOrder', r'locks held\\while pausing'), (XD + 1.02, 1.18, 'black!65', '2PC by the client')]


def fig_anomalies():
    t = Pic(r'x=1cm,y=1cm,font=\scriptsize,b/.style={%s}' % BASE)
    if not rows('fault'):
        stand_in('fault', 'ok')
    H = 2.0
    # (a) rates by load
    x0, w = 0, 2.8
    hi = 12
    sy = lin(0, hi, 0, H)
    for v in (0, 5, 10):
        t(r'\draw[black!12] (%s,%s) -- (%s,%s);' % (f(x0), f(sy(v)), f(x0 + w), f(sy(v))))
        t(r'\node[anchor=east,inner sep=2pt] at (%s,%s) {%s};' % (f(x0), f(sy(v)), v))
    for i, (ld, lab) in enumerate((('idle', 'idle\\strut'), ('both', 'both\\strut\\\\loaded'), ('one', 'one\\strut\\\\loaded'))):
        xc = x0 + w * (i + .5) / 3
        for j, (op, w_, c) in enumerate((('ins', '2pc', 'black!55'), ('del', '2pc', 'black!30'), ('ins', 'lev', 'cOrder'))):
            rd = {'ins': 'c2p', 'del': 'p2c'}[op]
            v = anom(op, w_, rd, ld) if w_ == '2pc' else max(anom('ins', 'lev', 'c2p', ld), anom('del', 'lev', 'p2c', ld))
            x = xc + (j - 1) * .32
            if v:
                t(r'\fill[%s] (%s,0) rectangle (%s,%s);' % (c, f(x - .12), f(x + .12), f(sy(v))))
            t(r'\node[anchor=south,inner sep=1pt,font=\tiny%s] at (%s,%s) {%s};' % (',text=cOrder' if w_ == 'lev' else '', f(x), f(sy(v)), '0' if not v else f'{v:.2f}' if v < 1 else f'{v:.1f}'))
        t(r'\node[anchor=north,align=center,inner sep=2.5pt] at (%s,0) {%s};' % (f(xc), lab))
    t(r'\draw[black!60] (%s,0) -- (%s,0);' % (f(x0), f(x0 + w)))
    t(r'\node[anchor=south,rotate=90,inner sep=0pt] at (%s,%s) {Runs with orphan (\%%)};' % (f(x0 - .4), f(H / 2)))
    t(r'\node[anchor=base,font=\scriptsize\bfseries,inner sep=0pt] at (%s,%s) {(a) Natural orphans};' % (f(x0 + w / 2), f(H + .17)))
    t(r'\fill[white] (%s,%s) rectangle (%s,%s);' % (f(x0), f(H - .68), f(x0 + 1.75), f(H + .03)))
    for i, (c, s) in enumerate((('black!55', '2PC, insertion'), ('black!30', '2PC, deletion'), ('cOrder', r'\textsf{leveled commits}'))):
        t(r'\fill[%s] (%s,%s) rectangle +(0.16,0.14);' % (c, f(x0 + .12), f(H - .16 - .23 * i)))
        t(r'\node[anchor=west,inner sep=2pt] at (%s,%s) {%s};' % (f(x0 + .28), f(H - .09 - .23 * i), s))
    # (b) skew of the commits
    sk = skews()
    ser = []
    for c, st_ in (('idle', 'black!75,line width=0.9pt'), ('both', 'black!75,densely dashed,line width=0.9pt'), ('one', 'cSet,line width=0.9pt')):
        v = sk.get(c)
        if not v:
            continue
        pts, n, q = [], len(v), 1.0
        while q * n >= 1 and 100 * q >= .02:   # stop at the bottom of the axis
            pts.append((max(quant(v, 1 - q) if q < 1 else v[0], .003), 100 * q))
            q /= 1.35
        ser.append((st_, '%% %s %s', pts))
    if not rows('skew'):
        stand_in('skew', 'ok')
    lines_panel(t, 3.9, 0, 2.8, H, (.01, 20), (.02, 100), [(.01, '0.01'), (.1, '0.1'), (1, '1'), (10, '10')], [.1, 1, 10, 100], 'Skew of the two commits (ms)', '2PCs with more skew (\\%)',
                '(b) Natural skew', [(a, b, [(max(x, .01), y) for x, y in p]) for a, b, p in ser], 1, 1)
    for i, (st_, s) in enumerate((('black!75', 'idle'), ('black!75,densely dashed', 'both loaded'), ('cSet', 'one loaded'))):
        t(r'\draw[%s,line width=0.9pt] (%s,%s) -- +(0.25,0);' % (st_, f(5.45), f(H - .12 - .23 * i)))
        t(r'\node[anchor=west,inner sep=2pt] at (%s,%s) {%s};' % (f(5.71), f(H - .12 - .23 * i), s))
    # (c) orphans by pause
    D = (0, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000)
    pos = {d: i for i, d in enumerate(D)}
    ser = []
    FLOOR = .02                                   # log axis; 0 is drawn on its floor
    for th, st_, mk in ((0, 'cOrder,line width=0.9pt', DOT % 'cOrder'), (10, 'cOrder!60!cDeep,line width=0.9pt', SQ % 'cOrder!60!cDeep'), (100, 'cDeep,line width=0.9pt', RING % 'cDeep'),
                        (1000, 'cDeep,densely dashed,line width=0.9pt', DOT % 'cDeep')):
        pts = [(pos[d], pause('toggle', d, th)) for d in D]
        if th:                                    # a class of readers ends where it first sees no orphan; only the fast ones run along the floor
            k = next((i for i, (_, y) in enumerate(pts) if y == 0), len(pts) - 1)
            pts = pts[:k + 1]
        ser.append((st_, mk, [(x, y if y is None else max(y, FLOOR)) for x, y in pts]))
    top = 10 * math.ceil(max(y for _, _, p in ser for _, y in p) / 10 + .01)
    lines_panel(t, XC, 0, 2.8, H, (-.3, len(D) - .7), (FLOOR, top), [(pos[d], f'{d:,}') for d in (0, 1, 10, 100, 1000)], [.1, 1, 10], 'Pause $\\delta$ (ms)', 'Reads with orphan (\\%)', '(c) Pauses and slow readers', ser, 0, 1)
    t(r'\node[anchor=east,inner sep=2pt] at (%s,0) {0};' % f(XC))
    for x, y, c, s in LABELS_C:
        t(r'\node[text=%s,fill=white,anchor=west,inner sep=.6pt] at (%s,%s) {%s};' % (c, f(x), f(y), s))
    # (d) one hot group
    D2 = (0, 1, 2, 5, 10, 20, 50, 100)
    pos = {d: i for i, d in enumerate(D2)}
    ser = [('black!55,densely dashed,line width=0.9pt', '%% %s %s', [(-.3, slot('2pcd', 'direct', 0, 'last')), (7.3, slot('2pcd', 'direct', 0, 'last'))]),
           (*LS['es'], [(pos[d], slot('lev', 'direct', d, 'all' if d else 'last')) for d in D2]), (*LS['lev'], [(pos[d], slot('lev', 'direct', d, 'late' if d else 'last')) for d in D2])]
    lines_panel(t, XD, 0, 2.3, H, (-.3, 7.3), (0, 1000), [(pos[d], d) for d in (0, 1, 10, 100)], [0, 500, 1000], 'Pause $\\delta$ before every round (ms)', 'Renames per second', '(d) Price of the pause', ser, 0, 0, .53)
    for x, y, c, s in LABELS_D:
        t(r'\node[text=%s,anchor=west,align=left,inner sep=1pt] at (%s,%s) {%s};' % (c, f(x), f(y), s))
    # (e) faults: one column per way of writing, its heading says what it shows
    x0, w = 14.38, 2.65
    xb, xz, top = x0 + .57, x0 + 2.38, 1.42
    sx = lin(0, max(fault('2pc', fl) for fl, _ in FNAMES if fl != 'relay'), xb, 1.0)
    for i, (fl, lab) in enumerate(FNAMES):
        y = top - i * .27
        t(r'\node[b,anchor=east,inner sep=1pt] at (%s,%s) {%s};' % (f(xb - .05), f(y), lab.replace('-\\\\', '')))
        if fl == 'relay':                                   # a 2PC has no relay
            t(r'\node[b,anchor=west,inner sep=1.5pt] at (%s,%s) {--};' % (f(xb), f(y)))
        else:
            v = fault('2pc', fl)
            t(r'\fill[black!55] (%s,%s) rectangle (%s,%s);' % (f(xb), f(y - .085), f(sx(v)), f(y + .085)))
            t(r'\node[b,anchor=west,inner sep=1.5pt] at (%s,%s) {%.1f};' % (f(sx(v)), f(y), v))
        v = fault('lev', fl)
        t(r'\node[b,inner sep=0pt,text=cOrder] at (%s,%s) {%s};' % (f(xz), f(y), '0' if not v else f'{v:.2f}'))
    t(r'\node[anchor=base west,inner sep=0pt,text=black!65] at (%s,%s) {2PC of Citus};' % (f(xb), f(top + .27)))
    t(r'\node[anchor=base,inner sep=0pt,text=cOrder] at (%s,%s) {\textsf{leveled}};' % (f(xz), f(top + .48)))
    t(r'\node[anchor=base,inner sep=0pt,text=cOrder] at (%s,%s) {\textsf{commits}};' % (f(xz), f(top + .27)))
    t(r'\draw[black!40] (%s,%s) -- (%s,%s);' % (f(xb - .62), f(top + .19), f(xz + .32), f(top + .19)))
    t(r'\node[anchor=north,inner sep=0pt] at (%s,-0.33) {Reads with orphan (\%%)};' % f((xb + xz) / 2))
    t(r'\node[anchor=base,font=\scriptsize\bfseries,inner sep=0pt] at (%s,%s) {(e) Crashes};' % (f((xb + xz) / 2), f(H + .17)))
    return '\n'.join(x for x in t.end().split('\n') if not x.startswith('% '))


FIGS = dict(corpus=fig_corpus, cost=fig_cost, sweeps=fig_sweeps, anomalies=fig_anomalies)

if __name__ == '__main__':
    for n in sys.argv[2:] or FIGS:
        s = FIGS[n]()
        open(f'fig_{n}.tex', 'w', newline='\n').write(s + '\n')
        print(f'fig_{n}.tex')
