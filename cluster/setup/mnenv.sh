. $HOME/tstar/env.sh; cd $T/mn; export X7_WORK=$T/mn/work PY="$T/venv/bin/python -I"; mkdir -p work res log
export TIDB_PW=$(sed 's/.*://' $T/pgpass) X7_TIDB_PORT=56450 X6_VT_PORT=56466
