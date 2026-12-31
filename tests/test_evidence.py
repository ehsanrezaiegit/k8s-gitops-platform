"""Offline checks for false positives in the drill's proof of abort and promotion."""
from unittest import TestCase
from unittest.mock import patch

from labs.checkout import verify


def run(phase, values):
    return {"status": {"phase": phase, "metricResults": [{
        "name": "checkout-success",
        "measurements": [{"phase": phase, "value": v} for v in values],
    }]}}


class EvidenceTests(TestCase):
    def test_abort_requires_a_measured_failure(self):
        self.assertTrue(verify.check_evidence(run("Failed", ["[0]"]), "Failed", [[0]]))

    def test_no_data_cannot_pass_as_a_regression(self):
        for value in ("[-1]", "[]", "[0,1]"):
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                verify.check_evidence(run("Failed", [value]), "Failed", [[0]])

    def test_provider_error_is_not_an_abort_proof(self):
        with self.assertRaises(RuntimeError):
            verify.check_evidence(run("Error", []), "Failed", [[0]])

    def test_three_successes_are_required(self):
        for count in (1, 2):
            with self.subTest(count=count), self.assertRaises(RuntimeError):
                verify.check_evidence(run("Successful", ["[1]"] * count), "Successful", [[1]] * 3)
        self.assertTrue(verify.check_evidence(run("Successful", ["[1]"] * 3), "Successful", [[1]] * 3))

    def test_running_is_not_a_decision(self):
        self.assertFalse(verify.check_evidence(run("Running", []), "Successful", [[1]] * 3))

    def test_revision_isolation(self):
        old = {"spec": {"args": [{"name": "revision", "value": "old"}]}}
        with patch.object(verify, "get", return_value={"items": [old]}):
            self.assertIsNone(verify.analysis_for("new"))
            self.assertEqual(verify.analysis_for("old"), old)

    def test_abort_must_preserve_the_service_selector(self):
        rollout = {"status": {"stableRS": "old", "abort": True, "availableReplicas": 2}}
        service = {"spec": {"selector": {"rollouts-pod-template-hash": "bad"}}}
        with patch.object(verify, "get", side_effect=[rollout, service]):
            self.assertIsNone(verify.stable("old"))

    def test_another_cluster_is_never_used(self):
        with patch.dict(verify.os.environ, {"DRILL_CONTEXT": "kind-gitops-lab"}), \
                patch.object(verify.subprocess, "check_output") as invoke:
            with self.assertRaises(RuntimeError):
                verify.kubectl("get", "pods")
            invoke.assert_not_called()

    def test_abort_must_keep_checkout_reachable(self):
        rollout = {"status": {"stableRS": "old", "abort": True, "availableReplicas": 2}}
        service = {"spec": {"selector": {"rollouts-pod-template-hash": "old"}}}
        for payload, expected in (("checkout", "old"), ("unavailable", None)):
            with self.subTest(payload=payload), \
                    patch.object(verify, "get", side_effect=[rollout, service]), \
                    patch.object(verify, "probe_code", return_value=True), \
                    patch.object(verify, "kubectl", return_value=payload):
                self.assertEqual(verify.stable("old"), expected)
