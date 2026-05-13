#!/usr/bin/env python3
import os
import shutil
import sqlite3
import tempfile
from pathlib import Path

import pytest

from migrate_tool import Migration, MigrationTool


@pytest.fixture
def temp_dir():
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.fixture
def setup_test_env(temp_dir):
    db_path = temp_dir / 'test.db'
    migrations_dir = temp_dir / 'migrations'
    migrations_dir.mkdir()

    tool = MigrationTool(str(db_path), str(migrations_dir))
    tool.connect()

    yield {'tool': tool, 'db_path': db_path, 'migrations_dir': migrations_dir}

    tool.close()


def create_migration_file(migrations_dir, version, content, description='test'):
    filename = f'V{version}__{description}.sql'
    filepath = migrations_dir / filename
    with open(filepath, 'w') as f:
        f.write(content)
    return filepath


def test_migration_checksum(temp_dir):
    migrations_dir = temp_dir / 'migrations'
    migrations_dir.mkdir()

    content = 'CREATE TABLE test (id INTEGER);'
    filepath = create_migration_file(migrations_dir, '001', content)

    migration = Migration('001', 'test', 'V001__test.sql', filepath)
    checksum = migration.calculate_checksum()

    assert checksum is not None
    assert len(checksum) == 32


def test_parse_migrations(setup_test_env):
    migrations_dir = setup_test_env['migrations_dir']
    tool = setup_test_env['tool']

    create_migration_file(migrations_dir, '002', 'CREATE TABLE t2 (id INTEGER);')
    create_migration_file(migrations_dir, '001', 'CREATE TABLE t1 (id INTEGER);')
    create_migration_file(migrations_dir, '003', 'CREATE TABLE t3 (id INTEGER);')

    migrations = tool.parse_migrations()

    assert len(migrations) == 3
    assert migrations[0].version == '001'
    assert migrations[1].version == '002'
    assert migrations[2].version == '003'


def test_init_schema_history(setup_test_env):
    tool = setup_test_env['tool']
    tool.init_schema_history()

    cursor = tool.conn.cursor()
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='schema_history'")
    result = cursor.fetchone()

    assert result is not None


def test_migrate_success(setup_test_env):
    migrations_dir = setup_test_env['migrations_dir']
    tool = setup_test_env['tool']

    create_migration_file(migrations_dir, '001', 'CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT);')
    create_migration_file(migrations_dir, '002', 'CREATE TABLE posts (id INTEGER PRIMARY KEY, title TEXT);')

    tool.migrate()

    applied = tool.get_applied_migrations()
    assert len(applied) == 2
    assert '001' in applied
    assert '002' in applied
    assert applied['001']['status'] == 'Applied'
    assert applied['002']['status'] == 'Applied'

    cursor = tool.conn.cursor()
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = [row['name'] for row in cursor.fetchall()]
    assert 'users' in tables
    assert 'posts' in tables


def test_migrate_checksum_validation(setup_test_env):
    migrations_dir = setup_test_env['migrations_dir']
    tool = setup_test_env['tool']

    filepath = create_migration_file(migrations_dir, '001', 'CREATE TABLE t1 (id INTEGER);')
    tool.migrate()

    with open(filepath, 'a') as f:
        f.write('\n-- modified')

    with pytest.raises(SystemExit) as excinfo:
        tool.migrate()
    assert excinfo.value.code == 1


def test_migrate_failed(setup_test_env):
    migrations_dir = setup_test_env['migrations_dir']
    tool = setup_test_env['tool']

    create_migration_file(migrations_dir, '001', 'INVALID SQL SYNTAX;')

    with pytest.raises(SystemExit) as excinfo:
        tool.migrate()
    assert excinfo.value.code == 1

    applied = tool.get_applied_migrations()
    assert '001' in applied
    assert applied['001']['status'] == 'Failed'


def test_repair(setup_test_env):
    migrations_dir = setup_test_env['migrations_dir']
    tool = setup_test_env['tool']

    create_migration_file(migrations_dir, '001', 'INVALID SQL SYNTAX;')

    try:
        tool.migrate()
    except SystemExit:
        pass

    applied = tool.get_applied_migrations()
    assert '001' in applied
    assert applied['001']['status'] == 'Failed'

    tool.repair()

    applied = tool.get_applied_migrations()
    assert '001' not in applied


def test_validate_success(setup_test_env):
    migrations_dir = setup_test_env['migrations_dir']
    tool = setup_test_env['tool']

    create_migration_file(migrations_dir, '001', 'CREATE TABLE t1 (id INTEGER);')
    tool.migrate()

    tool.validate()


def test_validate_failed(setup_test_env):
    migrations_dir = setup_test_env['migrations_dir']
    tool = setup_test_env['tool']

    filepath = create_migration_file(migrations_dir, '001', 'CREATE TABLE t1 (id INTEGER);')
    tool.migrate()

    with open(filepath, 'a') as f:
        f.write('\n-- modified')

    with pytest.raises(SystemExit) as excinfo:
        tool.validate()
    assert excinfo.value.code == 1


def test_get_migrations_with_status(setup_test_env):
    migrations_dir = setup_test_env['migrations_dir']
    tool = setup_test_env['tool']

    create_migration_file(migrations_dir, '001', 'CREATE TABLE t1 (id INTEGER);')
    create_migration_file(migrations_dir, '002', 'CREATE TABLE t2 (id INTEGER);')

    migrations = tool.get_migrations_with_status()
    assert migrations[0].status == 'Pending'
    assert migrations[1].status == 'Pending'

    tool.migrate()

    migrations = tool.get_migrations_with_status()
    assert migrations[0].status == 'Applied'
    assert migrations[1].status == 'Applied'


def test_migration_transaction_rollback(setup_test_env):
    migrations_dir = setup_test_env['migrations_dir']
    tool = setup_test_env['tool']

    create_migration_file(migrations_dir, '001', '''
        CREATE TABLE t1 (id INTEGER);
        CREATE TABLE t2 (id INTEGER);
        INVALID SYNTAX HERE;
    ''')

    try:
        tool.migrate()
    except SystemExit:
        pass

    cursor = tool.conn.cursor()
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 't_'")
    tables = [row['name'] for row in cursor.fetchall()]
    assert len(tables) == 0


def test_failed_migration_has_error(setup_test_env):
    migrations_dir = setup_test_env['migrations_dir']
    tool = setup_test_env['tool']

    create_migration_file(migrations_dir, '001', 'INVALID SQL SYNTAX;')

    try:
        tool.migrate()
    except SystemExit:
        pass

    applied = tool.get_applied_migrations()
    assert '001' in applied
    assert applied['001']['status'] == 'Failed'
    assert applied['001']['error'] is not None
    assert len(applied['001']['error']) > 0
