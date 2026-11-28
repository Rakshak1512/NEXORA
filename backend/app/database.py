import os
import logging
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.pool import NullPool
from fastapi import HTTPException, status
from .config import settings

logger = logging.getLogger("cynera.database")

Base = declarative_base()

# Connection string precedence: SUPABASE_DB_URL > DATABASE_URL
raw_db_url = settings.get_active_db_url()

# Status flag
IS_DATABASE_CONFIGURED = bool(raw_db_url)
DATABASE_STATUS = "CONNECTED" if IS_DATABASE_CONFIGURED else "BLOCKED_BY_CONFIGURATION"

if raw_db_url:
    if "postgresql" in raw_db_url or "postgres" in raw_db_url:
        # Vercel functions are short-lived and can scale horizontally. Do not
        # retain a process-local SQLAlchemy connection pool in serverless workers.
        database_url = make_url(raw_db_url)

        # The backend installs Psycopg 3 (psycopg[binary]); make the SQLAlchemy
        # driver explicit instead of falling back to the legacy psycopg2 driver.
        if database_url.drivername == "postgresql":
            database_url = database_url.set(drivername="postgresql+psycopg")

        # Supabase shared pooler port 5432 is session mode. Serverless requests
        # should use transaction mode (6543), which shares PostgreSQL connections.
        if (
            database_url.host
            and database_url.host.endswith(".pooler.supabase.com")
            and database_url.port == 5432
        ):
            database_url = database_url.set(port=6543)
            logger.warning(
                "[Database] Supabase session pooler URL detected; "
                "using transaction pooler port 6543 for serverless-safe connections."
            )

        connect_args = {}
        # Supavisor transaction mode does not support prepared statements.
        # Psycopg 3 prepares statements automatically after a threshold unless disabled.
        if database_url.drivername == "postgresql+psycopg":
            connect_args["prepare_threshold"] = None

        if os.getenv("VERCEL", "").lower() in {"1", "true"}:
            engine = create_engine(
                database_url,
                poolclass=NullPool,
                pool_pre_ping=True,
                connect_args=connect_args,
            )
            logger.info(
                "[Database] Supabase PostgreSQL configured with NullPool "
                "for Vercel serverless execution."
            )
        else:
            use_fallback = False
            try:
                # Fast pre-flight connection test (4s timeout) to detect paused or unreachable Supabase instances
                test_connect_args = dict(connect_args)
                test_connect_args["connect_timeout"] = 4
                test_engine = create_engine(
                    database_url,
                    poolclass=NullPool,
                    connect_args=test_connect_args,
                )
                with test_engine.connect() as conn:
                    conn.execute(text("SELECT 1"))
                test_engine.dispose()

                # Maintain a healthy local connection pool capable of concurrent queries.
                engine = create_engine(
                    database_url,
                    pool_size=10,
                    max_overflow=20,
                    pool_timeout=15,
                    pool_recycle=1800,
                    pool_pre_ping=True,
                    connect_args=connect_args,
                )
                logger.info(
                    "[Database] Supabase PostgreSQL configured with resilient "
                    "connection pool (10 base connections, up to 20 overflow)."
                )
            except Exception as pg_err:
                logger.warning(
                    f"[Database] Primary PostgreSQL connection failed ({pg_err}). "
                    "Gracefully falling back to local persistent SQLite store so all services remain available."
                )
                use_fallback = True

            if use_fallback:
                app_dir = os.path.dirname(os.path.abspath(__file__))
                backend_dir = os.path.dirname(app_dir)
                sqlite_path = os.path.abspath(os.path.join(backend_dir, "cynera.db")).replace(os.sep, "/")
                sqlite_url = f"sqlite:///{sqlite_path}"
                engine = create_engine(sqlite_url, connect_args={"check_same_thread": False})
                @event.listens_for(Engine, "connect")
                def set_sqlite_pragma(dbapi_connection, connection_record):
                    cursor = dbapi_connection.cursor()
                    cursor.execute("PRAGMA foreign_keys=ON")
                    cursor.close()
                logger.info(f"[Database] Fallback engine active: Local SQLite store at {sqlite_url}.")
    elif "sqlite" in raw_db_url:
        engine = create_engine(raw_db_url, connect_args={"check_same_thread": False})
        @event.listens_for(Engine, "connect")
        def set_sqlite_pragma(dbapi_connection, connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()
        logger.info("[Database] Engine configured: Local SQLite store.")
    else:
        engine = create_engine(raw_db_url)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
else:
    # No connection string configured
    engine = None
    SessionLocal = None
    logger.warning("[Database] No database URL configured in backend/.env. Database functionality is BLOCKED BY CONFIGURATION.")

def get_db():
    """Dependency for injecting SQLAlchemy database sessions with strict configuration guards and safe error handling."""
    if not SessionLocal:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Primary Supabase PostgreSQL database is not configured. Database-dependent operations are BLOCKED BY CONFIGURATION. Please enter SUPABASE_DB_URL in backend/.env."
        )
    db = SessionLocal()
    try:
        yield db
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[Database Error] Session error: {e}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Database connection or transaction error: {str(e)}"
        )
    finally:
        try:
            db.close()
        except Exception:
            pass

def test_database_connection() -> dict:
    """Executes a real query against the target database to verify live connectivity."""
    if not engine:
        return {
            "connected": False,
            "status": "BLOCKED_BY_CONFIGURATION",
            "message": "SUPABASE_DB_URL and DATABASE_URL are empty. Please configure Supabase in backend/.env."
        }
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return {
            "connected": True,
            "status": "CONNECTED",
            "engine": "postgresql" if "postgresql" in raw_db_url else "sqlite",
            "message": "Database connection verified successfully."
        }
    except Exception as e:
        return {
            "connected": False,
            "status": "CONNECTION_FAILED",
            "message": f"Could not establish database connection: {e}"
        }

# Optional Supabase Client Wrapper (if credentials are provided)
supabase_client = None
if settings.SUPABASE_URL and (settings.SUPABASE_SERVICE_ROLE_KEY or settings.SUPABASE_ANON_KEY or settings.SUPABASE_KEY):
    try:
        from supabase import create_client
        key = settings.SUPABASE_SERVICE_ROLE_KEY or settings.SUPABASE_ANON_KEY or settings.SUPABASE_KEY
        supabase_client = create_client(settings.SUPABASE_URL, key)
        logger.info("[Supabase Client] Successfully initialized Supabase API client.")
    except Exception as e:
        logger.warning(f"[Supabase Client] Could not initialize Supabase API client: {e}")
