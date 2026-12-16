# RepoShuttle

[![CI](https://github.com/AbdullahSaad5/repo-shuttle/actions/workflows/ci.yml/badge.svg)](https://github.com/AbdullahSaad5/repo-shuttle/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/AbdullahSaad5/repo-shuttle)](https://github.com/AbdullahSaad5/repo-shuttle/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Copy complete GitHub repositories between accounts—without forks, transfers,
or lost history.**

A local, cross-platform tool for copying complete Git repository histories
between two personal GitHub accounts—without creating a fork and without
transferring or deleting the source repository.

The application provides a polished local web UI, a CLI for automation, secure
token handling, automatic dependency installation, Git LFS support, destination
conflict checks, branch/tag verification, selectable working storage, and
optional local ZIP archives.

> The UI is served only from `127.0.0.1`. No hosted service, analytics,
> telemetry, external JavaScript, or third-party Python package is used.

## Highlights

- Copies every branch, tag, and reachable commit with unchanged Git object IDs
- Copies every Git LFS object
- Creates independent repositories that are not marked as forks
- Preserves visibility, default branch, description, homepage, basic feature
  flags, and archived state
- Supports a repository list file, direct CLI input, or all accessible repos
- Skips existing destinations whose branch and tag refs already match
- Asks, one repository at a time, whether to overwrite or skip an existing
  destination that has drifted
- Verifies every destination branch and tag after copying
- Lets you choose the folder used for temporary repository mirrors
- Can keep checked-out source files from every default branch in one local ZIP
- Can keep normal source-code working copies checked out from each repository's
  default branch
- Keeps tokens out of command arguments, Git remotes, logs, and browser output
- Works on Windows, macOS, and major Linux distributions
- Uses Python's standard library only

## Supported platforms

| Platform | Launcher | Automatic installer |
| --- | --- | --- |
| Windows 10/11 | `Run RepoShuttle Windows.cmd` | WinGet; Chocolatey fallback |
| macOS | `Run RepoShuttle.command` | Homebrew |
| Ubuntu/Debian | `copy-github-repos.sh` | `apt` |
| Fedora/RHEL | `copy-github-repos.sh` | `dnf`/`yum` |
| Arch Linux | `copy-github-repos.sh` | `pacman` |
| openSUSE | `copy-github-repos.sh` | `zypper` |
| Alpine Linux | `copy-github-repos.sh` | `apk` |
| WSL | `copy-github-repos.sh` | Distribution package manager |

The launcher installs Python 3, Git, and Git LFS only when missing. Installation
may require an administrator password or an operating-system confirmation.
Modern Windows needs WinGet or Chocolatey. macOS installs Homebrew from its
official installer if Homebrew is unavailable.

## Quick start

### Windows

1. Extract or clone this folder.
2. Double-click **`Run RepoShuttle Windows.cmd`**.
3. Approve dependency installation if requested.
4. The local UI opens in your default browser.

### macOS

1. Extract or clone this folder.
2. Double-click **`Run RepoShuttle.command`**.
3. If macOS blocks the first launch, right-click the file, choose **Open**, and
   confirm.
4. Approve dependency installation if requested.

### Linux / WSL

```bash
chmod +x copy-github-repos.sh
./copy-github-repos.sh
```

The UI opens at a random local port such as `http://127.0.0.1:54321`.
Closing the terminal stops the local server.

## Create the two GitHub access tokens

Create one fine-grained token while signed into each GitHub account:

<https://github.com/settings/personal-access-tokens/new>

Use a short expiration and revoke both tokens when the copy is complete.

### Source token

- **Resource owner:** source account
- **Repository access:** selected source repositories, or all repositories
- **Contents:** Read-only

### Destination token

- **Resource owner:** destination account
- **Repository access:** All repositories
- **Administration:** Read and write
- **Contents:** Read and write
- **Workflows:** Read and write

`All repositories` is needed because destination repositories do not exist when
the token is created. `Workflows` allows branches containing
`.github/workflows` files to be pushed.

Classic personal access tokens are also supported. Create them at
<https://github.com/settings/tokens/new>. A classic source token needs
`public_repo` for public-only repositories or `repo` for private repositories.
A classic destination token needs `repo` and `workflow`.

See [Token permissions](docs/TOKEN_PERMISSIONS.md) for details.

## Use the UI

1. Paste the source and destination tokens into the password fields, or leave
   them blank to use tokens already stored in `.env`.
2. Enter one source repository per line.
3. Optionally choose:
   - **Copy every accessible source repository**
   - **Save tokens to local `.env`**
   - **Preflight only**
   - **Keep a source-code ZIP**
   - **Keep working copies** (actual files from each source default branch)
   - **Working folder** (type a path or use **Browse…**)
4. Select **Validate & start**.
5. Follow cloning, LFS transfer, pushing, and verification in the live log.

Runs are idempotent: repeating the same selection compares every source and
destination branch/tag ref, skips repositories that are already current, and
creates no duplicate ZIP or working-copy output when everything matches. If an
existing destination differs, the run pauses and asks about that repository:

- **Overwrite** force-pushes the source's branches and tags and deletes any
  destination branch or tag the source doesn't have. This cannot be undone.
- **Skip** leaves it unchanged and moves on.
- **Stop run** ends the run before anything is copied.

Every question is asked during preflight, before any repository is copied.
**Preflight only** lists the repositories that differ without asking.
In CLI mode the same question appears in the terminal; pass `--overwrite` to
overwrite every differing destination without asking. Without a terminal and
without `--overwrite`, a differing destination is reported as failed.

If one repository fails (preflight, push, LFS, or verification), it is skipped
and the run continues with the rest. The run ends as **completed with errors**
and lists every failed repository with its reason, so you can fix them and
run again. If GitHub push protection blocks a secret already in the source's
history, RepoShuttle allows it through GitHub's bypass API and pushes again. Repositories that already match are skipped on the rerun.

The UI never returns saved token values to the browser. Password fields are
cleared after the job begins. When a working folder is selected, RepoShuttle
creates its temporary bare clones there and removes them after the run. If the
ZIP option is enabled, one timestamped `reposhuttle-*.zip` remains in that
folder. It contains the actual checked-out source files from each repository's
default branch and excludes `.git` internals. Git LFS files are materialized by
the normal checkout. If **Keep working copies** is enabled, a timestamped
`reposhuttle-*-working-copies-*` folder remains with one normal checkout per
repository. Each checkout uses the source repository's configured default
branch, including `main`, `master`, or a custom branch name.

## Repository list file

Edit `repositories.txt`:

```text
# Blank lines and comments are ignored
project-one
SourceUsername/project-two
https://github.com/SourceUsername/project-three
git@github.com:SourceUsername/project-four.git
```

Duplicate names are removed while preserving order. References to an owner
other than the authenticated source account are rejected.

## `.env` configuration

Copy `.env.example` to `.env`, or use the existing blank `.env`:

```dotenv
SOURCE_GITHUB_TOKEN=github_pat_source_token_here
DESTINATION_GITHUB_TOKEN=github_pat_destination_token_here
```

The application creates `.env` with owner-only permissions on macOS/Linux and
`.gitignore` excludes it. Treat it like a password file. Never commit or share
it.

When running from a downloaded source folder, configuration stays in that
folder. When installed as a Python package, configuration is stored per user:

- Windows: `%APPDATA%\RepoShuttle`
- macOS: `~/Library/Application Support/RepoShuttle`
- Linux: `$XDG_CONFIG_HOME/reposhuttle` or `~/.config/reposhuttle`

## CLI and automation

Run against `repositories.txt`:

```bash
python3 -m reposhuttle --cli
```

Use another file:

```bash
python3 -m reposhuttle --cli --file other-repositories.txt
```

Copy every repository accessible to the source token:

```bash
python3 -m reposhuttle --cli --all
```

Preflight without creating anything:

```bash
python3 -m reposhuttle --cli --dry-run
```

Use a specific working folder and retain a local archive:

```bash
python3 -m reposhuttle --cli \
  --working-directory "/path/to/RepoShuttle Backups" \
  --keep-local-zip \
  --keep-working-copies
```

`--keep-local-zip` and `--keep-working-copies` require
`--working-directory`. Supplying only
`--working-directory` places temporary clones there but still removes them when
the run finishes.

Start the UI without automatically opening a browser:

```bash
python3 -m reposhuttle --ui --no-browser --port 8765
```

Install dependencies without starting the tool:

```bash
./copy-github-repos.sh --install-only
```

Windows PowerShell:

```powershell
.\Run RepoShuttle.ps1 -InstallOnly
```

## What is copied

- All local branch refs and their complete reachable histories
- All tags and their reachable histories
- Git LFS objects
- Commit object IDs, authors, dates, signatures, and messages
- Repository visibility
- Default branch
- Description and homepage
- Issues/projects/wiki enabled flags
- Archived state

## What is not copied

Git and GitHub-hosted collaboration data are different systems. This tool does
not copy:

- issues, pull requests, reviews, comments, or discussions;
- stars, watchers, forks, or traffic;
- release pages or uploaded release assets;
- Actions run history, secrets, variables, or environments;
- collaborators, teams, deploy keys, or invitations;
- rulesets, branch protections, webhooks, or GitHub Pages settings;
- packages, container images, or Codespaces; or
- separate GitHub wiki repositories.

Workflow files and submodule definitions are copied because they are normal Git
files. Referenced submodule repositories must be copied separately.

Commits that are no longer reachable from any branch or tag cannot be obtained
through a normal Git clone and therefore cannot be copied.

## Safety and security

- The server binds exclusively to `127.0.0.1`.
- A random per-process request key protects every UI API request.
- A restrictive Content Security Policy prevents external UI resources.
- Tokens are never included in Git URLs or command arguments.
- Git receives tokens through a temporary environment-backed credential helper.
- Logs and API responses never contain token values.
- Existing destination repositories cause the entire preflight to stop.
- Temporary bare clones are deleted after each job; an explicitly requested
  ZIP archive is published only after the full run succeeds.

See [SECURITY.md](SECURITY.md) for reporting vulnerabilities and the full trust
model.

## Contributing and support

Contributions are welcome. Start with [CONTRIBUTING.md](CONTRIBUTING.md) for
the issue, branch, testing, pull-request, and review process. Project
decision-making is documented in [GOVERNANCE.md](GOVERNANCE.md), and
maintainers use [the release checklist](docs/RELEASING.md).

For installation and usage questions, see [SUPPORT.md](SUPPORT.md) and use
[GitHub Discussions](https://github.com/AbdullahSaad5/repo-shuttle/discussions).
Report security problems privately according to [SECURITY.md](SECURITY.md).

## Development

Requirements: Python 3.10+.

```bash
python3 scripts/check.py
```

No dependency installation is needed for tests. The GitHub Actions workflow
runs the suite on Windows, macOS, and Linux.

See [Architecture](docs/ARCHITECTURE.md) for the module boundaries and trust
model.

## License

[MIT](LICENSE)
