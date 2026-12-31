"""Bootstrap tests never contact a cluster or sleep."""
from subprocess import CompletedProcess
from unittest import TestCase
from unittest.mock import patch

from labs.checkout import bootstrap


def result(message=""):
    return CompletedProcess([], int(bool(message)), stderr=message)


class BootstrapTests(TestCase):
    def setUp(self):
        silent = patch("builtins.print")
        silent.start()
        self.addCleanup(silent.stop)

    def test_paced_documents_preserve_indented_examples(self):
        crd = "kind: CustomResourceDefinition\nschema: |\n  ---\n  sample\n"
        crds, rest = bootstrap.split_bundle(("---\n" + crd) * 4 + "---\nkind: Deployment\n")
        self.assertEqual([doc.strip() for doc in crds], [crd.strip()] * 4)
        self.assertEqual(rest.strip(), "kind: Deployment")
        with self.assertRaises(SystemExit):
            bootstrap.split_bundle(crd)

    @patch.object(bootstrap.time, "sleep")
    @patch.object(bootstrap.subprocess, "run")
    def test_unready_resets_the_success_streak(self, run, sleep):
        run.side_effect = [result(), result("EOF"), result(), result(), result()]
        bootstrap.api_ready(["kubectl"])
        self.assertEqual(run.call_count, 5)
        self.assertEqual(sleep.call_count, 4)

    @patch.object(bootstrap.time, "sleep")
    @patch.object(bootstrap.time, "monotonic", side_effect=[0, 0, 121])
    @patch.object(bootstrap.subprocess, "run", return_value=result("EOF"))
    def test_readiness_timeout_stops_bootstrap(self, run, clock, sleep):
        with self.assertRaisesRegex(SystemExit, "readiness"):
            bootstrap.api_ready(["kubectl"])
        self.assertEqual(run.call_count, 1)

    @patch.object(bootstrap.time, "sleep")
    @patch.object(bootstrap.subprocess, "run")
    def test_retry_after_etcd_timeout_preserves_the_write(self, run, sleep):
        run.side_effect = [result("etcdserver: request timed out\n")] + [result()] * 4
        bootstrap.apply(["kubectl"], "kind: Test")
        self.assertEqual(run.call_count, 5)
        self.assertEqual(run.call_args_list[0], run.call_args_list[-1])
        self.assertIn("--server-side", run.call_args.args[0])

    @patch.object(bootstrap.time, "sleep")
    @patch.object(bootstrap, "api_ready")
    @patch.object(bootstrap.subprocess, "run")
    def test_retries_are_bounded_and_permanent_errors_stop(self, run, ready, sleep):
        for error, attempts in [("TLS handshake timeout\n", 3), ("Forbidden\n", 1)]:
            run.reset_mock()
            run.return_value = result(error)
            with self.assertRaises(SystemExit):
                bootstrap.apply(["kubectl"], "kind: Test")
            self.assertEqual(run.call_count, attempts)
