#!/bin/bash
# tunnel.sh NAME HOST MODE FORWARD...   keep one ssh connection with the given -L/-R forwards open
# MODE tty requests a terminal, which makes both ends set TCP_NODELAY on the connection
cd $HOME/tstar; mkdir -p run; name=$1; host=$2; mode=$3; shift 3
echo $$ > run/tun_$name.pid
O="-F none -o UserKnownHostsFile=$HOME/tstar/known_hosts -o GlobalKnownHostsFile=/dev/null -o StrictHostKeyChecking=yes -o BatchMode=yes -o ExitOnForwardFailure=yes -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=20 -o Compression=no"
trap 'kill $c 2>/dev/null; exit' TERM INT
while true; do
  for s in $(ls -t $HOME/.ssh/agent/s.* 2>/dev/null); do SSH_AUTH_SOCK=$s timeout 5 ssh-add -l >/dev/null 2>&1 && { export SSH_AUTH_SOCK=$s; break; }; done
  echo "$(date +%T) connecting" >> run/tun_$name.log
  if [ $mode = tty ]; then
    LD_PRELOAD=$HOME/tstar/reuse.so ssh $O -tt "$@" $host 'echo UP; exec sleep infinity' >> run/tun_$name.log 2>&1 < <(exec sleep infinity) & c=$!
  else
    LD_PRELOAD=$HOME/tstar/reuse.so ssh $O "$@" $host 'echo UP; exec sleep infinity' >> run/tun_$name.log 2>&1 < /dev/null & c=$!
  fi
  wait $c; echo "$(date +%T) ended" >> run/tun_$name.log; sleep $((2 + RANDOM % 5))
done
