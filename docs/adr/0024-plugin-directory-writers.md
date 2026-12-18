# ADR-0024: Checking who can write the plugin install directory

- **Status:** accepted (2026-12-18). Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)): it decides a security control on the code the server loads, and the recommended outcome adds a warning that operators see.
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) CFG-4, with OPS-2 for the log line.
- **Builds on:** [ADR-0015](0015-plugin-install-directory.md), which puts the install directory on `sys.path`. It does not supersede it.
- **Deadline:** decided in time for its code to land in M4 (`0.1.0a2`), the first published release in which an operator can install a third-party plugin, beside work package 4.2. At the latest, decided in time for M7 (`0.1.0b1`), the first build offered to testers, with the plugin list of work package 7.1 ([plan](../plans/phase1-implementation-plan.md#m4-first-vertical-slice-url-to-published-file)).
- **Informed by:** measurements taken on 2026-12-18 with Docker Desktop on a Mac, and documentation and source code for the targets that could not be measured. [Evidence](#evidence) says which is which for each target.

One decision per ADR. See [How Boardtape plans work](../process.md#3-technical-decisions). Once accepted, an ADR changes only in its status line and for corrections of fact.

## Context

Since work package 1.6 ([#83](https://github.com/Boardtape/boardtape/pull/83)), `boardtape.plugins.install` appends `plugins` under `data_dir` to `sys.path` at startup and then discovers plugins through their entry points. In the image that is `/data/plugins`. The directory is appended, never prepended, so the standard library and Boardtape's own packages always win. Its `.pth` files are never run. A missing directory is neither added nor created. A plugin that fails to load is quarantined and the server still starts. The product owner confirmed each of these in [a comment on #83](https://github.com/Boardtape/boardtape/pull/83#issuecomment-7844208462), and left one question to this ADR: whether the server checks who can write the directory before it loads code from it, and what happens when the check fails.

### The trust model

A plugin is trusted code. It runs inside the server's process with the server's rights: it can read the database, the secrets key and every stored cookie, and it can reach the network. Quarantine catches a plugin that fails, not one that is malicious. Installing a plugin is the same act of trust as installing Boardtape.

It follows that anyone who can write the install directory can run code as Boardtape at its next start, and not only through a plugin. The directory is on `sys.path`, so a module placed there can be imported by any `import` in the process that finds nothing earlier on the path, such as a library's optional import.

No check on the directory can make an untrusted plugin safe. What a check can catch is a **misconfiguration**: an install directory, or the data directory above it, that people or processes other than Boardtape can write. That happens with a host bind mount or a network share that others can write, or with `/data` shared with another container.

### What argues against a check

- **Someone who can write the data directory can already do harm.** In a directory that others can write, they can delete or replace the database and its backups, whatever the files' own modes. Running code is worse, because it also reads the secrets key, which its `0600` mode otherwise protects (SEC-9). But the real boundary is the data directory, not the plugin directory.
- **The closest prior art does not check.** Python, `pip install --target` and Home Assistant's custom integrations all load code with no such check. The tools that do check mostly guard a file that grants access, such as a login. See [Prior art](#prior-art).
- **A check that misfires is worse than none.** On some supported targets the directory is writable by others by design, as the evidence shows. A check that refused to load plugins there would stop operators who did nothing wrong.

## Evidence

In this section, **the server's user** is the process's effective user id at startup. That is `1000` in the image by default, `PUID` when Compose sets `user: PUID:PGID`, and the operator's own user on a native install. Root (uid 0) can write anything, so a directory owned by root is no more open than one owned by the server's user.

### What was measured

Measured on 2026-12-18 on an arm64 Mac with Docker Desktop 4.103.0 (Docker Engine 29.10.2). The containers ran from the published image `ghcr.io/boardtape/boardtape:0.1.0a1`, from its base image `python:3.12-slim-bookworm`, and from `ubuntu:24.04`, each with `--network none`. The plugin was a synthetic wheel built for the test and installed with `pip install --no-index --target`. The project's test machine, an amd64 Mac Mini running Linux Mint, was not used for this ADR. None of these results depends on the processor's architecture.

| Case | What was seen |
|---|---|
| The image with a named volume at `/data`, which is also what `docker run` gives with no mount | `/data` is `drwxr-xr-x 1000:1000`. The container's umask is `0022`, so a directory made in it is `drwxr-xr-x 1000:1000`. |
| `pip install --target` as `1000:1000`, umask `0022` | The target and each package directory are `drwxr-xr-x`, and files `-rw-r--r--`. pip follows the umask and sets no modes of its own. |
| The same with umask `0002` | Directories are `drwxrwxr-x` and files `-rw-rw-r--`: group-writable throughout. |
| A new user's login shell on Ubuntu 24.04 | `/etc/login.defs` sets `UMASK 022` and `USERGROUPS_ENAB yes`, and `pam_umask` is in `common-session`. A user created with `useradd` gets a private group of the same name and a login umask of `0002`, so a directory they make is `drwxrwxr-x alice:alice`. |
| Docker Desktop on macOS: a bind mount of a directory owned by the Mac user (uid 501) | The mount's file system type is `fakeowner`. Every file shows as owned by whichever user the container runs as: `1000:1000` when run as `1000:1000`, and `1234:5678` when run as `1234:5678`. The mode is the host's, so a host directory set to `777` shows as `drwxrwxrwx`. |
| Docker Desktop on macOS: a `chmod` inside the container | Docker Desktop applies the new mode to the host file and also stores it in an extended attribute on that file (`com.docker.grpcfuse.ownership`). A later `chmod 755` on the host is not seen: the container still shows the stored `drwx------`. |
| The cost of a check, on a tree of 4,081 files and directories | Reading the directory and its top-level entries took 0.2 ms on the Mac bind mount and under 0.1 ms on a named volume. Reading every entry took 19.5 ms on the bind mount and 3.8 ms on the named volume. These are the best of five runs, with a warm cache. |

A network share was not measured. Reading every entry of a tree over SMB or NFS will cost more than either figure above.

### Each supported target

PRD-0001 OPS-1 supports the Home Assistant app, the image, the Compose file and a native install from PyPI. The cases that issue [#86](https://github.com/Boardtape/boardtape/issues/86) names fall under those four. Three checks are considered for each target:

- an **owner check**: does someone other than the server's user or root own the directory?
- a **group-write check**: can the directory's group write it?
- an **others-write check**: can every other user write it?

For each check, the table says whether it passes, fires on a real exposure, or **misfires**, that is, fires when no one else can write.

| Target | Owner and mode, as the server sees them | Owner check | Group-write check | Others-write check | Source |
|---|---|---|---|---|---|
| **The image, named volume** | `drwxr-xr-x`, owned by the server's user. | passes | passes | passes | measured |
| **Compose, bind mount on Linux,** set up as `compose.yaml` says (`mkdir`, then `chown 1000:1000`) | Owned by the server's user. `drwxr-xr-x` when made with umask `0022`, as inside the container. | passes | passes with umask `0022` | passes | measured in a container |
| **Hosts with per-user groups,** where each user has a private group that no one else is in. Ubuntu works this way by default. | A directory the operator makes on the host, or fills with `pip --target` from the host, is `drwxrwxr-x`. | passes | **misfires** | passes | Ubuntu 24.04 measured in a container. Linux Mint 22 is based on Ubuntu 24.04, but its own defaults were not checked. |
| **PUID/PGID containers** | The process runs as `PUID:PGID`, so files on the host are owned by that user ([LinuxServer.io](https://docs.linuxserver.io/general/understanding-puid-and-pgid/)). Boardtape's Compose file uses `user:` rather than an entrypoint that changes user. A `PGID` that several containers share, such as a `media` group, is common. Group write then lets those containers write, as the operator chose. | passes | fires: sometimes a real exposure, often intended | passes | documentation |
| **Unraid** | Unraid's *New Permissions* tool sets the owner to `nobody:users` (99:100), directories to `777` and files to `666` ([its script](https://github.com/unraid/webgui/blob/173c388b/emhttp/plugins/dynamix/scripts/newperms#L5-L47)). Unraid's SMB is reported in its forums to use `create mask = 0777` and `directory mask = 0777` ([forum](https://forums.unraid.net/topic/189591-executable-file-permissions-bit/)). LinuxServer.io's Unraid templates run containers as `99:100` with umask `022` ([an example](https://github.com/linuxserver/templates/blob/main/unraid/plex.xml)). So a directory that the container made itself is `drwxr-xr-x 99:100`, and one that the tool reset, or that was copied in over SMB, is `drwxrwxrwx`. | passes | fires whenever others-write fires | fires after *New Permissions* or an SMB copy: a real exposure, because any process on the host, under any user id, can write the directory | documentation and source; no Unraid machine was available. Unraid's own documentation states no default share mode, and the SMB masks come from forum posts. |
| **Docker Desktop on macOS, bind mount** | Always owned by the server's user (`fakeowner`). The mode is the host's, or a mode stored by an earlier `chmod` in a container. A directory a Mac user makes under their home folder is `drwxr-xr-x`. | always passes, so it shows nothing | passes by default | passes by default; fires on a host directory set to `777` | measured. Docker documents ownership on this mount type only for its older file sharing, which behaves the same way ([osxfs](https://github.com/docker/docker.github.io/blob/a17a06c6a15028011250900c49a1b59620cf1c65/docker-for-mac/osxfs.md)), so the behaviour may change in a later release. |
| **Docker Desktop on Windows, bind mount of a Windows folder** | "Docker Desktop sets permissions on shared volumes to a default value of 0777", and this cannot be configured ([Docker's documentation](https://docs.docker.com/desktop/troubleshoot-and-support/troubleshoot/topics/)). Who can really write the folder is decided by its Windows permissions, which the container cannot see. | not meaningful | **misfires** | **misfires** on every such mount | documentation; not measured |
| **Docker Desktop, either platform, named volume** | Linux semantics inside Docker Desktop's virtual machine, as for the image above. | passes | passes | passes | measured on macOS |
| **Native install on Linux or macOS** | The operator's own user and umask, on whatever disk `data_dir` points at. As the Linux rows above. | passes | as the Linux rows | as the Linux rows | follows from the rows above |
| **Native install on Windows** | The mode bits Python reports on Windows say nothing about who can write: access is decided by the folder's permissions. | not meaningful | not meaningful | not meaningful | documentation: on Windows, Python can set only a file's read-only flag ([`os.chmod`](https://docs.python.org/3/library/os.html#os.chmod)) |
| **Home Assistant app** | The Supervisor creates the app's data directory with `mkdir()` and no mode or owner of its own, and mounts it at `/data` read and write, setting no user ([Supervisor source](https://github.com/home-assistant/supervisor/blob/dc8a576b/supervisor/apps/app.py#L1219-L1223); [app configuration](https://contributors.home-assistant.io/apps/reference/configuration/)). Users report `/data` as `drwxr-xr-x root:root` ([forum](https://community.home-assistant.io/t/ha-supervisor-addon-data-directory-is-read-only-for-non-root-users/643924)). It is backed up with the app ([Supervisor source](https://github.com/home-assistant/supervisor/blob/dc8a576b/supervisor/apps/app.py#L1882-L1889)). Only the Supervisor and the app write it. | passes, as long as root counts as the server's own | passes | passes | documentation and the Supervisor's source. Not measured on the dev VM, because Boardtape's app does not exist yet. |

Two further points come out of the table:

- **The Home Assistant app's packaging is not settled.** The image runs as `1000`, but the Supervisor's `/data` is owned by root. The app will run as root or will take ownership of `/data` at startup; that is the packaging's choice (work package 7.9). Either way the directory is owned by the server's user or by root, and a check that counts root as the server's own passes.
- **On Docker Desktop the container cannot see the host's permissions.** On macOS the owner is faked. On Windows the mode is faked. A check there can only report what Docker Desktop chooses to show.

### Prior art

| Tool | What it does | Source |
|---|---|---|
| CPython | Adds `PYTHONPATH` and `site-packages` entries with no check on who can write them. `-P` and `-I` stop it adding the script's directory, which can be "potentially unsafe". The only identity check turns off the user's own `site-packages` when the effective and real user ids differ. | [command line](https://docs.python.org/3/using/cmdline.html), [`sys.path`](https://docs.python.org/3/library/sys_path_init.html), [`site`](https://docs.python.org/3/library/site.html) |
| `pip install --target` | No check of the target's modes; it writes with the process umask, as measured above. | [pip's source](https://github.com/pypa/pip/tree/4a58567/src/pip/_internal) |
| Home Assistant custom integrations | Loads `custom_components` with no check on owner or mode. It warns only that a custom integration has not been tested by Home Assistant. | [`loader.py`](https://github.com/home-assistant/core/blob/422de46a/homeassistant/loader.py#L206) |
| Ansible | Does not load an `ansible.cfg` from the working directory when that directory is world-writable. | [configuration](https://docs.ansible.com/ansible/latest/reference_appendices/config.html) |
| pkg_resources | Warns when its extraction directory is writable by group or others, and carries on. | [pip's vendored copy](https://github.com/pypa/pip/blob/4a58567/src/pip/_vendor/pkg_resources/__init__.py#L1441-L1465) |
| OpenSSH | `sshd` refuses keys and files whose owner or mode is too open (`StrictModes`, on by default). | [`sshd_config`](https://man.openbsd.org/sshd_config#StrictModes) |
| sudo | Refuses a world-writable `sudoers`, or one with the wrong owner. A `sudoers` option, `ignore_perms`, turns the check off. | [sudo's source](https://github.com/sudo-project/sudo/blob/129f5c40/plugins/sudoers/sudoers.c#L1446-L1449), [sudoers](https://www.sudo.ws/docs/man/sudoers.man/) |
| Git | Refuses a repository owned by another user unless it is listed in `safe.directory`. It checks the owner, not the mode. | [`safe.directory`](https://github.com/git/git/blob/master/Documentation/config/safe.adoc) |

The tools that refuse guard a login, a privilege change or a repository's configuration, and they run on the host, where they can see the real owner and mode. The tools that ignore, warn or do not check load code or configuration in user space. That is where Boardtape is.

## Options

### What happens when the check fails

**1. Skip.** If the check fails, the directory is not added to `sys.path`. The server starts with its first-party plugins, and logs one error that names the directory, what was found and the fix.

- **Buys:** the strongest guard. Code from a directory that others can write is never imported.
- **Costs:** an operator whose directory fails loses every third-party plugin at the next restart, with no change on their side. On the evidence above that includes Unraid after *New Permissions* and every Docker Desktop bind mount on Windows. If group write counts, it also includes every Ubuntu host. Skip needs an override, which is one more setting to document. It also changes what CFG-4 can show: a plugin that is installed but not loaded is in none of CFG-4's states, so the plugin list would need a new state, through a change request.

**2. Warn.** The directory is added as now. If the check fails, the server logs one warning at startup that names the directory, what was found and the fix.

- **Buys:** an operator with a real misconfiguration hears about it, and nothing stops for an operator without one. No setting, and no new plugin state.
- **Costs:** a warning at every start where the directory is open to others by design and the operator may not change it, Unraid above all, and a misleading one on Docker Desktop for Windows. A warning that is always there is easily ignored. It is a small amount of startup code, and a paragraph of documentation.

**3. No check.** Keep what #83 built. The documentation says that the install directory, and the data directory above it, must be writable by the Boardtape user only, and why.

- **Buys:** nothing to build and nothing to misfire. It does what Python, pip and Home Assistant do.
- **Costs:** an operator who never reads that paragraph gets no sign of a misconfiguration that lets others run code as Boardtape.

### What is checked

- **A. The install directory alone.** Misses a data directory that others can write, where anyone can rename the install directory away and put their own in its place.
- **B. The install directory and `data_dir`.** Two `stat` calls, and covers that replacement. The parents of `data_dir` are out of reach inside a container and are the host's business.
- **C. B, and each top-level entry of the install directory:** each package, module and `.dist-info`. It costs one call per entry, under a millisecond in the measurements. It catches a package that others can write inside a safe directory. Such a package usually arises when it is copied in with other modes, because pip gives everything it writes the same umask.
- **D. B, and every file and directory below it.** It also catches a single file opened up by a later `chmod`. The cost is a walk of every installed file at each start: 4 to 20 ms for about 4,000 entries on a local disk, more on a network share, and growing with every plugin's dependencies.

### Which bits count

- **The owner.** A directory owned by someone other than the server's user or root can be opened up by that owner at any time. It costs nothing to check. On Docker Desktop for macOS the owner is faked, and the check always passes.
- **Group write.** Misfires on every host with per-user groups, and fires on PUID/PGID setups where the operator shares a group between containers on purpose. Who is in the group cannot be read reliably from inside a container.
- **Write by others.** Means what it says on every Linux target. It is rare except where a platform sets it on everything. The sticky bit, as on `/tmp`, is no excuse here: it stops others from removing entries, not from adding a new module.

### An override

With option 1 an override is needed, because a check that refuses will refuse someone whose setup is safe. It would be one boolean setting, for example `plugins.check_permissions` in `config.yaml` and `BOARDTAPE__PLUGINS__CHECK_PERMISSIONS` in the environment ([ADR-0019](0019-environment-variable-namespaces.md)), documented with what it turns off. With option 2 an override would only silence a log line, which is not worth a setting.

## Decision

Accepted on 2026-12-18 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #112](https://github.com/Boardtape/boardtape/issues/112#issuecomment-7847736204):

> Accepted as recommended (2026-12-18): option 2, warn, with checks B and C, on the owner and on write by others, as ADR-0024's Decision section sets out in decisions 1 to 10.
>
> - No override setting, no new plugin state, and no change to diagnostics or the plugin list. No requirement changes.
> - The code is its own work package in M4, beside 4.2, so `0.1.0a2` has it. The documentation goes into 8.4.

**Option 2, warn**, with checks B and C, on the owner and on write by others. The decisions below are the decision.

It is chosen over skip because the evidence shows skip would break plugins on default setups of a common homelab platform (Unraid) and on Docker Desktop for Windows, and would need a setting and a new plugin state to recover from it. It is chosen over no check because the cost is a few `stat` calls and a paragraph of documentation, and an operator with a share that others can write gets told. It does not claim to stop a malicious plugin.

1. **When.** At startup, in `plugins/install.py`, once, before the install directory is added to `sys.path`. The check runs only if the install directory exists; a missing directory is neither added nor checked, as now.
2. **What is checked.** `data_dir`, the install directory, and each entry at the top level of the install directory. Each is checked as what the import system would load: symbolic links are followed. Nothing below the top level is read.
3. **What fails.** A path fails if its owner is neither the server's effective user id nor root, or if others can write it (`S_IWOTH`), with or without the sticky bit. Group write does not count.
4. **What happens.** The directory is added to `sys.path` as now, and every plugin loads as now. The check changes nothing but the log.
5. **What the operator sees.** One `WARNING` line per start in the server's log, however many paths fail, in the OPS-2 format once work package 7.7 builds it. It names the first path that failed, its owner and its mode in octal, how many others failed, that anyone who can write there can run code as Boardtape, and the fix (`chmod o-w` on the paths, or `chown` to the server's user). The wording is the work package's; it never includes the contents of a file.
6. **No override.** There is no setting to turn the check off. A warning stops nothing.
7. **Not on Windows.** On a native install on Windows (`os.name == "nt"`) the check is not run, because mode bits there do not say who can write.
8. **The plugin list and diagnostics are unchanged.** A plugin still shows one of CFG-4's states. The warning is about the directory, not a plugin, and needs no new state. CFG-10 does not list the directory's permissions; if the product owner wants them in diagnostics, or on the plugin list screen, that is a change request against CFG-10 or CFG-4, and not part of this decision.
9. **The trust model is documented,** for operators and plugin authors: a plugin is trusted code with the server's rights. The check guards against a misconfiguration, not against a malicious plugin. The documentation also says what to do on Unraid (`chmod o-w`, and that *New Permissions* undoes it), and that on Docker Desktop for Windows the warning shows for every bind mount and a named volume avoids it.
10. **Deadline.** The code lands in M4, as its own work package beside 4.2, if this is decided in time. Otherwise it lands in M7 at the latest, before testers get `0.1.0b1`. The documentation goes into work package 8.4.

## Consequences

- **Operators on most setups see nothing.** A named volume, a Compose bind mount set up as `compose.yaml` says, a per-user group host and the Home Assistant app all pass.
- **Operators on Unraid and on Docker Desktop for Windows see a warning at every start** until they change the mode or move to a named volume. On Unraid the warning is true. On Docker Desktop for Windows it is not, and the documentation has to say so.
- **The check is only as good as what the container can see.** On Docker Desktop it reports what Docker Desktop chooses to show, and a later Docker Desktop release may change that.
- **A file opened up below the top level goes unnoticed.** That is accepted for the startup cost; check D would catch it.
- **The Home Assistant app's packaging must leave `/data` owned by the server's user or by root,** and not writable by others. A check of the app on the dev VM belongs in the app's work package.
- **Plan.** The work package for decisions 1 to 8 is added to M4 when this is accepted, as [the plan's pending decision](../plans/phase1-implementation-plan.md#m4-first-vertical-slice-url-to-published-file) says. Its test makes the directory, `data_dir` and a top-level entry each writable by others, and owned by another user, one at a time, and checks the log line and that every plugin still loads.
- **Worth revisiting** if operators report that the warning is noise they cannot act on, if a plugin is found that others could write in a way decision 2 misses, or if Boardtape later loads plugins from somewhere that is not the data directory.
