# pyharness on this machine

An agent runner for the local model. It runs as a background service that works through tickets, or by hand from the command line.

| What | Where |
|---|---|
| Program | `/opt/pyharness/pyharness.pyz` |
| Settings, one file per service | `/etc/pyharness/local.args`, `/etc/pyharness/cloud.args` |
| OpenRouter API key | `/etc/pyharness/cloud.env` (root only) |
| Service template | `/etc/systemd/system/pyharness@.service` |
| Workspace and ticket board | `@DIR@`, `@DIR@/@BOARD@` |
| Transcripts | `@HOME@/pyharness-<name>.jsonl` (they grow; delete when not needed) |

The services run as the user `@USER@`. Commands below that start with `systemctl`, or edit `/etc/pyharness`, need root.

## Service

`pyharness@local` uses the model at `@URL@` and starts at boot. `pyharness@cloud` uses OpenRouter and is disabled until you turn it on.

```bash
systemctl status pyharness@local
journalctl -u pyharness@local -f            # follow what it does
systemctl restart pyharness@local           # after editing local.args
systemctl disable --now pyharness@local     # stop it, also at boot
```

If the model server is down, the service retries until it is back.

### Give it work

1. Put the project in `@DIR@`, so that its files, `.git` and `@BOARD@/` sit side by side. Only a `.git` directly in that folder gets commits. To use a subfolder instead, change `-C` in `local.args`.
2. Everything there must belong to `@USER@`: clone as `@USER@`, or run `chown -R @USER@: @DIR@` afterwards.
3. Tell the runner how this project is tested: put the command in a file named `pyharness.test` in the project's root and commit it (see below).
4. Add a ticket: one Markdown file per ticket, named in priority order. Through git (see below), or directly on this machine:

```bash
echo 'Add a --version flag to the CLI.' > @DIR@/@BOARD@/TODO/001-version-flag.md
```

The runner looks for tickets every 60 seconds. The service creates the board folders; their names are case-sensitive:

`TODO` → `Testing` (writes tests, which must fail) → `Doing` (implements until they pass) → `Done`, or `Failed` after 3 failed attempts in one stage.

Notes and results are added to the ticket file. To retry a failed ticket, delete its `## Runner log` section and move it back to `TODO`. In a git project everything is committed after each finished stage, including your own uncommitted changes.

```bash
python3 /opt/pyharness/pyharness.pyz -C @DIR@ --board @BOARD@ --status   # run as @USER@
```

### Switch to another project

```bash
/opt/pyharness/switch-project.sh https://example.com/me/project.git                        # as root
/opt/pyharness/switch-project.sh -b my-branch -t 'make test' git@example.com:me/project.git
```

It clones the new project as `@USER@`, creates the branch `ticket-runner-dev` from the default branch (or from `-b`), commits the board folders and the test command (`-t`) there, and pushes that branch. If the remote already has `ticket-runner-dev`, it continues that branch instead. Then it stops the service, **deletes the old project and its tickets**, and starts the service again.

It lists uncommitted files and unpushed commits and asks before deleting them; files covered by `.gitignore` go without asking. If the clone or the push fails, the old project stays.

### Tickets and results through git

The runner works on `ticket-runner-dev` only:

- **Pull:** every 60 seconds while idle, and between tickets. Commit tickets to `@BOARD@/TODO/` on `ticket-runner-dev` and push; the runner picks them up.
- **Push:** after each finished stage, never with force and never to another branch.
- **Merging is up to you:** merge `ticket-runner-dev` into your branch when you're happy with it, and your branch into `ticket-runner-dev` when the runner needs your changes.

If it can't pull or push, it keeps working on the tickets it has, and `journalctl -u pyharness@local` says why. It doesn't pull while there are uncommitted changes. To turn pushing off, delete `--push` and the line after it from `local.args`; delete `--pull` too to turn off both.

`@USER@` needs write access to the repository, without a password prompt. With SSH, create a key as `@USER@` with `ssh-keygen -t ed25519 -N ''`, and add `~/.ssh/id_ed25519.pub` to the repository as a deploy key with write access. Protect your main branch on the server: the key itself can write to every branch.

### The project's test command

`pyharness.test` is a shell snippet that exits with 0 when the tests pass. Each project has its own:

```bash
echo 'cargo test --offline' > pyharness.test
echo 'python3 -m pytest -q' > pyharness.test
echo 'make test'            > pyharness.test
```

- It is read before every attempt, so changes need no restart.
- It runs in the sandbox: no network, and only system-wide tools (`/usr`), not ones in a home folder such as `~/.cargo`. Dependencies must already be in the project folder or installed.
- If a tool is missing, the ticket log says the command "could not run".
- Without the file nothing is checked: the runner trusts the agent, and the ticket log says so.

### Turn on the cloud service

1. Put the key in `/etc/pyharness/cloud.env`.
2. Choose the model in `/etc/pyharness/cloud.args`.
3. `systemctl enable --now pyharness@cloud`

It sends the project's code and tickets to OpenRouter. It shares the board and folder with the local service, so tickets that touch the same files can collide. The agent's code can read the key from its environment, so use a key with a low spending limit.

## Command line

Run as `@USER@`, in a folder `@USER@` owns:

```bash
P="python3 /opt/pyharness/pyharness.pyz --url @URL@"
$P -C ~/project "Add tests for utils.py and make them pass"   # one task, then exit
$P -C ~/project                                               # chat; Ctrl-D quits
$P --help
```

| Option | Default | |
|---|---|---|
| `-C` | current folder | the only folder the agent can write to |
| `--reasoning` | `low` | `off`, `low`, `high`, `xhigh` |
| `--max-steps` | no limit | stop after this many steps |
| `--log FILE` | | save the transcript |
| `--yolo` | off | no sandbox: full access as your user |

Exit codes: `0` done, `2` step limit hit, `1` error.
