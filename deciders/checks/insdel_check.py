"""Brute-force checks of Proposition 5.2 (insdel) and of a part of Proposition A.19 (takeover).

 insdel    an update that only inserts (deletes) is executable iff its entities can be assigned witnesses
           through which they do not reference each other in a cycle, loops apart (arbitrary INDs, FDs)
 takeover  under primary keys, unique keys and foreign keys to primary keys, an update (insertions, deletions,
           modifications) in which no entity takes over a key value of another and whose inserted (deleted)
           entities do not reference each other in a cycle is executable: inserted, parents first, then modified,
           then deleted, children first

Run: python -I insdel_check.py [rounds] [seed]
"""
import itertools, random, sys


def inds_ok(inst, inds):
    for (r, X, s, Y) in inds:
        have = {tuple(t[y] for y in Y) for (q, _), t in inst.items() if q == s}
        for (q, _), t in inst.items():
            if q == r:
                v = tuple(t[x] for x in X)
                if None not in v and v not in have: return False
    return True


def fds_ok(inst, fds):
    for (r, X, A) in fds:
        m = {}
        for (q, _), t in inst.items():
            if q == r:
                k = tuple(t[x] for x in X)
                if None in k: continue
                if m.setdefault(k, t[A]) != t[A]: return False
    return True


def executable(I, J, legal):
    ch = [e for e in set(I) | set(J) if I.get(e) != J.get(e)]
    seen = set()
    def go(done, st):
        if len(done) == len(ch): return True
        if done in seen: return False
        seen.add(done)
        for e in ch:
            if e in done: continue
            s2 = dict(st)
            if e in J: s2[e] = J[e]
            else: s2.pop(e, None)
            if legal(s2) and go(done | {e}, s2): return True
        return False
    return go(frozenset(), dict(I)), ch


def acyclic_witnesses(J, new, inds):
    """greedy: write any entity all of whose INDs have a witness among the old and the written ones or itself"""
    cur = {e: t for e, t in J.items() if e not in new}
    rest = set(new)
    while rest:
        for e in rest:
            t = J[e]; ok = True
            for (r, X, s, Y) in inds:
                if e[0] != r: continue
                v = tuple(t[x] for x in X)
                if None in v: continue
                w = [f for f, u in list(cur.items()) + [(e, t)] if f[0] == s and tuple(u[y] for y in Y) == v]
                if not w: ok = False; break
            if ok: break
        else: return False
        cur[e] = J[e]; rest.discard(e)
    return True


def assignment_exists(J, new, inds):
    """the statement itself: some choice of witnesses without a cycle other than loops"""
    need = []
    for e in new:
        for (r, X, s, Y) in inds:
            if e[0] != r: continue
            v = tuple(J[e][x] for x in X)
            if None in v: continue
            need.append((e, [f for f, u in J.items() if f[0] == s and tuple(u[y] for y in Y) == v]))
    tot = 1
    for _, w in need: tot *= len(w)
    if tot > 3000: return None
    for choice in itertools.product(*[w for _, w in need]):
        g = {e: set() for e in new}
        for (e, _), f in zip(need, choice):
            if f in g and f != e: g[e].add(f)
        left = set(new); go = True
        while go:
            go = False
            for e in list(left):
                if not (g[e] & left): left.discard(e); go = True
        if not left: return True
    return False


def insdel(rng):
    nrel = rng.choice([1, 2, 2, 3]); ar = [rng.choice([2, 3]) for _ in range(nrel)]
    fds = [(r, (0,), a) for r in range(nrel) for a in range(1, ar[r])]
    if rng.random() < .3:
        r = rng.randrange(nrel)
        if ar[r] == 3: fds.append((r, (1,), 2))
    inds = []
    for _ in range(rng.choice([1, 2, 3])):
        r, s = rng.randrange(nrel), rng.randrange(nrel); k = rng.choice([1, 1, 2]); k = min(k, ar[r], ar[s])
        inds.append((r, tuple(rng.sample(range(ar[r]), k)), s, tuple(rng.sample(range(ar[s]), k))))
    legal = lambda L: inds_ok(L, inds) and fds_ok(L, fds)
    J = {}
    for _ in range(rng.choice([3, 4, 5, 6])):
        r = rng.randrange(nrel); t = tuple(rng.randrange(3) for _ in range(ar[r]))
        J[(r, t[0])] = t
    if not legal(J): return None
    es = list(J); n = rng.randint(1, len(es)); new = set(rng.sample(es, n))
    I = {e: t for e, t in J.items() if e not in new}
    if not legal(I): return None
    a = assignment_exists(J, new, inds)
    if a is None: return None
    x, _ = executable(I, J, legal); y, _ = executable(J, I, legal)
    assert x == a == y == acyclic_witnesses(J, new, inds), (I, J, inds, fds, x, y, a)
    return a


def takeover(rng):
    nrel = rng.choice([1, 2, 2, 3]); ptr = [[rng.randrange(nrel) for _ in range(rng.choice([0, 1, 2]))] for _ in range(nrel)]
    uq = [rng.random() < .5 for _ in range(nrel)]           # unique key on the last attribute, or on (pointer 1, last)
    comp = [uq[r] and ptr[r] and rng.random() < .4 for r in range(nrel)]
    ar = [1 + len(ptr[r]) + 1 for r in range(nrel)]
    fds = []
    for r in range(nrel):
        fds += [(r, (0,), a) for a in range(1, ar[r])]
        if uq[r]: fds.append((r, ((1, ar[r] - 1) if comp[r] else (ar[r] - 1,)), 0))
    inds = [(r, (1 + j,), t, (0,)) for r in range(nrel) for j, t in enumerate(ptr[r])]
    legal = lambda L: inds_ok(L, inds) and fds_ok(L, fds)
    def rnd(ids):
        L = {}
        for r in range(nrel):
            for i in ids[r]:
                L[(r, i)] = (i,) + tuple(rng.choice([None] + [k for k in range(4)]) if rng.random() < .9 else None for _ in ptr[r]) + (rng.randrange(6),)
        return L
    I = rnd([rng.sample(range(4), rng.randint(0, 3)) for _ in range(nrel)])
    if not legal(I): return None
    J = dict(I)
    for e in list(J):
        u = rng.random()
        if u < .25: del J[e]
        elif u < .6:
            t = list(J[e]); r = e[0]; a = rng.randrange(1, ar[r])
            t[a] = rng.choice([None, 0, 1, 2, 3]) if a < ar[r] - 1 else rng.randrange(6); J[e] = tuple(t)
    for r in range(nrel):
        for i in range(4):
            if (r, i) not in I and rng.random() < .35:
                J[(r, i)] = (i,) + tuple(rng.choice([None, 0, 1, 2, 3]) for _ in ptr[r]) + (rng.randrange(6),)
    if not legal(J) or I == J: return None
    # no takeover of a unique key value
    for r in range(nrel):
        if uq[r]:
            U = (1, ar[r] - 1) if comp[r] else (ar[r] - 1,)
            for e, t in J.items():
                for f, u in I.items():
                    if e[0] == f[0] == r and e != f:
                        v = tuple(t[a] for a in U)
                        if None not in v and v == tuple(u[a] for a in U): return None
    ins, dele = [e for e in J if e not in I], [e for e in I if e not in J]
    def order(S, L):                                        # parents first; None if cyclic
        left, out = set(S), []
        while left:
            for e in left:
                if all((t, L[e][1 + j]) not in left or (t, L[e][1 + j]) == e for j, t in enumerate(ptr[e[0]]) if L[e][1 + j] is not None): break
            else: return None
            out.append(e); left.discard(e)
        return out
    a, b = order(ins, J), order(dele, I)
    if a is None or b is None: return None
    mod = [e for e in I if e in J and I[e] != J[e]]; rng.shuffle(mod)
    st = dict(I)
    for e in a + mod + b[::-1]:
        if e in J: st[e] = J[e]
        else: del st[e]
        assert legal(st), (I, J, e, inds, fds)
    assert st == J
    return (len(a), len(mod), len(b))


if __name__ == '__main__':
    rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 300000
    rng = random.Random(int(sys.argv[2]) if len(sys.argv) > 2 else 1)
    yes = no = tk = mixed = 0
    for _ in range(rounds):
        r = insdel(rng)
        if r is True: yes += 1
        elif r is False: no += 1
        r = takeover(rng)
        if r: tk += 1; mixed += all(r)
    print(f'insdel: {yes} executable, {no} not; takeover: {tk} updates, {mixed} with insertions, modifications and deletions; all as stated')
