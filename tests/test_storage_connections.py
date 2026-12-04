"""Phase 8: the Storage keeps one persistent connection per thread (a measured speed-up)."""
import gc
import sqlite3
import threading
from pathlib import Path

import pytest

from voiceguard.rules import RuleEngine
from voiceguard.service import EvaluationService
from voiceguard.storage import Storage, StorageError

ROW = lambda i: {"conversation_id": f"c{i}", "messages": [{"speaker": "agent", "text": "I guarantee it"}]}


@pytest.fixture
def connects(monkeypatch):
    """Counts how many SQLite connections are opened."""
    calls = []
    real = sqlite3.connect

    def counting(*a, **k):
        calls.append(a)
        return real(*a, **k)
    monkeypatch.setattr("voiceguard.storage.sqlite3.connect", counting)
    return calls


def test_one_connection_is_reused_for_many_operations(tmp_path, connects):
    svc = EvaluationService(Storage(str(tmp_path / "a.db")))
    for i in range(50):
        svc.evaluate(ROW(i))
    svc.get_result(svc.evaluate(ROW(0)).result.evaluation_id)
    svc.summary()
    assert len(connects) == 1
    svc.close()


def test_each_thread_gets_its_own_connection_and_all_work(tmp_path, connects):
    svc = EvaluationService(Storage(str(tmp_path / "b.db")))
    errs = []

    def work(k):
        try:
            for i in range(20):
                svc.evaluate(ROW(k * 100 + i))
        except Exception as e:                       # noqa
            errs.append(e)
    ts = [threading.Thread(target=work, args=(k,)) for k in range(4)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert not errs and svc.summary()["total_conversations"] == 80
    assert len(connects) == 1 + 4                    # main thread + 4 workers
    svc.close()


def test_connection_is_released_when_its_thread_ends(tmp_path):
    st = Storage(str(tmp_path / "c.db"))
    t = threading.Thread(target=lambda: st.find_by_conversation("x"))
    t.start(); t.join(); gc.collect()
    live = [h for h in list(st._handles) if h.conn is not None]
    assert len(live) == 1                            # only the main thread's connection remains
    st.close()


def test_close_releases_the_file_so_it_can_be_deleted(tmp_path):
    db = tmp_path / "d.db"
    svc = EvaluationService(Storage(str(db)))
    svc.evaluate(ROW(1))
    svc.close()
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db) + suffix)
        if p.exists():
            p.unlink()                               # would fail on Windows if a handle were still open
    assert not db.exists()


def test_storage_usable_again_after_close(tmp_path):
    svc = EvaluationService(Storage(str(tmp_path / "e.db")))
    svc.evaluate(ROW(1)); svc.close()
    assert svc.evaluate(ROW(2)).status == "evaluated" and svc.summary()["total_conversations"] == 2
    svc.close()


def test_connection_is_replaced_after_a_database_error(tmp_path, connects):
    db = str(tmp_path / "f.db")
    svc = EvaluationService(Storage(db))
    svc.evaluate(ROW(1))
    other = sqlite3.connect(db)
    other.execute("ALTER TABLE findings RENAME TO findings_x")
    other.commit()
    with pytest.raises(StorageError):
        svc.evaluate(ROW(2))                         # findings table is "missing": error, rolled back
    other.execute("ALTER TABLE findings_x RENAME TO findings")
    other.commit(); other.close()
    n_before = len(connects)
    assert svc.evaluate(ROW(2)).status == "evaluated"
    assert len(connects) == n_before + 1             # the failed connection was discarded and reopened
    assert svc.summary()["total_conversations"] == 2
    svc.close()


def test_committed_data_is_visible_to_other_connections_immediately(tmp_path):
    db = str(tmp_path / "g.db")
    svc = EvaluationService(Storage(db))
    svc.evaluate(ROW(1))
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0] == 1
    svc.close()


def test_data_written_by_another_process_style_connection_is_seen(tmp_path):
    db = str(tmp_path / "h.db")
    st = Storage(db)
    assert st.find_by_conversation("c1") is None     # persistent connection has now been used
    svc2 = EvaluationService(Storage(db))
    svc2.evaluate(ROW(1))                             # a different Storage/connection writes it
    assert st.find_by_conversation("c1") is not None  # no stale snapshot on the persistent connection
    st.close(); svc2.close()
