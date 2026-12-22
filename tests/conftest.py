from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncIterator, Generator
from pathlib import Path

import asyncpg
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

# Module-level engine singleton to avoid event loop conflicts across fixtures/tests
# Created lazily on first use, recreated if event loop changes
_test_engine = None
_test_session_local = None
_test_engine_loop_id = None


def _get_test_engine():
    """Get or create the test engine singleton, recreating if event loop changes."""
    global _test_engine, _test_session_local, _test_engine_loop_id
    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        # No running loop - create one
        current_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(current_loop)
    current_loop_id = id(current_loop)

    if _test_engine is None or _test_engine_loop_id != current_loop_id:
        # Event loop changed or first use - dispose old engine if exists
        if _test_engine is not None:
            # We can't easily dispose in the old loop from here,
            # so we just create a new engine. The old one will be GC'd.
            pass

        # Use conservative pool settings to avoid "another operation is in progress"
        # errors. Disable pooling for test environments or use minimal pool.
        _test_engine = create_async_engine(
            os.environ.get("DATABASE_URL", DEFAULT_DB_URL_ASYNC),
            echo=False,
            pool_pre_ping=True,
            pool_recycle=300,
            pool_size=5,  # Reduced pool size
            max_overflow=0,  # No overflow to prevent concurrent operations
            pool_timeout=30,
        )
        _test_session_local = async_sessionmaker(_test_engine, expire_on_commit=False)
        _test_engine_loop_id = current_loop_id

    return _test_engine, _test_session_local


# Try to import testcontainers; skip if not available
try:
    from docker.errors import DockerException
    from testcontainers.community.postgres import PostgresContainer
    TESTCONTAINERS_AVAILABLE = True
except ImportError:
    TESTCONTAINERS_AVAILABLE = False
    DockerException = Exception

from app.utils.security import hash_password  # noqa: E402

# Windows: psycopg async requires SelectorEventLoop, not ProactorEventLoop
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


# Default fallback URLs (used when no container)
DEFAULT_DB_URL_ASYNC = "postgresql+asyncpg://finagent:password@localhost:5434/finagent"
DEFAULT_DB_URL_SYNC = "postgresql+psycopg://finagent:password@localhost:5434/finagent"
DEFAULT_DB_URL_ADMIN = "postgresql://finagent:password@localhost:5434/finagent"

# Check if workflow already configured database (CI services)
# If DATABASE_URL/MIGRATION_DATABASE_URL are already set to non-default values,
# we should use those instead of testcontainers
_db_url_async = os.environ.get("DATABASE_URL", "")
_db_url_sync = os.environ.get("MIGRATION_DATABASE_URL", "")
_workflow_provided_db = (
    _db_url_async and _db_url_async != DEFAULT_DB_URL_ASYNC
    and _db_url_sync and _db_url_sync != DEFAULT_DB_URL_SYNC
)

os.environ.setdefault("DATABASE_URL", DEFAULT_DB_URL_ASYNC)
os.environ.setdefault("MIGRATION_DATABASE_URL", DEFAULT_DB_URL_SYNC)
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("SECRET_KEY", "TEST_SECRET_KEY_REPLACE_IN_PRODUCTION")
os.environ.setdefault("TAVILY_API_KEY", "tvly-TEST_KEY_REPLACE_IN_PRODUCTION")
os.environ.setdefault("TINYSEARCH_API_KEY", "tinysearch-TEST_KEY_REPLACE_IN_PRODUCTION")
os.environ.setdefault("NVIDIA_API_KEY", "nvapi-TEST_KEY_REPLACE_IN_PRODUCTION")
os.environ.setdefault("NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1")
os.environ.setdefault("NVIDIA_MODEL", "openai/gpt-oss-20b")
os.environ.setdefault("NVIDIA_FALLBACK_MODEL", "openai/gpt-oss-20b")
os.environ.setdefault("NVIDIA_NEMOTRON_MODEL", "nvidia/nemotron-3-ultra")
os.environ.setdefault("LANGCHAIN_API_KEY", "")
os.environ.setdefault("LANGCHAIN_TRACING_V2", "false")

import app.db.session as db_session  # noqa: E402 (must be after env vars for pydantic settings)


# Session-scoped event loop to share across all tests and fixtures
# This avoids "Future attached to a different loop" errors
@pytest.fixture(scope="session")
def event_loop():
    """Create a session-scoped event loop for all tests."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


# Detect if we're in CI (GitHub Actions) or have Docker available
IN_CI = os.environ.get("CI") == "true" or os.environ.get("GITHUB_ACTIONS") == "true"
DOCKER_AVAILABLE = False

if TESTCONTAINERS_AVAILABLE:
    try:
        import docker
        client = docker.from_env()
        client.ping()
        DOCKER_AVAILABLE = True
    except Exception:
        DOCKER_AVAILABLE = False


# Use testcontainers in CI (Linux) ONLY if workflow hasn't already provided a database
# If DATABASE_URL/MIGRATION_DATABASE_URL are set to non-default values (by workflow services),
# use those instead of starting testcontainers
USE_TESTCONTAINERS = IN_CI and DOCKER_AVAILABLE and not _workflow_provided_db


@pytest.fixture(scope="session")
def pg_container() -> Generator["PostgresContainer | None", None, None]:
    """PostgreSQL container for CI. Uses existing PG on Windows/local."""
    if not USE_TESTCONTAINERS:
        yield None
        return

    try:
        with PostgresContainer("pgvector/pgvector:pg16") as pg:
            yield pg
    except DockerException:
        pytest.skip("Docker daemon not reachable. Start Docker Desktop or configure DOCKER_HOST.")


@pytest.fixture(scope="session")
def migrated_db_url(pg_container) -> Generator[str, None, None]:
    """Run migrations against test database and yield connection URL."""
    if USE_TESTCONTAINERS:
        url = pg_container.get_connection_url(driver="asyncpg")
        admin_url = pg_container.get_connection_url(driver="psycopg")
    elif _workflow_provided_db:
        # Use CI-provided database URLs (e.g., GitHub Actions service containers on port 5432)
        url = os.environ["DATABASE_URL"]
        admin_url = os.environ["MIGRATION_DATABASE_URL"]
    else:
        url = DEFAULT_DB_URL_ASYNC
        admin_url = DEFAULT_DB_URL_SYNC

    original_db_url = os.environ.get("DATABASE_URL")
    original_migration_url = os.environ.get("MIGRATION_DATABASE_URL")
    os.environ["DATABASE_URL"] = url
    os.environ["MIGRATION_DATABASE_URL"] = admin_url
    try:
        # Check if migrations are already applied (e.g., in CI workflow)
        # by checking the alembic_version table. If it exists and has entries,
        # skip running migrations to avoid conflicts.
        import psycopg
        admin_url_psycopg = admin_url.replace("postgresql+psycopg://", "postgresql://")
        try:
            with psycopg.connect(admin_url_psycopg) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT version_num FROM alembic_version")
                    row = cur.fetchone()
                    if row:
                        print(f"Migrations already applied (version: {row[0]}), skipping alembic upgrade")
                    else:
                        raise Exception("No alembic version found")
        except Exception:
            # Table doesn't exist or no version - run migrations
            subprocess.run(
                ["alembic", "upgrade", "heads"],
                check=True,
                cwd=str(Path(__file__).resolve().parent.parent),
            )
        yield url
    finally:
        if original_db_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = original_db_url
        if original_migration_url is None:
            os.environ.pop("MIGRATION_DATABASE_URL", None)
        else:
            os.environ["MIGRATION_DATABASE_URL"] = original_migration_url


@pytest.fixture(scope="session")
def admin_db_url(pg_container) -> str:
    """Admin (superuser) connection URL for test setup/teardown."""
    if USE_TESTCONTAINERS:
        url = pg_container.get_connection_url(driver="psycopg")
    elif _workflow_provided_db:
        # Use CI-provided database URL
        url = os.environ["MIGRATION_DATABASE_URL"]
    else:
        url = DEFAULT_DB_URL_ADMIN
    # asyncpg requires 'postgresql' scheme, not 'postgresql+psycopg'
    return url.replace("postgresql+psycopg://", "postgresql://")


# Extracted setup logic for reuse in clean_db fixture
async def _setup_finagent_app_role(admin_db_url: str) -> None:
    """Create finagent_app role and test data. Can be called multiple times.

    Includes retry logic for transient connection issues.
    """
    import asyncio

    max_retries = 3
    retry_delay = 1.0

    for attempt in range(max_retries):
        try:
            conn = await asyncpg.connect(admin_db_url)
            try:
                # Create finagent_app role if it doesn't exist (migration was never merged)
                # Use DO block for PostgreSQL 16 compatibility (CREATE ROLE IF NOT EXISTS added in PG 17)
                await conn.execute("""
                    DO $$
                    BEGIN
                        CREATE ROLE finagent_app NOSUPERUSER NOBYPASSRLS LOGIN;
                    EXCEPTION WHEN duplicate_object THEN
                        -- Role already exists, continue
                    END $$;
                """)
                await conn.execute(
                    "ALTER ROLE finagent_app WITH PASSWORD 'finagent_app_pwd'"
                )
                # Grant necessary permissions to finagent_app role
                await conn.execute(
                    "GRANT USAGE ON SCHEMA public TO finagent_app"
                )
                await conn.execute(
                    "GRANT SELECT, INSERT, UPDATE, DELETE ON managers, companies, portfolios, portfolio_holdings, morning_notes, recommendations, feedbacks TO finagent_app"
                )
                await conn.execute(
                    "GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO finagent_app"
                )
                alice_hash = hash_password("alice123")
                bob_hash = hash_password("bob123")
                await conn.execute(
                    "INSERT INTO managers (id, name, email, password_hash) VALUES "
                    f"(2, 'Alice', 'alice@example.com', '{alice_hash}'), "
                    f"(3, 'Bob', 'bob@example.com', '{bob_hash}') "
                    "ON CONFLICT (id) DO NOTHING"
                )
                await conn.execute(
                    "INSERT INTO companies (id, ticker, name) VALUES "
                    "(10, 'AAPL', 'Apple Inc') "
                    "ON CONFLICT (id) DO NOTHING"
                )
                await conn.execute(
                    "INSERT INTO portfolios (id, manager_id, name) VALUES "
                    "(100, 2, 'Alice growth'), (200, 3, 'Bob value') "
                    "ON CONFLICT (id) DO NOTHING"
                )
                await conn.execute(
                    "INSERT INTO morning_notes "
                    "(portfolio_id, manager_id, company_id, note_text) "
                    "SELECT * FROM (VALUES "
                    "(100, 2, 10, 'note-a1'), (100, 2, 10, 'note-a2'), "
                    "(200, 3, 10, 'note-b1') "
                    ") AS v(portfolio_id, manager_id, company_id, note_text) "
                    "WHERE NOT EXISTS ("
                    "SELECT 1 FROM morning_notes mn "
                    "WHERE mn.portfolio_id = v.portfolio_id "
                    "AND mn.note_text = v.note_text"
                    ")"
                )
                await conn.execute(
                    "INSERT INTO portfolio_holdings (portfolio_id, company_id, weight) "
                    "SELECT * FROM (VALUES "
                    "(100, 10, 0.5), (200, 10, 1.0) "
                    ") AS v(portfolio_id, company_id, weight) "
                    "WHERE NOT EXISTS ("
                    "SELECT 1 FROM portfolio_holdings ph "
                    "WHERE ph.portfolio_id = v.portfolio_id "
                    "AND ph.company_id = v.company_id"
                    ")"
                )
                await conn.execute(
                    "INSERT INTO recommendations "
                    "(morning_note_id, action, confidence, justification) "
                    "SELECT id, 'buy', 0.8, 'Strong fundamentals' "
                    "FROM morning_notes WHERE note_text = 'note-a1' "
                    "AND NOT EXISTS (SELECT 1 FROM recommendations r WHERE r.morning_note_id = morning_notes.id)"
                    "UNION ALL "
                    "SELECT id, 'hold', 0.6, 'Mixed signals' "
                    "FROM morning_notes WHERE note_text = 'note-b1' "
                    "AND NOT EXISTS (SELECT 1 FROM recommendations r WHERE r.morning_note_id = morning_notes.id)"
                )
                await conn.execute(
                    "INSERT INTO feedbacks "
                    "(morning_note_id, manager_id, action, justification, comment) "
                    "SELECT id, 2, 'buy', 'Strong fundamentals', 'really cool' "
                    "FROM morning_notes WHERE note_text = 'note-a1' "
                    "AND NOT EXISTS (SELECT 1 FROM feedbacks f WHERE f.morning_note_id = morning_notes.id)"
                )
                return  # Success
            except Exception:
                if attempt < max_retries - 1:
                    await asyncio.sleep(retry_delay)
                    retry_delay *= 2  # Exponential backoff
                    continue
                raise
            finally:
                await conn.close()
        except Exception:
            if attempt < max_retries - 1:
                await asyncio.sleep(retry_delay)
                retry_delay *= 2  # Exponential backoff
                continue
            raise


@pytest.fixture(scope="session")
def finagent_app_role(migrated_db_url: str, admin_db_url: str, event_loop) -> Generator[str, None, None]:
    """Create finagent_app role and test data. Uses session-scoped event loop."""

    async def _admin() -> asyncpg.Connection:
        return await asyncpg.connect(admin_db_url)

    async def _teardown() -> None:
        conn = await _admin()
        try:
            await conn.execute("DROP OWNED BY finagent_app CASCADE")
            await conn.execute("DROP ROLE IF EXISTS finagent_app")
        finally:
            await conn.close()

    # Use the session-scoped event loop instead of asyncio.run()
    event_loop.run_until_complete(_setup_finagent_app_role(admin_db_url.replace("postgresql+psycopg://", "postgresql://")))
    try:
        if USE_TESTCONTAINERS:
            # Extract host/port from admin_db_url
            host_port = admin_db_url.split('@', 1)[1]
            yield f"postgresql+asyncpg://finagent_app:finagent_app_pwd@{host_port}"
        elif _workflow_provided_db:
            # Use CI-provided database URL with finagent_app credentials
            host_port = admin_db_url.split('@', 1)[1]
            yield f"postgresql+asyncpg://finagent_app:finagent_app_pwd@{host_port}"
        else:
            yield "postgresql+asyncpg://finagent_app:finagent_app_pwd@localhost:5434/finagent"
    finally:
        event_loop.run_until_complete(_teardown())


@pytest.fixture
async def bound_engine() -> AsyncIterator[None]:
    """Provide the shared test engine for integration tests.

    Uses a module-level singleton engine to avoid event loop conflicts.
    Also patches the app's session module to use the test engine.
    """
    engine, session_local = _get_test_engine()
    # Patch test's db_session module
    db_session.engine = engine
    db_session.SessionLocal = session_local
    # Also patch the app's internal session module
    import app.db.session as app_db_session
    app_db_session._engine = engine
    app_db_session._session_factory = session_local
    try:
        yield
    finally:
        # Don't dispose the singleton engine - let it live for the test session
        pass

# Ensure the event loop policy is set for the test session
# This prevents "Future attached to a different loop" errors
@pytest.fixture(autouse=True)
def _event_loop_policy():
    """Ensure consistent event loop policy for async tests."""
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    yield


@pytest.fixture
async def clean_db(bound_engine, admin_db_url):
    """Provide a clean database state for each test by truncating and re-seeding.

    Truncates all tables and re-seeds with finagent_app_role data to ensure
    a clean state for each test while preserving the test data.
    """
    from sqlalchemy import text

    from app.db.session import SessionLocal

    # Truncate all tables and re-seed with finagent_app_role data
    async with SessionLocal() as session:
        await session.execute(text("""
            TRUNCATE TABLE feedbacks, recommendations, morning_notes,
                portfolio_holdings, portfolios, companies, managers
            RESTART IDENTITY CASCADE
        """))
        await session.commit()

    # Re-seed with finagent_app_role data
    admin_url = admin_db_url.replace("postgresql+psycopg://", "postgresql://")
    await _setup_finagent_app_role(admin_url)

    yield
    # No additional cleanup needed - next test will truncate and re-seed
