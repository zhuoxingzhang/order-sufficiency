"""hold.py PORT...   keeps the ports of the database servers of this machine free of outgoing connections.
The ports lie in the ephemeral range, so while a server is down, an outgoing connection may take its port, and the server
cannot start for up to a minute.  This process binds every port without listening.  The kernel then no longer gives the port to
outgoing connections, but a server that sets SO_REUSEADDR can still bind it and listen."""
import socket, sys, time
held = {}
while True:
    for p in map(int, sys.argv[1:]):
        if p not in held:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(('127.0.0.1', p)); held[p] = s
            except OSError:
                s.close()
    time.sleep(0.5)
