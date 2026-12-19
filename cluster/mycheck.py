"""Health checks over the MySQL protocol: vitess (an atomic commit on both shards), tidb (both storage nodes are up, and the rows are where they belong).
usage: python -I mycheck.py vitess|tidb"""
import os, sys, time
import pymysql

if sys.argv[1] == 'vitess':
    c = pymysql.connect(host='127.0.0.1', port=56466, user='root', database='ks', autocommit=True, connect_timeout=10, read_timeout=20, write_timeout=20)
    cur, ids = c.cursor(), '(-1, -2, -3, -4, -5, -6)'
    cur.execute(f'delete from parent where pid in {ids}')
    cur.execute('begin')
    cur.execute('insert into parent(pid) values (-1), (-2), (-3), (-4), (-5), (-6)')
    cur.execute('commit')
    cur.execute(f'select count(*) from parent where pid in {ids}')
    n = cur.fetchone()[0]
    cur.execute(f'delete from parent where pid in {ids}')
    print('Vitess commits on both shards' if n == 6 else f'{n} of 6 rows')
    sys.exit(n != 6)
for _ in range(12):
    try:
        c = pymysql.connect(host='127.0.0.1', port=56450, user='root', password=os.environ['TIDB_PW'], connect_timeout=10, read_timeout=20, write_timeout=20)
        cur = c.cursor()
        cur.execute("select count(*) from information_schema.tikv_store_status where store_state_name = 'Up'")
        n = cur.fetchone()[0]
        if n >= 2:
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import tidb_prep
            w = tidb_prep.check()
            print(f'TiDB: {n} storage nodes are up,', w or 'all rows are where they belong')
            if not w:
                sys.exit(0)
    except (pymysql.Error, OSError, AssertionError) as e:
        print(repr(e)[:300])
    time.sleep(3)
sys.exit(1)
