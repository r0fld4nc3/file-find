#!/usr/bin/env python3

import argparse
import os
import platform
import re
import stat
import sys
import time
from concurrent.futures import ThreadPoolExecutor  # / ProcessPoolExecutor
from datetime import datetime
from itertools import groupby
from pathlib import Path
from typing import Optional

_IS_WINDOWS: bool = platform.platform().casefold() == "windows"

# Colours and links when printing to terminal.
# Piping to file clean
USE_COLOUR = sys.stderr.isatty() and "NO_COLOR" not in os.environ
HL = "\033[1;33m" if USE_COLOUR else ""
DIM = "\033[2m" if USE_COLOUR else ""
RESET = "\033[0m" if USE_COLOUR else ""


def adaptable_file_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def osc8_link(text: str, path: Path) -> str:
    """Wrap text in OSC 8 hyperlink so it's clickable in supported terminals."""
    if not USE_COLOUR:
        return text
    return f"\033]8;;{path.resolve().as_uri()}\033\\{text}\033]8;;\033\\"


def print_results(results: list[tuple[Path, list[Path]]], kwords: list[str]) -> None:
    total = sum(len(found) for _, found in results)
    digits = len(str(total))
    pattern = re.compile("|".join(re.escape(k) for k in kwords), re.IGNORECASE)
    n = 0

    for root, found in results:
        print(f"\n{root}  {len(found)} matches")
        found.sort(key=lambda p: (p.parent, p.name.casefold()))

        for folder, files in groupby(found, key=lambda p: p.parent):
            print(f"  {DIM}{osc8_link(f'{folder.relative_to(root)}/', folder)}{RESET}")
            for f in files:
                n += 1
                try:
                    st = f.stat()
                    metadata = f"{adaptable_file_size(st.st_size):>10}  {datetime.fromtimestamp(st.st_mtime):%Y-%m-%d}"
                except OSError:
                    metadata = " " * 22

                # Subsitute pattern with highlighted colour
                name = pattern.sub(lambda m: f"{HL}{m.group(0)}{RESET}", f.name)
                print(f"    ({n:0{digits}d}) {DIM}{metadata}{RESET}  {osc8_link(name, f)}")

    print(f"\nTotal matches: {total}")


def match_name_to_keywords(file: str, kwords: list[str], f_types: Optional[list[str]] = None) -> Optional[str]:
    """
    Returns the first-matched kword otherwise None if no matches.
    When f_types is provided, the file's extension must also match one of them.
    """
    name = file.casefold()
    found_kword = next((k for k in kwords if k.casefold() in name), None)

    if not found_kword or not f_types:
        return found_kword

    suffix = Path(file).suffix.lstrip(".").casefold()  # Strip '.' from suffix
    wanted = {f.lstrip(".").casefold() for f in f_types}  # Also strip '.' for user-provided
    if suffix in wanted:
        return found_kword

    return None


def is_hidden(dirpath: str, name: str) -> bool:
    if name.startswith("."):
        return True

    if _IS_WINDOWS:
        try:
            attrs = os.lstat(os.path.join(dirpath, name)).st_file_attributes
        except OSError:
            return False
        return bool(attrs & stat.FILE_ATTRIBUTE_HIDDEN)

    return False


def scan_dir(
    root: str | Path, kwords: list[str], f_types: Optional[list[str]] = None, include_hidden: bool = False
) -> Optional[list[Path]]:
    root_path = Path(root) if not isinstance(root, Path) else root

    found: list[Path] = []

    i = 0
    t_start = time.perf_counter()
    for dirpath, dirnames, filenames in os.walk(root_path):
        if not include_hidden:
            # Exclude hidden folders
            dirnames[:] = [d for d in dirnames if not is_hidden(dirpath, d)]

        for name in filenames:
            i += 1
            # Exclude hidden files
            if not include_hidden and is_hidden(dirpath, name):
                continue

            if match_name_to_keywords(name, kwords, f_types):
                found.append(Path(dirpath, name))

    t_end = time.perf_counter()
    elapsed = t_end - t_start
    print(f"Iterated {i} files from '{root_path}'. Took {elapsed:.6f} seconds")

    if not found:
        return None

    return found


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Recursively search one or more root folders for files whose names contain any of the given keywords."
    )

    parser.add_argument("roots", nargs="+", type=Path, help="One or more root folders to start scanning from.")

    parser.add_argument(
        "-k",
        "--keywords",
        nargs="+",
        action="extend",
        required=True,
        help="One or more keywords to match against file names (case-insensitive). Can be repeated.",
    )

    parser.add_argument(
        "-f", "--file-types", nargs="+", action="extend", help="One or more file types without the dot '.'."
    )

    parser.add_argument("-ih", "--include-hidden", action="store_true", help="Inlcude searching in hidden folders.")

    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)

    # Roots validation
    roots: list[Path] = []
    for root_path in args.roots:
        if root_path.is_dir():
            roots.append(root_path)
        elif root_path.is_file():
            print(f"[WARN] '{root_path}' is a file, scanning its parent folder.")
            roots.append(root_path.parent)
        else:
            print(f"[WARN] '{root_path}' does not exist. Skipping.", file=sys.stderr)

    if not roots:
        return 1

    total_found: list[str] = []
    with ThreadPoolExecutor(max_workers=len(roots)) as pool:
        results = pool.map(
            scan_dir,
            roots,
            [args.keywords] * len(roots),
            [args.file_types] * len(roots),
            [args.include_hidden] * len(roots),
        )

        grouped = [(root, found) for root, found in zip(roots, results) if found]

    if grouped:
        print_results(grouped, args.keywords)
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
