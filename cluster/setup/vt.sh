#!/bin/bash
# vt.sh unpack|start|ready|check|stop|status|wipe     the Vitess 24.0.5 processes of this machine
# vt.sh load CLIENTS SECS | unload     insertions at full speed on the primary of this machine, whose replica falls behind
#   m1: etcd (56460/56461), vtctld (56462/56463), vtgate (56464/56465, MySQL protocol 56466)
#   m2: primary of shard -80 (56470-56472: http, grpc, mysql) and replica of shard 80- (56479-56481)
#   m3: primary of shard 80- (56473-56475) and replica of shard -80 (56476-56478)
#   The replicas acknowledge every commit (semi-synchronous replication), which atomic commits of Vitess require.
# "start" on all machines (m1 first), then "ready" on m1.
. $HOME/tstar/env.sh; unset LD_LIBRARY_PATH; umask 077
export VTROOT=$T/vt VT_MYSQL_ROOT=$T/mysql VTDATAROOT=$T/data/vt no_proxy=127.0.0.1 NO_PROXY=127.0.0.1 EXTRA_MY_CNF=$T/vt_extra.cnf
export PATH=$VTROOT/bin:$VT_MYSQL_ROOT/bin:$PATH
A=127.0.0.1; ETCD=$A:56460; CELL=zone1; D=$VTDATAROOT
TOPO="--topo-implementation etcd2 --topo-global-server-address $ETCD --topo-global-root /vitess/global"
CFG=--config-file-not-found-handling=ignore; LOCAL="--bind-address $A --grpc-bind-address $A"
V="timeout 60 vtctldclient --server $A:56463"
case $H in
  m2) TAB="100:-80:56470 201:80-:56479" ;;
  m3) TAB="200:80-:56473 101:-80:56476" ;;
esac
bg() { n=$1; shift; setsid nohup "$@" > $T/log/vt_$n.out 2>&1 < /dev/null & echo $! > $T/run/vt_$n.pid; }
up() { for _ in $(seq 1 ${2:-300}); do curl -s -o /dev/null --max-time 2 http://$A:$1/debug/status && return 0; sleep 0.3; done; echo "$H: nothing on $1"; return 1; }
mysql_up() { [ -S $D/vt_$(printf %010d $1)/mysql.sock ] && (echo > /dev/tcp/$A/$2) 2> /dev/null; }
tablet() {  # UID:SHARD:PORT   MySQL and vttablet; another attempt when one of them does not come up
  IFS=: read -r uid shard p <<< $1; dir=$D/vt_$(printf %010d $uid); pid=$T/run/vt_tablet_$uid.pid
  for i in 1 2 3 4 5 6; do
    mysql_up $uid $((p + 2)) && break
    if [ -d $dir ]; then how=start; else how=init; fi
    mysqlctl $CFG --tablet-uid $uid --mysql-port $((p + 2)) --log-format text $how > $T/log/vt_mysqlctl_$uid.out 2>&1 || { echo "$H: mysqlctl $uid failed ($i)"; tail -n 2 $T/log/vt_mysqlctl_$uid.out; sleep 3; }
  done
  for i in $(seq 1 45); do
    bg tablet_$uid vttablet $CFG $TOPO $LOCAL --tablet-path $CELL-$(printf %010d $uid) --tablet-hostname $A --init-keyspace ks --init-shard $shard \
      --init-tablet-type replica --health-check-interval 5s --backup-storage-implementation file --file-backup-storage-root $D/backups \
      --port $p --grpc-port $((p + 1)) --service-map 'grpc-queryservice,grpc-tabletmanager,grpc-updatestream' \
      --queryserver-config-pool-size 300 --queryserver-config-transaction-cap 300 --heartbeat-on-demand-duration=5s --log-format text
    for _ in $(seq 1 400); do
      kill -0 $(cat $pid) 2> /dev/null || break
      curl -s -o /dev/null --max-time 2 http://$A:$p/debug/status && { echo "$H: tablet $uid${i#1}"; return 0; }
      sleep 0.3
    done
    grep -h ' ERR ' $T/log/vt_tablet_$uid.out | tail -n 1 | cut -c1-200; kill $(cat $pid) 2> /dev/null; sleep 2
  done
  echo "$H: tablet $uid does not start"; return 1
}
case $1 in
unpack)  # dl_vt/{vitess,etcd,mysql}.tar.* -> vt, mysql
  cd $T/dl_vt && rm -rf x && mkdir -p x && tar --numeric-owner --no-same-owner -xzf vitess.tar.gz -C x --wildcards '*/bin/vtgate' '*/bin/vttablet' '*/bin/vtctld' '*/bin/vtctldclient' '*/bin/mysqlctl' '*/config/*' \
    && tar --numeric-owner --no-same-owner -xzf etcd.tar.gz -C x && tar --numeric-owner --no-same-owner -xJf mysql.tar.xz -C x || exit 1
  rm -rf $T/vt $T/mysql; mkdir -p $T/vt; mv x/vitess-24.0.5-*/* $T/vt/; mv x/mysql-8.4.2-* $T/mysql; cp x/etcd-*/etcd x/etcd-*/etcdctl $T/vt/bin/; rm -rf x
  ldd $T/mysql/bin/mysqld | grep -q 'libaio.so.1 => not found' && ln -sf /usr/lib/x86_64-linux-gnu/libaio.so.1t64 $T/mysql/lib/private/libaio.so.1
  ldd $T/mysql/bin/mysqld | grep 'not found'; $T/mysql/bin/mysqld --version; ls $T/vt/bin | tr '\n' ' ' ;;
start)
  mkdir -p $D/tmp $D/etcd $D/backups $T/log $T/run
  if [ $H = m1 ]; then
    bg etcd etcd --data-dir $D/etcd --listen-client-urls http://$ETCD --advertise-client-urls http://$ETCD \
      --listen-peer-urls http://$A:56461 --initial-advertise-peer-urls http://$A:56461 --initial-cluster default=http://$A:56461
    sleep 3; vtctldclient --server internal $TOPO AddCellInfo --root /vitess/$CELL --server-address $ETCD $CELL 2> /dev/null
    bg vtctld vtctld $CFG $TOPO $LOCAL --service-map 'grpc-vtctl,grpc-vtctld' --backup-storage-implementation file \
      --file-backup-storage-root $D/backups --port 56462 --grpc-port 56463 --log-format text
    up 56462 && { $V GetKeyspace ks > /dev/null 2>&1 || $V CreateKeyspace --durability-policy=semi_sync ks > /dev/null; } && echo "$H: etcd, vtctld"
  else
    printf "bind-address = $A\ninnodb_buffer_pool_size = 4G\nmax_connections = 1500\n" > $EXTRA_MY_CNF
    for t in $TAB; do tablet $t & done; wait
  fi ;;
tablet) tablet $2 ;;   # one tablet by hand: UID:SHARD:PORT
ready)
  for _ in $(seq 1 60); do [ "$($V GetTablets --keyspace ks 2> /dev/null | grep -c .)" = 4 ] && break; sleep 1; done
  $V PlannedReparentShard ks/-80 --new-primary $CELL-0000000100 > /dev/null 2>> $T/log/vt_ready.out
  $V PlannedReparentShard ks/80- --new-primary $CELL-0000000200 > /dev/null 2>> $T/log/vt_ready.out
  $V GetTablets --keyspace ks
  if ! $V GetSchema --table-names-only $CELL-0000000100 | grep -q '"cp"\|^cp'; then
    cat > $D/tmp/schema.sql <<'SQL'
create table parent (pid bigint not null, primary key (pid)) engine=InnoDB;
create table child (cid bigint not null, pid bigint not null, primary key (cid)) engine=InnoDB;
create table outbox (oid bigint not null, payload text not null, primary key (oid)) engine=InnoDB;
create table cg (gid bigint not null, name varchar(64) not null, primary key (gid)) engine=InnoDB;
create table cp (pid bigint not null, gid bigint not null, gname varchar(64) not null, body varchar(255) not null, primary key (pid)) engine=InnoDB;
create table ob (gid bigint not null, id varchar(40) not null, x text, primary key (gid, id)) engine=InnoDB;
SQL
    $V ApplySchema --sql-file $D/tmp/schema.sql ks
  fi
  if ! $V GetSchema --table-names-only $CELL-0000000100 | grep -q 'cp_l'; then
    cat > $D/tmp/schema2.sql <<'SQL'
create table parent_v (pid bigint not null, ts bigint not null, del tinyint not null, md text, primary key (pid, ts)) engine=InnoDB;
create table parent_l (pid bigint not null, ts bigint not null, del tinyint not null, md text, primary key (pid)) engine=InnoDB;
create table child_v (cid bigint not null, ts bigint not null, del tinyint not null, pid bigint, md text, primary key (cid, ts)) engine=InnoDB;
create table child_l (cid bigint not null, ts bigint not null, del tinyint not null, pid bigint, md text, primary key (cid)) engine=InnoDB;
create table cg_v (gid bigint not null, ts bigint not null, del tinyint not null, name varchar(64), md text, primary key (gid, ts)) engine=InnoDB;
create table cg_l (gid bigint not null, ts bigint not null, del tinyint not null, name varchar(64), md text, primary key (gid)) engine=InnoDB;
create table cp_v (pid bigint not null, ts bigint not null, del tinyint not null, gid bigint, gname varchar(64), body varchar(255), md text, primary key (pid, ts)) engine=InnoDB;
create table cp_l (pid bigint not null, ts bigint not null, del tinyint not null, gid bigint, gname varchar(64), body varchar(255), md text, primary key (pid)) engine=InnoDB;
create table a_parent (pid bigint not null, v bigint not null, primary key (pid)) engine=InnoDB;
create table a_child (cid bigint not null, pid bigint not null, v bigint not null, primary key (cid)) engine=InnoDB;
SQL
    python3 -I - > $D/tmp/vschema.json <<'P'
import json
k = dict(parent='pid', child='cid', outbox='oid', cg='gid', cp='pid', ob='gid', parent_v='pid', parent_l='pid', child_v='cid', child_l='cid',
         cg_v='gid', cg_l='gid', cp_v='pid', cp_l='pid', a_parent='pid', a_child='cid')
print(json.dumps({'sharded': True, 'vindexes': {'hash': {'type': 'hash'}}, 'tables': {t: {'column_vindexes': [{'column': c, 'name': 'hash'}]} for t, c in k.items()}}))
P
    $V ApplySchema --sql-file $D/tmp/schema2.sql ks; $V ApplyVSchema --vschema-file $D/tmp/vschema.json ks > /dev/null
  fi
  $V GetSchema --table-names-only $CELL-0000000100 | grep -q a_load || \
    $V ApplySchema --sql 'create table a_load (id bigint not null auto_increment, x varchar(200), primary key (id)) engine=InnoDB' ks
  bg vtgate vtgate $CFG $TOPO $LOCAL --mysql-server-bind-address $A --port 56464 --grpc-port 56465 --mysql-server-port 56466 \
    --cell $CELL --cells-to-watch $CELL --tablet-types-to-wait PRIMARY --service-map 'grpc-vtgateservice' \
    --mysql-auth-server-impl none --transaction-mode TWOPC --log-format text
  up 56464 60 && sleep 5 && echo "$H: vtgate" ;;
check)  # an atomic commit on both shards through vtgate
  [ "$($V GetTablets --keyspace ks 2> /dev/null | grep -c .)" = 4 ] || { echo "$H: not all tablets"; exit 1; }
  for _ in 1 2 3 4 5 6; do timeout 60 $T/venv/bin/python -I $T/mn/mycheck.py vitess && exit 0; sleep 3; done; exit 1 ;;
stop)
  for n in vtgate vtctld; do [ -f $T/run/vt_$n.pid ] && kill $(cat $T/run/vt_$n.pid) 2> /dev/null; rm -f $T/run/vt_$n.pid; done
  for t in $TAB; do IFS=: read -r uid shard p <<< $t; [ -f $T/run/vt_tablet_$uid.pid ] && kill $(cat $T/run/vt_tablet_$uid.pid) 2> /dev/null; rm -f $T/run/vt_tablet_$uid.pid; done
  [ -n "$TAB" ] && [ -d $D ] && sleep 3
  for t in $TAB; do IFS=: read -r uid shard p <<< $t; [ -S $D/vt_$(printf %010d $uid)/mysql.sock ] && mysqlctl $CFG --tablet-uid $uid --mysql-port $((p + 2)) --log-format text shutdown > $T/log/vt_mysqlctl_$uid.out 2>&1; done
  [ -f $T/run/vt_etcd.pid ] && { sleep 1; kill $(cat $T/run/vt_etcd.pid) 2> /dev/null; rm -f $T/run/vt_etcd.pid; }; echo "$H: Vitess stopped" ;;
load)
  IFS=: read -r uid shard p <<< ${TAB%% *}; S=$D/vt_$(printf %010d $uid)/mysql.sock
  bg load timeout $3 mysqlslap --no-defaults -u vt_dba -S $S --create-schema=vt_ks --no-drop --concurrency=$2 --iterations=1 --number-of-queries=500000000 \
    --pre-query='truncate vt_ks.a_load' --query="insert into vt_ks.a_load (x) values (repeat('x', 200))"
  sleep 1; kill -0 $(cat $T/run/vt_load.pid) && echo "$H: load on $uid" ;;
unload) [ -f $T/run/vt_load.pid ] && kill $(cat $T/run/vt_load.pid) 2> /dev/null; rm -f $T/run/vt_load.pid; echo "$H: no load" ;;
status) for f in $T/run/vt_*.pid; do [ -f $f ] && { kill -0 $(cat $f) 2> /dev/null && s=runs || s=dead; echo "$H: $(basename $f .pid) $s"; }; done ;;
wipe) rm -rf $D ;;
esac

