import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import apple_sdk_evidence as evidence

SIMULATOR_UUID = "00000000-0000-0000-0000-000000000001"


def valid_identity():
    return {
        "H": "a" * 40,
        "E": "b" * 40,
        "W": "d" * 40,
        "S": "ba67e3c7f3e2cdfadabcfe1de0689156ce3bd7f3",
        "base_sha": "c" * 40,
        "workflow_ref": "NickolayMamonov/MeetingsMP/.github/workflows/apple-sdk-exact-head.yml@refs/pull/52/merge",
        "workflow_path": ".github/workflows/apple-sdk-exact-head.yml",
        "repository": "NickolayMamonov/MeetingsMP",
        "event": "pull_request",
        "head_repository": "NickolayMamonov/MeetingsMP",
        "head_ref": "MEE6-52",
        "base_ref": "develop",
        "run_id": "123",
        "run_attempt": "1",
        "run_url": "https://github.com/NickolayMamonov/MeetingsMP/actions/runs/123/attempts/1",
    }


def expected_xml(cases=None):
    cases = cases or [
        (classname, name, "")
        for classname, names in evidence.EXPECTED_CASES.items()
        for name in names
    ]
    body = "".join(
        f'<testcase classname="{classname}" name="{name}">{body}</testcase>'
        for classname, name, body in cases
    )
    skipped = sum("<skipped" in body for _, _, body in cases)
    failures = sum("<failure" in body for _, _, body in cases)
    errors = sum("<error" in body for _, _, body in cases)
    return (
        f'<testsuite tests="{len(cases)}" failures="{failures}" errors="{errors}" '
        f'skipped="{skipped}">{body}</testsuite>'
    )


def report_tree(xml=None, count=1):
    temporary = tempfile.TemporaryDirectory()
    root = Path(temporary.name)
    xml_dir = root / "xml"
    xml_dir.mkdir()
    if xml is not None:
        for index in range(count):
            (xml_dir / f"TEST-suite-{index}.xml").write_text(xml, encoding="utf-8")
    return temporary, root


def make_complete_payload(root, xml=None, task_log=None, exit_code=0):
    (root / "logs").mkdir(exist_ok=True)
    (root / "xml").mkdir(exist_ok=True)
    (root / "identity.json").write_text(json.dumps(valid_identity()), encoding="utf-8")
    environment = {
        "architecture": "arm64",
        "macos": "15.7.1",
        "runner_image": "20261201.1",
        "java": 'openjdk version "21.0.5" 2024-10-15',
        "python": "Python 3.14.2",
        "xcode": "Xcode 26.0.1 Build version 17A400",
        "sdks": "iOS 26.0;iOS Simulator 26.0;",
        "simulator": {
            "name": "iPhone 16",
            "udid": SIMULATOR_UUID,
            "runtime_identifier": "com.apple.CoreSimulator.SimRuntime.iOS-26-0",
            "runtime_version": "26.0",
            "runtime_buildversion": "23A",
            "state_before_boot": "Shutdown",
        },
    }
    (root / "environment.json").write_text(json.dumps(environment), encoding="utf-8")
    if task_log is None:
        task_log = "\n".join(f"> Task {task}" for task in evidence.EXPECTED_TASKS)
    runtime_id = "com.apple.CoreSimulator.SimRuntime.iOS-26-0"
    runtimes = {
        "runtimes": [
            {
                "identifier": runtime_id,
                "version": "26.0",
                "buildversion": "23A",
                "isAvailable": True,
            }
        ]
    }
    devices = {
        "devices": {
            runtime_id: [
                {
                    "name": "iPhone 16",
                    "udid": SIMULATOR_UUID,
                    "isAvailable": True,
                    "state": "Shutdown",
                }
            ]
        }
    }
    blobs = (
        ".github/workflows/apple-sdk-exact-head.yml",
        ".github/scripts/apple_sdk_evidence.py",
        ".github/scripts/test_apple_sdk_evidence.py",
    )
    log_data = {
        "reviewed-blobs.log": "\n".join(f"{path} W={'a' * 40} H={'a' * 40}" for path in blobs),
        "source-commit.log": valid_identity()["S"],
        "uname.log": "arm64",
        "sw_vers.log": "ProductName:\tmacOS\nProductVersion:\t15.7.1\nBuildVersion:\t24G90\n",
        "java.log": "java.specification.version = 21\nos.arch = aarch64\nTemurin OpenJDK Runtime Environment\n",
        "xcode.log": "Xcode 26.0.1\nBuild version 17A400\n",
        "sdks.log": "iOS 26.0\niOS Simulator 26.0\n",
        "simctl-runtimes.log": json.dumps(runtimes),
        "simctl-devices.log": json.dumps(devices),
        "simulator-bootstatus.log": "Simulator booted\n",
        "simulator-uname.log": "arm64",
        "gradle-version.log": "Gradle 8.14.3\n",
        "gradle-tasks.log": "Task inventory captured\n",
        "gradle-apple.log": task_log,
    }
    for task in evidence.EXPECTED_TASKS:
        task_name = task.rsplit(":", 1)[1]
        task_help = f"Detailed task information for {task}\nPath\n     {task}\n"
        if task == ":meetings-sdk:iosSimulatorArm64Test":
            task_help += "\nOptions\n     --device <device>\n"
        log_data[f"gradle-help-{task_name}.log"] = task_help
    for name, content in log_data.items():
        (root / "logs" / name).write_text(content, encoding="utf-8")
    if xml is not None:
        (root / "xml" / "TEST-suite.xml").write_text(xml, encoding="utf-8")
    cases = evidence._parse_xml(root)
    (root / "cases.json").write_text(json.dumps(cases, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    outcomes = {
        "exit_code": exit_code,
        "tasks": evidence._task_outcomes(task_log),
        "all_required_tasks_executed": evidence._task_outcomes(task_log)
        == {task: "EXECUTED" for task in evidence.EXPECTED_TASKS},
        "command": evidence._gradle_command(SIMULATOR_UUID),
        "started_at": "2026-12-10T00:00:00Z",
        "completed_at": "2026-12-10T00:01:00Z",
    }
    (root / "outcomes.json").write_text(json.dumps(outcomes), encoding="utf-8")
    inventory = evidence._inventory(root)
    (root / "SHA256SUMS").write_text(
        "".join(f"{digest}  {name}\n" for name, digest in sorted(inventory.items())),
        encoding="utf-8",
    )


class SimulatorAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.runtimes = {
            "runtimes": [
                {
                    "identifier": "com.apple.CoreSimulator.SimRuntime.iOS-26-0",
                    "version": "26.0",
                    "buildversion": "23A",
                    "isAvailable": True,
                }
            ]
        }
        self.devices = {
            "devices": {
                "com.apple.CoreSimulator.SimRuntime.iOS-26-0": [
                    {"name": "iPhone 16", "udid": SIMULATOR_UUID, "isAvailable": True, "state": "Shutdown"}
                ]
            }
        }

    def test_selects_unique_approved_device_and_runtime(self):
        selected = evidence._device_from_simctl(self.runtimes, self.devices)
        self.assertEqual(selected["udid"], SIMULATOR_UUID)
        self.assertEqual(selected["runtime_version"], "26.0")

    def test_rejects_missing_wrong_unavailable_or_ambiguous_runtime(self):
        for runtimes, devices in (
            ({"runtimes": []}, self.devices),
            ({**self.runtimes, "runtimes": [{**self.runtimes["runtimes"][0], "version": "26.1"}]}, self.devices),
            ({**self.runtimes, "runtimes": [{**self.runtimes["runtimes"][0], "isAvailable": False}]}, self.devices),
            ({**self.runtimes, "runtimes": self.runtimes["runtimes"] * 2}, self.devices),
            (self.runtimes, {"devices": {}}),
        ):
            with self.subTest(runtimes=runtimes, devices=devices), self.assertRaises(evidence.EvidenceError):
                evidence._device_from_simctl(runtimes, devices)

    def test_rejects_missing_wrong_unavailable_or_ambiguous_device(self):
        runtime_id = "com.apple.CoreSimulator.SimRuntime.iOS-26-0"
        variants = [
            [],
            [{"name": "iPhone 16 Pro", "udid": SIMULATOR_UUID, "isAvailable": True}],
            [{"name": "iPhone 16", "udid": SIMULATOR_UUID, "isAvailable": False}],
            self.devices["devices"][runtime_id] * 2,
        ]
        for items in variants:
            with self.subTest(items=items), self.assertRaises(evidence.EvidenceError):
                evidence._device_from_simctl(self.runtimes, {"devices": {runtime_id: items}})


class IdentityAndTaskTests(unittest.TestCase):
    def test_identity_accepts_approved_fixture_and_rejects_wrong_identity(self):
        self.assertEqual(evidence._required_identity(valid_identity())["S"], valid_identity()["S"])
        for key, value in (
            ("S", "e" * 40),
            ("W", "not-a-sha"),
            ("head_repository", "fork/user"),
            ("head_ref", "other"),
            ("base_ref", "main"),
            ("event", "push"),
            ("repository", "fork/user"),
        ):
            identity = valid_identity()
            identity[key] = value
            with self.subTest(key=key), self.assertRaises(evidence.EvidenceError):
                evidence._required_identity(identity)

    def test_task_outcomes_require_each_expected_task_exactly_once_and_executed(self):
        good = "\n".join(f"> Task {task}" for task in evidence.EXPECTED_TASKS)
        self.assertEqual(evidence._task_outcomes(good), {task: "EXECUTED" for task in evidence.EXPECTED_TASKS})
        for line in (
            "> Task :meetings-sdk:iosSimulatorArm64Test FAILED",
            "> Task :meetings-sdk:iosSimulatorArm64Test SKIPPED",
            "> Task :meetings-sdk:iosSimulatorArm64Test NO-SOURCE",
            "> Task :meetings-sdk:iosSimulatorArm64Test UP-TO-DATE",
            "> Task :meetings-sdk:iosSimulatorArm64Test FROM-CACHE",
            "> Task :meetings-sdk:iosSimulatorArm64Test UNKNOWN-OUTCOME",
        ):
            altered = good.replace("> Task :meetings-sdk:iosSimulatorArm64Test", line)
            self.assertNotEqual(
                evidence._task_outcomes(altered),
                {task: "EXECUTED" for task in evidence.EXPECTED_TASKS},
            )
        self.assertNotEqual(evidence._task_outcomes(good + "\n> Task :meetings-sdk:iosSimulatorArm64Test"), {task: "EXECUTED" for task in evidence.EXPECTED_TASKS})
        self.assertNotEqual(evidence._task_outcomes(good.replace("> Task :meetings-sdk:compileKotlinIosArm64\n", "")), {task: "EXECUTED" for task in evidence.EXPECTED_TASKS})


class XmlEvidenceTests(unittest.TestCase):
    def test_all_29_expected_cases_are_required_and_valid(self):
        temporary, root = report_tree(expected_xml())
        with temporary:
            parsed = evidence._parse_xml(root)
        self.assertTrue(parsed["passed"])
        self.assertEqual(parsed["expected_case_count"], 29)
        self.assertEqual(parsed["totals"]["tests"], 29)

    def test_missing_duplicate_skipped_failed_and_error_cases_fail(self):
        all_cases = [(cls, name, "") for cls, names in evidence.EXPECTED_CASES.items() for name in names]
        variants = [
            all_cases[:-1],
            all_cases + [all_cases[0]],
            all_cases[:-1] + [(all_cases[-1][0], all_cases[-1][1], "<skipped/>")],
            all_cases[:-1] + [(all_cases[-1][0], all_cases[-1][1], "<failure/>")],
            all_cases[:-1] + [(all_cases[-1][0], all_cases[-1][1], "<error/>")],
        ]
        for cases in variants:
            temporary, root = report_tree(expected_xml(cases))
            with temporary:
                try:
                    parsed = evidence._parse_xml(root)
                except evidence.EvidenceError:
                    continue
            self.assertFalse(parsed["passed"])

    def test_exact_native_suffix_is_normalized_and_other_suites_are_retained(self):
        cases = [
            (classname, name, "")
            for classname, names in evidence.EXPECTED_CASES.items()
            for name in names
        ]
        cases[0] = (cases[0][0], cases[0][1] + "[iosSimulatorArm64]", "")
        cases.append(("example.OtherSuite", "unrelatedSuccessfulCase", ""))
        temporary, root = report_tree(expected_xml(cases))
        with temporary:
            parsed = evidence._parse_xml(root)
        self.assertTrue(parsed["passed"])
        self.assertEqual(parsed["totals"]["tests"], 30)
        self.assertEqual(parsed["observed_case_count"], 30)
        self.assertIn("example.OtherSuite::unrelatedSuccessfulCase", parsed["unexpected_cases"])

    def test_unrecognized_case_suffix_does_not_match_expected_inventory(self):
        cases = [
            (classname, name, "")
            for classname, names in evidence.EXPECTED_CASES.items()
            for name in names
        ]
        cases[0] = (cases[0][0], cases[0][1] + "[iosArm64]", "")
        temporary, root = report_tree(expected_xml(cases))
        with temporary:
            parsed = evidence._parse_xml(root)
        self.assertFalse(parsed["passed"])
        self.assertTrue(parsed["missing_cases"])

    def test_rejects_malformed_doctype_entities_empty_reports_and_wrong_totals(self):
        invalid = (
            "<testsuite>",
            '<!DOCTYPE testsuite [<!ENTITY x "x">]><testsuite tests="0" failures="0" errors="0" skipped="0"/>',
            '<testsuite tests="0" failures="0" errors="0" skipped="0"/>',
            expected_xml().replace('tests="29"', 'tests="28"', 1),
        )
        for text in invalid:
            temporary, root = report_tree(text)
            with temporary, self.subTest(prefix=text[:30]), self.assertRaises(evidence.EvidenceError):
                evidence._parse_xml(root)

    def test_enforces_total_xml_bytes_and_testcase_count_limits(self):
        temporary, root = report_tree(expected_xml())
        with temporary, mock.patch.object(evidence, "MAX_XML_TOTAL_BYTES", 1):
            with self.assertRaises(evidence.EvidenceError):
                evidence._parse_xml(root)

        temporary, root = report_tree(expected_xml())
        with temporary, mock.patch.object(evidence, "MAX_TESTCASES", 2):
            with self.assertRaises(evidence.EvidenceError):
                evidence._parse_xml(root)

    def test_enforces_report_count_size_and_symlink_limits(self):
        temporary, root = report_tree()
        with temporary:
            for index in range(evidence.MAX_XML_FILES + 1):
                (root / "xml" / f"TEST-{index}.xml").write_text("<testsuite/>", encoding="utf-8")
            with self.assertRaises(evidence.EvidenceError):
                evidence._parse_xml(root)

        temporary, root = report_tree("<testsuite/>")
        with temporary:
            report = root / "xml" / "TEST-suite.xml"
            report.write_bytes(b"x" * (evidence.MAX_XML_FILE_BYTES + 1))
            with self.assertRaises(evidence.EvidenceError):
                evidence._parse_xml(root)

        temporary, root = report_tree()
        with temporary:
            external = Path(temporary.name) / "outside.xml"
            external.write_text("<testsuite/>", encoding="utf-8")
            link = root / "xml" / "TEST-link.xml"
            try:
                link.symlink_to(external)
            except OSError:
                self.skipTest("symlink creation unavailable")
            with self.assertRaises(evidence.EvidenceError):
                evidence._parse_xml(root)


class PayloadVerificationTests(unittest.TestCase):
    def test_valid_payload_verifies_and_hash_mutation_fails(self):
        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name) / "payload"
        root.mkdir()
        with temporary:
            make_complete_payload(root, expected_xml())
            verdict = evidence._verify_directory(root)
            self.assertTrue(verdict["passed"])
            (root / "environment.json").write_text('{"architecture":"x86_64"}', encoding="utf-8")
            with self.assertRaises(evidence.EvidenceError):
                evidence._verify_directory(root)

    def test_missing_extra_traversal_and_symlink_payload_files_fail(self):
        for mode in ("missing", "extra", "traversal", "symlink"):
            temporary = tempfile.TemporaryDirectory()
            root = Path(temporary.name) / "payload"
            root.mkdir()
            with temporary:
                make_complete_payload(root, expected_xml())
                if mode == "missing":
                    (root / "cases.json").unlink()
                elif mode == "extra":
                    (root / "unexpected.json").write_text("{}", encoding="utf-8")
                elif mode == "traversal":
                    sums = root / "SHA256SUMS"
                    sums.write_text(sums.read_text(encoding="utf-8") + f"{'0' * 64}  ../outside.xml\n", encoding="utf-8")
                else:
                    target = root / "identity.json"
                    content = target.read_bytes()
                    target.unlink()
                    try:
                        target.symlink_to(root / "environment.json")
                    except OSError:
                        self.skipTest("symlink creation unavailable")
                    self.assertNotEqual(content, target.read_bytes())
                with self.subTest(mode=mode), self.assertRaises(evidence.EvidenceError):
                    evidence._verify_directory(root)

    def test_wrong_tasks_or_exit_status_fail(self):
        for task_log, exit_code in (
            ("\n".join(f"> Task {task}" for task in evidence.EXPECTED_TASKS[:-1]), 0),
            ("\n".join(f"> Task {task}" for task in evidence.EXPECTED_TASKS[:-1]) + "\n> Task :meetings-sdk:iosSimulatorArm64Test FAILED", 1),
            ("\n".join(f"> Task {task}" for task in evidence.EXPECTED_TASKS[:-1]) + "\n> Task :meetings-sdk:iosSimulatorArm64Test UP-TO-DATE", 0),
        ):
            temporary = tempfile.TemporaryDirectory()
            root = Path(temporary.name) / "payload"
            root.mkdir()
            with temporary:
                make_complete_payload(root, expected_xml(), task_log, exit_code)
                with self.assertRaises(evidence.EvidenceError):
                    evidence._verify_directory(root)

    def test_rejects_oversized_logs(self):
        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name) / "payload"
        root.mkdir()
        with temporary:
            make_complete_payload(root, expected_xml())
            (root / "logs" / "gradle.log").write_bytes(b"x" * (evidence.MAX_LOG_BYTES + 1))
            with self.assertRaises(evidence.EvidenceError):
                evidence._verify_directory(root)

    def test_collect_preserves_incomplete_run_but_marks_it_nonpassing(self):
        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name)
        input_dir = root / "input"
        logs = input_dir / "logs"
        xml = input_dir / "xml"
        logs.mkdir(parents=True)
        xml.mkdir()
        identity_path = input_dir / "identity.json"
        environment_path = input_dir / "environment.json"
        task_log = logs / "gradle-apple.log"
        output = root / "payload"
        github_output = root / "github-output"
        identity_path.write_text(json.dumps(valid_identity()), encoding="utf-8")
        environment_path.write_text(json.dumps({"architecture": "arm64"}), encoding="utf-8")
        task_log.write_text("\n".join(f"> Task {task}" for task in evidence.EXPECTED_TASKS), encoding="utf-8")
        args = type(
            "Args",
            (),
            {
                "output": output,
                "identity": identity_path,
                "environment": environment_path,
                "task_log": task_log,
                "log_dir": logs,
                "xml_dir": xml,
                "exit_code": 0,
                "simulator_udid": SIMULATOR_UUID,
                "started_at": "2026-12-10T00:00:00Z",
                "completed_at": "2026-12-10T00:01:00Z",
            },
        )()
        with temporary, mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(github_output)}):
            evidence.collect(args)
            self.assertTrue((output / "cases.json").is_file())
            self.assertFalse(json.loads((output / "cases.json").read_text(encoding="utf-8"))["passed"])
            self.assertIn("validation_passed=false", github_output.read_text(encoding="utf-8"))
            with self.assertRaises(evidence.EvidenceError):
                evidence._verify_directory(output)


if __name__ == "__main__":
    unittest.main()
