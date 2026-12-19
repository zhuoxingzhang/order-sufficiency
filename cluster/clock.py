"""Do the clocks of the machines run at the same rate?

Every STEP seconds for HOURS, measure the offset of the real, the monotonic and the raw clock of m2
and m3 to those of m1 over the tunnels (shortest round trips), then fit a line to the offsets.  Its
slope is the difference between the clock rates (1e-6 = one part per million).  The monotonic clock
follows the rate corrections of NTP, the raw clock does not.

usage: python -I clock.py HOURS [STEP]        one JSON line per machine and clock; samples in res/clock.csv
"""
import json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agentlib import Agent  # noqa: E402

NAMES = ('real', 'monotonic', 'raw')


def main():
    hours, step = float(sys.argv[1]), float(sys.argv[2]) if len(sys.argv) > 2 else 20.0
    ag = {m: Agent(m) for m in ('m2', 'm3')}
    t0, rows = time.monotonic(), []
    with open('res/clock.csv', 'w') as f:
        f.write('secs,machine,clock,offset_ns,error_ns\n')
        while time.monotonic() < t0 + 3600 * hours:
            for m in ag:
                for c in range(3):
                    try:
                        o, e = ag[m].offset(200, c)
                    except Exception:  # noqa    the tunnel reconnects
                        time.sleep(5)
                        ag[m] = Agent(m)
                        continue
                    rows.append((time.monotonic() - t0, m, c, o, e))
                    f.write('%.1f,%s,%s,%.0f,%.0f\n' % (rows[-1][0], m, NAMES[c], o, e))
            f.flush()
            time.sleep(step)
    for m in ag:
        for c in range(3):
            x = [(t, o) for t, mm, cc, o, _ in rows if mm == m and cc == c]
            n, sx, sy = len(x), sum(t for t, _ in x), sum(o for _, o in x)
            mx, my = sx / n, sy / n
            b = sum((t - mx) * (o - my) for t, o in x) / sum((t - mx) ** 2 for t, _ in x)
            res = max(abs(o - my - b * (t - mx)) for t, o in x)
            # the largest rate difference over any window of at least 60 s
            w = [((o2 - o1) / (t2 - t1)) for i, (t1, o1) in enumerate(x) for t2, o2 in x[i + 1:i + 12] if t2 - t1 >= 60]
            print(json.dumps(dict(exp='clock', machine=m, clock=NAMES[c], samples=n, hours=hours, rate_ppm=round(b / 1e3, 3),
                                  max_window_ppm=round(max(map(abs, w)) / 1e3, 3) if w else None, residual_us=round(res / 1e3, 1),
                                  err_us=round(max(e for _, mm, cc, _, e in rows if mm == m and cc == c) / 1e3, 1))), flush=True)


if __name__ == '__main__':
    main()
