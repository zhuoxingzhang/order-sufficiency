#!/bin/bash
# clean.sh   end the client sessions and the prepared transactions that an interrupted run left on this cluster
. $HOME/tstar/env.sh
for p in 56400 56401 56402; do
  psql -p $p -qAtc "select pg_terminate_backend(pid) from pg_stat_activity where datname='mn' and pid<>pg_backend_pid() and backend_type='client backend'" | wc -l
done | paste -sd' '
for p in 56401 56402; do psql -p $p -qAtc "select gid from pg_prepared_xacts where gid ~ '^(mn|y4)_'" | while read -r g; do psql -p $p -qc "rollback prepared '$g'"; done; done
psql -p 56400 -qAtc "select 'recovered', recover_prepared_transactions()"
for p in 56400 56401 56402; do psql -p $p -qAtc "select 'prepared on $p', count(*) from pg_prepared_xacts"; done
