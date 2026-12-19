"""Random test of Proposition A.19 (takeovers): primary keys, unique keys and foreign keys to primary keys.
If no entity takes over a key value of another one, and neither the inserted entities (in J) nor the deleted ones
(in I) reference each other in a cycle, then inserting first (referenced before referencing), modifying next and
deleting last (referencing before referenced) passes only through legal states."""
import random, sys

def schema(r):
    n = r.randint(1, 3)
    S = []
    for i in range(n):
        m = r.randint(1, 3)                                  # attributes besides the primary key
        uk = [a for a in range(m) if r.random() < .35]        # unique keys on single attributes
        fk = [(a, r.randrange(n)) for a in range(m) if r.random() < .5]
        S.append((m, uk, fk))
    return S

def legal(S, D):
    for (i, k), t in D.items():
        for a, j in S[i][2]:
            if t[a] is not None and (j, t[a]) not in D:
                return False
    for i, (m, uk, fk) in enumerate(S):
        for a in uk:
            v = [t[a] for (x, k), t in D.items() if x == i and t[a] is not None]
            if len(v) != len(set(v)):
                return False
    return True

def instance(r, S, keys, vals):
    for _ in range(60):
        D = {}
        for i, (m, uk, fk) in enumerate(S):
            f = dict(fk)
            for k in range(keys):
                if r.random() < .6:
                    D[i, k] = tuple((r.choice([None] + list(range(keys))) if a in f else r.randrange(vals)) for a in range(m))
        if legal(S, D):
            return D
    return None

def topo(S, D, part):
    """order of part in which referenced entities come first, or None if there is a cycle (loops apart)"""
    left, out = set(part), []
    while left:
        ok = [e for e in left if all((j, D[e][a]) == e or (j, D[e][a]) not in left for a, j in S[e[0]][2] if D[e][a] is not None)]
        if not ok:
            return None
        out += sorted(ok); left -= set(ok)
    return out

def takeover(S, I, J):
    for i, (m, uk, fk) in enumerate(S):
        for a in uk:
            for (x, k), t in I.items():
                if x == i and t[a] is not None:
                    for (y, l), u in J.items():
                        if y == i and l != k and u[a] == t[a]:
                            return True
    return False

def main(n, seed):
    r = random.Random(seed); used = skipped = needed = 0
    while used < n:
        S = schema(r); I = instance(r, S, 4, 6); J = instance(r, S, 4, 6)
        if I is None or J is None:
            continue
        ins, dele = [e for e in J if e not in I], [e for e in I if e not in J]
        mod = [e for e in I if e in J and I[e] != J[e]]
        a, b = topo(S, J, ins), topo(S, I, dele)
        if takeover(S, I, J) or a is None or b is None:
            skipped += 1
            continue
        D = dict(I); r.shuffle(mod)
        for e in a + mod + b[::-1]:
            if e in J:
                D[e] = J[e]
            else:
                del D[e]
            assert legal(S, D), (S, I, J, e)
        assert D == J
        used += 1; needed += bool(ins or dele) and len(a + mod + b) > 2
    print(f'{used} updates within the conditions, {needed} of them with insertions or deletions and more than two entities; {skipped} outside')

if __name__ == '__main__':
    main(int(sys.argv[1]), int(sys.argv[2]))
