#!/usr/bin/env python3
"""Install/remove report change notifications without modifying publisher records."""
import argparse
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.social_analytics.facebook_changes import install, installed_triggers


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--disable", action="store_true")
    args = parser.parse_args()
    with sqlite3.connect(args.database.resolve().as_uri() + "?mode=rw", uri=True, timeout=5) as conn:
        if args.disable:
            conn.execute("BEGIN IMMEDIATE")
            for name in installed_triggers(conn):
                conn.execute('DROP TRIGGER "' + name.replace('"','""') + '"')
        else:
            install(conn)
        print("installed_report_triggers", len(installed_triggers(conn)))


if __name__ == "__main__":
    main()
