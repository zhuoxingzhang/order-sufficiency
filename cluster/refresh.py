"""Bring a solid-state disk back to its normal speed.

The disks of our machines take synchronous writes into a cache, at 0.33 ms per write.  The cache has room for some 700,000 of them, and
the disk empties it only while no program writes.  Once it is full, the disk either stalls for one to four minutes, during which a write
may take a second, or it writes past the cache, at 2 ms per write, and goes on like this for hours if there are always a few writes.
This program therefore lets the disk rest, together with the sampler fsyncwatch.py, and then writes until the disk has taken up its
cache again, which needs up to 15,000 writes.  It rests for longer if that was not enough.
usage: python3 -I refresh.py [full]      full: let the disk rest even if it is fast, since it has taken many writes
"""
import mmap, os, sys, time

T, full, t0 = os.path.expanduser('~/tstar'), 'full' in sys.argv[1:], time.time()
PAUSE = f'{T}/run/fsyncwatch.pause'
fd = os.open(f'{T}/log/refresh.dat', os.O_CREAT | os.O_RDWR | os.O_DIRECT | os.O_DSYNC, 0o600)
if os.fstat(fd).st_size != 64 << 20:
    os.ftruncate(fd, 0)
    z = mmap.mmap(-1, 1 << 20)
    z.write(os.urandom(1 << 20))
    for i in range(64):
        os.pwrite(fd, z, i << 20)
m = mmap.mmap(-1, 4096)
m.write(os.urandom(4096))


def write(most, calm=3):
    """Write for at most so many seconds, until the disk has been fast for some seconds in a row.  Is it?"""
    t, good, n = time.time(), 0, 0
    while time.time() - t < most and good < calm:
        xs, s = [], time.time()
        while time.time() - s < 1:
            a = time.perf_counter()
            os.pwrite(fd, m, n % 16384 * 4096)
            xs.append((time.perf_counter() - a) * 1e3)
            n += 1
        xs.sort()
        good = good + 1 if xs[-1] < 60 and xs[len(xs) // 2] < 1 else 0
    return good >= calm


rests, fast = [], not full and write(3, 2)
try:
    while not fast and len(rests) < 4:
        rests.append((60, 120, 300, 600)[len(rests)])
        for _ in range(rests[-1] // 5):
            open(PAUSE, 'w').close()
            time.sleep(5)
        fast = write(90)
finally:
    if os.path.exists(PAUSE):
        os.unlink(PAUSE)
d = [x.split() for x in open('/proc/diskstats') if x.split()[2] == 'nvme0n1'][0]
with open(f'{T}/log/refresh.txt', 'w') as f:               # node.sh disk counts what the disk has written since then
    f.write(f'{int(d[18]) + int(d[9]) // 128}\n')
print(f'{"fast" if fast else "still slow"} after {time.time() - t0:.0f} s, of which {sum(rests)} s at rest')
