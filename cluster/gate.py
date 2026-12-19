"""Run one command as soon as no disk of a worker is stalled or slow, and again if one was meanwhile (see agentlib.py).
The output of the last try goes to standard output.
usage: python -I gate.py PROGRAM ARGUMENTS...        a Python program of this directory
       python -I gate.py --wait                      only wait for the disks
"""
import os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from agentlib import settle, steady  # noqa: E402

if sys.argv[1] == '--wait':
    settle()
    sys.exit()

out = sys.stdout
sys.stdout = sys.stderr                                # notes about the disks do not mix with the results
p = steady([sys.executable, '-I', os.path.join(HERE, sys.argv[1]), *sys.argv[2:]], stdout=subprocess.PIPE)
out.write(p.stdout.decode())
out.flush()
sys.exit(p.returncode)
