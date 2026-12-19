"""Client side of agent.py, and clock offsets between the machines.

PORTS maps a machine to the local end of the tunnel to its agent: m1 itself, m2 and m3.
steady runs a benchmark while the disks keep up.
"""
import json, os, socket, subprocess, threading, time

PORTS = {'m1': 56490, 'm2': 56491, 'm3': 56492}
TOKEN = open(os.path.expanduser('~/tstar/run/agent.token')).read().strip()


class Agent:
    def __init__(self, machine):
        self.m = machine
        self.s = socket.create_connection(('127.0.0.1', PORTS[machine]))
        self.s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.f = self.s.makefile('rwb')

    def send(self, cmd, **kw):
        self.f.write((json.dumps(dict(cmd=cmd, token=TOKEN, **kw)) + '\n').encode())
        self.f.flush()

    def recv(self):
        r = json.loads(self.f.readline())
        if 'error' in r:
            raise RuntimeError(f'{self.m}: {r["error"]}')
        return r

    def ask(self, cmd, **kw):
        self.send(cmd, **kw)
        return self.recv()

    def offset(self, n=400, clock=0):
        """Offset of the clock of the machine to ours in ns (median of the exchanges with the shortest round trips)
        and its error bound, half of that round trip.  clock: 0 real time, 1 monotonic, 2 raw."""
        mine = [time.time_ns, time.monotonic_ns, lambda: time.clock_gettime_ns(time.CLOCK_MONOTONIC_RAW)][clock]
        xs = []
        for _ in range(n):
            a = mine()
            c = self.ask('clock')['c'][clock]
            b = mine()
            xs.append((b - a, c - (a + b) / 2))
        xs.sort()
        best = sorted(x[1] for x in xs[:max(1, n // 20)])
        return best[len(best) // 2], xs[0][0] / 2


# ------------------------------------------------------------------ disks that keep up
# The write cache of a solid-state disk has room for some 700,000 synchronous writes, and the disk empties it only in pauses.  Once it is
# full, the disk stalls for minutes or needs 2 ms for a write instead of 0.33 ms.  refresh.py lets a disk rest.  fsyncwatch.py notes every
# sampled write of more than 30 ms and the median of every 10 s.
_ag = {}
SLOW = 1.0                                                 # ms, the median of a disk that is slow
MANY = 500000                                              # writes into the cache after which a disk rests before the next run


def disks(since):
    """{machine: (number of stalled writes since that time, the slowest of them, largest median of 10 s since then, the last median,
    the age of the sampler's last sign of life in s, writes into the cache since the last rest: every flush and every 64 kB count as one)}"""
    out = {}
    for m in PORTS:
        for again in (True, False):
            try:
                if m not in _ag:
                    _ag[m] = Agent(m)
                out[m] = [float(x) for x in _ag[m].ask('run', script='node.sh', args=['disk', str(since)], secs=20)['out'].split()[-6:]]
                break
            except (OSError, RuntimeError, ValueError, IndexError) as e:
                _ag.pop(m, None)
                if not again:
                    print(time.strftime('%T'), f'no news of the disk of {m}: {e}', flush=True)
    return out


def slow_disk(since, loaded=False):
    """[(machine, number of stalled writes since that time, the slowest in ms, largest median)] of the machines whose disk stalled or
    was slow; under a load of other transactions, whose writes queue, the median does not count"""
    return [(m, int(n), worst, med) for m, (n, worst, med, *_) in disks(since).items() if n or (med > SLOW and not loaded)]


def refresh(machines):
    """refresh.py at the same time on these machines, a dictionary that tells for each machine whether its disk rests even if it is fast.
    Are all of them fast now?"""
    fast = {}

    def one(m, full):
        out = _ag[m].ask('run', script='node.sh', args=['refresh'] + ['full'] * full, secs=1800)['out'].strip().split('\n')[-1]
        fast[m] = out.startswith('fast')
        print(time.strftime('%T'), m, out, flush=True)
    ts = [threading.Thread(target=one, args=x) for x in machines.items()]
    [t.start() for t in ts], [t.join() for t in ts]
    return len(fast) == len(machines) and all(fast.values())


def settle(quiet=10, most=3600):
    """Wait until no machine has had a stalled write for some seconds, all disks are fast, and their write caches have room."""
    t, stale = time.time(), 0
    while time.time() - t < most:
        d = disks(time.time() - quiet)
        need = {m: n > MANY for m, (stalls, _, _, med, _, n) in d.items() if stalls or med > SLOW or n > MANY}
        if need:
            if refresh({m: True for m, (*_, n) in d.items() if n > MANY / 5} | need):      # the others use the pause as well
                break
        elif len(d) < len(PORTS) or any(age > 25 for *_, age, _ in d.values()):
            time.sleep(3)
            stale += 1
            if stale > 30:
                print(time.strftime('%T'), 'no fresh sample: the samplers of the disks were last seen before', {m: v[4] for m, v in d.items()}, flush=True)
                break
        else:
            break
    if time.time() - t > 1:
        print(time.strftime('%T'), f'waited {time.time() - t:.0f} s for a disk', flush=True)


def still_slow():
    """the machines whose disk is slow now, after refresh.py has tested it and let it rest if necessary"""
    disks(time.time())                                     # connects to the agents
    return [m for m in PORTS if not refresh({m: False})]


def steady(argv, tries=3, most=3600, loaded=False, **kw):
    """subprocess.run, repeated if a disk stalled or turned slow meanwhile.  The attribute disk of the result holds
    what remained during the last try."""
    for k in range(tries):
        if not loaded:
            settle(most=most)
        t = time.time()
        p = subprocess.run(argv, **kw)
        p.disk = slow_disk(t, loaded)
        if not p.disk:
            break
        print(time.strftime('%T'), 'a disk stalled:', p.disk, 'run again' if k + 1 < tries else 'kept', flush=True)
    return p
