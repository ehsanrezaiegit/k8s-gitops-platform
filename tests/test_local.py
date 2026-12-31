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
    @patch.object(verify.time, "sleep")
    def test_baseline_proxy_timeout_rechecks_selector(self, sleep, output):
        rollout = json.dumps({"status": {"stableRS": "r", "currentPodHash": "r",
                                         "availableReplicas": 2, "phase": "Healthy"}})
        service = json.dumps({"spec": {"selector": {"rollouts-pod-template-hash": "r"}}})
        timeout = subprocess.CalledProcessError(
            1, ["kubectl"], stderr="Unable to connect to the server: context deadline exceeded")
        observed = json.dumps({"data": {"result": [{"value": [1, "200"]}]}})
        responses = [rollout, service, timeout, rollout, service, observed, "checkout"]
        with patch.object(subprocess, "check_output", side_effect=responses) as call:
            self.assertEqual(verify.wait("baseline", verify.stable), "r")
            self.assertEqual(call.call_args_list[:3], call.call_args_list[3:6])
            self.assertIn("prometheus:http/proxy", call.call_args_list[2].args[0][-1])
        sleep.assert_called_once_with(2)

    @patch("builtins.print")
    @patch.object(verify.time, "sleep")
    def test_persistent_timeouts_never_count_as_an_http_result(self, sleep, output):
        with patch.object(subprocess, "check_output",
                          side_effect=subprocess.TimeoutExpired(["kubectl"], 20)) as call:
            with self.assertRaises(verify.TransientReadError):
                verify.wait("regression", lambda: verify.probe_code("r", 503))
            self.assertEqual(call.call_count, 3)
            self.assertEqual([c.args[0] for c in sleep.call_args_list], [2, 4])

    @patch("builtins.print")
    @patch.object(verify.time, "sleep")
    def test_no_retry_after_polling_deadline(self, sleep, output):
        with patch.object(verify.time, "monotonic", side_effect=[0, 0, 149]), \
                patch.object(subprocess, "check_output",
                             side_effect=subprocess.TimeoutExpired(["kubectl"], 20)):
            with self.assertRaises(verify.TransientReadError):
                verify.wait("baseline", verify.stable)
        sleep.assert_not_called()

    @patch("builtins.print")
    @patch.object(verify.time, "sleep")
    def test_permanent_read_errors_and_failed_patches_stop_immediately(self, sleep, output):
        for verb, detail in [("get", "Error from server (Forbidden)"),
                             ("patch", "context deadline exceeded")]:
            error = subprocess.CalledProcessError(1, ["kubectl"], stderr=detail)
            with self.subTest(verb=verb), patch.object(subprocess, "check_output",
                                                       side_effect=error) as call:
                with self.assertRaises(subprocess.CalledProcessError):
                    verify.wait("check", lambda: verify.kubectl(verb, "rollout/demo-api"))
                call.assert_called_once()
        sleep.assert_not_called()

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
