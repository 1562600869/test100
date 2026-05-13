#!/usr/bin/env python3
import argparse
import hashlib
import os
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path


class Migration:
    def __init__(self, version, description, filename, filepath):
        self.version = version
        self.description = description
        self.filename = filename
        self.filepath = filepath
        self.checksum = None
        self.status = None
        self.executed_at = None

    def calculate_checksum(self):
        with open(self.filepath, 'r', encoding='utf-8') as f:
            content = f.read().replace('\r\n', '\n')
        return hashlib.md5(content.encode('utf-8')).hexdigest()


class MigrationTool:
    def __init__(self, db_path, migrations_dir):
        self.db_path = db_path
        self.migrations_dir = Path(migrations_dir)
        self.conn = None

    def connect(self):
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row

    def close(self):
        if self.conn:
            self.conn.close()

    def init_schema_history(self):
        cursor = self.conn.cursor()
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS schema_history (
                version TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                checksum TEXT NOT NULL,
                executed_at TEXT NOT NULL,
                status TEXT NOT NULL,
                error TEXT
            )
        ''')
        self.conn.commit()

    def parse_migrations(self):
        migrations = []
        pattern = re.compile(r'^V(\d+)__([\w_]+)\.sql$')

        if not self.migrations_dir.exists():
            return migrations

        for filename in os.listdir(self.migrations_dir):
            match = pattern.match(filename)
            if match:
                version = match.group(1)
                description = match.group(2).replace('_', ' ')
                filepath = self.migrations_dir / filename
                migration = Migration(version, description, filename, filepath)
                migration.checksum = migration.calculate_checksum()
                migrations.append(migration)

        migrations.sort(key=lambda m: int(m.version))
        return migrations

    def get_applied_migrations(self):
        cursor = self.conn.cursor()
        cursor.execute('SELECT * FROM schema_history ORDER BY version')
        rows = cursor.fetchall()
        return {row['version']: dict(row) for row in rows}

    def get_migrations_with_status(self):
        migrations = self.parse_migrations()
        applied = self.get_applied_migrations()

        for migration in migrations:
            if migration.version in applied:
                record = applied[migration.version]
                migration.status = record['status']
                migration.executed_at = record['executed_at']
                migration.stored_checksum = record['checksum']
            else:
                migration.status = 'Pending'
                migration.stored_checksum = None

        return migrations

    def migrate(self):
        self.init_schema_history()
        migrations = self.get_migrations_with_status()

        for migration in migrations:
            if migration.status == 'Applied':
                if migration.checksum != migration.stored_checksum:
                    print(f"ERROR: Checksum mismatch for {migration.filename}")
                    print(f"  Expected: {migration.stored_checksum}")
                    print(f"  Actual: {migration.checksum}")
                    sys.exit(1)
                continue

            if migration.status == 'Failed':
                print(f"Skipping failed migration: {migration.filename}")
                continue

            print(f"Executing: {migration.filename}")

            cursor = self.conn.cursor()
            cursor.execute('''
                INSERT INTO schema_history (version, filename, checksum, executed_at, status)
                VALUES (?, ?, ?, ?, ?)
            ''', (
                migration.version,
                migration.filename,
                migration.checksum,
                datetime.now().isoformat(),
                'Pending'
            ))
            self.conn.commit()

            try:
                with open(migration.filepath, 'r', encoding='utf-8') as f:
                    sql = f.read().replace('\r\n', '\n')

                cursor = self.conn.cursor()
                cursor.execute('BEGIN TRANSACTION')
                try:
                    cursor.executescript(sql)
                    cursor.execute('''
                        UPDATE schema_history SET status = ? WHERE version = ?
                    ''', ('Applied', migration.version))
                    self.conn.commit()
                    print(f"  SUCCESS: {migration.filename}")
                except Exception as e:
                    self.conn.rollback()
                    cursor.execute('''
                        UPDATE schema_history SET status = ?, error = ? WHERE version = ?
                    ''', ('Failed', str(e), migration.version))
                    self.conn.commit()
                    print(f"  FAILED: {migration.filename}")
                    print(f"  Error: {str(e)}")
                    sys.exit(1)
            except Exception as e:
                cursor.execute('''
                    UPDATE schema_history SET status = ?, error = ? WHERE version = ?
                ''', ('Failed', str(e), migration.version))
                self.conn.commit()
                print(f"  ERROR: Could not read {migration.filename}")
                print(f"  Error: {str(e)}")
                sys.exit(1)

        print("All migrations completed successfully.")

    def info(self):
        self.init_schema_history()
        migrations = self.get_migrations_with_status()

        print(f"{'Version':<10} {'Status':<10} {'Filename':<30} {'Executed At'}")
        print("-" * 80)

        for migration in migrations:
            executed_at = migration.executed_at or ''
            print(f"{migration.version:<10} {migration.status:<10} {migration.filename:<30} {executed_at}")

    def validate(self):
        self.init_schema_history()
        migrations = self.get_migrations_with_status()
        errors = []

        for migration in migrations:
            if migration.status == 'Applied':
                if migration.checksum != migration.stored_checksum:
                    errors.append(
                        f"Checksum mismatch for {migration.filename}: "
                        f"expected {migration.stored_checksum}, got {migration.checksum}"
                    )

        if errors:
            print("Validation failed:")
            for error in errors:
                print(f"  ERROR: {error}")
            sys.exit(1)
        else:
            print("Validation successful.")

    def repair(self):
        self.init_schema_history()
        cursor = self.conn.cursor()
        cursor.execute('DELETE FROM schema_history WHERE status = ?', ('Failed',))
        deleted = cursor.rowcount
        self.conn.commit()

        if deleted > 0:
            print(f"Repaired {deleted} failed migration(s).")
        else:
            print("No failed migrations to repair.")


def main():
    parser = argparse.ArgumentParser(description='SQL Migration Tool')
    parser.add_argument('--db', default='mydb.sqlite', help='SQLite database path')
    parser.add_argument('--migrations-dir', default='migrations', help='Migrations directory')
    subparsers = parser.add_subparsers(dest='command', required=True)

    subparsers.add_parser('migrate', help='Execute all pending migrations')
    subparsers.add_parser('info', help='Show migration status')
    subparsers.add_parser('validate', help='Validate migrations')
    subparsers.add_parser('repair', help='Repair failed migrations')

    args = parser.parse_args()

    tool = MigrationTool(args.db, args.migrations_dir)
    tool.connect()

    try:
        if args.command == 'migrate':
            tool.migrate()
        elif args.command == 'info':
            tool.info()
        elif args.command == 'validate':
            tool.validate()
        elif args.command == 'repair':
            tool.repair()
    finally:
        tool.close()


if __name__ == '__main__':
    main()
