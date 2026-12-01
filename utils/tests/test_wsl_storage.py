import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    "wsl_storage", Path(__file__).resolve().parents[1] / "wsl-storage.py"
)
storage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(storage)


class StorageTests(unittest.TestCase):
    def test_move_preview_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "old results"
            target = Path(temp) / "archive"
            source.mkdir()
            (source / "data").write_text("keep", encoding="utf-8")
            storage.organize(source, target, False)
            self.assertTrue(source.is_dir())
            target.mkdir()
            with self.assertRaises(ValueError):
                storage.organize(source, target, True)
            target.rmdir()
            storage.organize(source, target, True)
            self.assertFalse(source.exists())
            self.assertEqual((target / "data").read_text(encoding="utf-8"), "keep")

    def test_purge_exact_trash_entry(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"XDG_DATA_HOME": temp}):
            trash = Path(temp) / "Trash"
            (trash / "files" / "old").mkdir(parents=True)
            (trash / "info").mkdir()
            info = trash / "info" / "old.trashinfo"
            info.touch()
            keep = trash / "files" / "keep"
            keep.touch()
            with self.assertRaises(ValueError):
                storage.purge_trash("../keep", True)
            storage.purge_trash("old", False)
            self.assertTrue(info.exists())
            storage.purge_trash("old", True)
            self.assertFalse(info.exists())
            self.assertFalse((trash / "files" / "old").exists())
            self.assertTrue(keep.exists())

    def test_docker_plan_and_exact_cleanup(self):
        cache_id = "z" * 25
        container_id = "c" * 64
        cache = {"ID": cache_id, "Size": 1024, "LastUsedAt": "2000-01-01T00:00:00.123456789Z",
                 "Shared": False, "InUse": False, "Type": "regular"}
        container = {"Id": container_id, "Names": ["/test"], "State": "exited"}
        current = ([cache, {**cache, "ID": "a" * 25, "Shared": True}],
                   [container, {**container, "Id": "b" * 64, "State": "running"}], [])
        with patch.object(storage, "engine_id", return_value="desktop"), \
                patch.object(storage, "docker_inventory", return_value=current), \
                patch.object(storage, "builder_instances", return_value={}):
            plan = storage.docker_plan(14)
        self.assertEqual([row["id"] for row in plan["cache"]], [cache_id])
        self.assertEqual([row["id"] for row in plan["containers"]], [container_id])
        with patch.object(storage, "engine_id", return_value="another"):
            with self.assertRaisesRegex(ValueError, "another Docker Engine"):
                storage.docker_cleanup(plan, True)
        with patch.object(storage, "engine_id", return_value="desktop"), \
                patch.object(storage, "docker_inventory", return_value=current), \
                patch.object(storage.subprocess, "run") as execute:
            storage.docker_cleanup(plan, False)
            execute.assert_not_called()
        with patch.object(storage, "engine_id", return_value="desktop"), \
                patch.object(storage, "docker_inventory", side_effect=[current, ([], [], [])]), \
                patch.object(storage, "run", return_value="Driver: docker\n"), \
                patch.object(storage.subprocess, "run") as execute:
            storage.docker_cleanup(plan, True)
        prune, remove = [call.args[0] for call in execute.call_args_list]
        self.assertEqual(prune[-6:], ["--filter", f"id~=^({cache_id})$", "--filter",
                                     "inuse=false", "--filter", "shared=false"])
        self.assertEqual(remove[-3:], ["container", "rm", container_id])

    def test_running_container_refuses_cleanup(self):
        container_id = "b" * 64
        plan = {"engine": "desktop", "cutoff": "2000-01-01T00:00:00+00:00", "cache": [],
                "containers": [{"id": container_id}]}
        with patch.object(storage, "engine_id", return_value="desktop"), \
                patch.object(storage, "docker_inventory",
                             return_value=([], [{"Id": container_id, "State": "running"}], [])), \
                patch.object(storage.subprocess, "run") as execute:
            with self.assertRaisesRegex(ValueError, "no longer exited"):
                storage.docker_cleanup(plan, True)
            execute.assert_not_called()


class BuilderCleanupTests(unittest.TestCase):
    def setUp(self):
        self.container_id = "e" * 64
        self.volume_name = "buildx_buildkit_stale0_state"
        self.activity = "2000-01-01T00:00:00Z"
        self.node = {"Name": "stale0", "Endpoint": "unix:///var/run/docker.sock", "Status": "stopped"}
        self.builder = {"Name": "stale", "Driver": "docker-container", "Current": False,
                        "LastActivity": self.activity, "Nodes": [self.node]}
        self.container = {
            "Id": self.container_id, "Names": ["/buildx_buildkit_stale0"], "State": "exited",
            "Mounts": [{"Name": self.volume_name, "Type": "volume", "Destination": "/var/lib/buildkit"}],
        }
        self.volume = {"Name": self.volume_name, "Driver": "local", "CreatedAt": self.activity,
                       "UsageData": {"RefCount": 1, "Size": 1024}}
        self.initial = ([], [self.container], [self.volume])
        with patch.object(storage, "engine_id", return_value="desktop"), \
                patch.object(storage, "docker_inventory", return_value=self.initial), \
                patch.object(storage, "builder_instances", return_value={"stale": self.builder}):
            self.plan = storage.docker_plan(14)

    def test_builder_targets_are_separate_and_cleanup_is_exact(self):
        self.assertEqual(self.plan["containers"], [])
        row, = self.plan["builders"]
        self.assertEqual((row["name"], row["container"], row["volume"]),
                         ("stale", self.container_id, self.volume_name))
        empty = ([], [], [])
        inactive = {"stale": {**self.builder, "Nodes": [{**self.node, "Status": "inactive"}]}}
        unmounted = ([], [], [{**self.volume, "UsageData": {"RefCount": 0}}])
        with patch.object(storage, "engine_id", return_value="desktop"), \
                patch.object(storage, "docker_inventory",
                             side_effect=[self.initial, self.initial, unmounted, empty, empty, empty]), \
                patch.object(storage, "builder_instances", side_effect=[
                    {"stale": self.builder}, {"stale": self.builder}, inactive, inactive, {},
                ]), patch.object(storage.subprocess, "run") as execute:
            storage.docker_cleanup(self.plan, True)
        self.assertEqual([call.args[0][len(storage.DOCKER):] for call in execute.call_args_list], [
            ["container", "rm", self.container_id],
            ["volume", "rm", self.volume_name],
            ["buildx", "rm", "--keep-daemon", "--keep-state", "--", "stale"],
        ])

    def test_shared_volume_and_active_builder_reject_the_plan(self):
        other = {**self.container, "Id": "f" * 64, "Names": ["/other"]}
        for inventory, builder in (
            (([], [self.container, other], [self.volume]), self.builder),
            (self.initial, {**self.builder, "Nodes": [{**self.node, "Status": "running"}]}),
        ):
            with self.subTest(inventory=inventory, builder=builder), \
                    patch.object(storage, "engine_id", return_value="desktop"), \
                    patch.object(storage, "docker_inventory", return_value=inventory), \
                    patch.object(storage, "builder_instances", return_value={"stale": builder}), \
                    patch.object(storage.subprocess, "run") as execute:
                with self.assertRaisesRegex(ValueError, "state changed"):
                    storage.docker_cleanup(self.plan, True)
                execute.assert_not_called()

    def test_retry_after_container_removal_keeps_exact_volume(self):
        inactive = {"stale": {**self.builder, "Nodes": [{**self.node, "Status": "inactive"}]}}
        unmounted = ([], [], [{**self.volume, "UsageData": {"RefCount": 0}}])
        empty = ([], [], [])
        with patch.object(storage, "engine_id", return_value="desktop"), \
                patch.object(storage, "docker_inventory",
                             side_effect=[unmounted, unmounted, empty, empty, empty]), \
                patch.object(storage, "builder_instances", side_effect=[inactive, inactive, inactive, {}]), \
                patch.object(storage.subprocess, "run") as execute:
            storage.docker_cleanup(self.plan, True)
        self.assertEqual([call.args[0][len(storage.DOCKER):] for call in execute.call_args_list], [
            ["volume", "rm", self.volume_name],
            ["buildx", "rm", "--keep-daemon", "--keep-state", "--", "stale"],
        ])
