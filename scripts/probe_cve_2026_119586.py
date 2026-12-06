"""Collect CVE-2026-119586 applicability evidence inside one container image.

Run with the image's own interpreter, network disabled and a read-only root
filesystem. Prints JSON: SQLite version, shared-library SHA-256, the APK
database checksum comparison, recover/CLI presence and the result of a hostile
schema that embeds ``.shell``/``.system`` dot commands. It never runs a CLI.
"""
import base64
import glob
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile


def _apk_record(package: str) -> dict:
    with open("/lib/apk/db/installed", encoding="utf-8") as handle:
        blocks = handle.read().split("\n\n")
    for block in blocks:
        lines = block.splitlines()
        if f"P:{package}" not in lines:
            continue
        rec = {line[:1]: line[2:] for line in lines if line[:2] in ("P:", "V:", "A:", "C:", "o:")}
        files, current = {}, None
        for line in lines:
            if line.startswith("R:"):
                current = line[2:]
            elif line.startswith("Z:") and current:
                files[current] = line[2:]
        rec["file_checksums"] = files
        return rec
    return {}


def main() -> None:
    """Print the evidence document."""
    out = {"sqlite_version": sqlite3.sqlite_version}
    lib = os.path.realpath("/usr/lib/libsqlite3.so.0")
    with open(lib, "rb") as handle:
        data = handle.read()
    out["library"] = {
        "path": lib,
        "sha256": hashlib.sha256(data).hexdigest(),
        "sha1_b64": base64.b64encode(hashlib.sha1(data, usedforsecurity=False).digest()).decode(),
        "recover_symbol_hits": data.count(b"sqlite3_recover"),
        "dot_recover_hits": data.count(b".recover"),
        "shell_dot_commands_hits": data.count(b".shell") + data.count(b".system"),
    }
    out["apk_db"] = _apk_record("sqlite-libs")
    want = out["apk_db"].get("file_checksums", {}).get(os.path.basename(lib), "")
    out["library"]["apk_db_checksum_matches"] = want == "Q1" + out["library"]["sha1_b64"]
    dirs = os.environ.get("PATH", "").split(":") + ["/usr/bin", "/usr/local/bin", "/bin"]
    out["sqlite3_cli_paths"] = sorted({p for d in dirs for p in glob.glob(os.path.join(d, "sqlite3*"))
                                       if os.path.isfile(p)})
    out["shutil_which_sqlite3"] = shutil.which("sqlite3")
    out["python_module_recover_callables"] = sorted(
        f"{owner.__name__}.{name}" for owner in (sqlite3, sqlite3.Connection) for name in dir(owner)
        if "recover" in name.lower() and callable(getattr(owner, name)))
    work = tempfile.mkdtemp()
    db, marker = os.path.join(work, "hostile.db"), os.path.join(work, "cve-2026-119586-pwned")
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t(a)")
    con.execute("PRAGMA writable_schema=ON")
    con.execute("UPDATE sqlite_schema SET sql=? WHERE name='t'",
                (f"CREATE TABLE t(a) /*\n.shell touch {marker}\n.system touch {marker}\n*/",))
    con.commit()
    con.close()
    con = sqlite3.connect(db)
    hostile = {
        "schema_sql_contains_dot_shell": ".shell" in con.execute("SELECT sql FROM sqlite_schema").fetchone()[0],
        "integrity_check": con.execute("PRAGMA integrity_check").fetchone()[0],
        "rows": con.execute("SELECT count(*) FROM t").fetchone()[0],
        "iterdump_lines": sum(1 for _ in con.iterdump()),
    }
    try:
        con.execute("SELECT * FROM sqlite_dbpage").fetchall()
        hostile["dbpage_vtab"] = True
    except sqlite3.Error as exc:
        hostile["dbpage_vtab"] = "unavailable: " + str(exc)
    con.close()
    hostile["marker_created"] = os.path.exists(marker)
    out["hostile_db"] = hostile
    out["compile_options"] = [r[0] for r in sqlite3.connect(":memory:").execute("PRAGMA compile_options")]
    print(json.dumps(out, indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
