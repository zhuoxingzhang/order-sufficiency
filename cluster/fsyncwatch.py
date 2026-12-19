"""Latency of a synchronous write of 4 kB, to see when a disk stalls or turns slow: five samples per second while other programs write
much, and none otherwise, since the disk empties its write cache only in pauses, and since the first 40 ms of writes after a pause
take 1.4 ms each even on a healthy disk.  A sample writes twice and takes the second one.

fsync.txt gets a line per 10 s with samples (date, time, median and maximum in ms, the time in s, MB that the disk has written since the
last start of the machine) and stall.txt one per write of more than 30 ms (time in s, latency in ms, writes into the cache so far).
The file run/fsyncwatch.beat is touched every 10 s.  Ends when the file run/fsyncwatch.stop appears.
usage: python -I fsyncwatch.py        files in ~/tstar/log
"""
import os, time

T = os.path.expanduser('~/tstar')
fd = os.open(f'{T}/log/fsync.probe', os.O_CREAT | os.O_RDWR | os.O_DSYNC, 0o600)
buf = os.urandom(4096)
os.ftruncate(fd, 0)
for i in range(256):                                   # allocate 1 MB once, then only overwrite it
    os.pwrite(fd, buf, i * 4096)
open(f'{T}/log/stall.txt', 'a').close()


def disk():
    """write commands, MB written, and writes into the cache (every flush and every 64 kB count as one) since the start of the machine"""
    for line in open('/proc/diskstats'):
        w = line.split()
        if w[2] == 'nvme0n1':
            return int(w[7]), int(w[9]) // 2048, int(w[18]) + int(w[9]) // 128
    return 0, 0, 0


def resting():
    try:
        return time.time() - os.path.getmtime(f'{T}/run/fsyncwatch.pause') < 1200
    except OSError:
        return False


i, xs, t0, others, before, busy = 0, [], time.time(), [0] * 5, disk()[0], 0
end = t0 + 20 * 86400
while time.time() < end and not os.path.exists(f'{T}/run/fsyncwatch.stop'):
    others = others[1:] + [disk()[0] - before]             # writes of other programs in the last second
    busy = busy + 1 if sum(others) >= 20 and not resting() else 0
    if busy:
        a = time.perf_counter()
        os.pwrite(fd, buf, (i % 256) * 4096)
        b = time.perf_counter()
        os.pwrite(fd, buf, ((i + 1) % 256) * 4096)
        c = time.perf_counter()
        i += 2
        if busy > 5:                                       # awake by now
            xs.append((c - b) * 1e3)
        x = max(b - a, c - b) * 1e3
        if x > 30:
            with open(f'{T}/log/stall.txt', 'a') as f:
                f.write(f'{time.time():.2f} {x:.1f} {disk()[2]}\n')
    before = disk()[0]
    if time.time() - t0 >= 10:
        if len(xs) >= 10:
            xs.sort()
            with open(f'{T}/log/fsync.txt', 'a') as f:
                f.write(f"{time.strftime('%F %T')} {xs[len(xs) // 2]:.3f} {xs[-1]:.3f} {time.time():.1f} {disk()[1]}\n")
        open(f'{T}/run/fsyncwatch.beat', 'w').close()
        xs, t0 = [], time.time()
    time.sleep(0.2)
