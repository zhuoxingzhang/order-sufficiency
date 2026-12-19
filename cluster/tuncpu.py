"""How busy are the SSH tunnels?  Runs x7bench.py and samples the CPU time of every ssh process of this user on
this machine meanwhile.  One tunnel is one process, so a share near 1 means that the tunnel limits the run.

usage: python -I tuncpu.py ROUTE METHOD K C [WL]
"""
import json, os, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
TICK = os.sysconf('SC_CLK_TCK')


def ssh():
    """pid -> (cpu seconds, command line) of the ssh processes of this user"""
    out, me = {}, os.getuid()
    for p in os.listdir('/proc'):
        if not p.isdigit():
            continue
        try:
            if os.stat(f'/proc/{p}').st_uid != me:
                continue
            s = open(f'/proc/{p}/stat').read()
            name, f = s[s.index('(') + 1:s.rindex(')')], s[s.rindex(')') + 2:].split()
            if not name.startswith('ssh'):
                continue
            out[int(p)] = ((int(f[11]) + int(f[12])) / TICK, name, open(f'/proc/{p}/cmdline').read().replace('\0', ' ')[:400])
        except (OSError, ValueError):
            pass
    return out


if sys.argv[1] == 'sample':                           # on a worker: the shares over the next seconds
    a = ssh(); t = time.time(); time.sleep(float(sys.argv[2])); b = ssh(); dt = time.time() - t
    print(json.dumps(sorted((round((b[p][0] - a[p][0]) / dt, 2) for p in b if p in a), reverse=True)[:4]))
    sys.exit()
route, m, k, C = sys.argv[1:5]
wl = sys.argv[5] if len(sys.argv) > 5 else 'ins'
p = subprocess.Popen([sys.executable, '-I', f'{HERE}/x7bench.py', 'citus', wl, m, k, C, '1', '1', '3', '9'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=dict(os.environ, X7_ROUTE=route))
time.sleep(6)
a = ssh(); t = time.time(); time.sleep(5); b = ssh(); dt = time.time() - t
r = json.loads([x for x in p.communicate()[0].decode().splitlines() if x.startswith('{')][-1])
use = sorted(((b[q][0] - a[q][0]) / dt, q) for q in b if q in a)[::-1][:5]
print(wl, route, m, k, 'C', C, 'p50 %.2f tput %.0f' % (r['p50_ms'], r['tput']), '| busiest tunnels:', [(round(u, 2), b[q][2].split(' -L ')[1].split(' ')[0] if ' -L ' in b[q][2] else b[q][1]) for u, q in use], flush=True)
