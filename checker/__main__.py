import argparse
import json
import os
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from app.db import postgres_engine
from checker.evaluate import evaluate


def main():
    parser = argparse.ArgumentParser(description="Evaluate a trusted execution JSONL against PostgreSQL.")
    parser.add_argument("history", type=Path)
    args = parser.parse_args()
    try:
        engine = postgres_engine(os.environ["DATABASE_URL"])
        try:
            report = evaluate(args.history, engine)
        finally:
            engine.dispose()
    except (KeyError, OSError, ValueError, SQLAlchemyError) as exc:
        parser.exit(2, f"Unable to evaluate history ({type(exc).__name__}). Check the history path and DATABASE_URL.\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
