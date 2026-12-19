"""Lemma A.8: condition (4) of Theorem 3.6 over all elementary FDs of the closure equals condition (4) over the
FDs of a left-reduced cover, and the condition for fresh updates equals the test of the declared FDs.  Random FD sets.
"""
import itertools, random
def clo(X, F):
    X = set(X); ch = True
    while ch:
        ch = False
        for Y, A in F:
            if Y <= X and A not in X: X.add(A); ch = True
    return frozenset(X)
def reduce(F):
    G = []
    for Y, A in F:
        if A in Y: continue
        Y = set(Y)
        for y in sorted(Y):
            if A in clo(Y - {y}, F): Y.discard(y)
        G.append((frozenset(Y), A))
    return G
random.seed(1); n = viol = viol2 = 0
for trial in range(60000):
    U = range(random.choice([3, 4, 5, 6])); k = random.randint(0, 5)
    F = []
    for _ in range(k):
        Y = frozenset(random.sample(U, random.randint(0 if random.random() < .1 else 1, min(3, len(U)))))
        F.append((Y, random.choice(U)))
    # a primary key: some minimal key
    keys = [frozenset(X) for r in range(len(U) + 1) for X in itertools.combinations(U, r) if clo(X, F) == frozenset(U)]
    mk = [K for K in keys if not any(L < K for L in keys)]
    PK = random.choice(mk)
    Fz = set(PK) | {u for u in U if random.random() < .5}
    el = []
    for r in range(len(U) + 1):
        for X in itertools.combinations(U, r):
            X = frozenset(X); c = clo(X, F)
            for A in c - X:
                if all(A not in clo(X - {x}, F) for x in X): el.append((X, A))
    sup = lambda X: clo(X, F) == frozenset(U)
    c4 = all(X <= Fz and (sup(X) or A in Fz) for X, A in el)
    G = reduce(F)
    assert all((Y, A) in el for Y, A in G), (F, G)
    c4r = all(Y <= Fz and (sup(Y) or A in Fz) for Y, A in G)
    assert c4 == c4r, (F, Fz, c4, c4r)
    f = all(sup(X) or A in Fz for X, A in el)
    fr = all(sup(Y) or A in Fz for Y, A in F if A not in Y)
    assert f == fr, (F, Fz)
    # the unique minimum freeze
    m1 = set(PK) | {x for X, A in el for x in X} | {A for X, A in el if not sup(X)}
    m2 = set(PK) | {x for X, A in G for x in X} | {A for X, A in G if not sup(X)}
    assert m1 == m2
    n += 1; viol += not c4; viol2 += not f
print(n, 'cases,', viol, 'violate (4),', viol2, 'violate the fresh condition; all agree')
