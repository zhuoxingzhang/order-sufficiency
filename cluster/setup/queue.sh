#!/bin/bash
# queue.sh start|stop|list|log JOB     run the scripts in ~/tstar/queue one after another, in the order of their names
#   A job is a bash file NAME.job; its output goes to queue/out/NAME.out, and the file moves to queue/done/ afterwards.
#   A line "# limit SECS" in the job bounds its running time (default 3600).
cd $HOME/tstar; mkdir -p queue/out queue/done; umask 077
case $1 in
start) [ -f run/queue.pid ] && kill -0 $(cat run/queue.pid) 2>/dev/null && { echo "the queue already runs"; exit; }
  setsid nohup bash $HOME/tstar/queue.sh loop > /dev/null 2>&1 < /dev/null & sleep 0.5; echo started ;;
loop) echo $$ > run/queue.pid
  while true; do
    j=$(ls -1 queue/*.job 2>/dev/null | head -n 1)
    [ -z "$j" ] && { sleep 2; continue; }
    n=$(basename $j .job); echo $n > run/queue.now; s=$(date +%s)
    l=$(sed -n 's/^# limit //p' $j | head -n 1)
    timeout -k 20 ${l:-3600} bash $j > queue/out/$n.out 2>&1 < /dev/null; rc=$?
    echo "$(date '+%F %T') $n rc=$rc $(($(date +%s) - s)) s" >> queue/history; mv $j queue/done/; rm -f run/queue.now
  done ;;
stop) kill $(cat run/queue.pid) 2>/dev/null; rm -f run/queue.pid; echo stopped ;;
list) date '+%F %T'; echo "now: $(cat run/queue.now 2>/dev/null)"; ls -1 queue/*.job 2>/dev/null | xargs -r -n 1 basename | tr '\n' ' '; echo; tail -n ${2:-12} queue/history 2>/dev/null ;;
log) tail -n ${3:-30} queue/out/$2.out ;;
esac
