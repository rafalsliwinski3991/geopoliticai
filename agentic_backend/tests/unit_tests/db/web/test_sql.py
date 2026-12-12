"""Unit tests for the raw-psycopg db/web/sql.py module (units 5, 6)."""

import datetime
from datetime import datetime as dt
from typing import Any, cast

import pytest

from db.web import sql
from db.web.sql import (
    ThreadRow,
    claim_thread,
    find_owned_thread_created_at,
    is_staff,
    list_threads,
    owns_thread,
    title_from,
)

ROWS: dict[str, list[dict[str, Any]]] = {}

CHARGE_DAY = datetime.date(2026, 10, 16)


class _FakeCursor:
    """Returns what the test scripted, one statement at a time."""

    def __init__(self, conn: "_FakeConnection") -> None:
        self._conn = conn

    async def fetchone(self) -> dict[str, Any] | None:
        rows = self._conn.executed_rows[-1]
        return rows[0] if rows else None

    async def fetchall(self) -> list[dict[str, Any]]:
        return self._conn.executed_rows[-1]


class _FakeConnection:
    def __init__(self, scripted_rows: dict[str, list[dict[str, Any]]]) -> None:
        self.scripted_rows = scripted_rows
        self.executed: list[tuple[str, dict[str, Any]]] = []
        self.executed_rows: list[list[dict[str, Any]]] = []

    async def __aenter__(self) -> "_FakeConnection":
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    async def execute(self, statement: str, params: dict[str, Any]) -> _FakeCursor:
        self.executed.append((statement, params))
        self.executed_rows.append(self.scripted_rows.get(statement, []))
        return _FakeCursor(self)


class _FakePool:
    def __init__(self, scripted_rows: dict[str, list[dict[str, Any]]]) -> None:
        self.conn = _FakeConnection(scripted_rows)

    def connection(self) -> _FakeConnection:
        return self.conn


def pool(fake: _FakePool) -> Any:
    """The fakes structurally match what the helpers touch, not psycopg."""
    return cast(Any, fake)


@pytest.fixture
def seen(_fake_pool: _FakePool) -> list[tuple[str, dict[str, Any]]]:
    return _fake_pool.conn.executed


@pytest.fixture
def _fake_pool() -> _FakePool:
    return _FakePool({})


def test_title_from_truncates_and_collapses_whitespace() -> None:
    assert title_from("  a\t b  " * 20) == ("a b " * 20).strip()[: sql.MAX_TITLE_LENGTH]
    assert len(title_from("a b " * 40)) == sql.MAX_TITLE_LENGTH


def test_title_from_of_an_empty_query_is_empty() -> None:
    assert title_from("") == ""


@pytest.mark.anyio
async def test_claim_thread_reports_true_for_a_new_thread(
    _fake_pool: _FakePool, seen: list[tuple[str, dict[str, Any]]]
) -> None:
    _fake_pool.conn.scripted_rows = {sql.SELECT_THREAD_OWNER: [{"user_id": 7}]}
    assert await claim_thread(
        pool(_fake_pool), thread_id="t1", user_id=7, title="Question"
    )
    statements = [statement for statement, _ in seen]
    assert statements == [sql.UPSERT_THREAD, sql.SELECT_THREAD_OWNER]
    assert seen[0][1] == {"thread_id": "t1", "user_id": 7, "title": "Question"}


@pytest.mark.anyio
async def test_claim_thread_reports_true_for_the_owners_second_turn(
    _fake_pool: _FakePool,
) -> None:
    _fake_pool.conn.scripted_rows = {sql.SELECT_THREAD_OWNER: [{"user_id": 7}]}
    assert await claim_thread(pool(_fake_pool), thread_id="t1", user_id=7, title="")


@pytest.mark.anyio
async def test_claim_thread_reports_false_for_another_users_thread(
    _fake_pool: _FakePool,
) -> None:
    _fake_pool.conn.scripted_rows = {sql.SELECT_THREAD_OWNER: [{"user_id": 8}]}
    assert not await claim_thread(pool(_fake_pool), thread_id="t1", user_id=7, title="")


@pytest.mark.anyio
async def test_claim_thread_reports_false_for_an_unknown_thread(
    _fake_pool: _FakePool,
) -> None:
    _fake_pool.conn.scripted_rows = {sql.SELECT_THREAD_OWNER: []}
    assert not await claim_thread(pool(_fake_pool), thread_id="t1", user_id=7, title="")


@pytest.mark.anyio
async def test_owns_thread_reads_the_owner_without_upserting(
    _fake_pool: _FakePool, seen: list[tuple[str, dict[str, Any]]]
) -> None:
    _fake_pool.conn.scripted_rows = {sql.SELECT_THREAD_OWNER: [{"user_id": 7}]}
    assert await owns_thread(pool(_fake_pool), thread_id="t1", user_id=7)
    assert [statement for statement, _ in seen] == [sql.SELECT_THREAD_OWNER]


@pytest.mark.anyio
async def test_only_the_owner_can_read_the_creation_time(
    _fake_pool: _FakePool, seen: list[tuple[str, dict[str, Any]]]
) -> None:
    """The timestamp lookup is owner-scoped so an old row never reveals its age."""
    # Arrange
    created_at = dt.fromisoformat("2026-12-11T16:00:00Z")
    _fake_pool.conn.scripted_rows = {
        sql.SELECT_OWNED_THREAD_CREATED_AT: [{"created_at": created_at}]
    }

    # Act
    found = await find_owned_thread_created_at(
        pool(_fake_pool), thread_id="t1", user_id=7
    )

    # Assert
    assert found == created_at
    assert seen == [
        (sql.SELECT_OWNED_THREAD_CREATED_AT, {"thread_id": "t1", "user_id": 7})
    ]


@pytest.mark.anyio
async def test_list_threads_maps_rows_for_the_sidebar(_fake_pool: _FakePool) -> None:
    _fake_pool.conn.scripted_rows = {
        sql.SELECT_THREADS: [
            {
                "id": "t1",
                "title": "NATO",
                "created_at": dt.fromisoformat("2026-09-18T10:00:00Z"),
            }
        ]
    }
    rows = await list_threads(pool(_fake_pool), user_id=7)
    assert rows == [
        ThreadRow(
            id="t1",
            title="NATO",
            created_at=dt.fromisoformat("2026-09-18T10:00:00Z"),
        )
    ]


@pytest.mark.anyio
async def test_is_staff_reads_the_database(_fake_pool: _FakePool) -> None:
    _fake_pool.conn.scripted_rows = {sql.SELECT_IS_STAFF: [{"is_staff": True}]}
    assert await is_staff(pool(_fake_pool), user_id=1)
    _fake_pool.conn.scripted_rows = {sql.SELECT_IS_STAFF: [{"is_staff": False}]}
    assert not await is_staff(pool(_fake_pool), user_id=1)
    _fake_pool.conn.scripted_rows = {sql.SELECT_IS_STAFF: []}
    assert not await is_staff(pool(_fake_pool), user_id=1)


def test_quota_day_is_the_utc_date() -> None:
    """The quota resets at midnight UTC, so the day is taken in UTC, never in
    the test host's local time."""
    # Act
    day = sql.quota_day()
    # Assert
    assert day == datetime.datetime.now(datetime.timezone.utc).date()


@pytest.mark.anyio
async def test_quota_used_returns_the_spent_count() -> None:
    # Arrange
    import datetime

    fake = _FakePool({sql.SELECT_QUOTA_USED: [{"used": 7}]})

    # Act
    used = await sql.quota_used(pool(fake), user_id=1)

    # Assert
    assert used == 7
    statement, params = fake.conn.executed[0]
    assert statement == sql.SELECT_QUOTA_USED
    assert params["user_id"] == 1
    # The quota day is UTC (`sql.quota_day()`), not the test host's local date.
    assert params["day"] == datetime.datetime.now(datetime.timezone.utc).date()


@pytest.mark.anyio
async def test_quota_used_is_zero_without_a_row() -> None:
    # Arrange
    fake = _FakePool({sql.SELECT_QUOTA_USED: []})

    # Act
    used = await sql.quota_used(pool(fake), user_id=1)

    # Assert
    assert used == 0


@pytest.mark.anyio
async def test_increment_quota_sends_the_conditional_upsert() -> None:
    # Arrange
    fake = _FakePool({sql.INCREMENT_QUOTA: [{"used": 1}]})

    # Act
    used = await sql.increment_quota(pool(fake), user_id=1, day=CHARGE_DAY, limit=20)

    # Assert
    assert used == 1
    statement, params = fake.conn.executed[0]
    assert statement == sql.INCREMENT_QUOTA
    assert params == {
        "user_id": 1,
        "day": CHARGE_DAY,
        "limit": 20,
        "cost": 1,
    }


@pytest.mark.anyio
async def test_increment_quota_returns_falsy_at_the_cap() -> None:
    # Arrange
    fake = _FakePool({sql.INCREMENT_QUOTA: []})

    # Act
    used = await sql.increment_quota(pool(fake), user_id=1, day=CHARGE_DAY, limit=20)

    # Assert
    assert not used


@pytest.mark.anyio
async def test_increment_quota_refuses_an_over_cap_cost_before_any_sql() -> None:
    # Arrange: a fresh day would INSERT `used = cost` directly, where the
    # upsert's conflict WHERE cannot see it, so the guard in Python must say no.
    fake = _FakePool({sql.INCREMENT_QUOTA: [{"used": 3}]})

    # Act
    used = await sql.increment_quota(
        pool(fake), user_id=1, day=CHARGE_DAY, limit=2, cost=3
    )

    # Assert
    assert used is None
    assert fake.conn.executed == []


@pytest.mark.anyio
async def test_increment_quota_refuses_a_non_positive_cost_before_any_sql() -> None:
    # Arrange
    fake = _FakePool({sql.INCREMENT_QUOTA: [{"used": 1}]})

    # Act
    used = await sql.increment_quota(
        pool(fake), user_id=1, day=CHARGE_DAY, limit=20, cost=0
    )

    # Assert
    assert used is None
    assert fake.conn.executed == []


@pytest.mark.anyio
async def test_increment_site_quota_refuses_an_over_cap_cost_before_any_sql() -> None:
    # Arrange
    fake = _FakePool({sql.INCREMENT_SITE_QUOTA: [{"used": 3}]})

    # Act
    used = await sql.increment_site_quota(pool(fake), limit=2, cost=3)

    # Assert
    assert used is None
    assert fake.conn.executed == []


@pytest.mark.anyio
async def test_increment_site_quota_sends_the_conditional_upsert() -> None:
    # Arrange
    fake = _FakePool({sql.INCREMENT_SITE_QUOTA: [{"used": 1}]})

    # Act
    used = await sql.increment_site_quota(pool(fake), limit=500)

    # Assert
    assert used == 1
    statement, params = fake.conn.executed[0]
    assert statement == sql.INCREMENT_SITE_QUOTA
    # The quota day is UTC (`sql.quota_day()`), not the test host's local date.
    assert params == {
        "day": datetime.datetime.now(datetime.timezone.utc).date(),
        "limit": 500,
        "cost": 1,
    }


@pytest.mark.anyio
async def test_increment_quota_sends_the_cost() -> None:
    # Arrange
    fake = _FakePool({sql.INCREMENT_QUOTA: [{"used": 6}]})

    # Act
    used = await sql.increment_quota(
        pool(fake), user_id=1, day=CHARGE_DAY, limit=20, cost=5
    )

    # Assert
    assert used == 6
    statement, params = fake.conn.executed[0]
    assert statement == sql.INCREMENT_QUOTA
    assert params == {
        "user_id": 1,
        "day": CHARGE_DAY,
        "limit": 20,
        "cost": 5,
    }


@pytest.mark.anyio
async def test_increment_quota_charges_the_day_it_is_given() -> None:
    """The charge lands on the day the caller gives, never the clock: a turn
    charged just before midnight UTC must stay refundable on its own day
    after the date rolls over."""
    # Arrange: CHARGE_DAY is a fixed past date, so a `day` taken from the
    # clock instead of the caller cannot equal it.
    fake = _FakePool({sql.INCREMENT_QUOTA: [{"used": 20}]})

    # Act
    used = await sql.increment_quota(
        pool(fake), user_id=1, day=CHARGE_DAY, limit=50, cost=20
    )

    # Assert
    assert used == 20
    statement, params = fake.conn.executed[0]
    assert statement == sql.INCREMENT_QUOTA
    assert params["day"] == CHARGE_DAY


@pytest.mark.anyio
async def test_increment_site_quota_sends_the_cost() -> None:
    # Arrange
    fake = _FakePool({sql.INCREMENT_SITE_QUOTA: [{"used": 6}]})

    # Act
    used = await sql.increment_site_quota(pool(fake), limit=500, cost=5)

    # Assert
    assert used == 6
    statement, params = fake.conn.executed[0]
    assert statement == sql.INCREMENT_SITE_QUOTA
    assert params == {
        "day": datetime.datetime.now(datetime.timezone.utc).date(),
        "limit": 500,
        "cost": 5,
    }


@pytest.mark.anyio
async def test_increment_site_quota_returns_none_at_the_ceiling() -> None:
    # Arrange
    fake = _FakePool({sql.INCREMENT_SITE_QUOTA: []})

    # Act
    used = await sql.increment_site_quota(pool(fake), limit=500)

    # Assert
    assert used is None


@pytest.mark.anyio
async def test_refund_quota_sends_the_cost_user_and_day() -> None:
    """A refund gives `cost` units back to exactly this user's row for this
    day: the statement is scoped by both, so no other row can move."""
    # Arrange
    fake = _FakePool({})

    # Act
    await sql.refund_quota(pool(fake), user_id=7, day=CHARGE_DAY, cost=20)

    # Assert: one statement, the refund, named for the user, day, and cost.
    assert fake.conn.executed == [
        (sql.REFUND_QUOTA, {"user_id": 7, "day": CHARGE_DAY, "cost": 20})
    ]


@pytest.mark.anyio
@pytest.mark.parametrize("cost", [0, -1], ids=["zero", "negative"])
async def test_refund_quota_ignores_a_non_positive_cost(cost: int) -> None:
    """Only a real charge gives units back: a zero or negative refund is a
    caller bug, and running the UPDATE for it would write for nothing."""
    # Arrange
    fake = _FakePool({})

    # Act
    await sql.refund_quota(pool(fake), user_id=7, day=CHARGE_DAY, cost=cost)

    # Assert
    assert fake.conn.executed == []
