#!/bin/bash
# tidb.sh unpack|start ROLE...|stop|status    TiDB components of this machine
#   pd, tidb on m1 (ports 56420/56421, 56450/56451); tikv on every machine: m1 56424/56425, m2 56430/56431, m3 56440/56441
. $HOME/tstar/env.sh; unset LD_LIBRARY_PATH; B=$T/tidb; D=$T/data/tidb; mkdir -p $B $D $T/log $T/run
A=127.0.0.1
case $H in m1) KV=56424; KS=56425 ;; m2) KV=56430; KS=56431 ;; m3) KV=56440; KS=56441 ;; esac
bg() { n=$1; shift; setsid nohup "$@" > $T/log/$n.out 2>&1 < /dev/null & echo $! > $T/run/$n.pid; }
case $1 in
unpack) cd $T/dl_tidb && for f in *-linux-amd64.tar.gz; do tar xzf $f -C $B; done; ls $B ;;
start) shift; for r in "$@"; do for _ in 1 2 3 4 5 6; do case $r in
  pd) bg pd $B/pd-server --name=pd1 --data-dir=$D/pd --client-urls=http://$A:56420 --advertise-client-urls=http://$A:56420 \
        --peer-urls=http://$A:56421 --advertise-peer-urls=http://$A:56421 --initial-cluster=pd1=http://$A:56421 --config=$T/pd.toml --log-file=$T/log/pd.log ;;
  tikv) bg tikv $B/tikv-server --pd-endpoints=$A:56420 --addr=$A:$KV --advertise-addr=$A:$KV --status-addr=$A:$KS --data-dir=$D/tikv --config=$T/tikv.toml --log-file=$T/log/tikv.log ;;
  tidb) bg tidb $B/tidb-server --store=tikv --path=$A:56420 -P 56450 -status 56451 --host=$A --status-host=$A --advertise-address=$A --config=$T/tidb.toml --log-file=$T/log/tidb.log ;;
  esac; sleep 3; kill -0 $(cat $T/run/$r.pid) 2> /dev/null && break; sleep 3; done; done ;;   # again if it died (port taken by an outgoing connection)
stop) for n in tidb tikv pd; do [ -f $T/run/$n.pid ] && kill $(cat $T/run/$n.pid) 2>/dev/null && rm -f $T/run/$n.pid; done; sleep 2; echo "$H: stopped" ;;
kill) for n in tidb tikv pd; do [ -f $T/run/$n.pid ] && kill -9 $(cat $T/run/$n.pid) 2>/dev/null && rm -f $T/run/$n.pid; done; echo "$H: killed" ;;
wipe) rm -rf $D ;;
status) for n in pd tikv tidb; do [ -f $T/run/$n.pid ] && kill -0 $(cat $T/run/$n.pid) 2>/dev/null && echo "$H: $n runs"; done; tail -n 2 $T/log/{pd,tikv,tidb}.out 2>/dev/null ;;
esac

