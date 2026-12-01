from datetime import datetime, timezone

from sqlalchemy import (
    Column, ForeignKey, Index, Integer, JSON, MetaData, String, Table, Text,
    UniqueConstraint, event,
)
from sqlalchemy.ext.asyncio import create_async_engine

metadata = MetaData()

sessions = Table(
    "cs_sessions", metadata, Column("session_id", String(64), primary_key=True),
    Column("customer_id", Integer, nullable=False), Column("created_at", String(40), nullable=False),
)
runs = Table(
    "cs_runs", metadata, Column("run_id", String(32), primary_key=True),
    Column("session_id", ForeignKey(sessions.c.session_id), nullable=False, index=True),
    Column("status", String(20), nullable=False), Column("intent", String(40)),
    Column("duration_ms", Integer), Column("created_at", String(40), nullable=False),
    Column("order_number", String(24)),
    Column("request_id", String(64), nullable=False),
)
steps = Table(
    "cs_steps", metadata, Column("step_id", Integer, primary_key=True),
    Column("run_id", ForeignKey(runs.c.run_id), nullable=False, index=True),
    Column("kind", String(24), nullable=False), Column("name", String(50), nullable=False),
    Column("status", String(20), nullable=False), Column("duration_ms", Integer),
    Column("policy_ids", JSON, nullable=False),
)
messages = Table(
    "cs_messages", metadata, Column("message_id", Integer, primary_key=True),
    Column("run_id", ForeignKey(runs.c.run_id), nullable=False, index=True),
    Column("role", String(12), nullable=False), Column("body", Text, nullable=False),
    UniqueConstraint("run_id", "role"),
)
confirmations = Table(
    "cs_confirmations", metadata, Column("confirmation_id", String(32), primary_key=True),
    Column("run_id", ForeignKey(runs.c.run_id), nullable=False, unique=True),
    Column("action", String(20), nullable=False), Column("order_number", String(24)),
    Column("expires_at", Integer, nullable=False),
    Column("approved_at", Integer),
)
tickets = Table(
    "cs_tickets", metadata, Column("ticket_id", String(36), primary_key=True),
    Column("customer_id", Integer, nullable=False),
    Column("action", String(20), nullable=False), Column("order_number", String(24)),
    Column("status", String(20), nullable=False), Column("subject", String(200), nullable=False),
    Column("idempotency_key", String(64), nullable=False),
    Column("created_at", String(40), nullable=False),
    Column("request_id", String(64), nullable=False),
    UniqueConstraint("customer_id", "action", "idempotency_key"),
)
Index(
    "cs_one_order_action", tickets.c.customer_id, tickets.c.order_number, tickets.c.action,
    unique=True, sqlite_where=tickets.c.action != "ticket", postgresql_where=tickets.c.action != "ticket",
)
limits = Table(
    "cs_limits", metadata, Column("bucket", String(100), primary_key=True),
    Column("minute", Integer, primary_key=True), Column("count", Integer, nullable=False),
)
Index("cs_rate_expiry", limits.c.minute)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def engine(url: str):
    db = create_async_engine(url, pool_pre_ping=True, hide_parameters=True)
    if db.dialect.name == "sqlite":
        @event.listens_for(db.sync_engine, "connect")
        def configure(connection, _):
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.close()
    return db


def upsert(connection, table):
    if connection.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    elif connection.dialect.name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        raise ValueError("State storage requires PostgreSQL or SQLite")
    return insert(table)
