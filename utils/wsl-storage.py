#!/usr/bin/env python3
"""Inventory WSL storage and maintain explicitly selected local files and Docker objects."""

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess


DOCKER_SOCKET = "/var/run/docker.sock"
DOCKER = ("env", "-u", "DOCKER_CONTEXT", "-u", "DOCKER_HOST",
          "docker", "--host", f"unix://{DOCKER_SOCKET}")
CACHE_ID = re.compile(r"[a-z0-9]{20,64}")
CONTAINER_ID = re.compile(r"[0-9a-f]{64}")
BUILDX_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*")
BUILDKIT_PREFIX = "buildx_buildkit_"
LOCAL_ENDPOINTS = {"default", f"unix://{DOCKER_SOCKET}"}


def run(*command):
    return subprocess.check_output(command, text=True)


def engine_get(endpoint):
    return json.loads(run(
        "curl", "-q", "--noproxy", "*", "--silent", "--show-error", "--fail", "--max-time", "60",
        "--unix-socket", DOCKER_SOCKET, f"http://localhost/{endpoint}",
    ))


def report(paths):
    print(run("df", "-B1", "--", *paths), end="", flush=True)
    for path in paths:
        subprocess.run(["du", "-x", "-B1", "--max-depth=1", "--", path], check=True)


def reject_mounts(path):
    mounts = json.loads(run("findmnt", "--json", "--list", "--output", "TARGET"))
    for entry in mounts["filesystems"]:
        mount = Path(entry["target"])
        if mount == path or path in mount.parents:
            raise ValueError(f"Mount point at or below {path}: {mount}")


def organize(source, destination, apply):
    source = Path(source).absolute()
    if source.resolve(strict=True) != source or source in {
        *Path.home().resolve().parents, Path.home().resolve(), *Path.cwd().parents, Path.cwd(),
    }:
        raise ValueError(f"Choose a concrete file or directory outside the current working path: {source}")
    reject_mounts(source)
    if destination is None:
        print(f"{'Trash' if apply else 'Would trash'} {source}")
        if apply:
            subprocess.run(["gio", "trash", "--", source], check=True)
        return
    destination = Path(destination).absolute()
    if (destination.parent.resolve(strict=True) != destination.parent
            or destination.exists() or destination.is_symlink()
            or source in destination.parents
            or source.stat().st_dev != destination.parent.stat().st_dev):
        raise ValueError(f"Choose an unused destination on the same filesystem: {destination}")
    print(f"{'Move' if apply else 'Would move'} {source} -> {destination}")
    if apply:
        subprocess.run(["mv", "-nT", "--", source, destination], check=True)
        if source.exists():
            raise ValueError(f"Move did not complete: {source}")


def purge_trash(name, apply):
    if Path(name).name != name or name in {"", ".", ".."}:
        raise ValueError("Specify the exact name of one entry inside XDG Trash/files.")
    trash = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "Trash"
    item = trash / "files" / name
    info = trash / "info" / f"{name}.trashinfo"
    if not trash.is_absolute() or any(
        directory.resolve(strict=True) != directory for directory in (item.parent, info.parent)
    ):
        raise ValueError("Trash directories must be real local directories.")
    if not info.is_file() or info.is_symlink() or not (item.exists() or item.is_symlink()):
        raise ValueError(f"Trash entry or matching .trashinfo is missing: {name}")
    reject_mounts(item)
    print(f"{'Purge' if apply else 'Would purge'} {item}")
    if apply:
        if item.is_dir() and not item.is_symlink():
            shutil.rmtree(item)
        else:
            item.unlink()
        info.unlink()


def engine_id():
    identity = engine_get("info").get("ID")
    if not isinstance(identity, str) or not identity:
        raise ValueError("Local Docker Engine ID is unavailable.")
    return identity


def docker_inventory():
    disk = engine_get("system/df")
    return disk.get("BuildCache") or [], disk.get("Containers") or [], disk.get("Volumes") or []


def eligible_cache(row):
    return (row.get("InUse") is False and row.get("Shared") is False
            and row.get("Type") not in {"internal", "frontend"})


def older_than(timestamp, cutoff):
    if not timestamp or timestamp.startswith("0001-"):
        return False
    # Docker timestamps can have nanoseconds and Python 3.10 expects six digits.
    stamp = re.sub(r"(\.\d{6})\d+", r"\1", timestamp.replace("Z", "+00:00"))
    return datetime.fromisoformat(stamp) <= cutoff


def old_cache(row, cutoff):
    return eligible_cache(row) and older_than(row.get("LastUsedAt"), cutoff)


def builder_instances():
    rows = run(*DOCKER, "buildx", "ls", "--format", "{{json .}}")
    return {row["Name"]: row for row in map(json.loads, rows.splitlines())}


def is_builder_container(container):
    return any(name.startswith("/" + BUILDKIT_PREFIX) for name in container.get("Names") or [])


def builder_state(builder, instances, containers, volumes, cutoff):
    name = builder["Name"]
    nodes = builder.get("Nodes", [])
    activity = builder.get("LastActivity")
    # shortcut: only single-node builders on the integrated local Engine are supported.
    if (builder.get("Driver") != "docker-container" or builder.get("Current") is not False
            or builder.get("Err") or builder.get("Dynamic") or len(nodes) != 1
            or not BUILDX_NAME.fullmatch(name) or not older_than(activity, cutoff)):
        return None
    node = nodes[0]
    if (node.get("Endpoint") not in LOCAL_ENDPOINTS
            or node.get("Status") not in {"stopped", "inactive"}
            or not BUILDX_NAME.fullmatch(node["Name"])):
        return None
    if any(other["Name"] != name and other.get("Driver") == "docker-container"
           and candidate.get("Name") == node["Name"] and candidate.get("Endpoint") in LOCAL_ENDPOINTS
           for other in instances.values() for candidate in other.get("Nodes") or []):
        return None
    container_name = BUILDKIT_PREFIX + node["Name"]
    volume_name = container_name + "_state"
    container = next((row for row in containers if "/" + container_name in row["Names"]), None)
    volume = next((row for row in volumes if row["Name"] == volume_name), None)
    container_id = container["Id"] if container else None
    owners = {
        row["Id"] for row in containers
        if any(mount.get("Name") == volume_name for mount in row.get("Mounts") or [])
    }
    expected_owners = {container_id} if container_id else set()
    if owners != expected_owners:
        return None
    if container and (node["Status"] != "stopped" or container["State"] != "exited" or not volume
                      or not any(mount.get("Type") == "volume" and mount.get("Name") == volume_name
                                 and mount.get("Destination") == "/var/lib/buildkit"
                                 for mount in container.get("Mounts") or [])):
        return None
    if not container and node["Status"] != "inactive":
        return None
    usage = (volume.get("UsageData") or {}) if volume else {}
    if volume and (volume.get("Driver") != "local" or volume.get("Options")
                   or not volume.get("CreatedAt") or usage.get("RefCount") != len(expected_owners)):
        return None
    return {
        "name": name, "node": node["Name"], "endpoint": node["Endpoint"], "last_activity": activity,
        "container": container_id, "volume": volume_name,
        "volume_created_at": volume["CreatedAt"] if volume else None,
        "volume_bytes": usage.get("Size"),
    }


def docker_plan(days):
    if days < 1:
        raise ValueError("--days must be positive.")
    identity = engine_id()
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    cache, containers, volumes = docker_inventory()
    instances = builder_instances()
    builders = (builder_state(row, instances, containers, volumes, cutoff) for row in instances.values())
    return {
        "engine": identity,
        "cutoff": cutoff.isoformat(),
        "cache": [
            {"id": row["ID"], "last_used": row["LastUsedAt"], "bytes": row["Size"]}
            for row in cache if old_cache(row, cutoff)
        ],
        "containers": [
            {"id": row["Id"], "names": row["Names"], "writable_bytes": row.get("SizeRw")}
            for row in containers if row.get("State") == "exited" and not is_builder_container(row)
        ],
        "builders": [row for row in builders if row and row["container"] and row["volume_created_at"]],
    }


def selected_ids(records, pattern):
    ids = [row["id"] for row in records]
    if any(not isinstance(value, str) or not pattern.fullmatch(value) for value in ids):
        raise ValueError("The plan must contain complete Docker IDs.")
    if len(ids) != len(set(ids)):
        raise ValueError("The plan contains duplicate Docker IDs.")
    return ids


def prune_selector(ids):
    return "id~=^(" + "|".join(ids) + ")$"


def planned_builder_state(target, instances, containers, volumes, cutoff):
    name, node, volume = (target[key] for key in ("name", "node", "volume"))
    if (not BUILDX_NAME.fullmatch(name) or not BUILDX_NAME.fullmatch(node)
            or volume != BUILDKIT_PREFIX + node + "_state"
            or not CONTAINER_ID.fullmatch(target["container"]) or not target["volume_created_at"]):
        raise ValueError(f"Invalid builder target: {name}")
    instance = instances.get(name)
    if instance is None:
        if (any(row["Name"] == volume for row in volumes)
                or any(row["Id"] == target["container"] for row in containers)):
            raise ValueError(f"Builder {name} is gone but its resources remain. Review them separately.")
        return None
    current = builder_state(instance, instances, containers, volumes, cutoff)
    if (current is None
            or any(current[key] != target[key] for key in ("node", "endpoint", "last_activity", "volume"))
            or current["container"] not in {None, target["container"]}
            or current["volume_created_at"] not in {None, target["volume_created_at"]}
            or (current["container"] is None
                and any(row["Id"] == target["container"] for row in containers))):
        raise ValueError(f"Builder {name} or its state changed, is active, or shares its volume. Refresh the plan.")
    return current


def remove_builder(target, engine, cutoff):
    def refresh():
        if engine_id() != engine:
            raise ValueError("Plan belongs to another Docker Engine.")
        _, containers, volumes = docker_inventory()
        return planned_builder_state(target, builder_instances(), containers, volumes, cutoff)

    current = refresh()
    if current and current["container"]:
        subprocess.run([*DOCKER, "container", "rm", current["container"]], check=True)
        current = refresh()
    if current and current["volume_created_at"]:
        subprocess.run([*DOCKER, "volume", "rm", current["volume"]], check=True)
        current = refresh()
    if current:
        if current["container"] or current["volume_created_at"]:
            raise ValueError(f"Builder {current['name']} has new or remaining resources.")
        # Buildx otherwise stops and force-removes its daemon by name.
        subprocess.run([*DOCKER, "buildx", "rm", "--keep-daemon", "--keep-state", "--", current["name"]],
                       check=True)
        if refresh() is not None:
            raise ValueError(f"Builder {current['name']} remains registered.")


def docker_cleanup(plan, apply):
    cache_ids = selected_ids(plan["cache"], CACHE_ID)
    container_ids = selected_ids(plan["containers"], CONTAINER_ID)
    builders = plan.get("builders", [])
    names = [target["name"] for target in builders]
    if len(names) != len(set(names)):
        raise ValueError("The plan contains duplicate builder names.")
    if plan["engine"] != engine_id():
        raise ValueError("Plan belongs to another Docker Engine.")
    cutoff = datetime.fromisoformat(plan["cutoff"])
    if cutoff.tzinfo is None or cutoff >= datetime.now(timezone.utc):
        raise ValueError("Plan must have a past cutoff with a time zone.")
    cache, containers, volumes = docker_inventory()
    cache_by_id = {row["ID"]: row for row in cache}
    containers_by_id = {row["Id"]: row for row in containers}
    current_cache = [value for value in cache_ids if value in cache_by_id]
    current_containers = [value for value in container_ids if value in containers_by_id]
    if any(not old_cache(cache_by_id[value], cutoff) for value in current_cache):
        raise ValueError("A planned cache record was used, became shared, or is too recent. Refresh the plan.")
    if any(containers_by_id[value]["State"] != "exited" for value in current_containers):
        raise ValueError("A planned container is no longer exited. Refresh the plan.")
    if any(is_builder_container(containers_by_id[value]) for value in current_containers):
        raise ValueError("Select Buildx containers through the builders section.")
    instances = builder_instances() if builders else {}
    current_builders = [
        target for target in builders
        if planned_builder_state(target, instances, containers, volumes, cutoff) is not None
    ]
    print(json.dumps({"apply": apply, "cache_ids": current_cache,
                      "container_ids": current_containers, "builders": current_builders}, indent=2), flush=True)
    if not apply:
        return
    if current_cache:
        builder = run(*DOCKER, "buildx", "inspect", "default")
        if not re.search(r"^Driver:\s+docker\s*$", builder, re.MULTILINE):
            raise ValueError("Cache cleanup requires the integrated Docker builder.")
        subprocess.run([
            *DOCKER, "buildx", "prune", "--builder", "default", "--force",
            "--filter", prune_selector(current_cache), "--filter", "inuse=false",
            "--filter", "shared=false",
        ], check=True)
    if current_containers:
        subprocess.run([*DOCKER, "container", "rm", *current_containers], check=True)
    for target in current_builders:
        remove_builder(target, plan["engine"], cutoff)
    remaining_cache, remaining_containers, _ = docker_inventory()
    if (set(cache_ids) & {row["ID"] for row in remaining_cache}
            or set(container_ids) & {row["Id"] for row in remaining_containers}):
        raise ValueError("Some selected targets remain. Review a fresh inventory.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    inventory = commands.add_parser("report", help="show guest filesystem and directory sizes in bytes")
    inventory.add_argument("paths", nargs="*", default=["."])
    move = commands.add_parser("organize", help="move one path or send it to Trash")
    move.add_argument("source")
    move.add_argument("destination", nargs="?")
    purge = commands.add_parser("purge-trash", help="permanently remove one named Trash entry")
    purge.add_argument("name")
    plan = commands.add_parser("docker-plan", help="list Docker cleanup candidates as JSON")
    plan.add_argument("--days", type=int, default=14)
    cleanup = commands.add_parser("docker-cleanup", help="revalidate and optionally apply an exact Docker plan")
    cleanup.add_argument("plan", type=Path)
    for mutation in (move, purge, cleanup):
        mutation.add_argument("--apply", action="store_true", help="execute after previewing the command")
    args = parser.parse_args()

    try:
        if args.command == "report":
            report(args.paths)
        elif args.command == "organize":
            organize(args.source, args.destination, args.apply)
        elif args.command == "purge-trash":
            purge_trash(args.name, args.apply)
        elif args.command == "docker-plan":
            print(json.dumps(docker_plan(args.days), indent=2))
        elif args.command == "docker-cleanup":
            docker_cleanup(json.loads(args.plan.read_text(encoding="utf-8")), args.apply)
    except (OSError, KeyError, TypeError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
