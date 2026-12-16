# Changelog

All notable changes follow the principles of Keep a Changelog.

## [Unreleased]

### Added

- Classic GitHub personal access token support alongside fine-grained tokens
- Contributor workflow, pull request checklist, issue routing, governance,
  support, code ownership, and maintainer release process
- Modular Python package with separate migration, GitHub, Git, configuration,
  CLI, web, and UI asset modules
- Selectable working folders for temporary repository mirrors
- Optional local ZIP archives containing checked-out source files from each
  repository's default branch, without `.git` internals
- Optional normal working copies checked out from every source repository's
  default branch
- Per-repository overwrite/skip/stop prompt when an existing destination's
  branches or tags differ from the source, plus `--overwrite` for CLI runs
- A repository that fails is skipped and the run continues; the run ends as
  "completed with errors" with each failure and its reason
- Secrets in history that GitHub push protection blocks are allowed through
  the bypass API and the push is retried; a clear hint if that is refused

### Changed

- Redesigned the local migration console with a clearer account route,
  numbered setup flow, repository counter, safety controls, migration pipeline,
  responsive layout, and improved token and progress interactions
- Saved-token hints now identify the configured credential without exposing it
- Identical existing destinations are treated as completed no-ops, making
  repeated runs idempotent

### Fixed

- Local ZIP archives now contain browsable source code instead of bare Git
  database internals
- Destination repository creation now explains the token permissions required
  when GitHub masks insufficient access as `404 Not Found`
- macOS Bash 3.2 crash when the launcher starts without forwarded arguments
- Homebrew dependency installation now uses its supported no-ask mode
- macOS wrapper no longer waits for Return after RepoShuttle exits

## [1.0.1] - 2026-07-27

### Fixed

- Updated CI checks to use the RepoShuttle filenames after the project rename
- Upgraded GitHub Actions to their Node.js 24-compatible major versions

## [1.0.0] - 2026-07-27

### Added

- Local browser UI with progress, logs, dry-run mode, and token status
- Complete branch, tag, commit-history, and Git LFS copying
- Source/destination token account detection
- Repository-list parsing with comments, URLs, and deduplication
- Destination conflict preflight and post-copy ref verification
- Cross-platform macOS/Linux Bash launcher
- Windows PowerShell and double-click launchers
- Automatic Python, Git, and Git LFS installation
- CLI automation mode
- Security, architecture, troubleshooting, and contribution documentation
- Windows, macOS, and Linux continuous integration
