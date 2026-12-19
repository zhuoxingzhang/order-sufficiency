"""Brute-force check of the statements on redundant and derived values and on hierarchies
(Theorem 3.2, Proposition A.20).

Schemas: 1-3 relations with a primary key id, nullable pointers (foreign keys to ids, also into the
same relation), own attributes, and definitions  D = g(own attributes, source attributes of the
referenced rows)  with g = identity, concatenation (injective), or an aggregate over the referencing
rows (count, any).  Entity references must be acyclic in every legal instance.

Statements checked on random updates (I, J), which may insert and delete rows:

 S1 (redundant values)   if some changed row differs in I and J only in values that are redundant in
                         every legal intermediate state, then no legal order exists
 S2 (converse)           a fresh modification update in which no definition has both a changed D and
                         a changed remote input is executed by writing every changed row before the
                         rows that it references in I
 S3 (kept reference)     if a row references s before and after a modification update that changes a
                         remote input of s, then no legal order exists (injective g)
 S4 (insert/delete)      insertions parent first and deletions child first pass only through legal
                         states if all definitions read only referenced rows
 S5 (binary)             for injective g a state is legal iff no forbidden pair (u new, v old) occurs

Run: python -I derived_check.py [rounds] [seed]
"""
import itertools
import random
import sys

NULL = None


class Schema:
    def __init__(self, rng, aggregates):
        n = rng.choice([1, 1, 2, 2, 3])
        self.rel = list(range(n))
        self.ptr = {}       # relation -> list of target relations (nullable pointers)
        self.own = {}       # relation -> number of own attributes
        self.defs = {}      # relation -> list of (own indices, [(pointer index, kind, index)])
        self.agg = {}       # relation -> list of (kind, source relation, pointer index)
        for r in self.rel:
            # relations may reference themselves and relations with a smaller number
            targets = [t for t in self.rel if t <= r]
            self.ptr[r] = [rng.choice(targets) for _ in range(rng.choice([0, 1, 1, 2]))]
            self.own[r] = rng.choice([1, 1, 2])
            self.defs[r] = []
        for r in self.rel:
            k = rng.choice([0, 1, 1, 2])
            used = set()
            for _ in range(k):
                remote = []
                for j, t in enumerate(self.ptr[r]):
                    cand = [('o', a) for a in range(self.own[t])]
                    cand += [('d', a) for a in range(len(self.defs[t]) + (1 if t == r else 0))]
                    cand = [c for c in cand if (j,) + c not in used]
                    if cand and rng.random() < .8:
                        c = rng.choice(cand)
                        used.add((j,) + c)
                        remote.append((j,) + c)
                if not remote:
                    continue
                own = [a for a in range(self.own[r]) if rng.random() < .5]
                # a definition that reads itself through a self-reference (nested paths) is allowed
                self.defs[r].append((own, remote))
        for r in self.rel:
            self.agg[r] = []
            if aggregates:
                src = [(q, j) for q in self.rel for j, t in enumerate(self.ptr[q]) if t == r]
                if src and rng.random() < .7:
                    q, j = rng.choice(src)
                    self.agg[r].append((rng.choice(['count', 'any']), q, j))


# a row: (pointers tuple, own tuple, derived tuple, aggregates tuple)
def acyclic(sch, inst):
    state = {}

    def visit(e):
        if state.get(e) == 1:
            return False
        if state.get(e) == 2:
            return True
        state[e] = 1
        r, _ = e
        for j, p in enumerate(inst[e][0]):
            if p is not NULL:
                f = (sch.ptr[r][j], p)
                if f in inst and not visit(f):
                    return False
        state[e] = 2
        return True
    return all(visit(e) for e in inst)


def define(sch, inst, e, k):
    r, _ = e
    own, remote = sch.defs[r][k]
    row = inst[e]
    val = [row[1][a] for a in own]
    for j, kind, a in remote:
        p = row[0][j]
        if p is NULL:
            val.append(NULL)
            continue
        f = inst.get((sch.ptr[r][j], p))
        if f is None:
            return 'dangling'
        x = f[1][a] if kind == 'o' else (f[2][a] if a < len(f[2]) else 'missing')
        val.append(x)
    return tuple(val) if len(val) > 1 else val[0]


def aggregate(sch, inst, e, k):
    kind, q, j = sch.agg[e[0]][k]
    rows = [row for (s, _), row in inst.items() if s == q and row[0][j] == e[1]]
    if kind == 'count':
        return len(rows)
    return any(isinstance(row[1][0], int) and row[1][0] % 2 == 1 for row in rows)


def legal(sch, inst):
    for e, row in inst.items():
        r, _ = e
        for j, p in enumerate(row[0]):
            if p is not NULL and (sch.ptr[r][j], p) not in inst:
                return False
    if not acyclic(sch, inst):
        return False
    for e, row in inst.items():
        r, _ = e
        for k in range(len(sch.defs[r])):
            if row[2][k] != define(sch, inst, e, k):
                return False
        for k in range(len(sch.agg[r])):
            if row[3][k] != aggregate(sch, inst, e, k):
                return False
    return True


def topo(sch, rows):
    """Entities, referenced ones first, for pointer maps rows: e -> pointers (acyclic)."""
    out, seen = [], set()

    def visit(e):
        if e in seen:
            return
        seen.add(e)
        for j, p in enumerate(rows[e][0]):
            if p is not NULL and (sch.ptr[e[0]][j], p) in rows:
                visit((sch.ptr[e[0]][j], p))
        out.append(e)
    for e in rows:
        visit(e)
    return out


def complete(sch, base):
    """Fill in the derived values of an instance given pointers and own attributes."""
    inst = {}
    for e in topo(sch, base):
        r, _ = e
        row = base[e]
        inst[e] = (row[0], row[1], (), ())
        der = []
        for k in range(len(sch.defs[r])):
            der.append(define(sch, inst, e, k))
            inst[e] = (row[0], row[1], tuple(der), ())
    for e in list(inst):
        row = inst[e]
        inst[e] = row[:3] + (tuple(aggregate(sch, inst, e, k) for k in range(len(sch.agg[e[0]]))),)
    return inst


def random_base(sch, rng, n):
    base, ids = {}, {r: [] for r in sch.rel}
    for i in range(n):
        r = rng.choice(sch.rel)
        ids[r].append(i)
        ptr = []
        for t in sch.ptr[r]:
            c = [x for x in ids[t] if x != i]
            ptr.append(rng.choice(c) if c and rng.random() < .8 else NULL)
        base[(r, i)] = (tuple(ptr), tuple(rng.randrange(4) for _ in range(sch.own[r])))
    return base


def mutate(sch, rng, base, insdel, fresh_from):
    new = dict(base)
    ents = list(base)
    nxt = [fresh_from]

    def fresh():
        nxt[0] += 1
        return nxt[0]
    for e in rng.sample(ents, min(len(ents), rng.choice([1, 1, 2, 2, 3]))):
        ptr, own = new[e]
        what = rng.random()
        if what < .45 and ptr:
            j = rng.randrange(len(ptr))
            c = [x for (r, x) in ents if r == sch.ptr[e[0]][j] and (r, x) != e]
            p = list(ptr)
            p[j] = rng.choice(c + [NULL])
            new[e] = (tuple(p), own)
        else:
            a = rng.randrange(len(own))
            o = list(own)
            o[a] = fresh() if rng.random() < .8 else rng.randrange(4)
            new[e] = (ptr, tuple(o))
    if insdel:
        for _ in range(rng.choice([0, 1, 2])):
            r = rng.choice(sch.rel)
            i = fresh()
            ptr = []
            for t in sch.ptr[r]:
                c = [x for (s, x) in new if s == t]
                ptr.append(rng.choice(c) if c and rng.random() < .8 else NULL)
            new[(r, i)] = (tuple(ptr), tuple(rng.randrange(4) for _ in range(sch.own[r])))
        for e in rng.sample(ents, min(len(ents), rng.choice([0, 1, 2]))):
            if e in new:
                del new[e]
    # drop rows with dangling pointers until closed
    changed = True
    while changed:
        changed = False
        for e in list(new):
            if any(p is not NULL and (sch.ptr[e[0]][j], p) not in new for j, p in enumerate(new[e][0])):
                del new[e]
                changed = True
    return new


def state(I, J, T):
    out = {}
    for e in set(I) | set(J):
        src = J if e in T else I
        if e in src:
            out[e] = src[e]
    return out


def redundant(sch, K, e, names, dom):
    """Is K[e] on the positions names = [(part, index)] redundant: does no other legal instance
    differ from K only there?  dom gives candidate values."""
    row = K[e]
    for vals in itertools.product(dom, repeat=len(names)):
        new = [list(x) for x in row]
        for (part, i), v in zip(names, vals):
            new[part][i] = v
        new = tuple(tuple(x) for x in new)
        if new != row:
            L = dict(K)
            L[e] = new
            if legal(sch, L):
                return False
    return True


def main():
    rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 20000
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    rng = random.Random(seed)
    cnt = dict.fromkeys(['updates', 'exec', 'S1', 'S2', 'S3', 'S4ins', 'S4del', 'S5', 'noexec',
                         'noexec_S1', 'noexec_S3'], 0)
    for it in range(rounds):
        aggregates = rng.random() < .4
        sch = Schema(rng, aggregates)
        base = random_base(sch, rng, rng.choice([2, 3, 4, 5]))
        insdel = rng.random() < .5
        I = complete(sch, base)
        nb = mutate(sch, rng, base, insdel, 100)
        test = {e: (nb[e][0], nb[e][1], (), ()) for e in nb}
        if not acyclic(sch, test):
            continue
        J = complete(sch, nb)
        assert legal(sch, I) and legal(sch, J), 'generator'
        ch = [e for e in set(I) | set(J) if I.get(e) != J.get(e)]
        if not ch or len(ch) > 6:
            continue
        cnt['updates'] += 1
        ok = {}
        for k in range(len(ch) + 1):
            for T in itertools.combinations(ch, k):
                ok[frozenset(T)] = legal(sch, state(I, J, T))
        # reachable legal states by single writes
        reach = {frozenset()}
        for k in range(len(ch)):
            for T in [t for t in reach if len(t) == k]:
                for e in ch:
                    if e not in T and ok[T | {e}]:
                        reach.add(T | {e})
        executable = frozenset(ch) in reach
        cnt['exec' if executable else 'noexec'] += 1
        mod = set(I) == set(J)
        has_agg = any(sch.agg[r] for r in sch.rel)
        # S1 -------------------------------------------------------------------------------------
        s1 = False
        for e in ch:
            if e in I and e in J:
                names = [(part, i) for part in range(4) for i in range(len(I[e][part]))
                         if I[e][part][i] != J[e][part][i]]
                if any(part == 0 for part, _ in names) or len(names) > 2:
                    # values outside the candidate domain matter for pointers; keep to others
                    if any(part == 0 for part, _ in names):
                        continue
                dom = set()
                for part, i in names:
                    for X in (I, J):
                        for f, row in X.items():
                            for p2 in range(1, 4):
                                dom.update(row[p2])
                dom |= {'other', 0, 1, 2}
                if len(names) > 2:
                    continue
                allred = all(redundant(sch, state(I, J, T), e, names, dom) for T, v in ok.items() if v)
                if allred:
                    s1 = True
                    break
        if s1:
            cnt['S1'] += 1
            assert not executable, ('S1', sch.__dict__, I, J)
        if not executable and s1:
            cnt['noexec_S1'] += 1
        if has_agg:
            continue
        # S3 -------------------------------------------------------------------------------------
        s3 = False
        if mod:
            for e in I:
                r = e[0]
                for own, remote in sch.defs[r]:
                    for j, kind, a in remote:
                        p, p2 = I[e][0][j], J[e][0][j]
                        if p is not NULL and p == p2:
                            f = (sch.ptr[r][j], p)
                            part = 1 if kind == 'o' else 2
                            if I[f][part][a] != J[f][part][a]:
                                s3 = True
            if s3:
                cnt['S3'] += 1
                assert not executable, ('S3', sch.__dict__, I, J)
                cnt['noexec_S3'] += 1
        # S2 -------------------------------------------------------------------------------------
        if mod:
            bad, fresh = False, True
            for r in sch.rel:
                for k, (own, remote) in enumerate(sch.defs[r]):
                    dch = any(I[e][2][k] != J[e][2][k] for e in I if e[0] == r)
                    for j, kind, a in remote:
                        t = sch.ptr[r][j]
                        part = 1 if kind == 'o' else 2
                        col = {I[f][part][a] for f in I if f[0] == t}
                        sch_changed = [f for f in I if f[0] == t and I[f][part][a] != J[f][part][a]]
                        if any(J[f][part][a] in col for f in sch_changed):
                            fresh = False
                        if dch and sch_changed:
                            bad = True
            if fresh and not bad:
                cnt['S2'] += 1
                order = [e for e in reversed(topo(sch, I)) if e in ch]
                T = frozenset()
                for e in order:
                    T = T | {e}
                    assert ok[T], ('S2', sch.__dict__, I, J, order)
                assert executable
        # S4 -------------------------------------------------------------------------------------
        if all(e in J and I[e] == J[e] for e in I) and len(J) > len(I):
            cnt['S4ins'] += 1
            T = frozenset()
            for e in [e for e in topo(sch, J) if e in ch]:
                T = T | {e}
                assert ok[T], ('S4ins', sch.__dict__, I, J)
        if all(e in I and I[e] == J[e] for e in J) and len(I) > len(J):
            cnt['S4del'] += 1
            T = frozenset()
            for e in [e for e in reversed(topo(sch, I)) if e in ch]:
                T = T | {e}
                assert ok[T], ('S4del', sch.__dict__, I, J)
        # S5 -------------------------------------------------------------------------------------
        # forbidden pairs without the acyclicity requirement: legality up to cycles
        pairs = set()
        for u in ch:
            for v in ch:
                if u != v and not pair_ok(sch, I, J, u, v):
                    pairs.add((v, u))
        for T, v in ok.items():
            viol = any(a not in T and b in T for a, b in pairs)
            st = state(I, J, T)
            lg = legal_nocycle(sch, st)
            assert lg == (not viol), ('S5', sch.__dict__, I, J, T, pairs)
        cnt['S5'] += 1
    print(cnt)


def row_ok(sch, inst, e):
    """Constraints that the row e needs from the rows that it references."""
    r, _ = e
    row = inst[e]
    for j, p in enumerate(row[0]):
        if p is not NULL and (sch.ptr[r][j], p) not in inst:
            return False
    return all(row[2][k] == define(sch, inst, e, k) for k in range(len(sch.defs[r])))


def legal_nocycle(sch, inst):
    return all(row_ok(sch, inst, e) for e in inst)


def need_ok(sch, row, e, f, frow):
    """May the version row of e coexist with the version frow of the entity f that it references?"""
    r, _ = e
    for j, p in enumerate(row[0]):
        if p is not NULL and (sch.ptr[r][j], p) == f:
            if frow is None:
                return False
    for k, (own, remote) in enumerate(sch.defs[r]):
        want = row[2][k]
        parts = list(want) if len(own) + len(remote) > 1 else [want]
        for pos, (j, kind, a) in enumerate(remote):
            p = row[0][j]
            if p is not NULL and (sch.ptr[r][j], p) == f:
                x = frow[1][a] if kind == 'o' else frow[2][a]
                if parts[len(own) + pos] != x:
                    return False
    return True


def pair_ok(sch, I, J, u, v):
    """u new and v old may coexist (either may be absent)."""
    nu, ov = J.get(u), I.get(v)
    if nu is not None and not need_ok(sch, nu, u, v, ov):
        return False
    if ov is not None and not need_ok(sch, ov, v, u, nu):
        return False
    return True


if __name__ == '__main__':
    main()
