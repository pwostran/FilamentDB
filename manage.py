#!/usr/bin/env python3
"""FilamentDB admin CLI.

  manage.py init-db
  manage.py create-user USERNAME [--admin | --view-only]   (also resets a password)
  manage.py has-users                                      (exit 0 if any user exists)
"""
import argparse
import getpass
import sys

from app import db
from app.db import get_db


def cmd_init(_):
    db.init_db()
    print(f"Database ready: {db.DB_PATH}")


def cmd_user(a):
    db.init_db()
    pw = getpass.getpass("Password (8+ chars): ")
    if len(pw) < 8 or pw != getpass.getpass("Repeat: "):
        sys.exit("Passwords must match and be at least 8 characters")
    with get_db() as c:
        c.execute("""INSERT INTO users (username, password_hash, is_admin, view_only)
                     VALUES (?,?,?,?)
                     ON CONFLICT(username) DO UPDATE SET password_hash=excluded.password_hash,
                     is_admin=excluded.is_admin, view_only=excluded.view_only, active=1""",
                  (a.username, db.hash_password(pw), 1 if a.admin else 0,
                   1 if a.view_only and not a.admin else 0))
    role = "admin" if a.admin else ("view only" if a.view_only else "editor")
    print(f"User {a.username} saved ({role})")


def cmd_has_users(_):
    db.init_db()
    with get_db() as c:
        sys.exit(0 if c.execute("SELECT 1 FROM users LIMIT 1").fetchone() else 1)


def main():
    p = argparse.ArgumentParser(description="FilamentDB admin")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init-db").set_defaults(fn=cmd_init)
    u = sub.add_parser("create-user", help="create a user, or reset an existing user's password")
    u.add_argument("username")
    u.add_argument("--admin", action="store_true")
    u.add_argument("--view-only", action="store_true", help="can look but not change anything")
    u.set_defaults(fn=cmd_user)
    sub.add_parser("has-users", help=argparse.SUPPRESS).set_defaults(fn=cmd_has_users)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
