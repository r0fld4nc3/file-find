#!/usr/bin/env python3

import argparse
import io
import os
import platform
import queue
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import Future, ProcessPoolExecutor
from contextlib import redirect_stdout
from datetime import datetime
from fnmatch import translate
from functools import partial
from itertools import groupby
from pathlib import Path
from typing import NamedTuple, Optional, Union

_IS_WINDOWS: bool = platform.system().casefold() == "windows"

# Readable size in binary units (1 KiB = 1024 bytes)
_SIZE_UNITS: tuple[str, ...] = ("B", "KiB", "MiB", "GiB", "TiB")

_THRESHOLD_RESULTS_FOR_PAGER: int = 500
_THRESHOLD_RESULTS_FOR_PAGER_MIN: int = 10
_THREADS_DEFAULT_NUM: int = 32

# Colours and links when printing to terminal.
# Piping to file clean
USE_COLOUR = sys.stdout.isatty() and "NO_COLOR" not in os.environ


def _sgr(code: str) -> str:
    """ANSI style code, or nothing when colour is off."""
    return f"\033[{code}m" if USE_COLOUR else ""


# Colour codes and OSC 8 links, so searches look at the visible text only
ANSI = re.compile(r"\033\[[0-9;]*m|\033\]8;;.*?\033\\")
HL = _sgr("1;4;33")  # bold + underline + yellow
MUTED = _sgr("38;5;248")  # light grey:
LINK = _sgr("4;94")  # underline + bright blue
RESET = _sgr("0")


class Nav:
    """
    Commands for the built-in basic ass pager.
    Each tuple lists the accepted inputs.
    """

    next: tuple[str, ...] = ("", "n", "next", "d", "down")
    prev: tuple[str, ...] = ("p", "prev", "u", "up")
    top: tuple[str, ...] = ("t", "top")
    bottom: tuple[str, ...] = ("b", "bottom")
    quit: tuple[str, ...] = ("q", "quit", "exit", "stop")


class RootResult(NamedTuple):
    """Final result for one root, which is everything its tasks found, added up."""

    root: Path
    scanned: int  # entries checked, across all tasks for this root
    found: list[Path]
    elapsed: float  # seconds from the start of the scan until this root finished


class TaskResult(NamedTuple):
    """What one worker task returns after scanning its batch of folders."""

    scanned: int  # entries checked in this batch
    found: list[Path]
    subdirs: list[str]  # Folders left, to queue as next tasks


class Matcher:
    """
    Keyword and file type checks. Compiled once and shared by all workers.

    Keywords are one regex, so each name is checked with a single search.
    With tight=1, a keyword must be at the start or end of the name. With tight=2, the name must be exactly a keyword. Both ignore a file's extension.

    File type patterns ('name*') are compiled the same with fnmatch.translate.
    """

    def __init__(self, kwords: Optional[list[str]], f_types: Optional[list[str]], tight: int = 0) -> None:
        self.tight = tight

        if kwords:
            alternatives = "|".join(re.escape(k.casefold()) for k in kwords)
            if tight >= 2:
                # Tighter: the name (without extension) is exactly one of the keywords
                pattern = f"^(?:{alternatives})$"
            elif tight == 1:
                # Tight: ^ = starts with a keyword, $ = ends with keyword. Both = "is exactly" it.
                pattern = f"^(?:{alternatives})|(?:{alternatives})$"
            else:
                pattern = alternatives

            self.keywords = re.compile(pattern)
            # Same keywords, case-insensitive on the original name, for highlighting in the output
            self.highlight = re.compile(pattern, re.IGNORECASE)
        else:
            self.keywords = self.highlight = None

        self.types = re.compile("|".join(translate(f.lstrip(".").casefold()) for f in f_types)) if f_types else None

    def _keyword_part(self, name: str, is_file: bool) -> str:
        """The part of the name keywords are checked against. Tight mode ignores file extension."""
        return os.path.splitext(name)[0] if self.tight and is_file else name

    def highlighted(self, name: str, is_dir: bool = False) -> str:
        """Name with matched keywords highlighted"""
        if not self.highlight:
            return name
        part = self._keyword_part(name, not is_dir)
        return self.highlight.sub(lambda m: f"{HL}{m.group(0)}{RESET}", part) + name[len(part) :]

    def matches(self, name: str, check_types: bool = True) -> bool:
        """
        True when the name contains any keyword (skipped if no keywords),
        and when file types are provided as well as check_types is True, extension matches one of them.
        """

        if self.keywords and not self.keywords.search(self._keyword_part(name, check_types).casefold()):
            return False

        if self.types and check_types:
            suffix = os.path.splitext(name)[1].lstrip(".").casefold()
            return self.types.match(suffix) is not None

        return True


class Progress:
    """
    One live line "N entries scanned..." per root on stderr, redrawn in place.

    Only the main thread writes `counts` and `elapsed`.
    One background thread redraws all lines every `interval` seconds.
    """

    def __init__(self, roots: list[Path], interval: float = 0.1) -> None:
        self.roots = roots
        self.counts: list[int] = [0] * len(roots)
        self.elapsed: list[Optional[float]] = [None] * len(roots)  # Set when a root finishes
        self.interval = interval
        self.live = sys.stderr.isatty()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._drawn: bool = False

    def __enter__(self) -> "Progress":
        if self.live:
            self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        if self.live:
            self._stop.set()
            self._thread.join()
        self._draw()

    def _line(self, idx: int) -> str:
        count = f"{self.counts[idx]:,}"
        elapsed = self.elapsed[idx]
        if elapsed is None:
            return f"'{self.roots[idx]}': {count} entries scanned..."
        return f"'{self.roots[idx]}': {count} entries scanned in {adaptable_time_notation(elapsed)}"

    def _draw(self) -> None:
        lines = [self._line(i) for i in range(len(self.roots))]

        if not self.live:
            # Not a terminal, plain lines and no escape codes
            sys.stderr.write("\n".join(lines) + "\n")
            return

        # Cut lines to terminal width.
        # Wrapped lines is 2 rows and moving the cursor up
        # would make it draw in the wrong place.
        width = shutil.get_terminal_size().columns - 1
        out = []
        if self._drawn:
            out.append(f"\033[{len(lines)}A")  # cursor up to the first progress line
        for line in lines:
            out.append(f"\r\033[2K{line[:width]}\n")  # clear the line, then rewrite

        sys.stderr.write("".join(out))
        sys.stderr.flush()
        self._drawn = True

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            self._draw()


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    global _THRESHOLD_RESULTS_FOR_PAGER, _THRESHOLD_RESULTS_FOR_PAGER_MIN

    parser = argparse.ArgumentParser(
        prog="ff",
        description="Recursively search one or more folders for files by name keywords, file types, or both.",
        epilog="""examples:
        ff ~/Downloads -k invoice                 names containing "invoice"
        ff /mnt/disk2 -f blend                    every .blend file
        ff /mnt/disk2 -f 'blend*'                 .blend files plus numbered backups
        ff ~/Projects -k trooper -f blend fbx     keywords and file types together
        ff ~/Projects -k street -id            also match folder names   
        ff ~/Projects -k street -od               only folder names, no files
        ff /mnt/hdd -f blend -j 4                 fewer workers, for a spinning hard drive

Keep roots before -k/-f, or use -- to separate them:
        ff -k trooper -- /mnt/a /mnt/b""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument(
        "roots",
        nargs="*",
        default=[Path.cwd()],
        type=Path,
        help="One or more root folders to start scanning from. (default: current directory)",
    )

    parser.add_argument(
        "-k",
        "--keywords",
        nargs="+",
        action="extend",
        # required=True,
        help="One or more keywords to match against file names (case-insensitive). Can be repeated.",
    )

    parser.add_argument(
        "-t",
        "--tight",
        action="count",
        default=0,
        help="Stricter keyword matching, ignoring a file's extension. "
        "-t: keyword at the start or end of the name. -tt: the name is exactly the keyword.",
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
        "-od",
        "--only-dirs",
        action="store_true",
        help="Only show folders whose names match a keyword, no files. Implies -id.",
    )

    parser.add_argument(
        "-ih", "--include-hidden", action="store_true", help="Include hidden files and folders in the search."
    )

    parser.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=_THREADS_DEFAULT_NUM,
        help=f"Number of worker processes scanning at the same time (default: {_THREADS_DEFAULT_NUM}). "
        "Lower for a hard drive, raise for network shares.",
    )

    parser.add_argument(
        "-pt",
        "--pager-threshold",
        type=int,
        default=_THRESHOLD_RESULTS_FOR_PAGER,
        help=f"Open results in a pager when there are more matches than this (default: {_THRESHOLD_RESULTS_FOR_PAGER})",
    )

    if not (argv if argv is not None else sys.argv[1:]):
        parser.print_help()
        parser.exit()

    args = parser.parse_args(argv)

    # One of -k or -f MUST be present
    if not args.keywords and not args.file_types:
        parser.error("give at least one of -k/--keywords or -f/--file-types")

    if args.tight and not args.keywords:
        parser.error("-t/--tight needs -k/--keywords")

    # --only-dirs implies --include-dirs
    if args.only_dirs:
        args.include_dirs = True

    if args.only_dirs and not args.keywords:
        parser.error("-od/--only-dirs needs -k/--keywords (folders match on keywords only)")

    # Process incorrect jobs
    if args.jobs < 1:
        print(f"[WARN] Invalid jobs amount, defaulting to {parser.get_default('jobs')}", file=sys.stderr)
        args.jobs = parser.get_default("jobs")  # Set to default

    # Update internal Pager Threshold Line Value
    if args.pager_threshold < _THRESHOLD_RESULTS_FOR_PAGER_MIN:
        print(
            f"[WARN] Chosen -pt is below minimum of {_THRESHOLD_RESULTS_FOR_PAGER_MIN}, defaulting to {_THRESHOLD_RESULTS_FOR_PAGER_MIN}",
            file=sys.stderr,
        )
        args.pager_threshold = _THRESHOLD_RESULTS_FOR_PAGER_MIN
    _THRESHOLD_RESULTS_FOR_PAGER = args.pager_threshold

    return args


def adaptable_file_size(n: float) -> str:
    for unit in _SIZE_UNITS:
        if n < 1024 or unit == _SIZE_UNITS[-1]:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.2f} {unit}"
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


def basic_ass_navigation(lines: list[str]) -> None:
    """Built-in pager for when no real one is available, one screen of lines at a time."""
    page_size = max(shutil.get_terminal_size().lines - 2, 5)
    pages = -(-len(lines) // page_size)
    page = 0

    while True:
        start = page * page_size
        sys.stdout.write("\033[2J\033[H")  # Clear screen, cursor to top
        sys.stdout.write("\n".join(lines[start : start + page_size]) + "\n")

        try:
            cmd = input(
                f"-- page {page + 1}/{pages} -- [Enter] next  [p]rev  [t]op  [b]ottom  [number] page  [/text] find  [q]uit: "
            )
        except EOFError:  # CTRL + D or CTRL + Z
            break

        cmd = cmd.strip().casefold()

        if cmd in Nav.quit:
            break
        elif cmd in Nav.next:
            page = min(page + 1, pages - 1)
        elif cmd in Nav.prev:
            page = max(page - 1, 0)
        elif cmd in Nav.top:
            page = 0
        elif cmd in Nav.bottom:
            page = pages - 1
        elif cmd.isdigit():
            page = min(max(int(cmd) - 1, 0), pages - 1)
        elif cmd.startswith("/") and len(cmd) > 1:
            # Next line after "this" page ignoring colour codes
            pin = cmd[1:]
            hit = next(
                (i for i in range(start + page_size, len(lines)) if pin in ANSI.sub("", lines[i]).casefold()),
                None,
            )
            if hit is not None:
                page = hit // page_size

        # Unknown: show same page again

    print(lines[-1])  # "Scanned, matched, etc summary"


def get_pager() -> Optional[list[str]]:
    """
    $PAGER if set, else `less` on PATH, else `less` bundled with git for Windows.
    """
    cmd = shlex.split(os.environ.get("PAGER", "less"), posix=not _IS_WINDOWS)
    if cmd and shutil.which(cmd[0]):
        return cmd

    if _IS_WINDOWS:
        # Git for Windows ships less.exe but not added to PATH
        git = shutil.which("git")
        if git:
            less = Path(git).resolve().parent.parent / "usr" / "bin" / "less.exe"
            if less.is_file():
                return [str(less)]

    return None


def show(text: str, matches: Optional[int] = None) -> None:
    """
    Print text, or page through it when stdout is a terminal: a real pager (less) if available, otherwise the built-in basic-ass one.
    """
    lines = text.rstrip("\n").splitlines()
    count: int = len(lines) if matches is None else matches
    switch_to_pager: bool = count > _THRESHOLD_RESULTS_FOR_PAGER

    # Standard write without needing to call for a pager
    if not sys.stdout.isatty() or not switch_to_pager:
        sys.stdout.write(text)
        return

    pager = get_pager()
    if pager:
        # -R keeps colours
        # -F exits at once if it fits on screen. Unset as the result is decided before we get here
        # -X leaves text after quitting
        # -i for case-insensitive searches.
        env = {**os.environ, "LESS": os.environ.get("LESS", "-RXi"), "LESSCHARSET": "utf-8"}

        # CTRL + C to stop a search, prevent it from terminating script
        old_handler = signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            subprocess.run(pager, input=text, encoding="utf-8", errors="replace", env=env)
        finally:
            signal.signal(signal.SIGINT, old_handler)

        return

    # Uncaught pager call
    if not sys.stdin.isatty():
        sys.stdout.write(text)
        return

    basic_ass_navigation(lines)


def osc8_link(text: str, path: Path) -> str:
    """Wrap text in OSC 8 hyperlink so it's clickable in supported terminals."""
    if not USE_COLOUR:
        return text
    # Prefer abspath, not resolve(): resolve() turns mapped drives (S:\) into \\server\share paths, and
    # it needs a disk call (a network round trip) per link - very SLOW
    return f"\033]8;;{Path(os.path.abspath(path)).as_uri()}\033\\{text}\033]8;;\033\\"


def percent_of(total: Union[float, int], part: Union[float, int], decimals: int = 1) -> str:
    if not total:
        return "0%"
    share = part / total
    smallest = 10 ** -(decimals + 2)  # 0.001 for 1 decimal == 0.1%
    if 0 < share < smallest:
        return f"<{smallest:.{decimals}%}"
    return f"{share:.{decimals}%}"


def print_results(results: list[RootResult], matcher: Matcher) -> None:
    total_scanned = sum(result.scanned for result in results)
    total_found = sum(len(result.found) for result in results)
    total_time = max(result.elapsed for result in results)
    digits = len(str(total_found))
    n = 0
    total_file_size: float = 0

    for result in results:
        root, found = result.root, result.found
        if not found:
            continue

        print(f"\n'{root}':  {len(found):,} matches in {adaptable_time_notation(result.elapsed)}")
        found.sort(key=lambda p: (p.parent, p.name.casefold()))

        for i, (folder, files) in enumerate(groupby(found, key=lambda p: p.parent)):
            if i:  # i = 0 == False so it skips
                print()  # Newline for visual spacing

            print(f"* {LINK}{osc8_link(f'{folder.relative_to(root)}/', folder)}{RESET}")
            for f in files:
                n += 1
                try:
                    st = f.stat()
                    is_dir = stat.S_ISDIR(st.st_mode)
                    size = "<DIR>" if is_dir else adaptable_file_size(st.st_size)
                    if not is_dir:
                        total_file_size += st.st_size
                    metadata = f"{size:>11}  {datetime.fromtimestamp(st.st_mtime):%d-%m-%Y}"
                except OSError:
                    is_dir = False
                    metadata = " " * 23

                # Substitute pattern with highlighted colour
                name = matcher.highlighted(f.name, is_dir)
                if is_dir:
                    name += "/"
                print(f"    {n:0{digits}d}. {MUTED}{metadata}{RESET}  {osc8_link(name, f)}")

    # Total size text visible or not depending if not size is registered, likely meaning only folders themselves were matched.
    total_size_text = f"Total size {adaptable_file_size(total_file_size)}" if total_file_size else ""

    print(
        f"\nScanned {total_scanned:,}. Matched {total_found:,} ({percent_of(total_scanned, total_found)}). Took {adaptable_time_notation(total_time)}. {total_size_text}"
    )


def is_hidden(entry: os.DirEntry) -> bool:
    if entry.name.startswith("."):
        return True

    if _IS_WINDOWS:
        try:
            attrs = entry.stat(follow_symlinks=False).st_file_attributes
        except OSError:
            return False
        return bool(attrs & stat.FILE_ATTRIBUTE_HIDDEN)

    return False


def scan_folders(
    path: str,
    matcher: Matcher,
    include_dirs: bool = False,
    only_dirs: bool = False,
    include_hidden: bool = False,
    budget: int = 64,
) -> TaskResult:
    """
    Scan `path` and the folders below it, up to `budget` folders, and return what's left over so the caller can queue it as new tasks.
    """
    stack: list[str] = [path]
    found: list[Path] = []
    scanned = 0

    while stack and budget > 0:
        budget -= 1

        try:
            with os.scandir(stack.pop()) as e:
                entries = list(e)
        except OSError:  # no perms, removed, etc
            continue

        for entry in entries:
            # Exclude hidden files and folders
            if not include_hidden and is_hidden(entry):
                continue

            try:
                is_dir = entry.is_dir()
            except OSError:
                is_dir = False

            if is_dir:
                # No need to follow symlinks
                if not entry.is_symlink():
                    stack.append(entry.path)

                # Only dir match if keywords are provided
                if include_dirs and matcher.keywords:
                    scanned += 1
                    # File types don't apply, match keywords only
                    if matcher.matches(entry.name, check_types=False):
                        found.append(Path(entry.path))

                continue

            if only_dirs:
                # Skip file scanning when --only-dirs option is toggled on.
                continue

            scanned += 1
            if matcher.matches(entry.name):
                found.append(Path(entry.path))

    return TaskResult(scanned=scanned, found=found, subdirs=stack)


def scan_roots(
    roots: list[Path],
    matcher: Matcher,
    include_dirs: bool,
    only_dirs: bool,
    include_hidden: bool,
    jobs: int,
    progress: Progress,
) -> list[RootResult]:
    """
    Scan all roots with one shared pool of worker processes. Each task scans a batch of folders
    and hands back the folders it didn't get to, which are queued as new tasks.

    Processes instead of threads: matching names is Python work that holds the GIL, so threads
    get in each other's way when the folders are already cached. Processes don't share a GIL.

    Only this (main) thread collects results and updates progress, so no locks are needed.
    """
    scan = partial(
        scan_folders, matcher=matcher, include_dirs=include_dirs, only_dirs=only_dirs, include_hidden=include_hidden
    )

    found: list[list[Path]] = [[] for _ in roots]
    scanned: list[int] = [0] * len(roots)
    elapsed: list[float] = [0.0] * len(roots)
    pending: list[int] = [0] * len(roots)  # folders queued but not yet collected, per root
    owner: dict[Future, int] = {}  # which root a running task belongs to
    finished: queue.SimpleQueue[Future] = queue.SimpleQueue()

    t_start = time.perf_counter()
    # Workers ignore Ctrl+C, so only the main process handles it and stops the pool cleanly
    pool = ProcessPoolExecutor(max_workers=jobs, initializer=signal.signal, initargs=(signal.SIGINT, signal.SIG_IGN))

    def submit(idx: int, path: str) -> None:
        future = pool.submit(scan, path)
        owner[future] = idx
        pending[idx] += 1
        future.add_done_callback(finished.put)  # hand the future back to this thread when done

    try:
        for idx, root in enumerate(roots):
            submit(idx, str(root))

        while owner:
            future = finished.get()
            idx = owner.pop(future)
            task = future.result()  # re-raises if the worker hit an unexpected error

            found[idx].extend(task.found)
            scanned[idx] += task.scanned
            pending[idx] -= 1
            for subdir in task.subdirs:
                submit(idx, subdir)  # leftovers become new tasks

            progress.counts[idx] = scanned[idx]
            if pending[idx] == 0:  # nothing left for this root
                elapsed[idx] = time.perf_counter() - t_start
                progress.elapsed[idx] = elapsed[idx]
    finally:
        # On Ctrl+C or an error, discard queued folders instead of scanning them all first
        pool.shutdown(cancel_futures=True)

    return [
        RootResult(root=roots[i], scanned=scanned[i], found=found[i], elapsed=elapsed[i]) for i in range(len(roots))
    ]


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

    matcher = Matcher(args.keywords, args.file_types, args.tight)

    with Progress(roots) as progress:
        results = scan_roots(
            roots, matcher, args.include_dirs, args.only_dirs, args.include_hidden, args.jobs, progress
        )

    if any(result.found for result in results):
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            # Redirect print_results into `buffer` (doesn't print)
            print_results(results, matcher)

        # Take buffer values and print here
        total_found = sum(len(result.found) for result in results)
        show(buffer.getvalue(), matches=total_found)
        return 0

    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
