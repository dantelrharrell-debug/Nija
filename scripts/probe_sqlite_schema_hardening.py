"""Read-only CVE-2026-119586 core-library probe (no shell, no CLI).

Builds a throwaway database whose ``sqlite_schema.sql`` carries a planted
``.shell`` dot-command after the CREATE statement, then reopens it.  SQLite
cores with upstream check-in e21c5bc59ae6 (3.54.1, Amazon Linux
3.40.0-1.amzn2023.0.10) reject the schema as malformed; unpatched cores accept
it and expose the planted text through ``iterdump()``.  Python never executes
dot-commands, so ``marker_created`` must always be false.
"""
import json, os, sqlite3, tempfile
work = tempfile.mkdtemp()
db = os.path.join(work, "t.db")
marker = os.path.join(work, "pwned")
c = sqlite3.connect(db)
c.execute("CREATE TABLE t1(a,b,c)")
c.execute("INSERT INTO t1 VALUES(1,2,3)")
c.commit()
c.execute("PRAGMA writable_schema=ON")
c.execute("UPDATE sqlite_schema SET sql = sql || ';' || char(10) || '.shell touch ' || ? WHERE name='t1'", (marker,))
c.commit()
c.close()
out = {"sqlite_version": sqlite3.sqlite_version}
c = sqlite3.connect(db)
try:
    out["fresh_integrity_check"] = c.execute("PRAGMA integrity_check").fetchone()[0]
except sqlite3.DatabaseError as e:
    out["fresh_integrity_check"] = "error: " + str(e)
try:
    out["fresh_select"] = c.execute("SELECT * FROM t1").fetchall()
except sqlite3.DatabaseError as e:
    out["fresh_select"] = "error: " + str(e)
out["iterdump_lines_with_dot_command"] = None
try:
    out["iterdump_lines_with_dot_command"] = sum(1 for l in c.iterdump() if ".shell" in l)
except sqlite3.DatabaseError as e:
    out["iterdump_lines_with_dot_command"] = "error: " + str(e)
c.close()
c = sqlite3.connect(db)
c.execute("PRAGMA writable_schema=ON")
out["writable_schema_integrity_check"] = c.execute("PRAGMA integrity_check").fetchone()[0]
c.close()
out["marker_created"] = os.path.exists(marker)
print(json.dumps(out, sort_keys=True))
