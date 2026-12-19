"""Theorem 4.4 (a) on random updates: if the constraints are FDs and INDs whose right sides contain keys, and no relation
references itself through a chain of INDs, then a fresh modification update needs atomic visibility if and only if it
changes a redundant value (Definition 3.1).

Both sides are evaluated from their definitions, without precedence graphs: the left one by a search through the legal
intermediate states, the right one by trying every other value for the changed attributes of an entity.

usage: python converse_check.py SEED UPDATES
"""
import itertools
import random
import sys
from collections import Counter

ARITY = {'S': 3, 'R': 4, 'T': 3}          # attribute 0 is the primary key
NEW = (7, 8, 9)                           # values that occur in no initial instance


def legal(state, fds, inds):
    by = {}
    for (rel, _), t in state.items():
        by.setdefault(rel, []).append(t)
    for rel, ts in by.items():
        for X, a in fds[rel]:
            seen = {}
            for t in ts:
                if seen.setdefault(tuple(t[x] for x in X), t[a]) != t[a]:
                    return False
    for r, X, s, Y in inds:
        right = {tuple(t[y] for y in Y) for t in by.get(s, ())}
        if any(tuple(t[x] for x in X) not in right for t in by.get(r, ())):
            return False
    return True


def random_schema(rnd):
    fds = {rel: [((0,), a) for a in range(1, n)] for rel, n in ARITY.items()}
    keys = {rel: [0] for rel in ARITY}
    for rel, n in ARITY.items():
        if rnd.random() < .35:                                      # a second key
            k = rnd.randrange(1, n)
            keys[rel].append(k)
            fds[rel] += [((k,), a) for a in range(n) if a != k]
        for _ in range(rnd.choice((0, 0, 1, 2))):                   # other FDs
            X = tuple(rnd.sample(range(1, n), rnd.choice((1, 1, 2))))
            rest = [a for a in range(1, n) if a not in X]
            if rest:
                fds[rel].append((X, rnd.choice(rest)))
    inds = []
    for r, s, p in (('R', 'S', .9), ('R', 'S', .35), ('T', 'R', .5), ('T', 'S', .3)):
        if rnd.random() < p:
            key = rnd.choice(keys[s])
            more = [y for y in range(ARITY[s]) if y != key]
            Y = [key] + rnd.sample(more, min(rnd.choice((0, 1, 1, 2)), len(more), ARITY[r] - 1))
            inds.append((r, tuple(rnd.sample(range(ARITY[r]), len(Y))), s, tuple(Y)))
    return fds, inds


def fill(rnd, sizes, inds, only_new, old=None):
    """A random candidate for an instance, or for the result of an update of the instance old."""
    state = {}
    for rel in 'SRT':
        for k in range(sizes[rel]):
            t = [k] + [rnd.randrange(2) for _ in range(ARITY[rel] - 1)]
            if old is not None:
                o = old[rel, k]
                for a in range(1, ARITY[rel]):
                    t[a] = o[a] if rnd.random() < .5 else rnd.choice(NEW if (rel, a) in only_new else (0, 1) + NEW)
            for r, X, s, Y in inds:
                if r == rel and sizes[s] and rnd.random() < .93:
                    w = state[s, rnd.randrange(sizes[s])]
                    if old is not None and rnd.random() < .6:       # keep the witness
                        for k2 in range(sizes[s]):
                            if all(old[rel, k][x] == old[s, k2][y] for x, y in zip(X, Y)):
                                w = state[s, k2]
                    for x, y in zip(X, Y):
                        if x:
                            t[x] = w[y]
            state[rel, k] = tuple(t)
    return state


def executable(I, J, changed, ok):
    reach, todo = {frozenset()}, [frozenset()]
    while todo:
        T = todo.pop()
        for e in changed:
            U = T | {e}
            if U not in reach and ok[U][0]:
                reach.add(U)
                todo.append(U)
    return frozenset(changed) in reach


def redundant(state, e, N, a, fds, inds):
    values = sorted({v for t in state.values() for v in t} | {99})
    for vs in itertools.product(values, repeat=len(N)):
        t = list(state[e])
        for n, v in zip(N, vs):
            t[n] = v
        if t[a] != state[e][a] and legal({**state, e: tuple(t)}, fds, inds):
            return False
    return True


def changes_redundant_value(I, J, changed, ok, fds, inds):
    for e in changed:
        N = [a for a in range(len(I[e])) if I[e][a] != J[e][a]]
        before = [s for T, (good, s) in ok.items() if good and e not in T]
        for a in N:
            if all(redundant(s, e, N, a, fds, inds) for s in before):
                return True
    return False


def main(seed, updates):
    rnd = random.Random(seed)
    count, done = Counter(), 0
    while done < updates:
        fds, inds = random_schema(rnd)
        only_new = {(rel, x) for rel in ARITY for X, _ in fds[rel] for x in X} | {(s, y) for _, _, s, Y in inds for y in Y}
        used = {r for r, *_ in inds} | {s for _, _, s, _ in inds}
        kind = ('primary keys', 'FDs')[any(len(f) > ARITY[r] - 1 for r, f in fds.items())] + (' and INDs' if inds else ' only') + ':'
        for _ in range(40):
            sizes = {rel: rnd.choice((1, 2, 2, 3)) if rel in used or rel == 'R' else 0 for rel in 'SRT'}
            I = fill(rnd, sizes, inds, only_new)
            if not legal(I, fds, inds):
                continue
            column = {}
            for (rel, _), t in I.items():
                for a, v in enumerate(t):
                    column.setdefault((rel, a), set()).add(v)
            for _ in range(8):
                J = fill(rnd, sizes, inds, only_new, I)
                changed = [e for e in I if I[e] != J[e]]
                if not 1 < len(changed) < 6 or not legal(J, fds, inds):
                    continue
                if any(I[e][a] != J[e][a] and (e[0], a) in only_new and J[e][a] in column[e[0], a]
                       for e in changed for a in range(len(I[e]))):
                    continue                                        # not fresh
                ok = {}
                for k in range(len(changed) + 1):
                    for T in itertools.combinations(changed, k):
                        s = {e: J[e] if e in T else I[e] for e in I}
                        ok[frozenset(T)] = (legal(s, fds, inds), s)
                left = not executable(I, J, changed, ok)
                right = changes_redundant_value(I, J, changed, ok, fds, inds)
                done += 1
                count[kind, 'needs atomic visibility' if left else 'has a legal order'] += 1
                assert left == right, (fds, inds, I, J)
    for k, v in sorted(count.items()):
        print(v, *k)
    print(done, 'updates, no exception')


if __name__ == '__main__':
    main(int(sys.argv[1]), int(sys.argv[2]))
