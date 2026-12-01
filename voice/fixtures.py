"""Explicit opt-in download of public evaluation files; never records a user."""

import argparse
import json
from pathlib import Path

from .models import prepare_models

RUSSIAN_REFERENCE = (
    "Ничьих не требуя похвал счастлив уж я надеждой сладкой что дева с трепетом любви "
    "посмотрит может быть украдкой на песни грешные мои у лукоморья дуб зеленый"
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path("audio"))
    args = parser.parse_args()
    assets = json.loads(Path(__file__).with_name("fixtures.lock.json").read_text())["files"]
    prepare_models(args.directory, assets)
    (args.directory / "references.jsonl").write_text(json.dumps({"audio": "russian.wav", "reference": RUSSIAN_REFERENCE}, ensure_ascii=False) + "\n")
    (args.directory / "SOURCES.json").write_text(json.dumps(assets, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
