"""Verify that the Python environment can read and write SQLite data in memory."""

import sqlite3
from contextlib import closing


def test_sqlite_round_trip_in_memory():
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.execute("CREATE TABLE transactions (id INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO transactions (id) VALUES (?)", (42,))
        connection.commit()

        assert connection.execute("SELECT id FROM transactions").fetchall() == [(42,)]
