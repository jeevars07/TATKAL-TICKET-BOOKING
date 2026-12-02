"""Create the database and fill it with demo data.

    python init_db.py            -> create / top up the database
    python init_db.py --reset    -> delete the database first, then rebuild it
"""
import sys
from pathlib import Path

from app import config, db, seed


def main():
    if "--reset" in sys.argv:
        for suffix in ("", "-wal", "-shm"):
            Path(str(config.DATABASE_PATH) + suffix).unlink(missing_ok=True)
        print("Old database deleted.")

    conn = db.get_connection()
    try:
        db.init_db(conn)
        seed.seed_all(conn)
        print(f"Database ready: {config.DATABASE_PATH}\n")
        for table, count in db.table_counts(conn).items():
            print(f"  {table:<20} {count:>6} rows")
    finally:
        conn.close()


if __name__ == "__main__":
    main()