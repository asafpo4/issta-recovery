"""Database helpers for suppliers-sim: plain SQL with psycopg 3."""

from pathlib import Path

import psycopg
from psycopg import sql

from app.config import get_settings

SCHEMA_FILE = Path(__file__).with_name("schema.sql")
DEFAULT_SCHEMA = "suppliers"


def connect(schema: str = DEFAULT_SCHEMA) -> psycopg.Connection:
    """Open a connection whose tables are looked up in the given schema."""
    conn = psycopg.connect(get_settings().database_url)
    conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
    conn.commit()
    return conn


def init_schema(conn: psycopg.Connection, schema: str = DEFAULT_SCHEMA) -> None:
    """Create the schema and the tables if they are missing. Safe to run many times."""
    conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema)))
    conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
    conn.execute(SCHEMA_FILE.read_text())
    conn.commit()
