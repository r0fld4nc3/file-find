# ff: find files by keyword

A small CLI that recursively searches one or more folders for files whose names contain any of the given keywords. Search can optionally be limited to certain file types.

## Requirements

- Python 3.10 or newer
- [uv](https://docs.astral.sh/uv/) is optional. `python3` works just as well.

## Usage

```
ff ROOT [ROOT ...] -k KEYWORD [KEYWORD ...] [-f TYPE [TYPE ...]] [-ih]
```

| Argument | Description |
| --- | --- |
| `ROOT` | One or more folders to start scanning from. If a path points to a file, its parent folder is picked and scanned. Paths that don't exist are skipped. |
| `-k`, `--keywords` | **Required.** One or more keywords to look for in file names. Matching is case-insensitive, and a file matches if its name contains *any* of the keywords. Repeatable flag. |
| `-f`, `--file-types` | One or more file extensions to restrict results to, with or without the dot (`blend` or `.blend`). Repeatable flag. |
| `-ih`, `--include-hidden` | Also search hidden files and folders (names starting with `.`, plus files with the hidden attribute on Windows). Hidden are skipped by default. |
| `-h`, `--help` | Show the help text. |

### Examples

Find anything with "alias" or "custom" in the name, in two folders:

```bash
ff ~/Downloads /mnt/share -k alias custom
```

Find only `.blend` files with "that_project" in the name:

```bash
ff /mnt/InternalHomie -k that_project -f blend
```

Repeat flags instead of listing values together:

```bash
ff ~/Projects -k project -k clone -f blend -f fbx
```

Include hidden folders such as `.config`:

```bash
ff ~ -k aliases -ih
```

This makes it usable in scripts, for example `ff ~/Downloads -k invoice && echo "found some"`.

## Installing on Linux

Pick one of the options below. Replace `/path/to/find_file.py` with the actual location of the script.

### Option 1: shell alias (quickest)

**bash** (`~/.bashrc`) or **zsh** (`~/.zshrc`):

```bash
alias ff='uv run /path/to/find_file.py'
# or without uv:
alias ff='python3 /path/to/find_file.py'
```

**fish**:

```fish
alias --save ff 'uv run /path/to/ff.py'
# or without uv:
alias --save ff 'python3 /path/to/ff.py'
```

### Option 2: put it on your PATH

1. Make it executable and link it into a folder on your `PATH`:

   ```bash
   chmod +x /path/to/find_file.py
   mkdir -p ~/.local/bin
   ln -s /path/to/find_file.py ~/.local/bin/find_file
   ```

2. Check that `~/.local/bin` is on your `PATH` (it is on most distros):

   ```bash
   echo $PATH | tr ':' '\n' | grep .local/bin
   ```

   If nothing prints, add it. For bash/zsh, put `export PATH="$HOME/.local/bin:$PATH"` in your shell config. For fish, run `fish_add_path ~/.local/bin` once.

### Uninstalling

- Alias: remove the line from your shell config. 
- In fish, run `functions --erase ff` and delete `~/.config/fish/functions/ff.fish`.
- PATH: `rm ~/.local/bin/find_file`