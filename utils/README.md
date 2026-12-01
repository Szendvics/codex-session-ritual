# WSL storage maintenance

After cloning to a local Windows drive, double-click `utils\Wsl-Storage.bat`. It
measures the Windows disks and opens a menu for the WSL report, file cleanup,
Docker plans, and VHDX compaction. Writes require confirmation in the menu.
Compaction opens a separate elevated Windows PowerShell after confirmation.
The launcher respects configured PowerShell policies and enables
`RemoteSigned` for its own process when every policy scope is undefined.

Run the Windows scripts from the repository on a local Windows drive. The
Python utility runs in WSL with Python 3.10 or newer.
The utilities work without Codex YOLO mode. From a restricted Codex session,
Windows interop or the local Docker socket may need approval for the specific
command.

### Measure

```powershell
$utils = (Resolve-Path .\utils).Path
& "$utils\Measure-WslStorage.ps1" -Docker
```

This reports Windows free space and VHDX file size and allocation in bytes.
`-Distro` selects the registered WSL 2 distribution. `-Docker` adds the standard
Docker Desktop disk at `%LOCALAPPDATA%\Docker\wsl\disk\docker_data.vhdx`.

From the checkout in WSL, use `report` for guest filesystem and one-level
directory usage. Treat guest usage, Docker cache bytes, and Windows VHDX
allocation as separate measurements.

```bash
python3 utils/wsl-storage.py report "$HOME/work"
```

### Organize or delete selected data

```bash
python3 utils/wsl-storage.py organize ./old-results ./archive/old-results
python3 utils/wsl-storage.py organize ./old-results
python3 utils/wsl-storage.py purge-trash old-results
```

`organize` moves a single path to an unused destination on the same filesystem,
or sends it to Trash via `gio` when you omit the destination. `purge-trash`
removes a single named entry from the home Trash. Each command previews by
default. Add `--apply` to the reviewed command after closing workloads that use
the selected path.

```bash
python3 utils/wsl-storage.py docker-plan --days 14 > docker-cleanup.json
python3 utils/wsl-storage.py docker-cleanup docker-cleanup.json
python3 utils/wsl-storage.py docker-cleanup docker-cleanup.json --apply
```

Review the JSON and remove entries you want to keep before applying it. The
Docker utility uses the local Engine socket and its integrated builder. Cache
candidates are private, unused records with a last-use timestamp older than the
cutoff. Exited containers are listed separately. The cutoff also applies to the
last activity of local, single-node Buildx builders with a stopped container
and a dedicated state volume. Each builder entry names the builder, the exact
container ID, and the state volume. Review or remove the whole entry to keep
those resources together.

Apply verifies the Engine ID, cache eligibility, container state, and builder
ownership. It removes the builder container and volume without force before
removing the builder registration. A running container or a volume in use
blocks removal. Images, other volumes, and other builders remain available.
Older plans with only cache and containers still work.
[Buildx docker-container driver](https://docs.docker.com/build/builders/drivers/docker-container/)

### Trim and compact VHDX files

```powershell
& "$utils\Compact-WslStorage.ps1" -Docker
```

For the maintenance window, finish active work. If the session ritual is
installed, save the sessions with `saveSessions --kill`. Then run
`Compact-WslStorage.ps1 -Docker -Apply` from an elevated Windows PowerShell. Keep the script on a local Windows drive so its
process and logs survive WSL shutdown. With `-Docker`, the script trims the
filesystem and Docker data if Docker is running. It requests Docker Desktop
stop asynchronously, shuts down WSL, and waits for Docker to exit before
compaction. This avoids Desktop waiting on a WSL terminal. Omit `-Docker` to
terminate and compact just the selected distro. The script holds the ritual's
snapshot lock during maintenance so autosave cannot bring WSL back up
mid-operation.

The script mounts each detached dynamic VHDX read-only for Hyper-V
`Optimize-VHD -Mode Full` and dismounts it afterward. A successful run restarts
previously running targets and writes before and after sizes, free space, and
a transcript under `%LOCALAPPDATA%\codex-sessions\maintenance`. If you saved
sessions, run `restoreSessions` to reopen them.
[WSL shutdown](https://learn.microsoft.com/en-us/windows/wsl/basic-commands#shutdown),
[Docker Desktop stop](https://docs.docker.com/reference/cli/docker/desktop/stop/),
[Optimize-VHD](https://learn.microsoft.com/en-us/powershell/module/hyper-v/optimize-vhd)

Run `python3 -B -m unittest discover -s utils/tests` from the repository root in WSL.
