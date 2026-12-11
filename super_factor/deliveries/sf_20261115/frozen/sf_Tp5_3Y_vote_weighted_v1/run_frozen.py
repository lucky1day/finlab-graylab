"""Run a frozen rule on a private same-structure data snapshot."""
import argparse
import json
from pathlib import Path

from factor_lab import Config, load_panel, walk


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.resolve().is_relative_to(args.data_dir.resolve()):
        parser.error("Output must be outside the read-only input directory")
    meta = json.loads(Path(__file__).with_name("scheme.json").read_text())
    panel = load_panel(meta["task"], meta["tenor"], args.data_dir)
    output, _ = walk(panel, Config(**meta["config"]))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    output.to_csv(args.out, index=False, float_format="%.17g", date_format="%Y-%m-%d")


if __name__ == "__main__":
    main()
