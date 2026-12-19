"""Which labels of the analyzer rest on the assumption that updates are fresh (Sec. 4.2 of the paper)?

Under primary keys, unique keys and foreign keys, the label "order suffices" can depend on this
assumption only if a row takes over a key value that another row of its table gives up in the same
update.  Without such a handover, every edge of the precedence graph leaves an inserted row or enters
a deleted one, so that the graph has no cycle whatever values the update writes.  With a handover, a
cycle passes through a modified row, which leaves two ways:
  key      a modified row gives up or takes over the key value.  The template modifies an attribute of
           a unique key (or of the primary key), and writes more than one row of this table
  replace  a deleted row hands its key value to an inserted row, and a modified row moves its pointer
           from a row that depends on the one to a row that depends on the other
For every template labelled "order suffices", this program lists the ways that its writes leave open.
Whether a write runs for several rows is not visible to the analyzer: sites.py prints the code of the
write sites found here, for inspection.

Usage: python -I fresh.py django|rails <app_root> <out.json>
"""
import json
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import classify as CL
import rails_constraints as RC
import rails_templates as RT


def load(kind, app):
    """Constraints, write sites and templates, as in run_django.py and run_rails.py."""
    if kind == 'django':
        import django_front as DF
        prj = DF.Project(app)
        models = DF.scan_models(prj)
        sch, refs = DF.build_schema(models)
        sites, defs, calls = DF.scan(prj, models)
        pre = DF.mutability(sites, models, sch)
    else:
        import rails_models as RM
        import rails_writes as RW
        import run_rails
        sch, _ = run_rails.load_schema(app)
        models, _, prefix, _ = RM.scan(app)
        RM.assign_tables(models, prefix, sch.tables)
        refs = RM.references(models)
        for f in sch.fks:
            if not any(r['table'] == f['table'] and r['cols'] == f['cols'] and r['ref'] == f['ref'] for r in refs):
                refs.append(dict(table=f['table'], cols=f['cols'], ref=f['ref'], ref_cols=f['ref_cols'], model=None,
                                 target=None, assoc=None, poly=False, kind='db_fk', opts={}, line=0, dependent=None))
        sites, defs, calls = RW.scan_all(app, models)
        pre, _ = RW.mutability(sites, models, sch)
        for m in models.values():                       # uniqueness validations are unique keys as well
            if getattr(m, 'table', None) in sch.tables:
                for cols, scope, cond in m.uniques:
                    if all(c.isidentifier() for c in tuple(scope) + tuple(cols)):
                        sch.add_unique(m.table, tuple(scope) + tuple(cols), partial=cond)
    cps = RC.copies(models, refs, sites, sch)
    der = RC.derived(models, refs, sites, sch)
    tps = RT.Builder(models, refs, sites, sch, defs, calls).templates()
    cps += RC.pushed(tps, refs, sch)
    kept, _ = CL.maintained(tps, [x for x in cps if x['evidence'] != 'triangle'])
    return sch, [r for r in refs if r['ref']], pre, kept, der, tps


def keys_of(t, sch):
    """Distinct unique keys of table t besides its primary key, and the primary key."""
    pk = tuple(sch.pk.get(t, ()))
    seen, out = {frozenset(pk)}, []
    for c, _ in sch.unique.get(t, ()):
        if frozenset(c) not in seen:
            seen.add(frozenset(c))
            out.append(tuple(c))
    return out, pk


def reach(start, tables, refs):
    """Tables of `tables` that start reaches through references among them (start included)."""
    if start not in tables:
        return set()
    out, todo = {start}, [start]
    while todo:
        x = todo.pop()
        for r in refs:
            if r['table'] == x and r['ref'] in tables and r['ref'] not in out:
                out.add(r['ref'])
                todo.append(r['ref'])
    return out


def depends(writes, sch, refs, pre):
    ops, mod = CL.summarize(writes)
    nulled, excluded = summarize_flags()
    out = []
    for t in sorted(ops):
        m = mod.get(t, set())
        second, pk = keys_of(t, sch)
        hit = [k for k in second + [pk] if set(k) & (m - {'*', '?'})]
        if hit:
            at = {a for k in hit for a in k}
            via = sorted({str(w.get('via')) for w in writes if w['table'] == t and w['op'] == 'modify'
                          and id(w) not in excluded and set(w['attrs']) & at})
            out.append(dict(way='key', table=t, keys=['+'.join(k) for k in hit], attrs=sorted(at & m), sites=via,
                            ops=sorted(ops[t])))
    ins = {t for t in ops if 'insert' in ops[t]}
    dele = {t for t in ops if 'delete' in ops[t]}
    for r in refs:
        R, S, fk = r['table'], r['ref'], set(r['cols'])
        m = mod.get(R, set())
        if not (fk & m or ({'*', '?'} & m and fk & set(pre.get(R, ())))) or fk <= nulled.get(R, set()):
            continue
        for t in sorted(reach(S, ins, refs) & reach(S, dele, refs)):
            second, _ = keys_of(t, sch)
            if second:
                out.append(dict(way='replace', table=t, keys=['+'.join(k) for k in second], pointer='%s.%s' % (R, '+'.join(r['cols']))))
    return ops, mod, out


def summarize_flags():
    return CL.summarize.nulled, CL.summarize.excluded


def main():
    kind, app, dst = sys.argv[1:4]
    sch, refs, pre, copies, der, tps = load(kind, app)
    res = []
    for tp in tps:
        c = CL.classify(tp['writes'], refs, copies, der, mutable=pre)
        if c is None:
            continue
        ops, mod, dep = depends(tp['writes'], sch, refs, pre)
        res.append(dict(kind=tp['kind'], origin=tp['origin'], strict=c['strict'], oneway=c['oneway'], depends=dep))
    con = [r for r in res if r['oneway'] == 'order']
    stats = dict(templates=len(res), order=len(con), depends=sum(bool(r['depends']) for r in con),
                 key=sum(any(d['way'] == 'key' for d in r['depends']) for r in con),
                 replace=sum(any(d['way'] == 'replace' for d in r['depends']) for r in con),
                 key_sites=len({s for r in con for d in r['depends'] if d['way'] == 'key' for s in d['sites']}))
    with open(dst, 'w', encoding='utf-8') as f:
        json.dump(dict(stats=stats, templates=res), f, indent=1)
    print(os.path.basename(os.path.normpath(app)), json.dumps(stats))


if __name__ == '__main__':
    main()
