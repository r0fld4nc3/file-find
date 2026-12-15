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
from fnmatch import fnmatchcase
from itertools import groupby
from pathlib import Path
from typing import NamedTuple, Optional, Union

_IS_WINDOWS: bool = platform.system().casefold() == "windows"


# Colours and links when printing to terminal.
# Piping to file clean
USE_COLOUR = sys.stdout.isatty() and "NO_COLOR" not in os.environ


def _sgr(code: str) -> str:
    """ANSI style code, or nothing when colour is off."""
    return f"\033[{code}m" if USE_COLOUR else ""


HL = _sgr("1;4;33")  # bold + underline + yellow
MUTED = _sgr("38;5;248")  # light grey:
LINK = _sgr("4;94")  # underline + bright blue
RESET = _sgr("0")


class ScanResult(NamedTuple):
    total_scanned: int
    found: list[Path]
    elapsed: float  # seconds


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
        # required=True,
        help="One or more keywords to match against file names (case-insensitive). Can be repeated.",
    )

    parser.add_argument(
        "-f",
        "--file-types",
        nargs="+",
        action="extend",
        help="One or more file types, with or without the dot. "
        "Wildcards allowed, quote them: 'blend*' (anything after), "
        "'blend?' (one character), 'blend[0-9]' (one digit).",
    )

    parser.add_argument(
        "-id", "--include-dirs", action="store_true", help="Include folders whose names match a keyword in the results."
    )

    parser.add_argument(
        "-ih", "--include-hidden", action="store_true", help="Include hidden files and folders in the search."
    )

    args = parser.parse_args(argv)

    # One of -k or -f MUST be present
    if not args.keywords and not args.file_types:
        parser.error("give at least one of -k/--keywords or -f/--file-types")

    return args


def adaptable_file_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def adaptable_time_notation(seconds: float) -> str:
    """
    Readable duration, picking the unit by size.
    850 ms, 4.32 seconds, 2 minutes 5 seconds, 1 hour 3 minutes.
    """
    ms = round(seconds * 1000)
    if ms < 1:
        return "<1 ms"

    if ms < 1000:
        return f"{ms} ms"

    if round(seconds, 2) < 60:
        return f"{seconds:.2f} seconds"

    total = round(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)

    def plural(value: int, name: str) -> str:
        return f"{value} {name}" if value == 1 else f"{value} {name}s"

    parts: list[str] = []
    if hours:
        parts.append(plural(hours, "hour"))

    if minutes:
        parts.append(plural(minutes, "minute"))

    if secs and not hours:
        parts.append(plural(secs, "second"))

    return " ".join(parts)


def osc8_link(text: str, path: Path) -> str:
    """Wrap text in OSC 8 hyperlink so it's clickable in supported terminals."""
    if not USE_COLOUR:
        return text
    return f"\033]8;;{path.resolve().as_uri()}\033\\{text}\033]8;;\033\\"


def print_results(results: list[tuple[Path, ScanResult]], kwords: list[str]) -> None:
    # results is a [(root_path_1, ScanResult), (root_path_2, ScanResult)]

    total_scanned = sum(result.total_scanned for _, result in results)
    total_found = sum(len(result.found) for _, result in results)
    total_time = sum(result.elapsed for _, result in results)
    digits = len(str(total_found))
    # Don't highlight when kwords is None
    pattern = re.compile("|".join(re.escape(k) for k in kwords), re.IGNORECASE) if kwords else None
    n = 0
    total_file_size: float = 0

    for root, result in results:
        found = result.found
        print(f"\n{root}  {len(found)} matches in {adaptable_time_notation(result.elapsed)}")
        found.sort(key=lambda p: (p.parent, p.name.casefold()))

        for folder, files in groupby(found, key=lambda p: p.parent):
            print(f"  * {LINK}{osc8_link(f'{folder.relative_to(root)}/', folder)}{RESET}")
            for f in files:
                n += 1
                try:
                    st = f.stat()
                    is_dir = stat.S_ISDIR(st.st_mode)
                    size = "<DIR>" if is_dir else adaptable_file_size(st.st_size)
                    if not is_dir:
                        total_file_size += st.st_size
                    metadata = f"{size:>10}  {datetime.fromtimestamp(st.st_mtime):%Y-%m-%d}"
                except OSError:
                    is_dir = False
                    metadata = " " * 22

                # Substitute pattern with highlighted colour
                # Don't highlight when kwords is None
                name = pattern.sub(lambda m: f"{HL}{m.group(0)}{RESET}", f.name) if pattern else f.name
                if is_dir:
                    name += "/"
                print(f"    {n:0{digits}d}. {MUTED}{metadata}{RESET}  {osc8_link(name, f)}")

    print(
        f"\nScanned {total_scanned}. Matched {total_found}. Took {adaptable_time_notation(total_time)}. Total size {adaptable_file_size(total_file_size)}"
    )


def matches(name: str, kwords: list[str], f_types: Optional[list[str]] = None) -> bool:
    """
    True when the name contains any keyword (skipped if not keywords provided) and,
    when f_types is given, the extension must match one of them.
    """
    casefolded = name.casefold()

    # Check each kword in kwords for a match to the casefolded name.
    # Return false when no match is found.
    if kwords and not any(k.casefold() in casefolded for k in kwords):
        return False

    # A match is found. Check for file types.
    if f_types:
        suffix = os.path.splitext(name)[1].lstrip(".").casefold()
        return any(fnmatchcase(suffix, f) for f in f_types)

    return True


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
    root: Union[str, Path],
    kwords: list[str],
    f_types: Optional[list[str]] = None,
    include_dirs: bool = False,
    include_hidden: bool = False,
) -> Optional[ScanResult]:
    """
    Return the matched paths and the time taken in seconds, or None if nothing matched.
    """
    root_path = Path(root) if not isinstance(root, Path) else root

    found: list[Path] = []

    i = 0
    t_start = time.perf_counter()
    for dirpath, dirnames, filenames in os.walk(root_path):
        if not include_hidden:
            # Exclude hidden folders
            dirnames[:] = [d for d in dirnames if not is_hidden(dirpath, d)]

        # Only include dir matching if kwords are also provided
        # otherwise, would match **ALL** folders...
        if include_dirs and kwords:
            for name in dirnames:
                i += 1
                # File types don't apply, match keywords only
                if matches(name, kwords):
                    found.append(Path(dirpath, name))

        for name in filenames:
            i += 1
            # Exclude hidden files
            if not include_hidden and is_hidden(dirpath, name):
                continue

            if matches(name, kwords, f_types):
                found.append(Path(dirpath, name))

    elapsed = time.perf_counter() - t_start
    print(f"'{root_path}': Iterated {i} files taking {adaptable_time_notation(elapsed)}", file=sys.stderr)

    if not found:
        return None

    return ScanResult(i, found, elapsed)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)

    # Roots validation
    roots: list[Path] = []
    for root_path in args.roots:
        if root_path.is_dir():
            roots.append(root_path)
        elif root_path.is_file():
            print(f"[WARN] '{root_path}' is a file, scanning its parent folder.", file=sys.stderr)
            roots.append(root_path.parent)
        else:
            print(f"[WARN] '{root_path}' does not exist. Skipping.", file=sys.stderr)

    if not roots:
        return 1

    # args.keywords is None when -k isn't provided. Process it once here
    kwords: list[str] = args.keywords or []
    # f_types can also be processed once without building a pattern
    # on every iteration or search.
    # We don't need to process this every time in the `wanted` match
    f_types: Optional[list[str]] = [f.lstrip(".").casefold() for f in args.file_types] if args.file_types else None

    with ThreadPoolExecutor(max_workers=len(roots)) as pool:
        results = pool.map(
            scan_dir,
            roots,
            [kwords] * len(roots),
            [f_types] * len(roots),
            [args.include_dirs] * len(roots),
            [args.include_hidden] * len(roots),
        )

        grouped = [(root, result) for root, result in zip(roots, results) if result]

    if grouped:
        print_results(grouped, kwords)
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
