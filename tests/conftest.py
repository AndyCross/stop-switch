import os
from pathlib import Path

import pytest

from stopswitch.policy import Policy
from stopswitch.store import Store

ROOT = Path(__file__).resolve().parents[1]
PG = os.environ.get("STOPSWITCH_TEST_PG")  # e.g. host=localhost port=55432 user=postgres password=postgres dbname=postgres


def _pg_store():
    import psycopg

    with psycopg.connect(PG, autocommit=True) as con:
        con.execute("DROP SCHEMA public CASCADE")
        con.execute("CREATE SCHEMA public")
    return Store.postgres(PG)


@pytest.fixture(params=["sqlite"] + (["postgres"] if PG else []))
def store(request, tmp_path):
    s = Store.sqlite(str(tmp_path / "t.db")) if request.param == "sqlite" else _pg_store()
    s.init()
    return s


@pytest.fixture
def policy():
    return Policy.load(ROOT / "policy.toml")
