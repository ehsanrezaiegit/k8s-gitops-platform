"""Check isolation and cleanup without connecting to a real cluster."""
import json
import os
import subprocess
from unittest import TestCase
from unittest.mock import patch

from labs.checkout import local, verify


class LocalTests(TestCase):
    def setUp(self):
        env = patch.dict(os.environ, KUBECONFIG="temporary", DRILL_CONTEXT=local.CONTEXT,
                         DRILL_NAMESPACE="checkout-drill-0123456789")
        env.start()
        self.addCleanup(env.stop)

    def test_existing_cluster_never_targets_live_namespaces(self):
        with patch.object(subprocess, "check_output") as call:
            for name in ("workloads", "workloads-staging", "checkout-drill", "default", ""):
                os.environ["DRILL_NAMESPACE"] = name
                with self.assertRaises(RuntimeError):
                    verify.kubectl("get", "pods")
            call.assert_not_called()

    def test_both_proxy_requests_use_the_temporary_namespace(self):
        ns = verify.namespace()
        values = [{"status": {"stableRS": "r", "currentPodHash": "r", "availableReplicas": 2,
                              "phase": "Healthy"}},
                  {"spec": {"selector": {"rollouts-pod-template-hash": "r"}}},
                  {"data": {"result": [{"value": [1, "200"]}]}}]
        with patch.object(subprocess, "check_output",
                          side_effect=[json.dumps(v) for v in values] + ["checkout"]) as call:
            self.assertEqual(verify.stable(), "r")
            for c in call.call_args_list[-2:]:
                self.assertIn(f"/namespaces/{ns}/services/", c.args[0][-1])

    @patch("builtins.print")
    @patch.object(local, "cleanup")
    @patch.object(local, "render", return_value="manifests")
    @patch.object(local, "preflight")
    @patch.object(local, "kube")
    def test_creation_conflict_never_enters_cleanup(self, kube, preflight, render, cleanup, output):
        kube.side_effect = subprocess.CalledProcessError(1, ["kubectl"])
        with self.assertRaises(subprocess.CalledProcessError):
            local.run()
        cleanup.assert_not_called()

    def test_delete_uses_server_side_uid_precondition(self):
        ns = verify.namespace()
        with patch.object(local, "kube") as kube, patch("builtins.print"):
            local.cleanup(ns, "owned-uid")
            first = kube.call_args_list[0]
            self.assertEqual(first.args[1], f"--raw=/api/v1/namespaces/{ns}")
            self.assertEqual(json.loads(first.kwargs["data"])["preconditions"], {"uid": "owned-uid"})
            for name, uid in (("workloads", "x"), (ns, "")):
                with self.assertRaises(RuntimeError):
                    local.cleanup(name, uid)

    def test_cleanup_after_failed_workload_creation(self):
        with patch.object(local, "preflight"), patch.object(local, "render"), \
                patch.object(local, "cleanup") as cleanup, patch("builtins.print"), \
                patch.object(local, "kube", side_effect=["uid", RuntimeError("failed"), "", ""]):
            with self.assertRaisesRegex(RuntimeError, "failed"):
                local.run()
            cleanup.assert_called_once_with(verify.namespace(), "uid")
