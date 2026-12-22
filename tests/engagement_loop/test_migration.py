"""Static safety checks for the engagement-loop Supabase migration."""

from pathlib import Path

MIGRATION = Path("db/migrations/010_add_engagement_loop_tables.sql")
PYTEST_CONFIG = Path("pytest.ini")


def test_migration_is_isolated_and_enables_rls_for_every_table() -> None:
    sql = MIGRATION.read_text(encoding="utf-8")
    tables = (
        "ia_engagement_loops",
        "ia_engagement_facts",
        "ia_engagement_contents",
        "ia_engagement_events",
        "ia_engagement_metrics",
        "ia_engagement_responses",
    )
    for table in tables:
        assert f"CREATE TABLE IF NOT EXISTS {table}" in sql
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in sql
        assert f"REVOKE ALL ON TABLE {table} FROM anon, authenticated" in sql
        assert f"GRANT ALL ON TABLE {table} TO service_role" in sql

    assert "REFERENCES ia_alert" not in sql
    assert "REFERENCES ia_sector" not in sql


def test_migration_guards_criteria_and_publication_idempotency() -> None:
    sql = MIGRATION.read_text(encoding="utf-8")
    assert "NEW.criteria IS DISTINCT FROM OLD.criteria" in sql
    assert "NEW.status <> 'planned'" in sql
    assert "invalid engagement loop status transition" in sql
    assert "UNIQUE (loop_id, slot, revision)" in sql
    assert "UNIQUE (content_sha256)" in sql
    assert "approved_sha256 = content_sha256" in sql


def test_migration_preserves_audit_events_and_limits_sequence_grants() -> None:
    sql = MIGRATION.read_text(encoding="utf-8")
    assert "engagement events are append-only" in sql
    assert "ON ALL SEQUENCES IN SCHEMA public" not in sql
    assert "ON SEQUENCE ia_engagement_facts_id_seq" in sql


def test_migration_rejects_audit_event_delete_update_and_truncate() -> None:
    sql = MIGRATION.read_text(encoding="utf-8")
    assert (
        "BEFORE UPDATE ON ia_engagement_events\n"
        "FOR EACH ROW EXECUTE FUNCTION ia_reject_engagement_event_mutation();" in sql
    )
    assert (
        "BEFORE DELETE ON ia_engagement_events\n"
        "FOR EACH ROW EXECUTE FUNCTION ia_reject_engagement_event_mutation();" in sql
    )
    assert (
        "BEFORE TRUNCATE ON ia_engagement_events\n"
        "FOR EACH STATEMENT EXECUTE FUNCTION ia_reject_engagement_event_mutation();" in sql
    )
    # 상위 loop/content 삭제(CASCADE/SET NULL)도 같은 trigger로 차단되며,
    # service_role의 DELETE/TRUNCATE 권한은 회수한다.
    assert "ON DELETE CASCADE" in sql
    assert "REVOKE DELETE, TRUNCATE ON TABLE ia_engagement_events FROM service_role;" in sql


def test_migration_requires_publication_within_approval_window() -> None:
    sql = MIGRATION.read_text(encoding="utf-8")
    assert "AND approval_expires_at IS NOT NULL" in sql
    assert "AND published_at <= approval_expires_at" in sql


def test_pytest_console_entrypoint_can_import_repo_packages() -> None:
    config = PYTEST_CONFIG.read_text(encoding="utf-8")
    assert "pythonpath = ." in config
    assert Path("tests/engagement_loop/__init__.py").is_file()
