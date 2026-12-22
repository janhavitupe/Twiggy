"""Each test run creates its own database next to TEST_DATABASE_URL and drops it afterwards."""
import os
import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

import seed
from app.service import Refusal, Service

ADMIN_URL = os.environ.get("TEST_DATABASE_URL",
                           "postgresql://postgres:test@127.0.0.1:55432/twiggy_test")


@pytest.fixture(scope="session")
def db_url():
    name = f"twiggy_test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {name}")
        url = make_conninfo(ADMIN_URL, dbname=name)
        try:
            counts = seed.load(url, Path(__file__).parent.parent / "dataset")
            assert counts == {"restaurants": 120, "dishes": 3000}
            yield url
        finally:
            conn.execute(f"DROP DATABASE {name} WITH (FORCE)")


@pytest.fixture(scope="session")
def service(db_url):
    with ConnectionPool(db_url, min_size=1, max_size=10) as pool:
        yield Service(pool)


@pytest.fixture
def db(db_url):
    with psycopg.connect(db_url, autocommit=True, row_factory=dict_row) as conn:
        yield conn


@pytest.fixture
def user(service):
    def make(diet="nonveg", allergens=(), city="Bengaluru", budget=None):
        token = service.create_eval_user(diet, list(allergens), city, budget).token
        return service.user_id_for_token(token)
    return make


@pytest.fixture
def dish(db):
    """The first dish matching a SQL condition, at an open restaurant unless told otherwise."""
    def find(where="true", city="Bengaluru", is_open=True):
        row = db.execute(
            f"""SELECT d.* FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id
                WHERE r.city = %s AND r.is_open = %s AND ({where}) ORDER BY d.id LIMIT 1""",
            (city, is_open)).fetchone()
        assert row, f"the dataset has no dish where {where}"
        return row
    return find


@pytest.fixture
def refused():
    def check(code, fn, *args, **kwargs):
        with pytest.raises(Refusal) as caught:
            fn(*args, **kwargs)
        assert caught.value.code == code, caught.value
        return caught.value
    return check


