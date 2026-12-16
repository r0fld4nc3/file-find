# ff: find files by keyword

A small CLI that recursively searches one or more folders for files whose names contain any of the given keywords. Search can optionally be limited to certain file types, or done by file type alone to list every file of that type. Folders are scanned in parallel by several worker processes.

## Requirements

- Python 3.10 or newer
- [uv](https://docs.astral.sh/uv/) is optional. `python3` works just as well.

## Usage

```
ff ROOT [ROOT ...] [-k KEYWORD [KEYWORD ...]] [-t | -tt] [-f TYPE [TYPE ...]] [-id] [-od] [-ih] [-j JOBS] [-pt MATCHES]
```

At least one of `-k` or `-f` is required. Running `ff` with no arguments shows the full help, including examples.

| Argument | Description |
| --- | --- |
| `ROOT` | One or more folders to start scanning from. If a path points to a file, its parent folder is picked and scanned. Paths that don't exist are skipped. |
| `-k`, `--keywords` | One or more keywords to look for in file names. Matching is case-insensitive, and a file matches if its name contains *any* of the keywords. Optional if `-f` is given. Repeatable flag. |
| `-t`, `--tight` | Stricter keyword matching, ignoring a file's extension. Requires `-k`.<br>`-t`: a keyword must be at the start or the end of the name, or be the whole name. `-k 01 -t` matches `01.chf`, `01_intro.mp4` and `track_01.wav`, but not `2001_report.pdf`.<br>`-tt`: the name must be exactly a keyword. `-k 01 -tt` matches `01.chf` and `01`, but not `01_intro.mp4`. |
| `-f`, `--file-types` | One or more file extensions to restrict results to, with or without the dot (`blend` or `.blend`). Used without `-k`, it lists every file of those types. Supports wildcards: `*` matches anything, `?` matches one character and `[0-9]` matches one digit, so `'blend*'` matches `.blend`, `.blend1`, `.blend2` and so on. Quote patterns with wildcards so the shell doesn't expand them first. Repeatable flag. |
| `-id`, `--include-dirs` | Also return folders whose names contain a keyword. Folders match on keywords only, and `-f` doesn't apply to them. Files inside a matched folder are still searched as usual. Has no effect without `-k`. |
| `-od`, `--only-dirs` | Only return folders whose names contain a keyword, and no files. Implies `-id`. Requires `-k`, since folders match on keywords only. Subfolders of a matched folder are still searched. |
| `-ih`, `--include-hidden` | Also search hidden files and folders (names starting with `.`, plus files with the hidden attribute on Windows). Hidden are skipped by default. |
| `-j`, `--jobs` | Number of worker processes scanning at the same time (default: 16). Values below 1 fall back to the default. |
| `-pt`, `--pager-threshold` | When there are more matches than this, the results open in a pager instead of being printed (default: 500). |
| `-h`, `--help` | Show the help text. |

### Examples

Find anything with "alias" or "custom" in the name, in two folders:

```bash
ff ~/Downloads /mnt/share -k alias custom
```

Find a file you only half remember: its name starts or ends with "01", or is just "01", whatever the extension:

```bash
ff /mnt/disk2 -k 01 -t
```

Find a file named exactly "01", whatever its extension:

```bash
ff /mnt/disk2 -k 01 -tt
```

Find only `.blend` files with "that_project" in the name:

```bash
ff /mnt/disk2 -k that_project -f blend
```

List every `.blend` file, whatever its name:

```bash
ff /mnt/disk2 -f blend
```

Include Blender's numbered backups (`.blend1`, `.blend2`, ...):

```bash
ff /mnt/disk2 -f 'blend*'
```

List only the numbered backups:

```bash
ff /mnt/disk2 -f 'blend[0-9]*'
```

Find Substance Painter autosave files:

```bash
ff ~/Documents -f 'spp*' -k auto save autosave
```

Repeat flags instead of listing values together:

```bash
ff ~/Projects -k project -k clone -f blend -f fbx
```

Also list folders with "street" in the name, not just files:
 
```bash
ff ~/Projects -k street -id
```

List only folders with "street" in the name, without any files:

```bash
ff ~/Projects -k street -od
```


Include hidden folders such as `.config`:

```bash
ff ~ -k aliases -ih
```

Scan a spinning hard drive with fewer workers:

```bash
ff /mnt/hdd -f blend -j 4
```

Open the results in a pager as soon as there are more than 50 matches:

```bash
ff /mnt/disk2 -f blend -pt 50
```

`ff` exits with code `0` when it finds at least one match and `1` when nothing is found, so it can be used in scripts, for example `ff ~/Downloads -k invoice && echo "found some"`. Stopping a scan with Ctrl+C exits with code `130`.

### Output

While scanning, each root gets a live progress line on stderr that updates in place. When a root finishes, its line shows the final count and the time it took:

```
'/mnt/disk2': 250,682 entries scanned in 412 ms
'/mnt/share': 18,204 entries scanned...
```

Results are then grouped by root, then by folder relative to that root:

```
'/mnt/disk2':  3 matches in 412 ms
* Projects/Characters/Stormtrooper/
    1.  61.20 MiB  02-08-2023  Stormtrooper.blend
    2.  58.90 MiB  28-07-2023  Stormtrooper.blend1

* Projects/Characters/
    3.      <DIR>  19-12-2025  Stormtrooper_Rigged/

Scanned 268,886. Matched 3 (<0.1%). Took 412 ms. Total size 120.10 MiB
```

- Roots without matches are left out of the results, but still count towards the totals.
- The last line sums up all roots: entries scanned, matches (with their share of everything scanned), the total time of the whole scan and the combined size of the matched files. Folders don't count towards the size, and the size is left out when only folders matched.
- Sizes are in binary units: 1 KiB = 1024 bytes, 1 MiB = 1024 KiB, and so on, like Windows Explorer and `ls -lh`. File managers that use decimal units (1 GB = 1000 MB), such as macOS Finder and GNOME Files, show slightly larger numbers for the same file: 9.97 GiB is 10.7 GB.
- Progress lines and warnings go to stderr, so only the results reach stdout when you pipe or redirect. When stderr isn't a terminal, each root gets one plain summary line instead of a live display.
- In a terminal, matched keywords are highlighted, and folders and file names are clickable links in terminals that support them (Konsole, kitty, WezTerm, GNOME Terminal, Windows Terminal). Colour and links are turned off when the output is piped or redirected, or when the `NO_COLOR` environment variable is set.

## Installing on Linux

Pick one of the options below, and replace `/path/to/repo` with the folder where you cloned or downloaded it.

### Option 1: shell alias (quickest)

**bash** (`~/.bashrc`) or **zsh** (`~/.zshrc`):

```bash
alias ff='uv run /path/to/repo/src/find_file.py'
# or without uv:
alias ff='python3 /path/to/repo/src/find_file.py'
```

**fish**:

```fish
alias --save ff 'uv run /path/to/repo/src/find_file.py'
# or without uv:
alias --save ff 'python3 /path/to/repo/src/find_file.py'
```

### Option 2: put it on your PATH

1. Make it executable and link it into a folder on your `PATH`:

   ```bash
   chmod +x /path/to/repo/src/find_file.py
   mkdir -p ~/.local/bin
   ln -s /path/to/repo/src/find_file.py ~/.local/bin/ff
   ```

2. Check that `~/.local/bin` is on your `PATH` (it is on most distros):

   ```bash
   echo $PATH | tr ':' '\n' | grep .local/bin
   ```

   If nothing prints, add it. For bash/zsh, put `export PATH="$HOME/.local/bin:$PATH"` in your shell config. For fish, run `fish_add_path ~/.local/bin` once.

### Uninstalling

- Alias: remove the line from your shell config. 
- In fish, run `functions --erase ff` and delete `~/.config/fish/functions/ff.fish`.
- PATH: `rm ~/.local/bin/ff`