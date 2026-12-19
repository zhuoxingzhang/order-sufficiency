#!/bin/bash
# mesh.sh start|status|stop   ssh tunnels between the machines; run "start" on every machine
#   One ssh process handles no more messages than one core allows.  Every link that carries the load of an experiment therefore
#   consists of $N tunnels that share their local port (reuse.so), and the kernel spreads the connections over them.
cd $HOME/tstar; H=$(hostname -s); N=4; fwd() { for p in $2; do printf -- "-$1 127.0.0.1:${p%%=*}:127.0.0.1:${p##*=} "; done; }
run() { local n=$1 h=$2; shift 2; [ -f run/tun_$n.pid ] && kill -0 $(cat run/tun_$n.pid) 2>/dev/null && { echo "$n already runs"; return; }
  setsid nohup ./tunnel.sh $n $h tty "$@" > /dev/null 2>&1 < /dev/null & }
more() { local n=$1 h=$2 i; shift 2; for i in $(seq 2 $N); do run ${n}_$i $h "$@"; done; }
case $1 in
start)
  if [ $H = m1 ]; then
    run a64 m2 $(fwd L "56401 56412 56430 56431") $(fwd R "56400")        # between the coordinator and the workers
    run a65 m3 $(fwd L "56402 56411 56440 56441") $(fwd R "56400")
    run c64 m2 $(fwd L "57401=56401 57412=56412")                          # from the clients straight to the workers
    run c65 m3 $(fwd L "57402=56402 57411=56411")
    # TiDB: the placement driver and a third TiKV on this machine; Vitess: topology server, vtctld, vtgate here, tablets there
    run p64 m2 $(fwd R "56420 56424 56425 56460 56463 56465")
    run p65 m3 $(fwd R "56420 56424 56425 56460 56463 56465")
    run v64 m2 $(fwd L "56470 56471 56472 56479 56480 56481")
    run v65 m3 $(fwd L "56473 56474 56475 56476 56477 56478")
    run g64 m2 $(fwd L "56491=56490")        # the helper agent.py
    run g65 m3 $(fwd L "56492=56490")
    run r64 m2 $(fwd L "58401=56401 58411=56412")   # the readers of the failure runs have connections of their own
    run r65 m3 $(fwd L "58402=56402 58412=56411")
    sleep 4
    more a64 m2 $(fwd L "56401 56430"); more a65 m3 $(fwd L "56402 56440")
    more c64 m2 $(fwd L "57401=56401"); more c65 m3 $(fwd L "57402=56402")
  elif [ $H = m2 ]; then
    run b65 m3 $(fwd L "56402 56411 56440 56441") $(fwd R "56412 56430 56431")
    run w65 m3 $(fwd L "56473 56474 56475 56476 56477 56478") $(fwd R "56470 56471 56472 56479 56480 56481")
    sleep 4; more b65 m3 $(fwd L "56402")
  elif [ $H = m3 ]; then
    run d64 m2 $(fwd L "56401"); sleep 4; more d64 m2 $(fwd L "56401")
  fi; sleep 1 ;;
status) for f in run/tun_*.pid; do n=$(basename $f .pid); kill -0 $(cat $f) 2>/dev/null && s=keeper || s=dead; echo "$H $n $s $(grep -E "connecting|UP|ended" run/$n.log | tail -n 1)"; done
  ss -ltn | awk '{print $4}' | grep -E ":5[678]4" | sort | uniq -c | awk '{print $2 "x" $1}' | tr '\n' ' '; echo ;;
stop) for f in run/tun_*.pid; do kill $(cat $f) 2>/dev/null; rm -f $f; done ;;
esac
