"""Code of the write sites that fresh.py found, for inspection.

Usage: python -I sites.py <app_root> <fresh.json> [context lines]
Prints, for every write site that modifies a key attribute in a template labelled "order suffices", the
table, its keys, the attributes, the number of templates and the code around the site.
"""
import json
import os
import re
import sys


def main():
    app, src = sys.argv[1:3]
    ctx = int(sys.argv[3]) if len(sys.argv) > 3 else 8
    sites = {}
    for t in json.load(open(src, encoding='utf-8'))['templates']:
        if t['oneway'] != 'order':
            continue
        for d in t['depends']:
            for s in d.get('sites', ()):
                x = sites.setdefault((d['table'], s), dict(keys=set(), attrs=set(), ops=set(), origins=[]))
                x['keys'] |= set(d['keys'])
                x['attrs'] |= set(d['attrs'])
                x['ops'] |= set(d['ops'])
                x['origins'].append(t['origin'])
    for (table, s), x in sorted(sites.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        print('\n#### %s | keys %s | attrs %s | ops %s | %d templates, e.g. %s\n  at %s' % (
            table, ' ; '.join(sorted(x['keys'])), ','.join(sorted(x['attrs'])), ','.join(sorted(x['ops'])), len(x['origins']), x['origins'][0], s))
        m = re.match(r'(?:\S+ )?(\S+?):(\d+)$', s)
        f = os.path.join(app, m.group(1)) if m else None
        if not f or not os.path.exists(f):
            continue
        lines = open(f, encoding='utf-8', errors='replace').read().splitlines()
        n = int(m.group(2))
        for i in range(max(1, n - ctx), min(len(lines), n + ctx // 2) + 1):
            print('%s%5d %s' % ('>' if i == n else ' ', i, lines[i - 1][:170]))


if __name__ == '__main__':
    main()
