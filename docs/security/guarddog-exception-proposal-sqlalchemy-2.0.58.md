# GuardDog exception proposal: SQLAlchemy 2.0.58 (for separate review; NOT applied)

Status: proposal only. `scripts/check_guarddog_report.py` and every workflow
still fail on these findings. No allowlist or ignore is wired anywhere.

Scope: the exact primary-image wheel
`sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl`,
sha256 `3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`
(matches `trading-pip-install-artifacts.json` in CI run 47477795151 and an
independent `pip download` of the same file).

| Rule | Location | Matched text | Assessment |
|---|---|---|---|
| threat-filesystem-autostart | sqlalchemy/testing/profiling.py:303 | `".profile"` | Default extension for cProfile dump files in SQLAlchemy's test-suite profiler (`stats.dump_stats(dumpfile)`); not a shell profile. |
| threat-filesystem-autostart | sqlalchemy/testing/profiling.py:200 | `open(` | Reads the profiling statistics file `self.fname`. |
| threat-filesystem-autostart | sqlalchemy/testing/profiling.py:219 | `open(` | Writes the same profiling statistics file. |
| capability-filesystem-delete | sqlalchemy/dialects/sqlite/provision.py:136 | `os.remove(` | Test provisioning deletes a temporary attached SQLite database. |
| capability-filesystem-read | sqlalchemy/dialects/oracle/cx_oracle.py:888 | `.read(` | Reads Oracle LOB values returned by the driver. |
| capability-network-download / -outbound | sqlalchemy/dialects/oracle/base.py:421 | `fetch(` | Documentation heading about the SQL `FETCH` clause. |
| capability-process-spawn | sqlalchemy/orm/_orm_constructors.py:1379 | `eval(` | Docstring warning not to pass untrusted strings to `relationship()`. |

Proposed narrow exception (if approved): bind to the exact wheel sha256 above
and to the exact `(rule, location)` pairs in this table; any other finding,
location, version or digest must still fail closed.
