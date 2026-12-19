"""Random test of Proposition 5.5 (protected readers) and Corollaries A.30 and A.31: leveled commits with pauses and replicas.
A reader is safe if the entities that it sees new are closed under predecessors of the precedence graph."""
import random, sys

def levels(r):
    n, m = r.randint(2, 8), r.randint(1, 4)
    sh = [r.randrange(m) for _ in range(n)]
    E = [(a, b) for b in range(n) for a in range(b) if r.random() < .35]         # acyclic: a must come before b
    lam = [0] * n
    for b in range(n):
        lam[b] = max([0] + [lam[a] + (sh[a] != sh[b]) for a, x in E if x == b])
    return n, m, sh, E, lam

def run(r, mode):
    """mode: wait (rounds wait for all copies), lag (pause instead of the wait), drift (clocks at different rates)"""
    n, m, sh, E, lam = levels(r)
    d = 1 + max(lam)
    delta = r.choice([0, 1, 2, 5]) if mode == 'wait' else r.choice([1, 2, 5])
    lagmax = 0 if mode == 'drift' else r.choice([0, .5, 1])
    rho = .02 if mode == 'drift' else 0
    pause = delta + (lagmax if mode == 'lag' else 0)
    if mode == 'drift':
        pause = delta / (1 + rho * r.random())                       # the writer's clock may run fast
    copies = r.randint(1, 3)
    start, app = r.random(), {}
    for i in range(d):
        ack = start
        for h in range(m):
            c = start + r.random()                                     # commit of this round on shard h
            for k in range(copies):
                prev = app.get((i - 1, h, k), 0)
                app[i, h, k] = max(prev, c + (0 if k == 0 else r.random() * lagmax))
                ack = max(ack, app[i, h, k] if mode != 'lag' else c)
        start = ack + pause
    end = start + 1
    sees = lambda e, k, t: app[lam[e], sh[e], k] <= t
    closed = lambda T: all(a in T for a, b in E if b in T)
    T = set()                                                          # reverse reader: later rounds first
    t = r.random() * end
    for i in reversed(range(d)):
        for h in r.sample(range(m), m):
            k = r.randrange(copies); t += r.random() * r.choice([.01, .3, 2])
            T |= {e for e in range(n) if lam[e] == i and sh[e] == h and sees(e, k, t)}
    if mode != 'drift' and not closed(T):
        return 'reverse reader'
    if delta:                                                          # fast reader: every shard once within less than delta
        T, t0 = set(), r.random() * end
        span = delta * (1 - 2 * rho) / (1 - rho * r.random()) if rho else delta
        for h in r.sample(range(m), m):
            k = r.randrange(copies); t = t0 + r.random() * span * .999999
            T |= {e for e in range(n) if sh[e] == h and sees(e, k, t)}
        if not closed(T):
            return 'fast reader'
        T, t0 = set(), r.random() * end                                # control: a reader that is too slow
        for h in r.sample(range(m), m):
            t = t0 + r.random() * 4 * span
            T |= {e for e in range(n) if sh[e] == h and sees(e, r.randrange(copies), t)}
        return None if closed(T) else 'slow'
    return None

def main(n, seed):
    r = random.Random(seed)
    for mode in ('wait', 'lag', 'drift'):
        out = {}
        for _ in range(n):
            x = run(r, mode); out[x] = out.get(x, 0) + 1
        assert not set(out) - {None, 'slow'}, (mode, out)
        print(mode, 'protected readers always safe;', out.get('slow', 0), 'of', n, 'slow readers saw an illegal state')

if __name__ == '__main__':
    main(int(sys.argv[1]), int(sys.argv[2]))
