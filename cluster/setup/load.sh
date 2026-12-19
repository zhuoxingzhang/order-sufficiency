#!/bin/bash
# load.sh init | run SECS CLIENTS [RATE] | stop    a TPC-B-like load on the PostgreSQL server of this worker (database load)
. $HOME/tstar/env.sh; export PGPORT=${ROLES%% *}; mkdir -p $T/run
case $1 in
init) psql -d postgres -qAtc "select 1 from pg_database where datname='load'" | grep -q 1 || { psql -d postgres -qc "create database load"; pgbench -i -s 100 -q load 2>&1 | tail -n 1; } ;;
run) pgbench -n -M prepared -c $3 -j 4 -T $2 ${4:+-R $4} load > $T/run/load.log 2>&1 & echo $! > $T/run/load.pid; wait; grep -E "tps|latency average" $T/run/load.log ;;
bg) setsid nohup $0 run $2 $3 $4 > /dev/null 2>&1 < /dev/null & ;;
stop) kill $(cat $T/run/load.pid) 2>/dev/null; sleep 0.5; echo stopped ;;
esac
