"""Verify the offline and release paths without making network calls."""
import hashlib
import io
import os
from pathlib import Path
import tarfile
import tempfile
from unittest import TestCase
from unittest.mock import patch

from labs.checkout import cache, exporter


class ExporterTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Path(tmp.name) / exporter.FILENAME
        with tarfile.open(self.archive, "w:gz") as bundle:
            for name in ("blackbox_exporter", "blackbox.yml", "LICENSE", "NOTICE", "ignored"):
                member = tarfile.TarInfo(f"{exporter.ROOT}/{name}")
                member.size = 4
                bundle.addfile(member, io.BytesIO(b"test"))
        env = patch.dict(os.environ, BLACKBOX_ARCHIVE=str(self.archive))
        env.start()
        self.addCleanup(env.stop)

    def test_bad_checksum_stops_before_docker(self):
        with patch.object(exporter.subprocess, "check_output") as docker:
            with self.assertRaisesRegex(SystemExit, "checksum mismatch"):
                exporter.build(exporter.CONTAINER_PIN)
            docker.assert_not_called()

    def test_changed_container_pin_cannot_use_an_old_release(self):
        with self.assertRaisesRegex(SystemExit, "pin changed"):
            exporter.build("sha256:" + "0" * 64)

    def test_offline_build_only_uses_expected_files(self):
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        def docker(cmd, **kwargs):
            self.assertIn("--network=none", cmd)
            self.assertIn("--pull=false", cmd)
            files = {f.name for f in Path(cmd[-1]).iterdir()}
            self.assertEqual(files, {"blackbox_exporter", "blackbox.yml", "NOTICE", "LICENSE"})
            return "sha256:" + "b" * 64
        with patch.object(exporter, "SHA256", digest), patch("builtins.print"), \
                patch.object(exporter.subprocess, "check_output", side_effect=docker), \
                patch.object(exporter.subprocess, "run") as download:
            self.assertEqual(exporter.build(exporter.CONTAINER_PIN), "sha256:" + "b" * 64)
            download.assert_not_called()

    def test_missing_blackbox_never_pulls_from_registry(self):
        with patch.object(cache, "available", return_value=False), patch("builtins.print"), \
                patch.object(cache.subprocess, "run") as command, \
                patch.object(exporter, "build", side_effect=SystemExit("stop")) as build:
            command.return_value.returncode = 1
            with self.assertRaisesRegex(SystemExit, "stop"):
                cache.stage("prom/blackbox-exporter", exporter.CONTAINER_PIN)
            build.assert_called_once_with(exporter.CONTAINER_PIN)
            self.assertEqual(command.call_count, 1)
            self.assertEqual(command.call_args.args[0][:3], ["docker", "image", "inspect"])
