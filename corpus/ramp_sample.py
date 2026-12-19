"""Draw N query sites per application from the result of ramp_sites.py and print them with their context, to check by hand
that each of them reads a table that one of the 76 templates writes.

usage: python -I ramp_sample.py SENTRY_SRC GITLAB_SRC SITES_JSON N SEED
"""
import json, os, random, sys

src = {'Sentry': sys.argv[1], 'GitLab': sys.argv[2]}
sites, n, rnd = json.load(open(sys.argv[3], encoding='utf-8')), int(sys.argv[4]), random.Random(int(sys.argv[5]))
for app in ('Sentry', 'GitLab'):
    for i, (model, path, line, call) in enumerate(sorted(rnd.sample(sites[app]['sites'], n)), 1):
        text = open(os.path.join(src[app], path), encoding='utf-8').read().split('\n')
        print(f'--- {app[0]}{i:02d} {model} .{call}  {path}:{line}')
        for k in range(max(0, line - 3), min(len(text), line + 5)):
            print(f'{">" if k == line - 1 else " "} {text[k][:150]}')
