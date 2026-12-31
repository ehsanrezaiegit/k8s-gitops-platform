"""Check the cached mode's image and namespace boundaries without Docker."""
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from labs.checkout import cache, local

MANIFEST = Path("labs/checkout/monitoring.yaml").read_text()
REPO = "docker.io/prom/prometheus"
DIGEST = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64


class CacheTests(TestCase):
    def test_import_must_match_repository_and_content_digest(self):
        line = f"unpacking {REPO}@{DIGEST} ({DIGEST})...done"
        self.assertEqual(cache.imported_ref(line, REPO), f"{REPO}@{DIGEST}")
        for bad in (line.replace(REPO, "other"), line.replace(DIGEST, OTHER, 1),
                    line + "\n" + line.replace(DIGEST, OTHER), ""):
            with self.assertRaises(RuntimeError):
                cache.imported_ref(bad, REPO)

    @patch.object(cache, "available", return_value=True)
    @patch.object(cache.subprocess, "check_output", side_effect=[cache.NODE, "x86_64"])
    def test_both_pins_preserved_when_already_cached(self, command, available):
        with patch("builtins.print"):
            rendered = cache.prepare(MANIFEST)
        self.assertEqual(rendered.count("imagePullPolicy: Never"), 2)
        for _, name, digest in cache.PIN.findall(MANIFEST):
            self.assertIn(f"image: docker.io/{name}@{digest}", rendered)
        self.assertEqual(command.call_count, 2)

    @patch.object(cache.subprocess, "check_output", side_effect=[cache.NODE, "x86_64"])
    @patch.object(cache, "stage")
    def test_unpinned_input_refused_before_import(self, stage, command):
        with self.assertRaises(RuntimeError):
            cache.prepare(MANIFEST.replace("@sha256:", "@unknown:", 1))
        stage.assert_not_called()

    @patch.object(cache.subprocess, "check_output", return_value="another-node")
    def test_wrong_cluster_shape_refused(self, command):
        with self.assertRaises(RuntimeError):
            cache.prepare(MANIFEST)

    def test_failed_import_precedes_namespace_creation(self):
        with patch.object(local, "preflight"), patch.object(local, "render"), \
                patch.object(cache, "prepare", side_effect=RuntimeError("failed")), \
                patch.object(local, "kube") as kube, patch("builtins.print"):
            with self.assertRaisesRegex(RuntimeError, "failed"):
                local.run(cached=True)
            kube.assert_not_called()
