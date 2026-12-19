# sys.sh (sourced by the jobs on m1)   which system runs on the cluster: use citus | use tidb | use vitess | use none
. $HOME/tstar/mnenv.sh
ask() { $PY - "$@" <<'P'
import sys; sys.path.insert(0, '.')
from agentlib import Agent
m, script, args = sys.argv[1], sys.argv[2], sys.argv[3:]
r = Agent(m).ask('run', script=script, args=args, secs=600)
print(r['out'].strip()); sys.exit(r['rc'])
P
}
normal() {  # normal SYSTEM   undo what an interrupted job may have left behind: loads, relays before the workers, commits that wait for a replica
  timeout 60 $PY - <<'P'
import sys; sys.path.insert(0, '.')
from agentlib import PORTS, Agent
for m in PORTS:
    Agent(m).ask('unload')
P
  if [ $1 = vitess ]; then ask m2 vt.sh unload; fi
  if [ $1 = citus ]; then
    [ "$(timeout 30 psql -h 127.0.0.1 -p 56400 -d mn -Atc "select count(*) from run_command_on_workers('select current_setting(''synchronous_standby_names'')') where success and result = ''")" = 2 ] ||
      { ask m2 replica.sh mode async; ask m3 replica.sh mode async; }
    timeout 60 $PY -c "import sys; sys.path.insert(0, '.'); import grid_rtt as g; g.nodes(g.NATIVE)"
  fi
}
healthy() {  # healthy SYSTEM   does it answer (and commit) on both workers?
  case $1 in
  none) return 0 ;;
  citus) [ "$(timeout 30 psql -h 127.0.0.1 -p 56400 -d mn -Atc "select count(*) from run_command_on_workers('select 1') where success" 2> /dev/null)" = 2 ] ;;
  tidb) timeout 200 $PY mycheck.py tidb || { $PY tidb_prep.py; $PY mkmaps.py tidb; timeout 200 $PY mycheck.py tidb; } ;;
  vitess) ask m1 vt.sh check | grep 'commits on both' ;;
  esac
}
use() {
  if [ "$(cat $T/run/system 2>/dev/null)" = $1 ]; then normal $1 > /dev/null 2>&1; healthy $1 && { echo "already $1"; return; }; fi
  for try in 1 2 3; do
    echo "$(date +%T) switching to $1"; echo switching > $T/run/system
    ask m1 tidb.sh stop; ask m2 tidb.sh stop; ask m3 tidb.sh stop
    [ -f $T/vt.sh ] && { ask m1 vt.sh stop; ask m2 vt.sh stop; ask m3 vt.sh stop; }
    if [ $1 = citus ]; then ask m2 node.sh start; ask m3 node.sh start; ask m1 node.sh start
    else ask m1 node.sh stop; ask m2 node.sh stop; ask m3 node.sh stop; fi
    case $1 in
    tidb) ask m1 tidb.sh start pd; ask m2 tidb.sh start tikv; ask m3 tidb.sh start tikv; sleep 5; ask m1 tidb.sh start tidb; sleep 10 ;;
    vitess) ask m1 vt.sh start; ask m2 vt.sh start & a=$!; ask m3 vt.sh start & b=$!; wait $a $b; ask m1 vt.sh ready ;;
    esac
    normal $1 > /dev/null 2>&1
    healthy $1 && { echo $1 > $T/run/system; echo "$(date +%T) $1 runs"; return; }
    echo "$(date +%T) $1 is not healthy"
  done
  echo "FAILED to start $1"; exit 1
}
