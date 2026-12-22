"""What is on the drive after the program is killed."""

import random
import subprocess
import sys
import threading
import time

import pytest

pytest.importorskip("sqlcipher3")

from pdm_memory.storage import portable
from pdm_memory.storage.portable import create_store, open_store
from pdm_memory.storage.portable_errors import WrongKeyError

KEY = "PDMKEY-0123-4567-89AB-CDEF-GHJK-MNPQ-RS4S"
ROWS = 2000

SAVER = """
import sys
from pdm_memory.storage.portable import open_store
store = open_store(sys.argv[1], sys.argv[2])
home = store.collections()[0].id
number = 0
while True:
    with store.use(home) as memory:
        memory.save(f"fact {number}", tags=["one", "two", "three"])
    print(number, flush=True)
    number += 1
"""

# Stops in the middle of a large write, with pages already in the database file.
HALF_WRITER = """
import sys, time
from pdm_memory.storage import portable
database = sys.argv[1] + "/memory.pdmstore"
key = portable.derive_database_key(sys.argv[2], portable.read_store_id(sys.argv[1]))
connection = portable.open_connection(database, key, mode="rw")
connection.execute("PRAGMA cache_size = 5")
connection.execute("BEGIN IMMEDIATE")
connection.execute("CREATE TABLE half_done (text TEXT)")
connection.execute("UPDATE filler SET text = upper(text)")
print("written", flush=True)
time.sleep(60)
"""


@pytest.fixture()
def store_folder(tmp_path):
    folder = tmp_path / "PDM Memory"
    create_store(folder, KEY)
    return folder


def child(script, folder):
    return subprocess.Popen(
        [sys.executable, "-c", script, str(folder), KEY],
        stdout=subprocess.PIPE,
        text=True,
    )


def raw_connection(folder, mode="rw"):
    key = portable.derive_database_key(KEY, portable.read_store_id(folder))
    return portable.open_connection(folder / "memory.pdmstore", key, mode=mode)


def contents(folder):
    return {path.name: path.read_bytes() for path in sorted(folder.iterdir())}


@pytest.mark.parametrize("attempt", range(10))
def test_a_kill_keeps_every_confirmed_save(store_folder, attempt):
    saver = child(SAVER, store_folder)
    lines = [saver.stdout.readline()]
    assert lines[0], "the child did not save"
    reader = threading.Thread(target=lambda: lines.extend(saver.stdout))
    reader.start()
    time.sleep(random.uniform(0.02, 0.4))
    saver.kill()
    reader.join()
    saver.wait()
    confirmed = {f"fact {int(line)}" for line in lines if line.endswith("\n")}

    with open_store(store_folder, KEY) as store:
        home = store.collections()[0].id
        kept = {
            row.compressed_fact for row in store.driver.list(user=home, limit=100_000)
        }
        assert (
            store.driver._conn().execute("PRAGMA cipher_integrity_check").fetchall()
            == []
        )
    assert confirmed <= kept
    assert len(kept - confirmed) <= 1


@pytest.mark.parametrize("half_written_first_page", [False, True])
def test_a_wrong_key_after_a_kill_changes_nothing(
    store_folder, half_written_first_page
):
    connection = raw_connection(store_folder)
    connection.execute("CREATE TABLE filler (text TEXT)")
    connection.executemany("INSERT INTO filler VALUES (?)", [("row " * 50,)] * ROWS)
    connection.commit()
    connection.close()

    writer = child(HALF_WRITER, store_folder)
    assert writer.stdout.readline() == "written\n"
    writer.kill()
    writer.wait()
    assert (store_folder / "memory.pdmstore-journal").stat().st_size > 0
    if half_written_first_page:
        with open(store_folder / "memory.pdmstore", "r+b") as database:
            database.seek(200)
            database.write(b"\x00" * 400)

    before = contents(store_folder)
    with pytest.raises(WrongKeyError):
        open_store(store_folder, portable.new_memory_key())
    assert contents(store_folder) == before

    with open_store(store_folder, KEY) as store:
        query = store.driver._conn().execute
        assert (
            query(
                "SELECT count(*) FROM filler WHERE text = ?", ("row " * 50,)
            ).fetchone()[0]
            == ROWS
        )
        assert (
            query("SELECT 1 FROM sqlite_master WHERE name = 'half_done'").fetchone()
            is None
        )
        assert query("PRAGMA cipher_integrity_check").fetchall() == []
