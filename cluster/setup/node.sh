#!/bin/bash
# node.sh init|start|stop|status|disk SINCE|io|refresh [full]   the PostgreSQL servers of this machine (coordinator 56400 on m1, workers 56401/56402 on m2/m3)
. $HOME/tstar/env.sh; cd $T; mkdir -p data log sock
case $1 in
init)
  for p in $ROLES; do
    [ -e data/$p ] && { echo "data/$p exists"; continue; }
    umask 077; sed 's/.*://' pgpass > pwfile
    initdb -D data/$p -U tstar --auth=scram-sha-256 --pwfile=pwfile -E UTF8 --locale=C.UTF-8 > log/initdb_$p.log 2>&1 || { tail -n 5 log/initdb_$p.log; exit 1; }
    rm -f pwfile
    cat >> data/$p/postgresql.conf <<C
port = $p
listen_addresses = '127.0.0.1'
unix_socket_directories = '$T/sock'
shared_preload_libraries = 'citus'
citus.node_conninfo = 'sslmode=disable'
shared_buffers = 8GB
max_connections = 800
max_prepared_transactions = 1600
wal_level = replica
max_wal_size = 16GB
min_wal_size = 4GB
track_commit_timestamp = on
log_min_messages = warning
C
    echo "$H: $p initialised"
  done ;;
start) for p in $ROLES; do for _ in 1 2 3 4 5 6; do pg_isready -q -h 127.0.0.1 -p $p || pg_ctl -D data/$p -l log/$p.log -w -t 60 start > /dev/null && { echo "$H: $p started"; break; }; sleep 3; done; done ;;
stop) for p in $ROLES; do pg_ctl -D data/$p -m ${2:-fast} -w stop > /dev/null && echo "$H: $p stopped"; done ;;
status) for p in $ROLES; do echo "$H: $(pg_isready -p $p)"; done ;;
disk) awk -v s="$2" '$1 >= s {n++; if ($2 > m) m = $2} END {printf "%d %.1f ", n, m}' log/stall.txt    # slow writes since that time: their number, the slowest (ms)
  tail -n 400 log/fsync.txt | awk -v s="$2" 'NF > 5 {if ($5 - 5 >= s && $3 > w) w = $3; l = $3} END {printf "%.3f %.3f ", w, l}'; echo -n "$(($(date +%s) - $(stat -c %Y run/fsyncwatch.beat))) "
  awk -v r="$(awk '$2 > 100 {c++} (FNR == NR || $2 > 100) && NF != 2 && $NF > r {r = $NF} END {print c ? r : -1}' log/refresh.txt log/stall.txt)" \
    '$3 == "nvme0n1" {print r < 0 ? 0 : $19 + int($10 / 128) - r}' /proc/diskstats ;;   # largest median of 10 s since then, the last one, the age of the sampler's last sign of life (s), writes into the cache since the last refresh or stall (0 for a disk that never stalled)
io) awk '$3 == "nvme0n1" {print $8, int($10 / 2048)}' /proc/diskstats ;;      # write commands and MB written since the start of the machine
refresh) python3 -I mn/refresh.py "${@:2}" ;;       # bring the disk back to its normal speed, see refresh.py
esac

