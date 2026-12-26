"""The command line: `thence run`, for an app that is nothing but its sources, and `thence schema`."""

import argparse
import importlib
import io
import json
import logging
import os
import sys
from collections.abc import Mapping

from sqlalchemy.exc import ArgumentError

from thence.adapters import Adapter, Known
from thence.source import described
from thence.sources import AT_ONCE, Sources


def main() -> None:
    parser = argparse.ArgumentParser(prog="thence", description="Syncs APIs, CSV files and web pages into your database.")
    commands = parser.add_subparsers(required=True)
    run = commands.add_parser("run", help="runs sources side by side, each after those it needs")
    run.add_argument("id", nargs="*", help="which ones (without any: every one)")
    run.add_argument("--sources", default="sources", metavar="FOLDER", help="where their files are (sources/)")
    run.add_argument("--database", default=os.environ.get("DATABASE_URL"), metavar="URL", help="as SQLAlchemy has it ($DATABASE_URL)")
    run.add_argument("--at-once", type=int, default=AT_ONCE, metavar="N", help=f"how many run side by side at most ({AT_ONCE})")
    run.set_defaults(command=_run)
    schema = commands.add_parser("schema", help="prints the JSON schema of a source's file, for editors")
    schema.set_defaults(command=_schema)
    for command in (run, schema):
        command.add_argument("--adapters", metavar="MODULE:NAME", help="your own adapters: a dict in a module, e.g. shop.adapters:ADAPTERS")
    given = parser.parse_args()
    # Python 3.14 has another encoding for a file on Windows, which lacks most characters.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    given.command(parser, given)


def _run(parser: argparse.ArgumentParser, given: argparse.Namespace) -> None:
    if given.database is None:
        parser.error("without a database: --database, or $DATABASE_URL")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    # It logs every address it asks, with the secrets that may be in there.
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    try:
        sources = Sources(given.sources, adapters=_adapters(given.adapters))
        if unknown := [id_ for id_ in given.id if id_ not in sources]:
            parser.error(f"no source {', '.join(unknown)} in {given.sources}")
        runs = sources.run_all(given.id or sources, given.database, given.at_once)
    except (ValueError, ArgumentError) as error:
        sys.exit(str(error))
    failed = False
    for id_, report in runs:
        if report is None:
            continue
        for table, count in report.tables.items():
            print(f"{id_}: {table}: {count.rows} rows, {count.new} new, {count.changed} changed, {count.gone} gone")
        for message in (*(f"failed: {failure}" for failure in report.failed), *report.problems):
            print(f"  {message}")
        failed |= bool(report.failed)
    sys.exit(failed)


def _schema(parser: argparse.ArgumentParser, given: argparse.Namespace) -> None:
    print(json.dumps(described(Known(_adapters(given.adapters))), indent=2, ensure_ascii=False))


def _adapters(given: str | None) -> Mapping[str, Adapter]:
    if given is None:
        return {}
    # As Python finds a module it is told to run.
    sys.path.insert(0, os.getcwd())
    module, _, name = given.partition(":")
    return getattr(importlib.import_module(module), name)


if __name__ == "__main__":
    main()
