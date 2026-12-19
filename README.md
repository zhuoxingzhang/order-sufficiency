# Atomic Visibility Is the Price of Mutable Redundancy: Schema, Placement and Write Order on Sharded SQL Engines

This repository is the artifact of the paper.
[`order-sufficiency-full.pdf`](order-sufficiency-full.pdf) is its full version, whose appendix holds the proofs (Appendix A) and further experimental results (Appendix B).
The repository holds the code, the inputs and the stored results behind the figures and numbers of Section 6 and the checks of the appendix.

| Directory | Paper | Contents |
|---|---|---|
| [`corpus/`](corpus) | Sections 6.1 and 6.2, Figure 4 | Cross-database write templates of GitLab and Sentry, classified by hand and by a second annotator, and audits of their readers |
| [`apps/`](apps) | Sections 6.1 and 6.2, Figures 4 and 8, Appendix B.1 | Static analyzer for Rails and Django applications, run on ten applications, GitLab and Sentry; its agreement with the hand labels; blind hand labels of 135 sampled templates; how derived values are maintained and where key values are handed over |
| [`cluster/`](cluster) | Sections 6.3 to 6.5, Figures 5 to 7, Appendix B.2 | Runs on three machines: two-phase commit, RAMP transactions, snapshot transactions and leveled commits on Citus, Vitess and TiDB, readers, pauses, replicas, clocks and crashes |
| [`deciders/`](deciders) | Figures 9 and 10, Appendices A and B.3 | Deciders of order-sufficiency, freezing and shard keys on GitLab, and the bounded searches and random tests that check the appendix |
| [`single-server/`](single-server) | none | The runs of the first version of the paper, with all nodes on one server |

The README of each directory describes its runs and lists the commands that recompute the numbers of the paper from the stored results, without a database.

## Requirements

- Python 3.11 or later and `pip install -r requirements.txt`; every script runs with `python -I`.
- For new runs of `cluster/`: PostgreSQL 18.7 with Citus 14.4.1, Vitess 24.0.5 with MySQL 8.4.2 and etcd 3.5.25, and TiDB 8.5.8 on three machines (see [`cluster/README.md`](cluster/README.md#setup)).
- For new runs of `corpus/` and `apps/`: checkouts of the analyzed applications at the commits given there, whose code is read but never run.

## License

The code is released under the MIT License (see [`LICENSE`](LICENSE)).
The schema facts, model names, identifiers and code locations extracted from GitLab, Sentry and the ten applications (`deciders/data`, `corpus/out`, `apps/out`) remain subject to the licenses of these projects.
