#!/bin/bash
# replica.sh init|start|stop|wipe|mode async|mode apply|status    the streaming replica of the other worker on this machine
#   56411 on m3 follows 56401 (worker 1 on m2); 56412 on m2 follows 56402 (worker 2 on m3)
# mode (on the machine of a primary): apply makes a commit wait until its replica has applied it, async does not wait;
#   either way, the primary keeps 16 GB of log, so that a replica that lags can still follow
. $HOME/tstar/env.sh; cd $T; mkdir -p data log
case $H in m2) R=56412; P=56402; MINE=56401; NAME=r56411 ;; m3) R=56411; P=56401; MINE=56402; NAME=r56412 ;; *) echo "no replica here"; exit 1 ;; esac
case $1 in
init)
  [ -e data/$R ] && { echo "data/$R exists"; exit 1; }
  pg_basebackup -h 127.0.0.1 -p $P -D data/$R -X stream -c fast -R -d "host=127.0.0.1 port=$P user=$PGUSER application_name=r$R" || exit 1
  printf "port = $R\nhot_standby_feedback = on\nshared_buffers = 4GB\nsynchronous_standby_names = ''\n" >> data/$R/postgresql.conf
  # ALTER SYSTEM settings of the primary come with the copy and would win
  sed -i '/^synchronous_standby_names/d;/^port/d' data/$R/postgresql.auto.conf
  grep -c primary_conninfo data/$R/postgresql.auto.conf ;;
start) pg_ctl -D data/$R -l log/$R.log -w -t 120 start > /dev/null && echo "$H: $R started" ;;
stop) pg_ctl -D data/$R -m fast -w stop > /dev/null && echo "$H: $R stopped" ;;
mode) if [ $2 = apply ]; then V="'$NAME'"; C=remote_apply; else V="''"; C=on; fi
  psql -p $MINE -qc "alter system set wal_keep_size = '16GB'"
  psql -p $MINE -qc "alter system set synchronous_standby_names = $V" && psql -p $MINE -qc "alter system set synchronous_commit = $C" && psql -p $MINE -qAtc "select pg_reload_conf()" > /dev/null
  sleep 1; psql -p $MINE -qAtc "select current_setting('synchronous_standby_names'), current_setting('synchronous_commit')" ;;
wipe) [ -e data/$R/postmaster.pid ] && { echo "$R runs"; exit 1; }; rm -rf data/$R; echo "$H: $R removed" ;;
status) echo "$H: $(pg_isready -p $R)"; psql -p $MINE -qAtc "select application_name, state, sync_state, replay_lag from pg_stat_replication" ;;
esac
