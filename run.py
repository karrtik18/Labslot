"""Start the lab booking website.

    python run.py            start on http://127.0.0.1:8000
    python run.py --reset    delete the database and rebuild labs, students and 4 weeks of slots
    python run.py --port 9000
"""

import argparse

from labbook import config, db, server

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Lab booking system")
    ap.add_argument("--reset", action="store_true", help="rebuild the database from scratch")
    ap.add_argument("--host", default=config.HOST)
    ap.add_argument("--port", type=int, default=config.PORT)
    args = ap.parse_args()
    if args.reset:
        db.init_db(reset=True).close()
        print("Database rebuilt.")
    server.serve(args.host, args.port)
