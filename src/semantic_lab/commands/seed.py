"""The seed command: load the taxonomies, generate the dataset and rebuild the Postgres tables."""

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TextIO

from semantic_lab import redaction
from semantic_lab.commands import resources
from semantic_lab.commands.resources import Refused
from semantic_lab.domain.errors import GenerationError, TaxonomyError
from semantic_lab.seed import load
from semantic_lab.seed.generate import DEFAULT_SEED, generate


def main(argv: Sequence[str], env: Mapping[str, str], out: TextIO, err: TextIO) -> int:
    parser = argparse.ArgumentParser(
        prog="seed", description="Rebuild the Postgres tables from the taxonomies and a seed."
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="the generator seed")
    parser.add_argument(
        "--taxonomy-dir", type=Path, default=Path("ontology/taxonomy"), help="the .ttl files"
    )
    args = parser.parse_args(argv)
    try:
        counts = _rebuild(args.taxonomy_dir, args.seed, env)
    except Refused as refused:
        err.write(f"{refused}\n")
        return refused.code
    for table in load.TABLES:
        out.write(f"{table}  {counts[table]}\n")
    return 0


def _rebuild(taxonomy_dir: Path, seed: int, env: Mapping[str, str]) -> Mapping[str, int]:
    """The rows of each table after the rebuild. Nothing is connected to until the dataset is
    generated and the reader's DSN is read."""
    settings = resources.settings(env)
    taxonomy = resources.taxonomy(taxonomy_dir)
    try:
        dataset = generate(taxonomy, seed)
    except (GenerationError, TaxonomyError) as error:
        raise Refused(f"seed: {error}") from None
    try:
        reader = load.reader_of(settings.postgres_reader_dsn)
    except load.ReaderError as error:
        raise Refused(f"reader: {error}") from None
    dsn = settings.postgres_dsn
    with resources.postgres(dsn, secrets=[reader.password]) as connection:
        try:
            return load.rebuild(connection, taxonomy, dataset, reader)
        except load.ReaderError as error:
            secrets = [redaction.dsn_password(dsn), reader.password]
            raise Refused(f"reader: {redaction.blanked(str(error), secrets)}") from None


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ, sys.stdout, sys.stderr))
