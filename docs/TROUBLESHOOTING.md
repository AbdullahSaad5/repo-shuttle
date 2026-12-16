# Troubleshooting

## A token is invalid or cannot access a repository

Confirm the token belongs to the expected account, has not expired, and has
access to every selected source repository. Organization-owned repositories are
outside the initial personal-account scope of this tool.

For a classic source token, use `public_repo` for public-only repositories or
`repo` when private repositories are included.

## GitHub returns 404 or 403 while creating a repository

GitHub can return `404 Not Found` when a valid token lacks permission to use an
endpoint. If this appears after RepoShuttle logs that it added checked-out
source to the local ZIP, the source clones succeeded but GitHub rejected
creation of the destination repository. The partial ZIP is removed because
archives are only published after a complete migration.

The fine-grained destination token needs:

- Repository access: All repositories
- Administration: Read and write
- Contents: Read and write
- Workflows: Read and write

For a classic destination token, edit or recreate the token with the `repo`
scope and also `workflow` when repositories can contain `.github/workflows`
files.

Some organizations require administrator approval for fine-grained tokens.

## A destination repository already exists

RepoShuttle compares all source and destination branch/tag refs. If they match,
the repository is already current and the run skips it. If they differ, the
run pauses and asks whether to overwrite it, skip it, or stop. Overwrite
replaces its branches and tags with the source's and deletes extra ones. In
non-interactive CLI runs, pass `--overwrite` or remove the name from
`repositories.txt`.

If an overwrite push is rejected, the destination probably has branch
protection or rulesets that block force-pushes or branch deletion. Relax them
for the copy, or skip that repository.

## Push declined: "Push cannot contain secrets" (GH013)

GitHub push protection found a credential, such as a cloud service-account
key, somewhere in the repository's history. RepoShuttle copies history
unchanged, so it can't drop the secret. Instead it allows each blocked secret
through GitHub's push-protection bypass API (reason `will_fix_later`, as the
destination user) and pushes again. This needs only the destination token's
Contents write permission.

If that automatic bypass is refused, the repository is skipped and the log
says so. Do one of these, then run again:

- Open each `unblock-secret` link from the log while signed into the
  destination account and allow the secret.
- Or turn off **Push protection for yourself** for the destination account at
  <https://github.com/settings/security_analysis>, then turn it back on after
  the copy.

Either way, treat the secret as leaked: revoke it and issue a new one.

## Workflow files are rejected

Give the destination fine-grained token Workflows read/write permission. For a
classic token, add the `workflow` scope.

## Git LFS fails

Run:

```bash
git lfs install
git lfs version
```

Confirm the destination account has sufficient LFS storage and bandwidth.

## A working folder or ZIP archive fails

Choose a folder that exists on a writable local or external drive with enough
free space for the temporary bare Git mirrors, fetched LFS objects, normal
source checkouts, and (when enabled) the ZIP archive. RepoShuttle can create the
final folder, but its parent must be writable.

If **Browse…** cannot open a picker on Linux, enter the absolute path manually.
The picker uses Zenity or KDialog when either is available.

An archive is published only when the full migration succeeds. A failed run
removes its temporary workspace and incomplete `.zip.partial` file.

## The browser does not open

The terminal prints the local URL. Copy it into a browser. You can also run:

```bash
python3 -m reposhuttle --ui --no-browser --port 8765
```

Then open `http://127.0.0.1:8765`.

## Windows cannot find a newly installed command

Close the launcher and run it again. If Windows still cannot find Python, Git,
or Git LFS, restart Windows so the updated PATH is applied.

## macOS blocks the launcher

Right-click `Run RepoShuttle.command`, choose **Open**, and confirm. You can also
launch it from Terminal:

```bash
./copy-github-repos.sh
```

The terminal remains open while RepoShuttle's local server is running. After
the server exits, the wrapper does not pause for keyboard input. If Terminal
still shows `[Process completed]`, choose the desired behavior under **Terminal
Settings → Profiles → Shell → When the shell exits**.
