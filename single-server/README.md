# Runs on one server

The first version of the paper measured Citus and Vitess with all nodes on one server (two 64-core AMD EPYC 7742 processors, 1 TB of memory) and injected delays.
The paper now reports the runs on three machines in [`../cluster`](../cluster) instead.
The figure, section and theorem numbers in this directory are those of the first version.

| Directory | Contents |
|---|---|
| [`engines/`](engines) | Orphans and inconsistent copies on Citus and Vitess under one two-phase commit and under ordered commits, by read direction and pause |
| [`cost/`](cost) | Latency and throughput of leveled commits relative to the fastest two-phase commit |
| [`recovery/`](recovery) | Recovery of a stopped update and deadlocks across workers |

These runs used PostgreSQL 17.11 with Citus 14.2.0, and Vitess 24.0.5 with MySQL 8.4.2 (see [`engines/README.md`](engines/README.md#setup)).
