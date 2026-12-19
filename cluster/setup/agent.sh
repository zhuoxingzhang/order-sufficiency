#!/bin/bash
# agent.sh start|stop|status   the helper agent.py on this machine (127.0.0.1:56490)
. $HOME/tstar/mnenv.sh; umask 077
case $1 in
start) [ -s $T/run/agent.token ] || { echo "no token"; exit 1; }
  [ -f $T/run/agent.pid ] && kill $(cat $T/run/agent.pid) 2>/dev/null
  setsid nohup $PY agent.py > $T/log/agent.out 2>&1 < /dev/null & echo $! > $T/run/agent.pid; sleep 1; echo "$H: agent $(cat $T/run/agent.pid)" ;;
stop) kill $(cat $T/run/agent.pid) 2>/dev/null; rm -f $T/run/agent.pid ;;
status) kill -0 $(cat $T/run/agent.pid) 2>/dev/null && echo "$H: agent runs" || echo "$H: no agent" ;;
esac
