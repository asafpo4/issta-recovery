"""PR 9.3a: a database made before this step gets the new status and the new column when the schema runs again."""

import uuid

import psycopg
from psycopg import sql

from app.db import init_schema


def test_an_old_database_gets_informed_and_new_time_when_the_schema_runs_again(database_url):
    name = f"test_{uuid.uuid4().hex[:8]}"
    try:
        with psycopg.connect(database_url) as conn:
            init_schema(conn, name)
            conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(name)))
            # Make the table look like the old schema: five statuses, under the auto-generated name.
            conn.execute("ALTER TABLE case_ DROP CONSTRAINT case_status_check")
            conn.execute(
                "ALTER TABLE case_ ADD CONSTRAINT case__status_check "
                "CHECK (status IN ('OPEN', 'OFFERED', 'CHOSEN', 'DONE', 'CONTACT'))"
            )
            conn.execute("ALTER TABLE disruption DROP COLUMN new_time")
            conn.commit()

            init_schema(conn, name)  # the migration

            definition = conn.execute(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = 'case_status_check' AND connamespace = current_schema()::regnamespace"
            ).fetchall()
            old_name = conn.execute(
                "SELECT count(*) FROM pg_constraint WHERE conname = 'case__status_check' "
                "AND connamespace = current_schema()::regnamespace"
            ).fetchone()[0]
            columns = conn.execute(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = 'disruption' AND column_name = 'new_time'"
            ).fetchone()[0]
            assert len(definition) == 1
            assert "INFORMED" in definition[0][0]
            assert old_name == 0
            assert columns == 1

            init_schema(conn, name)  # a second run changes nothing
            again = conn.execute(
                "SELECT count(*) FROM pg_constraint WHERE conname = 'case_status_check' "
                "AND connamespace = current_schema()::regnamespace"
            ).fetchone()[0]
            assert again == 1
    finally:
        with psycopg.connect(database_url) as conn:
            conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(name)))
            conn.commit()
