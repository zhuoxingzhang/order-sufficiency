# common settings of the multi-node runs (sourced)
export T=$HOME/tstar
export PATH=$T/pg/bin:/usr/local/bin:/usr/bin:/bin PGPASSFILE=$T/pgpass PGUSER=tstar PGHOST=127.0.0.1 PGDATABASE=mn
export LD_LIBRARY_PATH=$T/pg/lib
H=$(hostname -s)
case $H in
  m1) ROLES="56400" ;;
  m2) ROLES="56401" ;;
  m3) ROLES="56402" ;;
esac
