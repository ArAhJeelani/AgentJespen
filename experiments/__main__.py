import argparse
import asyncio
import json
import os
from pathlib import Path

import httpx
from sqlalchemy.exc import SQLAlchemyError

from agent.config import Limits
from app.db import postgres_engine
from experiments.runner import run_experiment
from experiments.scenario import Scenario


def main():
    parser = argparse.ArgumentParser(description="Run a repeatable Gemini payment experiment.")
    parser.add_argument("scenario", type=Path)
    parser.add_argument("output", type=Path, help="New directory for histories and reports")
    parser.add_argument("--max-seconds", type=float, default=60, help="Agent deadline per trial")
    args = parser.parse_args()

    try:
        from agent.providers.gemini import Gemini, thinking_from_env

        scenario = Scenario.model_validate_json(args.scenario.read_text(encoding="utf-8"))
        key = os.environ["GEMINI_API_KEY"]
        model = os.environ["GEMINI_MODEL"]
        thinking = thinking_from_env()
        database = postgres_engine(os.environ["DATABASE_URL"])
        try:
            summary = asyncio.run(run_experiment(
                scenario, args.output, os.getenv("SIMULATOR_URL", "http://127.0.0.1:8000"),
                database, lambda: Gemini(api_key=key, model=model, **thinking),
                limits=Limits(seconds=args.max_seconds), secrets=(key,),
            ))
        finally:
            database.dispose()
    except (KeyError, ValueError, OSError, ImportError, httpx.HTTPError, SQLAlchemyError) as exc:
        parser.exit(2, f"Experiment stopped ({type(exc).__name__}). Check scenario, output path, and service configuration.\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
