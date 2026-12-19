"""How many rounds do leveled commits need for the templates of the ten applications?

Every table lies on a shard of its own.  For a template labelled "order suffices", the precedence graph at the
level of tables has one node per table and operation and, for every reference R.P -> S.L between two written
tables, the edges
  insert S -> insert R,  insert S -> modify R and modify R -> delete S (if P is modified),  delete R -> delete S
The number of rounds is the number of nodes on a longest path (Section 5.3 of the paper).

Usage: python -I rounds.py <out directory>
"""
import gzip
import json
import os
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import classify as CL  # noqa: E402

APPS = ('PostHog', 'chatwoot', 'discourse', 'instructure', 'makeplane', 'mastodon', 'openedx', 'saleor', 'spree', 'zulip')


def rounds(t):
    ops, mod = CL.summarize(t['writes'])
    E = defaultdict(set)
    for req, kind, r, s, col in (x[:5] for x in t['reasons'] if len(x) >= 5):
        if kind not in ('reference', 'copy'):
            continue
        ro, so = ops.get(r, set()), ops.get(s, set())
        moved = 'modify' in ro and bool({'*', '?'} & mod.get(r, set()) or set(str(col).split(',')) & mod.get(r, set()))
        if 'insert' in so:
            for o in ('insert', 'modify') if moved else ('insert',):
                if o in ro:
                    E[('insert', s)].add((o, r))
        if 'delete' in so:
            for o in ('delete', 'modify') if moved else ('delete',):
                if o in ro:
                    E[(o, r)].add(('delete', s))
    memo = {}

    def depth(v, path=()):
        if v in path:
            return 0
        if v not in memo:
            memo[v] = 1 + max((depth(w, path + (v,)) for w in E.get(v, ())), default=0)
        return memo[v]
    return max((depth(v) for v in list(E)), default=1)


def main():
    tot = Counter()
    for a in APPS:
        d = json.load(gzip.open(os.path.join(sys.argv[1], a + '.json.gz'), 'rt', encoding='utf-8'))
        c = Counter()
        for t in d['templates']:
            if t['oneway'] != 'order':
                continue
            c[rounds(t)] += 1
        tot += c
        print('%-12s' % a, dict(sorted(c.items())))
    n = sum(tot.values())
    print('all', n, dict(sorted(tot.items())))
    acc = 0
    for k in sorted(tot):
        acc += tot[k]
        print('at most %d rounds: %.1f%%' % (k, 100 * acc / n))


if __name__ == '__main__':
    main()
