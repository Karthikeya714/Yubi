#!/usr/bin/env python
"""Micro-benchmark behind the Phase 8 storage change: cost of SQLite operations in isolation.

    python scripts/storage_microbench.py

Compares inserting one row per transaction with (a) a new connection per operation (what Storage
did before Phase 8) and (b) one persistent connection (what it does now), under several journal /
synchronous settings, plus an open-read-close loop. Numbers are machine specific; run it on yours.
"""
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from voiceguard.storage import SCHEMA  # noqa: E402

N = 300
ROW = lambda i: (f"e{i}", f"c{i}", "h", "1", "f", "clean", None, 0, 20, 1.0, "t")
INSERT = "INSERT INTO evaluations VALUES (?,?,?,?,?,?,?,?,?,?,?)"


def make_db(journal="WAL"):
    path = os.path.join(tempfile.mkdtemp(prefix="vg-micro-"), "m.db")
    c = sqlite3.connect(path)
    c.execute(f"PRAGMA journal_mode={journal}")
    c.executescript(SCHEMA)
    c.commit(); c.close()
    return path


def measure(label, fn):
    t = time.perf_counter()
    fn()
    print(f"{label:62s} {1000 * (time.perf_counter() - t) / N:8.3f} ms/op", flush=True)


def new_connection_per_op(journal, sync, anchor=False):
    path = make_db(journal)
    held = sqlite3.connect(path) if anchor else None

    def run():
        for i in range(N):
            c = sqlite3.connect(path, timeout=30)
            c.execute("PRAGMA foreign_keys=ON"); c.execute(f"PRAGMA synchronous={sync}")
            c.execute(INSERT, ROW(i)); c.commit(); c.close()
    measure(f"new connection per op | {journal:6s} sync={sync:6s} anchor={anchor}", run)
    if held:
        held.close()


def persistent_connection(journal, sync):
    path = make_db(journal)
    c = sqlite3.connect(path)
    c.execute(f"PRAGMA synchronous={sync}")

    def run():
        for i in range(N):
            c.execute(INSERT, ROW(i)); c.commit()
    measure(f"ONE persistent connection | {journal:6s} sync={sync:6s}", run)
    c.close()


def batched_single_transaction():
    path = make_db("WAL")
    c = sqlite3.connect(path)
    c.execute("PRAGMA synchronous=NORMAL")

    def run():
        for i in range(N):
            c.execute(INSERT, ROW(i))
        c.commit()
    measure("ONE persistent connection, ONE transaction for all rows", run)
    c.close()


def open_read_close():
    path = make_db("WAL")

    def run():
        for _ in range(N):
            c = sqlite3.connect(path)
            c.execute("SELECT 1 FROM evaluations LIMIT 1").fetchall()
            c.close()
    measure("open + read + close only (no write), WAL", run)


if __name__ == "__main__":
    print(f"python {sys.version.split()[0]}, sqlite {sqlite3.sqlite_version}, {N} operations each")
    new_connection_per_op("WAL", "NORMAL"); new_connection_per_op("WAL", "NORMAL", anchor=True)
    new_connection_per_op("WAL", "FULL"); new_connection_per_op("DELETE", "FULL")
    persistent_connection("WAL", "NORMAL"); persistent_connection("WAL", "FULL")
    persistent_connection("DELETE", "FULL"); batched_single_transaction(); open_read_close()
