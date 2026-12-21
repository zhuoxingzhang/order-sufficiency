# Cluster (Sections 6.3 to 6.5, Figures 5 to 7, Appendix B.2)

Runs on three machines with separate storage: the cost of atomic visibility and of write order, what readers see without any injected delay, and what crashes leave behind.

| Paper | Program | Results |
|---|---|---|
| Section 6.3, Figures 5a and 5b; Appendix B.2, larger updates and variants | `grid_cost.py` parts `k8`, `sweep` | `results/cost.jsonl` |
| Section 6.3, Figures 5c to 5e (contended renames) | `grid_contend.py` parts `main`, `hot`, `size` | `results/contend.jsonl` |
| Section 6.3, Figure 6a (distance) | `grid_rtt.py` | `results/rtt.jsonl` |
| Section 6.3, Figure 6b (rounds) | `grid_cost.py` part `rounds` | `results/rounds.jsonl` |
| Section 6.4, Figure 7a; Appendix B.2, further readers | `grid_misc.py anomaly`, `anomaly_vt` | `results/anomaly.jsonl`, `results/anomaly_vt.jsonl` |
| Section 6.4, Figure 7b (skew) | `grid_misc.py skew` | `results/skew.jsonl`, `results/skew_*.txt` |
| Section 6.4, Figures 7c and 7d (pauses), reports | `grid_contend.py` parts `pause`, `slot`, `report` | `results/contend.jsonl` |
| Section 6.4, replicas | `grid_misc.py replica`, `replica_vt` | `results/replica.jsonl`, `results/replica_vt.jsonl` |
| Section 6.4, clocks | `clock.py` | `results/clock.csv` |
| Section 6.5, Figure 7e (crashes) | `grid_misc.py fault` | `results/fault.jsonl` |
| Appendix B.2, reference tables | `grid_misc.py ref` | `results/ref.jsonl` |
| Appendix B.2, recovery, locks and deadlocks | `w6_recovery.py`, `w6_fence.py`, `w6_dl_run.py` | `results/w6_rec.jsonl`, `results/w6_fence.jsonl`, `results/w6_dl.jsonl` |

The stored results reproduce the numbers and figures of the paper without a database:

```bash
python -I claims.py results       # every number of Sections 6.3 to 6.5 and Appendix B.2
python -I figures.py results      # Figures 4 to 7 as TikZ code
```

## Setup

- Machines `m1`, `m2` and `m3`, each with an 8-core AMD Ryzen 7 9700X, 60 GB of memory and an NVMe disk, under Ubuntu 26.04, connected by 1 Gbit/s Ethernet.
  `m1` runs the clients and the coordinator of Citus, the gateway and the topology server of Vitess, or the SQL and placement servers of TiDB.
  `m2` and `m3` hold the data and, where replicas are studied, a replica of each other.
- PostgreSQL 18.7 with Citus 14.4.1; Vitess 24.0.5 with MySQL 8.4.2 and etcd 3.5.25; TiDB 8.5.8.
  `setup/node.sh`, `setup/vt.sh` and `setup/tidb.sh` start them with the settings of the paper.
  `setup/sys.sh` switches between the engines, of which only one runs at a time.
- `setup/replica.sh` creates, starts and removes streaming replicas of the Citus workers; `mode async` and `mode apply` choose whether a commit waits until the replica has applied it.
- Every commit is flushed to disk (`fsync` and the defaults of every engine).
- The machines admit only ssh connections, so all traffic between them runs through ssh tunnels (`setup/mesh.sh`).
  One ssh process handles no more messages than one core allows.
  The links that carry the load therefore consist of four tunnels that share a local port (`setup/reuse.c`), and `setup/hold.py` keeps the ports of the servers free while a server is down.
  A round trip of a query takes 0.2 ms.
- `agent.py` runs on every machine and serves clock readings, crashes, restarts and background load to the programs on `m1`.
- `setup/queue.sh` runs the experiments one after another.

## Programs

- `x7bench.py` is the benchmark client for single updates of k rows (templates `ins`, `del` and `rep`, and `chain`); its docstring defines every way of writing.
  The paper uses `h` and `hA` (2PC of the engine), `Pd` (2PC by the client with a logged decision), `Pp` (the same without the log), `RF` and `RS` (RAMP-Fast and RAMP-Small), `Los` (leveled commits with an outbox), `Ls` (without it), `Lt` (without it and on the shard tables, as `Pd`), `Es` (eager first round), `Ps` (ordered 2PC), `ms` (the default mode of Vitess) and `b` (one commit per row).
  For every cell, the paper compares with the fastest 2PC.
- `contend.py` runs writers and readers that meet on hot groups, in an open loop with Poisson arrivals.
  `--pause last`, `all` and `late` place the pause before the last round, before every round with the locks taken first, or before every round with the locks taken after it.
  `--read report` joins all projects with their groups instead of following one reference.
- `anomaly.py` counts the runs in which a reader sees a child without its parent or a stale copy while one writer inserts, deletes or copies; `--rroute replica` reads from the replicas.
  `anomaly_vt.py` does the same on Vitess and `reftab.py` for rows of a reference table.
- `skew.py` measures the time between the two commits of one 2PC, `clock.py` the drift between the clocks of the machines.
- `fault.py` kills clients, relay, coordinator or worker, or cuts the network to a worker, while 32 clients move projects to new groups and 8 readers look for orphans.
  Its method `2pcd` is a 2PC that the clients run themselves, with a resolver that finishes the transactions of crashed clients.
- `w6_recovery.py`, `w6_fence.py` and `w6_dl_run.py` test the relay against racing updates, the locks of concurrent updates, and deadlocks across workers.
- `x7_proxy.py` relays connections with an added delay (Figure 6a).

Every program prints one JSON line per run; the `grid_*.py` programs run all cells of an experiment in random order and skip the cells that their result file already holds.

After minutes of heavy writing, the disk of one machine stalled for a minute or two, with flushes of 200 instead of 0.5 ms.
`fsyncwatch.py` therefore times a small synchronous write five times per second on every machine.
The `grid_*.py` programs start a run only once the disks have been quiet for ten seconds, and repeat a run during which a write took more than 30 ms.
The field `disk` of a result lists the slow writes that remained; an empty list marks an undisturbed run, and crashes are expected to show some.
