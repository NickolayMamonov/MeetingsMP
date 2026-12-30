import errno
import hashlib
import io
import json
import os
import re
import select
import shlex
import signal
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import apple_sdk_evidence as evidence

SIMULATOR_UUID = "00000000-0000-0000-0000-000000000001"
TEST_BINARY = b"synthetic Mach-O identity"


def binary_identity():
    return {
        "path": evidence.TEST_BINARY_PATH,
        "size": len(TEST_BINARY),
        "sha256": hashlib.sha256(TEST_BINARY).hexdigest(),
        "inspections": {
            "lipo": {"tool_path": "/Applications/Xcode/usr/bin/lipo", "exit_code": 0},
            "vtool": {"tool_path": "/Applications/Xcode/usr/bin/vtool", "exit_code": 0},
        },
    }


def binary_build(platform="IOSSIMULATOR", tools=""):
    return (
        "Load command 0\n"
        "      cmd LC_BUILD_VERSION\n"
        "  cmdsize 24\n"
        f" platform {platform}\n"
        "    minos 18.0\n"
        "      sdk 26.0\n"
        f"   ntools {len(tools.splitlines()) // 2}\n"
        f"{tools}"
    )


def simulator_inventory(state, udid=SIMULATOR_UUID, runtime_version="26.0"):
    runtime_id = "com.apple.CoreSimulator.SimRuntime.iOS-26-0"
    return {
        "runtimes": [
            {
                "identifier": runtime_id,
                "version": runtime_version,
                "buildversion": "23A",
                "isAvailable": True,
            }
        ],
        "devices": {
            runtime_id: [
                {
                    "name": "iPhone 16",
                    "udid": udid,
                    "isAvailable": True,
                    "state": state,
                }
            ]
        },
    }


def selected_simulator(state="Shutdown"):
    return {
        "name": "iPhone 16",
        "udid": SIMULATOR_UUID,
        "runtime_identifier": "com.apple.CoreSimulator.SimRuntime.iOS-26-0",
        "runtime_version": "26.0",
        "runtime_buildversion": "23A",
        "state_before_boot": state,
    }


def admission_record(state="Shutdown"):
    specs = evidence._phase_specs(SIMULATOR_UUID)
    post_state_log = json.dumps(
        {"devices": simulator_inventory("Booted")["devices"]}
    )
    log_lengths = {
        "boot": 0,
        "bootstatus": len(f"Simulator booted{os.linesep}".encode("utf-8")),
        "post_state": len(post_state_log.encode("utf-8")),
    }
    phases = {}
    for name in evidence.ADMISSION_PHASE_NAMES:
        spec = specs[name]
        if name == "boot" and state == "Booted":
            phases[name] = {
                **evidence._phase_record(name, spec),
                "reason": "already_booted",
            }
        elif name.startswith("failure_"):
            phases[name] = evidence._phase_record(name, spec)
        else:
            phases[name] = {
                **evidence._phase_record(name, spec),
                "status": "success",
                "started_at": "2026-12-10T00:00:00Z",
                "completed_at": "2026-12-10T00:00:00Z",
                "deadline_monotonic": 120.0,
                "elapsed_seconds": 0.0,
                "log_bytes": log_lengths[name],
                "exit_code": 0,
            }
    return {
        "schema_version": 1,
        "status": "ready",
        "udid": SIMULATOR_UUID,
        "runtime_identifier": "com.apple.CoreSimulator.SimRuntime.iOS-26-0",
        "runtime_version": "26.0",
        "runtime_buildversion": "23A",
        "state_before_boot": state,
        "boot_attempted": state == "Shutdown",
        "already_booted": state == "Booted",
        "started_at": "2026-12-10T00:00:00Z",
        "completed_at": "2026-12-10T00:00:01Z",
        "monotonic_deadline": 720.0,
        "elapsed_seconds": 1.0,
        "total_budget_seconds": 720,
        "first_failed_phase": None,
        "phases": phases,
    }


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


def reseal_payload(root):
    inventory = evidence._inventory(root)
    (root / "SHA256SUMS").write_text(
        "".join(f"{digest}  {name}\n" for name, digest in sorted(inventory.items())),
        encoding="utf-8",
    )


def make_complete_payload(root, xml=None, task_log=None, exit_code=0):
    (root / "logs").mkdir(exist_ok=True)
    (root / "xml").mkdir(exist_ok=True)
    (root / "identity.json").write_text(json.dumps(valid_identity()), encoding="utf-8")
    admission = admission_record()
    environment = {
        "schema_version": 3,
        "status": "ready",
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
        "admission": admission,
        "test_binary": binary_identity(),
    }
    (root / "environment.json").write_text(json.dumps(environment), encoding="utf-8")
    if task_log is None:
        task_log = "\n".join(
            [
                *(f"> Task {task}" for task in evidence.EXPECTED_TASKS),
                "BUILD SUCCESSFUL in 1s",
                "43 actionable tasks: 43 executed",
                "Configuration cache entry stored.",
            ]
        )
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
    devices_after = simulator_inventory("Booted")["devices"]
    blobs = (
        ".github/workflows/apple-sdk-exact-head.yml",
        ".github/scripts/apple_sdk_evidence.py",
        ".github/scripts/test_apple_sdk_evidence.py",
    )
    log_data = {
        "reviewed-blobs.log": "\n".join(f"{path} W={'a' * 40} H={'a' * 40}" for path in blobs),
        "source-commit.log": valid_identity()["S"],
        "uname.log": "arm64",
        "sw_vers.log": "ProductName:\t\tmacOS\r\nProductVersion:\t\t15.7.1\r\nBuildVersion:\t\t24G90\r\n",
        "java.log": "java.specification.version = 21\nos.arch = aarch64\nTemurin OpenJDK Runtime Environment\n",
        "xcode.log": "Xcode 26.0.1\nBuild version 17A400\n",
        "sdks.log": "iOS 26.0\niOS Simulator 26.0\n",
        "simctl-runtimes.log": json.dumps(runtimes),
        "simctl-devices.log": json.dumps(devices),
        "simulator-admission.log": json.dumps(admission, sort_keys=True),
        "simulator-boot.log": "",
        "simulator-bootstatus.log": "Simulator booted\n",
        "simctl-devices-after.log": json.dumps({"devices": devices_after}),
        "lipo-path.log": "/Applications/Xcode/usr/bin/lipo\n",
        "vtool-path.log": "/Applications/Xcode/usr/bin/vtool\n",
        "test-binary-identity.log": json.dumps(binary_identity(), sort_keys=True),
        "test-binary-archs.log": "arm64\n",
        "test-binary-build.log": binary_build(),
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
    task_observations = evidence._parse_task_log(task_log)
    outcomes = {
        "exit_code": exit_code,
        **task_observations,
        "all_required_tasks_executed": task_observations["tasks"]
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


class FakeClock:
    def __init__(self):
        self.value = 0.0

    def monotonic(self):
        return self.value

    def utc_now(self):
        return "2026-12-10T00:00:00Z"

    def advance(self, seconds):
        self.value += seconds


class FakeOwnedProcess:
    def __init__(self, pid, clock, returncode=0):
        self.pid = pid
        self.clock = clock
        self.returncode = returncode

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is not None:
            return self.returncode
        self.clock.advance(timeout or 0)
        raise subprocess.TimeoutExpired("synthetic process", timeout)


class FakeProcess:
    def __init__(self, pid, clock, exit_code, output, hangs, stdout, duration=0.0):
        self.pid = pid
        self.clock = clock
        self.returncode = None if hangs else exit_code
        self.waited_seconds = 0.0
        if not hangs:
            self.clock.advance(duration)
        if output:
            stdout.write(output)
            stdout.flush()

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is not None:
            return self.returncode
        self.clock.advance(timeout or 0)
        self.waited_seconds += timeout or 0
        raise subprocess.TimeoutExpired("synthetic simctl", timeout)


class FakeSimctlFactory:
    def __init__(
        self,
        clock,
        fail_phase=None,
        hang_phase=None,
        ignore_term=False,
        post_state=None,
        oversized_phase=None,
        hang_phases=(),
        phase_durations=None,
        phase_outputs=None,
        cleanup_durations=None,
        phase_observer=None,
    ):
        self.clock = clock
        self.fail_phase = fail_phase
        self.hang_phase = hang_phase
        self.ignore_term = ignore_term
        self.post_state = post_state or simulator_inventory("Booted")
        self.oversized_phase = oversized_phase
        self.hang_phases = set(hang_phases)
        self.phase_durations = phase_durations or {}
        self.phase_outputs = phase_outputs or {}
        self.cleanup_durations = cleanup_durations or {}
        self.phase_observer = phase_observer
        self.bootstatus_succeeded = False
        self.device_listing_count = 0
        self.calls = []
        self.processes = []
        self.signals = []

    def _phase(self, argv):
        arguments = argv[2:]
        if arguments[0] == "boot":
            return "boot"
        if arguments[0] == "bootstatus":
            return "bootstatus"
        if arguments[:3] == ["list", "devices", "available"]:
            self.device_listing_count += 1
            return (
                "post_state"
                if self.bootstatus_succeeded and self.device_listing_count == 1
                else "failure_devices"
            )
        if arguments[:2] == ["list", "runtimes"]:
            return "failure_runtimes"
        raise AssertionError(f"unapproved synthetic command: {argv}")

    def __call__(self, argv, stdout, stderr, start_new_session, shell):
        self.assertion = (start_new_session, shell)
        self.calls.append(self._phase(argv))
        phase = self.calls[-1]
        if self.phase_observer is not None:
            self.phase_observer(phase)
        exit_code = 1 if phase == self.fail_phase else 0
        hangs = phase == self.hang_phase or phase in self.hang_phases
        if phase == "bootstatus":
            self.bootstatus_succeeded = exit_code == 0 and not hangs
        if phase in ("post_state", "failure_devices"):
            inventory = self.post_state if phase == "post_state" else simulator_inventory("Booted")
            output = json.dumps({"devices": inventory["devices"]}).encode()
        elif phase == "failure_runtimes":
            inventory = simulator_inventory("Booted")
            output = json.dumps({"runtimes": inventory["runtimes"]}).encode()
        else:
            output = b""
        output = self.phase_outputs.get(phase, output)
        if phase == self.oversized_phase:
            output = b"x" * 128
        process = FakeProcess(
            1000 + len(self.processes),
            self.clock,
            exit_code,
            output,
            hangs,
            stdout,
            self.phase_durations.get(phase, 0.0),
        )
        process.phase = phase
        self.processes.append(process)
        return process

    def kill_group(self, pid, signum):
        if signum == 0:
            process = next(process for process in self.processes if process.pid == pid)
            if process.returncode is not None:
                raise ProcessLookupError(errno.ESRCH, pid)
            return
        self.signals.append(signum)
        process = next(process for process in self.processes if process.pid == pid)
        if signum == signal.SIGTERM:
            self.clock.advance(self.cleanup_durations.get(process.phase, 0.0))
        if signum == signal.SIGTERM and self.ignore_term:
            return
        process.returncode = -signum


class SimulatorSupervisionTests(unittest.TestCase):
    def terminate_fixture(self, rows, probe_errno, status="valid", returncode=0, reap_on_kill=True):
        clock = FakeClock()
        process = FakeOwnedProcess(4321, clock, returncode)
        signals = []
        snapshots = []

        def kill_group(pid, signum):
            self.assertEqual(pid, process.pid)
            if signum == 0:
                if probe_errno is not None:
                    raise OSError(probe_errno, "synthetic probe result")
                return
            signals.append(signum)
            if signum == evidence.SIGKILL and reap_on_kill:
                process.returncode = -signum

        def observer(pgid, deadline, monotonic):
            self.assertEqual(pgid, process.pid)
            snapshots.append(len(snapshots) + 1)
            return {
                "argv": ["/bin/ps", "-g", str(pgid), "-o", "pid=,ppid=,pgid=,stat="],
                "exit_code": 0 if status == "valid" else None,
                "errno": None,
                "elapsed_seconds": 0.01,
                "rows": rows,
                "stdout_bytes": 0,
                "stderr": "",
                "status": status,
            }

        result = evidence._terminate_owned_process(
            process,
            clock.monotonic,
            kill_group,
            20,
            observe_group=observer,
            sleep=clock.advance,
        )
        return result, signals, snapshots, process

    def test_group_absence_and_proven_zombies_are_the_only_completed_states(self):
        cases = (
            ([], errno.ESRCH, "absent"),
            ([{"pid": 88, "ppid": 1, "pgid": 4321, "state": "Z"}], errno.EPERM, "zombie_only"),
        )
        for rows, probe_errno, expected_state in cases:
            with self.subTest(state=expected_state):
                result, signals, _, _ = self.terminate_fixture(rows, probe_errno)
                self.assertTrue(result["reaped"])
                self.assertTrue(result["cleanup_complete"])
                self.assertEqual(result["group_state"], expected_state)
                self.assertEqual(result["group_gone"], expected_state == "absent")
                self.assertEqual(result["members"], rows)
                self.assertEqual(result["signal_results"][1]["errno"], probe_errno)
                self.assertNotIn(evidence.SIGKILL, signals)

    def test_live_unknown_and_mixed_groups_never_complete(self):
        cases = (
            ([], errno.EPERM, "valid"),
            ([{"pid": 88, "ppid": 1, "pgid": 4321, "state": "S"}], errno.EPERM, "valid"),
            (
                [
                    {"pid": 88, "ppid": 1, "pgid": 4321, "state": "Z"},
                    {"pid": 89, "ppid": 1, "pgid": 4321, "state": "S"},
                ],
                errno.EPERM,
                "valid",
            ),
            ([{"pid": 88, "ppid": 1, "pgid": 4321, "state": "Z"}], errno.EPERM, "timeout"),
        )
        for rows, probe_errno, status in cases:
            with self.subTest(rows=rows, status=status):
                result, signals, snapshots, _ = self.terminate_fixture(rows, probe_errno, status)
                self.assertFalse(result["cleanup_complete"])
                self.assertNotEqual(result["group_state"], "absent")
                self.assertEqual(result["group_gone"], False)
                self.assertIn(evidence.SIGKILL, signals)
                self.assertLessEqual(len(snapshots), evidence.MAX_GROUP_OBSERVATIONS)

    def test_wrong_group_malformed_and_oversized_snapshot_rows_fail_closed(self):
        for rows in (
            [{"pid": 88, "ppid": 1, "pgid": 9999, "state": "Z"}],
            [{"pid": 88, "ppid": 1, "pgid": 4321, "state": ""}],
            [{"pid": 88, "ppid": 1, "pgid": 4321, "state": "X"}],
            [{"pid": 0, "ppid": 1, "pgid": 4321, "state": "Z"}],
        ):
            with self.subTest(rows=rows):
                result, _, _, _ = self.terminate_fixture(rows, errno.EPERM)
                self.assertFalse(result["cleanup_complete"])
                self.assertEqual(result["group_state"], "unknown")

    def test_permission_malformed_oversized_and_timed_out_snapshots_are_unknown(self):
        rows = [{"pid": 88, "ppid": 1, "pgid": 4321, "state": "Z"}]
        for snapshot_status in ("permission", "malformed", "oversize", "timeout"):
            with self.subTest(snapshot_status=snapshot_status):
                result, _, _, _ = self.terminate_fixture(rows, errno.EPERM, snapshot_status)
                self.assertFalse(result["cleanup_complete"])
                self.assertEqual(result["group_state"], "unknown")

    def test_leader_must_be_reaped_even_when_group_is_zombie_only(self):
        rows = [{"pid": 88, "ppid": 1, "pgid": 4321, "state": "Z"}]
        result, _, _, process = self.terminate_fixture(
            rows, errno.EPERM, returncode=None, reap_on_kill=False
        )
        self.assertIsNone(process.returncode)
        self.assertFalse(result["reaped"])
        self.assertFalse(result["cleanup_complete"])
        self.assertEqual(result["group_state"], "zombie_only")

    def test_deadline_exhaustion_cannot_produce_cleanup_success(self):
        clock = FakeClock()
        process = FakeOwnedProcess(4321, clock, 0)
        signals = []

        def kill_group(pid, signum):
            signals.append(signum)

        def observer(pgid, deadline, monotonic):
            return {
                "status": "valid",
                "exit_code": 0,
                "stderr": "",
                "rows": [],
                "elapsed_seconds": 0,
                "argv": ["/bin/ps", "-g", str(pgid), "-o", "pid=,ppid=,pgid=,stat="],
            }

        with mock.patch.object(evidence, "TERMINATE_GRACE_SECONDS", 5):
            result = evidence._terminate_owned_process(
                process,
                clock.monotonic,
                kill_group,
                1,
                observe_group=observer,
                sleep=clock.advance,
            )
        self.assertFalse(result["cleanup_complete"])
        self.assertEqual(result["group_state"], "unknown")
        self.assertEqual(signals, [signal.SIGTERM, 0])

    def test_reaped_leader_observation_count_is_bounded_and_does_not_spin(self):
        rows = [{"pid": 88, "ppid": 1, "pgid": 4321, "state": "S"}]
        result, _, snapshots, _ = self.terminate_fixture(rows, None)
        self.assertEqual(result["group_state"], "live")
        self.assertLessEqual(len(snapshots), evidence.MAX_GROUP_OBSERVATIONS)
        self.assertGreaterEqual(result["elapsed_seconds"], 0)

    def run_admission(self, root, factory, state="Shutdown", cancellation=lambda: None):
        log_dir = root / "logs"
        log_dir.mkdir()
        (log_dir / "simctl-runtimes.log").write_text(
            json.dumps({"runtimes": simulator_inventory("Shutdown")["runtimes"]}),
            encoding="utf-8",
        )
        output_path = root / "metadata" / "admission.json"
        output_path.parent.mkdir()
        return evidence._run_simulator_admission(
            selected_simulator(state),
            log_dir,
            output_path,
            process_factory=factory,
            monotonic=factory.clock.monotonic,
            utc_now=factory.clock.utc_now,
            kill_group=factory.kill_group,
            cancellation=cancellation,
        )

    def invoke_boot_cli(self, root, record):
        selection_path = root / "selection.json"
        selection_path.write_text(json.dumps(selected_simulator()), encoding="utf-8")
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.object(evidence, "_run_simulator_admission", return_value=record),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            exit_code = evidence.main(
                [
                    "boot",
                    "--selection",
                    str(selection_path),
                    "--log-dir",
                    str(root / "logs"),
                    "--output",
                    str(root / "metadata" / "admission.json"),
                ]
            )
        summary_lines = [
            line.removeprefix("Simulator admission diagnostics: ")
            for line in stdout.getvalue().splitlines()
            if line.startswith("Simulator admission diagnostics: ")
        ]
        return exit_code, summary_lines, stderr.getvalue()

    def test_shutdown_device_runs_fixed_bounded_boot_sequence_and_records_readiness(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            factory = FakeSimctlFactory(FakeClock())
            output = root / "github-output"
            with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}):
                record = self.run_admission(root, factory)

            self.assertEqual(record["status"], "ready")
            self.assertTrue(record["boot_attempted"])
            self.assertEqual(factory.calls, ["boot", "bootstatus", "post_state"])
            self.assertEqual(factory.assertion, (True, False))
            self.assertEqual(output.read_text(encoding="utf-8"), "simulator_boot_attempted=true\n")
            self.assertEqual(
                json.loads((root / "logs" / "simulator-admission.log").read_text(encoding="utf-8")),
                record,
            )
            after = json.loads((root / "logs" / "simctl-devices-after.log").read_text(encoding="utf-8"))
            self.assertEqual(
                after["devices"]["com.apple.CoreSimulator.SimRuntime.iOS-26-0"][0]["state"],
                "Booted",
            )
            self.assertTrue(record["phases"]["bootstatus"]["exit_code"] == 0)

    def test_already_booted_device_skips_boot_but_still_proves_bootstatus_and_state(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            factory = FakeSimctlFactory(FakeClock())
            output = root / "github-output"
            with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}):
                record = self.run_admission(root, factory, "Booted")

            self.assertEqual(record["status"], "ready")
            self.assertTrue(record["already_booted"])
            self.assertFalse(record["boot_attempted"])
            self.assertEqual(factory.calls, ["bootstatus", "post_state"])
            self.assertFalse(output.exists())
            self.assertEqual(record["phases"]["boot"]["reason"], "already_booted")

    def test_boot_and_bootstatus_failures_never_advance_to_later_phases(self):
        for failed_phase, expected_calls in (
            ("boot", ["boot", "failure_devices", "failure_runtimes"]),
            ("bootstatus", ["boot", "bootstatus", "failure_devices", "failure_runtimes"]),
        ):
            with tempfile.TemporaryDirectory() as temporary, self.subTest(phase=failed_phase):
                root = Path(temporary)
                factory = FakeSimctlFactory(FakeClock(), fail_phase=failed_phase)
                record = self.run_admission(root, factory)
                self.assertEqual(record["status"], "failed")
                self.assertEqual(factory.calls, expected_calls)
                self.assertNotEqual(record["status"], "ready")

    def test_archived_attempt2_preserves_post_state_as_first_primary_failure(self):
        bootstatus_output = b"x" * 11082 + b"\nFinished"
        factory = FakeSimctlFactory(
            FakeClock(),
            hang_phases={"post_state", "failure_devices", "failure_runtimes"},
            phase_durations={"bootstatus": 117.55},
            phase_outputs={"bootstatus": bootstatus_output, "post_state": b""},
            cleanup_durations={"post_state": 6.083},
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            record = self.run_admission(root, factory)

            self.assertEqual(
                factory.calls,
                ["boot", "bootstatus", "post_state", "failure_devices", "failure_runtimes"],
            )
            self.assertEqual(record["first_failed_phase"], "post_state")
            self.assertEqual(record["phases"]["bootstatus"]["status"], "success")
            self.assertEqual(record["phases"]["bootstatus"]["elapsed_seconds"], 117.55)
            self.assertEqual(record["phases"]["bootstatus"]["log_bytes"], 11091)
            self.assertEqual(record["phases"]["post_state"]["status"], "timed_out")
            self.assertAlmostEqual(record["phases"]["post_state"]["elapsed_seconds"], 36.083)
            self.assertEqual(record["phases"]["post_state"]["log_bytes"], 0)
            self.assertEqual(record["phases"]["failure_devices"]["status"], "timed_out")
            self.assertEqual(record["phases"]["failure_runtimes"]["status"], "timed_out")
            self.assertEqual(record["status"], "timed_out")
            self.assertEqual(
                json.loads((root / "logs" / "simulator-admission.log").read_text(encoding="utf-8")),
                record,
            )
            exit_code, summary_lines, _ = self.invoke_boot_cli(root, record)
            self.assertEqual(exit_code, 1)
            summary = json.loads(summary_lines[0])
            self.assertEqual(summary["first_failed_phase"], "post_state")
            self.assertEqual(summary["status"], "timed_out")
            summary_phases = {phase["name"]: phase for phase in summary["phases"]}
            self.assertEqual(summary_phases["bootstatus"]["log_bytes"], 11091)
            self.assertEqual(summary_phases["post_state"]["log_bytes"], 0)

    def test_archived_attempt3_preserves_bootstatus_failure_despite_booted_diagnostics(self):
        observed_primary_failures = []
        root = None
        factory = FakeSimctlFactory(
            FakeClock(),
            hang_phases={"bootstatus"},
            cleanup_durations={"bootstatus": 5.112},
            phase_observer=lambda phase: (
                observed_primary_failures.append(
                    json.loads(
                        (root / "logs" / "simulator-admission.log").read_text(encoding="utf-8")
                    )["first_failed_phase"]
                )
                if phase.startswith("failure_")
                else None
            ),
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            record = self.run_admission(root, factory)

            self.assertEqual(
                factory.calls,
                ["boot", "bootstatus", "failure_devices", "failure_runtimes"],
            )
            self.assertEqual(record["first_failed_phase"], "bootstatus")
            self.assertEqual(record["phases"]["bootstatus"]["status"], "timed_out")
            self.assertEqual(record["phases"]["bootstatus"]["log_bytes"], 0)
            self.assertAlmostEqual(record["phases"]["bootstatus"]["elapsed_seconds"], 485.112)
            self.assertEqual(record["phases"]["post_state"]["status"], "not_attempted")
            self.assertIsNone(record["phases"]["post_state"]["log_bytes"])
            self.assertEqual(record["phases"]["failure_devices"]["status"], "success")
            diagnostic_devices = json.loads(
                (root / "logs" / "simctl-devices-failure.log").read_text(encoding="utf-8")
            )
            self.assertEqual(
                diagnostic_devices["devices"]["com.apple.CoreSimulator.SimRuntime.iOS-26-0"][0]["state"],
                "Booted",
            )
            self.assertEqual(record["status"], "timed_out")
            self.assertEqual(observed_primary_failures, ["bootstatus", "bootstatus"])
            exit_code, summary_lines, _ = self.invoke_boot_cli(root, record)
            self.assertEqual(exit_code, 1)
            self.assertEqual(json.loads(summary_lines[0])["first_failed_phase"], "bootstatus")
            evidence._verify_admission_diagnostics(
                root / "logs", record, record["phases"]
            )

    def test_hangs_in_boot_bootstatus_and_post_state_are_bounded(self):
        timeout_values = {
            "ADMISSION_BUDGET_SECONDS": 10,
            "BOOT_TIMEOUT_SECONDS": 0.2,
            "BOOTSTATUS_TIMEOUT_SECONDS": 0.2,
            "POST_STATE_TIMEOUT_SECONDS": 0.2,
            "DIAGNOSTIC_TIMEOUT_SECONDS": 0.2,
            "TERMINATE_GRACE_SECONDS": 0.2,
            "KILL_REAP_SECONDS": 0.2,
            "PROCESS_POLL_SECONDS": 0.1,
        }
        for phase in ("boot", "bootstatus", "post_state"):
            with tempfile.TemporaryDirectory() as temporary, self.subTest(phase=phase):
                root = Path(temporary)
                factory = FakeSimctlFactory(FakeClock(), hang_phase=phase)
                with mock.patch.multiple(evidence, **timeout_values):
                    record = self.run_admission(root, factory)
                self.assertEqual(record["status"], "timed_out")
                self.assertEqual(record["phases"][phase]["status"], "timed_out")
                self.assertTrue(record["phases"][phase]["termination"]["term_sent"])
                self.assertNotEqual(record["status"], "ready")
                if phase == "boot":
                    self.assertNotIn("bootstatus", factory.calls)
                if phase == "bootstatus":
                    self.assertNotIn("post_state", factory.calls)

    def test_timeout_escalates_term_to_kill_and_reaps_owned_process_group(self):
        timeout_values = {
            "ADMISSION_BUDGET_SECONDS": 10,
            "BOOT_TIMEOUT_SECONDS": 0.2,
            "DIAGNOSTIC_TIMEOUT_SECONDS": 0.2,
            "TERMINATE_GRACE_SECONDS": 0.2,
            "KILL_REAP_SECONDS": 0.2,
            "PROCESS_POLL_SECONDS": 0.1,
        }
        with tempfile.TemporaryDirectory() as temporary:
            factory = FakeSimctlFactory(FakeClock(), hang_phase="boot", ignore_term=True)
            with mock.patch.multiple(evidence, **timeout_values):
                record = self.run_admission(Path(temporary), factory)
            termination = record["phases"]["boot"]["termination"]
            self.assertEqual(record["status"], "timed_out")
            self.assertTrue(termination["term_sent"])
            self.assertTrue(termination["kill_sent"])
            self.assertTrue(termination["reaped"])
            self.assertEqual(factory.signals[:2], [signal.SIGTERM, evidence.SIGKILL])

    def test_completed_cleanup_does_not_change_failed_admission_status(self):
        timeout_values = {
            "ADMISSION_BUDGET_SECONDS": 10,
            "BOOT_TIMEOUT_SECONDS": 0.2,
            "DIAGNOSTIC_TIMEOUT_SECONDS": 0.2,
            "TERMINATE_GRACE_SECONDS": 0.2,
            "KILL_REAP_SECONDS": 0.2,
            "PROCESS_POLL_SECONDS": 0.1,
        }
        snapshot = {
            "argv": ["/bin/ps", "-g", "1000", "-o", "pid=,ppid=,pgid=,stat="],
            "exit_code": 0,
            "errno": None,
            "elapsed_seconds": 0.01,
            "rows": [{"pid": 88, "ppid": 1, "pgid": 1000, "state": "Z"}],
            "stdout_bytes": 20,
            "stderr": "",
            "status": "valid",
        }
        with tempfile.TemporaryDirectory() as temporary:
            factory = FakeSimctlFactory(FakeClock(), hang_phase="boot")
            with mock.patch.multiple(evidence, **timeout_values), mock.patch.object(
                evidence, "_ps_group_snapshot", return_value=snapshot
            ):
                record = self.run_admission(Path(temporary), factory)
        termination = record["phases"]["boot"]["termination"]
        self.assertEqual(record["status"], "timed_out")
        self.assertEqual(record["phases"]["boot"]["status"], "timed_out")
        self.assertTrue(termination["cleanup_complete"])

    def test_signal_cancellation_stops_gradle_authorizing_phases(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            factory = FakeSimctlFactory(FakeClock(), hang_phase="boot")
            observations = 0

            def cancellation():
                nonlocal observations
                observations += 1
                return "received SIGTERM" if observations >= 2 else None

            record = self.run_admission(root, factory, cancellation=cancellation)
            self.assertEqual(record["status"], "cancelled")
            self.assertEqual(record["phases"]["boot"]["status"], "cancelled")
            self.assertEqual(factory.calls, ["boot"])
            self.assertEqual(factory.signals, [signal.SIGTERM])
            self.assertNotEqual(record["status"], "ready")

    def test_oversized_admission_output_stops_owned_process_and_fails_closed(self):
        timeout_values = {
            "ADMISSION_BUDGET_SECONDS": 10,
            "BOOT_TIMEOUT_SECONDS": 1,
            "DIAGNOSTIC_TIMEOUT_SECONDS": 0.2,
            "TERMINATE_GRACE_SECONDS": 0.2,
            "KILL_REAP_SECONDS": 0.2,
            "PROCESS_POLL_SECONDS": 0.1,
            "MAX_ADMISSION_LOG_BYTES": 4,
        }
        with tempfile.TemporaryDirectory() as temporary:
            factory = FakeSimctlFactory(
                FakeClock(),
                hang_phase="boot",
                oversized_phase="boot",
            )
            with mock.patch.multiple(evidence, **timeout_values):
                record = self.run_admission(Path(temporary), factory)
            self.assertEqual(record["status"], "failed")
            self.assertIn("log limit exceeded", record["phases"]["boot"]["reason"])
            self.assertTrue(record["phases"]["boot"]["termination"]["term_sent"])
            self.assertNotIn("bootstatus", factory.calls)

    def test_failure_diagnostics_are_independent_bounded_best_effort_phases(self):
        timeout_values = {
            "ADMISSION_BUDGET_SECONDS": 10,
            "DIAGNOSTIC_TIMEOUT_SECONDS": 0.2,
            "TERMINATE_GRACE_SECONDS": 0.2,
            "KILL_REAP_SECONDS": 0.2,
            "PROCESS_POLL_SECONDS": 0.1,
        }
        with tempfile.TemporaryDirectory() as temporary:
            factory = FakeSimctlFactory(
                FakeClock(),
                fail_phase="boot",
                hang_phase="failure_devices",
            )
            with mock.patch.multiple(evidence, **timeout_values):
                record = self.run_admission(Path(temporary), factory)
            self.assertEqual(record["status"], "failed")
            self.assertEqual(record["phases"]["failure_devices"]["status"], "timed_out")
            self.assertEqual(record["phases"]["failure_runtimes"]["status"], "success")
            self.assertEqual(
                factory.calls,
                ["boot", "failure_devices", "failure_runtimes"],
            )

    def test_wrong_initial_state_and_wrong_post_state_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            factory = FakeSimctlFactory(FakeClock())
            record = self.run_admission(root, factory, state="Creating")
            self.assertEqual(record["status"], "failed")
            self.assertEqual(record["phases"]["boot"]["status"], "failed")
            self.assertEqual(record["first_failed_phase"], "boot")
            self.assertNotIn("boot", factory.calls)

        wrong_runtime = simulator_inventory("Booted")
        wrong_runtime["devices"] = {
            "com.apple.CoreSimulator.SimRuntime.iOS-26-1": list(
                wrong_runtime["devices"]["com.apple.CoreSimulator.SimRuntime.iOS-26-0"]
            )
        }
        invalid_post_states = (
            simulator_inventory("Shutdown"),
            simulator_inventory("Booted", udid="00000000-0000-0000-0000-000000000002"),
            wrong_runtime,
        )
        for post_state in invalid_post_states:
            with tempfile.TemporaryDirectory() as temporary, self.subTest(post_state=post_state):
                root = Path(temporary)
                factory = FakeSimctlFactory(FakeClock(), post_state=post_state)
                record = self.run_admission(root, factory)
                self.assertEqual(record["status"], "failed")
                self.assertEqual(record["phases"]["post_state"]["status"], "failed")
                self.assertEqual(record["first_failed_phase"], "post_state")
                self.assertNotEqual(record["status"], "ready")

    def test_log_byte_observations_distinguish_empty_missing_and_unsafe_logs(self):
        with tempfile.TemporaryDirectory() as temporary:
            log_dir = Path(temporary) / "logs"
            log_dir.mkdir()
            path = log_dir / "simulator-bootstatus.log"
            path.write_bytes(b"")
            self.assertEqual(evidence._phase_log_bytes(log_dir, "bootstatus"), 0)
            path.write_bytes(b"Finished\n")
            self.assertEqual(
                evidence._phase_log_bytes(log_dir, "bootstatus"),
                len(b"Finished\n"),
            )
            path.unlink()
            self.assertIsNone(evidence._phase_log_bytes(log_dir, "bootstatus"))
            path.mkdir()
            with self.assertRaisesRegex(evidence.EvidenceError, "not a regular file"):
                evidence._phase_log_bytes(log_dir, "bootstatus")
            path.rmdir()
            target = log_dir / "target.log"
            target.write_bytes(b"safe")
            try:
                path.symlink_to(target)
            except OSError:
                self.skipTest("symlink creation is unavailable on this Windows host")
            with self.assertRaisesRegex(evidence.EvidenceError, "is a symlink"):
                evidence._phase_log_bytes(log_dir, "bootstatus")

    def test_boot_cli_emits_bounded_structured_summary_and_returns_nonzero(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            factory = FakeSimctlFactory(FakeClock(), fail_phase="boot")
            record = self.run_admission(root, factory)
            exit_code, summary_lines, stderr = self.invoke_boot_cli(root, record)
            self.assertEqual(exit_code, 1)
            self.assertIn("simulator admission did not reach a verified ready state", stderr)
            self.assertEqual(len(summary_lines), 1)
            self.assertLessEqual(len(summary_lines[0].encode("utf-8")), evidence.MAX_ADMISSION_SUMMARY_BYTES)
            summary = json.loads(summary_lines[0])
            self.assertEqual(summary["first_failed_phase"], "boot")
            self.assertEqual(
                [phase["name"] for phase in summary["phases"]],
                list(evidence.ADMISSION_PHASE_NAMES),
            )
            self.assertNotIn("reason", summary["phases"][0])
            for summarized in summary["phases"]:
                stored = record["phases"][summarized["name"]]
                for key in (
                    "status",
                    "timeout_seconds",
                    "elapsed_seconds",
                    "exit_code",
                    "signal",
                    "log_bytes",
                ):
                    self.assertEqual(summarized[key], stored[key])
                if stored["termination"] is not None:
                    self.assertEqual(
                        summarized["cleanup"]["cleanup_complete"],
                        stored["termination"]["cleanup_complete"],
                    )
                    self.assertEqual(
                        summarized["cleanup"]["reaped"],
                        stored["termination"]["reaped"],
                    )

    def test_posix_parent_child_group_termination(self):
        if sys.platform != "darwin":
            self.skipTest("POSIX process-group test requires macOS and is not proved on Windows")
        child_code = (
            "import os,signal,threading;"
            "signal.signal(signal.SIGTERM,signal.SIG_IGN);"
            "print(f'child-ready:{os.getpid()}:{os.getpgrp()}',flush=True);"
            "threading.Event().wait()"
        )
        parent_code = (
            "import os,select,signal,subprocess,sys,time\n"
            "def stop(*_):\n"
            "    print('parent-terminated',flush=True)\n"
            "    sys.exit(0)\n"
            "signal.signal(signal.SIGTERM,stop)\n"
            "signal.signal(signal.SIGCHLD,signal.SIG_IGN)\n"
            f"child=subprocess.Popen([sys.executable,'-c',{child_code!r}],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)\n"
            "deadline=time.monotonic()+10\n"
            "ready_bytes=bytearray()\n"
            "while b'\\n' not in ready_bytes and len(ready_bytes)<=65536:\n"
            "    remaining=deadline-time.monotonic()\n"
            "    if remaining<=0 or not select.select([child.stdout],[],[],remaining)[0]: raise RuntimeError('child readiness timed out')\n"
            "    ready_bytes.extend(os.read(child.stdout.fileno(),min(4096,65537-len(ready_bytes))))\n"
            "if len(ready_bytes)>65536: raise RuntimeError('child readiness exceeded limit')\n"
            "ready=ready_bytes.decode('utf-8').strip()\n"
            "print(f'ready:{child.pid}:{os.getpgrp()}:{ready}',flush=True)\n"
            "signal.pause()\n"
        )
        process = subprocess.Popen(
            [sys.executable, "-c", parent_code],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        output = bytearray()
        child_pid = None
        termination = None
        deadline = time.monotonic() + 10
        try:
            while b"\n" not in output and len(output) <= evidence.MAX_GROUP_OBSERVATION_BYTES:
                remaining = deadline - time.monotonic()
                self.assertGreater(remaining, 0, "bounded child readiness handshake timed out")
                readable, _, _ = select.select([process.stdout], [], [], remaining)
                self.assertTrue(readable, "bounded child readiness handshake timed out")
                output.extend(os.read(process.stdout.fileno(), min(4096, evidence.MAX_GROUP_OBSERVATION_BYTES + 1 - len(output))))
            self.assertLessEqual(len(output), evidence.MAX_GROUP_OBSERVATION_BYTES)
            ready = output.decode("utf-8").splitlines()[0]
            self.assertIn("child-ready:", ready)
            fields = ready.split(":")
            child_pid = int(fields[1])
            self.assertEqual(int(fields[2]), process.pid)
            self.assertEqual(fields[3], "child-ready")
            self.assertEqual(int(fields[4]), child_pid)
            self.assertEqual(int(fields[5]), process.pid)
            self.assertTrue(
                (termination := evidence._terminate_owned_process(
                    process, time.monotonic, os.killpg, time.monotonic() + 15
                ))["cleanup_complete"],
                json.dumps(termination, sort_keys=True),
            )
            diagnostic = json.dumps(
                {
                    "child_pid": child_pid,
                    "child_pgid": process.pid,
                    "termination": termination,
                },
                sort_keys=True,
            )
            self.assertTrue(termination["kill_sent"], diagnostic)
            self.assertTrue(termination["leader_reaped"], diagnostic)
            self.assertIn(termination["group_state"], {"absent", "zombie_only"}, diagnostic)
            signal_names = [item["signal"] for item in termination["signal_results"]]
            expected_signals = ["SIGTERM", "probe"]
            if termination["kill_sent"]:
                expected_signals.append("SIGKILL")
            expected_signals.extend(["probe"] * (len(termination["observations"]) - 1))
            self.assertEqual(signal_names, expected_signals, diagnostic)
            parent_output = bytearray(output)
            parent_read_deadline = time.monotonic() + 1
            while len(parent_output) <= evidence.MAX_GROUP_OBSERVATION_BYTES:
                remaining = parent_read_deadline - time.monotonic()
                if remaining <= 0:
                    break
                readable, _, _ = select.select([process.stdout], [], [], remaining)
                if not readable:
                    break
                chunk = os.read(
                    process.stdout.fileno(),
                    min(4096, evidence.MAX_GROUP_OBSERVATION_BYTES + 1 - len(parent_output)),
                )
                if not chunk:
                    break
                parent_output.extend(chunk)
            self.assertIn("parent-terminated", parent_output.decode("utf-8"), diagnostic)
            self.assertEqual(len(termination["observations"]) <= evidence.MAX_GROUP_OBSERVATIONS, True)
        finally:
            if termination is None and process.poll() is None:
                termination = evidence._terminate_owned_process(
                    process, time.monotonic, os.killpg, time.monotonic() + 15
                )
            if process.stdout is not None:
                process.stdout.close()
            if child_pid is not None and termination is not None:
                state = termination.get("group_state")
                self.assertIn(state, {"absent", "zombie_only"}, json.dumps(termination, sort_keys=True))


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

    def test_task_parser_accepts_repeated_bare_headers_and_records_exact_lines(self):
        task = ":meetings-shared:linkDebugFrameworkIosSimulatorArm64"
        log_text = "\n".join(
            [
                f"> Task {evidence.EXPECTED_TASKS[0]}",
                f"> Task {task}",
                "w: repeated framework operation header from an earlier output batch",
                "> Task :meetings-sdk:iosSimulatorArm64Test",
                "> Task :meetings-sdk:compileKotlinIosSimulatorArm64",
                f"> Task {task}",
                "BUILD SUCCESSFUL in 3m 10s",
            ]
        )
        parsed = evidence._parse_task_log(log_text)
        self.assertEqual(parsed["tasks"], {required: "EXECUTED" for required in evidence.EXPECTED_TASKS})
        self.assertEqual(
            [record for record in parsed["task_headers"] if record["task"] == task],
            [
                {"task": task, "suffix": "", "line_number": 2},
                {"task": task, "suffix": "", "line_number": 6},
            ],
        )
        evidence._verify_task_log(log_text, parsed)

    def test_task_parser_rejects_missing_prefix_collisions_and_every_suffix(self):
        base = [f"> Task {task}" for task in evidence.EXPECTED_TASKS]
        adverse_suffixes = (
            "FAILED",
            "SKIPPED",
            "NO-SOURCE",
            "UP-TO-DATE",
            "FROM-CACHE",
            "UNKNOWN-OUTCOME",
        )
        for suffix in adverse_suffixes:
            for position in ("before", "after"):
                lines = list(base)
                index = evidence.EXPECTED_TASKS.index(":meetings-sdk:iosSimulatorArm64Test")
                if position == "before":
                    lines[index] = f"> Task :meetings-sdk:iosSimulatorArm64Test {suffix}"
                else:
                    lines[index] += f"\n> Task :meetings-sdk:iosSimulatorArm64Test {suffix}"
                lines.append("BUILD SUCCESSFUL in 1s")
                with self.subTest(suffix=suffix, position=position):
                    parsed = evidence._parse_task_log("\n".join(lines))
                    with self.assertRaises(evidence.EvidenceError):
                        evidence._verify_task_log("\n".join(lines), parsed)

        missing = "\n".join([*base[:-1], "BUILD SUCCESSFUL in 1s"])
        collision = "\n".join(
            [*base[:-1], "> Task :meetings-sdk:iosSimulatorArm64TestExtra", "BUILD SUCCESSFUL in 1s"]
        )
        for log_text in (missing, collision):
            with self.subTest(log_text=log_text), self.assertRaises(evidence.EvidenceError):
                evidence._verify_task_log(log_text, evidence._parse_task_log(log_text))

    def test_task_parser_requires_one_successful_terminal_summary_and_zero_exit(self):
        tasks = [f"> Task {task}" for task in evidence.EXPECTED_TASKS]
        variants = (
            "\n".join(tasks),
            "\n".join([*tasks, "BUILD FAILED in 1s"]),
            "\n".join([*tasks, "BUILD SUCCESSFUL in 1s", "BUILD SUCCESSFUL in 2s"]),
            "\n".join([*tasks, "BUILD SUCCESSFUL without duration"]),
            "\n".join([*tasks, "BUILD SUCCESSFUL in 1s", f"> Task {evidence.EXPECTED_TASKS[0]}"]),
            "\n".join([*tasks, "BUILD SUCCESSFUL in 1s", "warning after build summary"]),
        )
        for log_text in variants:
            parsed = evidence._parse_task_log(log_text)
            with self.subTest(log_text=log_text), self.assertRaises(evidence.EvidenceError):
                evidence._verify_task_log(log_text, parsed)

    def test_task_parser_accepts_only_the_ordered_optional_success_footer(self):
        prefix = "\n".join(f"> Task {task}" for task in evidence.EXPECTED_TASKS)
        accepted = (
            "BUILD SUCCESSFUL in 1s",
            "BUILD SUCCESSFUL in 1s\n\n",
            "BUILD SUCCESSFUL in 1s\n43 actionable tasks: 43 executed",
            "BUILD SUCCESSFUL in 1s\n\nConfiguration cache entry stored.\n",
            "BUILD SUCCESSFUL in 1s\n43 actionable tasks: 43 executed\nConfiguration cache entry stored.\n\n",
        )
        for summary in accepted:
            log_text = f"{prefix}\n{summary}"
            parsed = evidence._parse_task_log(log_text)
            with self.subTest(summary=summary):
                self.assertTrue(parsed["build_summary_terminal"])
                evidence._verify_task_log(log_text, parsed)

        rejected = (
            "43 actionable tasks: 43 executed\n43 actionable tasks: 43 executed",
            "Configuration cache entry stored.\n43 actionable tasks: 43 executed",
            "43 actionable tasks: 43 executed\nConfiguration cache entry stored.\nConfiguration cache entry stored.",
            "0 actionable tasks: 0 executed",
            "43 actionable tasks: 42 executed",
            "43 actionable tasks: 43 executed.",
            "43 actionable tasks: 43 executed\n2 tasks failed",
            "Configuration cache entry reused.",
            "unknown Gradle output",
            "> Task :unrelated:lateTask",
            f"> Task {evidence.EXPECTED_TASKS[0]}",
            "BUILD SUCCESSFUL in 1s\nBUILD SUCCESSFUL in 2s",
            "BUILD SUCCESSFUL in 1s\nBUILD FAILED in 2s",
            "BUILD SUCCESSFUL without duration",
        )
        for footer in rejected:
            log_text = f"{prefix}\nBUILD SUCCESSFUL in 1s\n{footer}"
            parsed = evidence._parse_task_log(log_text)
            with self.subTest(footer=footer):
                self.assertFalse(parsed["build_summary_terminal"])
                with self.assertRaises(evidence.EvidenceError):
                    evidence._verify_task_log(log_text, parsed)

    def test_failed_duplicate_header_cannot_be_masked_by_bare_header(self):
        task = ":meetings-sdk:iosSimulatorArm64Test"
        log_text = "\n".join(
            [
                *(f"> Task {required}" for required in evidence.EXPECTED_TASKS[:-1]),
                f"> Task {task}",
                f"> Task {task} FAILED",
                "BUILD SUCCESSFUL in 1s",
            ]
        )
        parsed = evidence._parse_task_log(log_text)
        self.assertEqual(parsed["tasks"][task], "ADVERSE_OR_UNKNOWN")
        with self.assertRaises(evidence.EvidenceError):
            evidence._verify_task_log(log_text, parsed)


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

        temporary, root = report_tree(expected_xml())
        xml_path = next((root / "xml").glob("TEST-*.xml"))
        xml_path.write_bytes(
            ('<!DOCTYPE testsuite><' + expected_xml()[1:]).encode("utf-16")
        )
        with temporary, self.assertRaises(evidence.EvidenceError):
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

    def test_sw_vers_parser_accepts_only_exact_fields_with_ascii_separator_variation(self):
        accepted = (
            "ProductName:\t\tmacOS\nProductVersion:\t\t15.7.1\nBuildVersion:\t\t24H241\n",
            "ProductName:\tmacOS\nProductVersion:\t15.7.1\nBuildVersion:\t24H241\n",
            "ProductName:   macOS   \nProductVersion:\t 15.7.1 \t\nBuildVersion: 24H241\n",
            "ProductName: \tmacOS\nProductVersion: 15.7.1\t\nBuildVersion:\t24H241\r\n",
            "\r\nProductName:  macOS\r\n\r\nProductVersion:\t15.7.1\r\nBuildVersion: 24H241\r\n",
        )
        for sample in accepted:
            temporary = tempfile.TemporaryDirectory()
            root = Path(temporary.name) / "payload"
            root.mkdir()
            with temporary, self.subTest(sample=sample):
                make_complete_payload(root, expected_xml())
                (root / "logs" / "sw_vers.log").write_text(sample, encoding="utf-8")
                reseal_payload(root)
                self.assertTrue(evidence._verify_directory(root)["passed"])

        rejected = (
            "ProductName: macOSX\nProductVersion: 15.7.1\nBuildVersion: 24H241\n",
            "ProductName: macOS\nProductVersion: 15.7.10\nBuildVersion: 24H241\n",
            "ProductName: macOS\nProductVersion: 15.7.1-extra\nBuildVersion: 24H241\n",
            "ProductName: macOS\nProductName: macOS\nProductVersion: 15.7.1\nBuildVersion: 24H241\n",
            "ProductName: macOS\nProductName: Linux\nProductVersion: 15.7.1\nBuildVersion: 24H241\n",
            "ProductName: macOS\nBuildVersion: 24H241\n",
            "ProductName: macOS\nProductVersion: 15.7.1\n",
            "ProductName: macOS\nProductVersion: 15.7.1\nBuildVersion: 24H241\nUnknown: value\n",
            "ProductName:\t\nProductVersion: 15.7.1\nBuildVersion: 24H241\n",
            "ProductName: macOS extra\nProductVersion: 15.7.1\nBuildVersion: 24H241\n",
            "ProductName : macOS\nProductVersion: 15.7.1\nBuildVersion: 24H241\n",
        )
        for sample in rejected:
            temporary = tempfile.TemporaryDirectory()
            root = Path(temporary.name) / "payload"
            root.mkdir()
            with temporary, self.subTest(sample=sample):
                make_complete_payload(root, expected_xml())
                (root / "logs" / "sw_vers.log").write_text(sample, encoding="utf-8")
                reseal_payload(root)
                with self.assertRaises(evidence.EvidenceError):
                    evidence._verify_directory(root)

    def test_already_booted_simulator_has_explicit_valid_readiness_evidence(self):
        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name) / "payload"
        root.mkdir()
        with temporary:
            make_complete_payload(root, expected_xml())
            environment_path = root / "environment.json"
            environment = json.loads(environment_path.read_text(encoding="utf-8"))
            environment["simulator"]["state_before_boot"] = "Booted"
            environment["admission"] = admission_record("Booted")
            environment_path.write_text(json.dumps(environment), encoding="utf-8")
            (root / "logs" / "simulator-admission.log").write_text(
                json.dumps(environment["admission"], sort_keys=True),
                encoding="utf-8",
            )
            devices_path = root / "logs" / "simctl-devices.log"
            devices = json.loads(devices_path.read_text(encoding="utf-8"))
            devices["devices"]["com.apple.CoreSimulator.SimRuntime.iOS-26-0"][0]["state"] = "Booted"
            devices_path.write_text(json.dumps(devices), encoding="utf-8")
            reseal_payload(root)
            self.assertTrue(evidence._verify_directory(root)["passed"])

    def test_readiness_metadata_and_post_state_are_mandatory_and_recomputed(self):
        for mode in (
            "missing_record",
            "incomplete",
            "missing_bootstatus",
            "over_budget",
            "wrong_udid",
            "not_booted_after_admission",
            "contradictory_already_booted",
        ):
            temporary = tempfile.TemporaryDirectory()
            root = Path(temporary.name) / "payload"
            root.mkdir()
            with temporary, self.subTest(mode=mode):
                make_complete_payload(root, expected_xml())
                admission_path = root / "logs" / "simulator-admission.log"
                environment_path = root / "environment.json"
                environment = json.loads(environment_path.read_text(encoding="utf-8"))
                if mode == "missing_record":
                    admission_path.unlink()
                else:
                    admission = json.loads(admission_path.read_text(encoding="utf-8"))
                    if mode == "incomplete":
                        admission["status"] = "admission_incomplete"
                        environment["status"] = "admission_incomplete"
                    elif mode == "missing_bootstatus":
                        admission["phases"]["bootstatus"]["status"] = "not_attempted"
                    elif mode == "over_budget":
                        admission["elapsed_seconds"] = evidence.ADMISSION_BUDGET_SECONDS + 1
                    elif mode == "wrong_udid":
                        admission["udid"] = "00000000-0000-0000-0000-000000000002"
                    elif mode == "not_booted_after_admission":
                        devices_path = root / "logs" / "simctl-devices-after.log"
                        devices = json.loads(devices_path.read_text(encoding="utf-8"))
                        devices["devices"]["com.apple.CoreSimulator.SimRuntime.iOS-26-0"][0]["state"] = "Shutdown"
                        devices_path.write_text(json.dumps(devices), encoding="utf-8")
                    elif mode == "contradictory_already_booted":
                        admission["already_booted"] = True
                    admission_path.write_text(json.dumps(admission, sort_keys=True), encoding="utf-8")
                    environment["admission"] = admission
                environment_path.write_text(json.dumps(environment), encoding="utf-8")
                reseal_payload(root)
                with self.assertRaises(evidence.EvidenceError):
                    evidence._verify_directory(root)

    def test_admission_failure_phase_and_log_bytes_are_recomputed(self):
        for mode in (
            "wrong_first_failed_phase",
            "missing_success_bytes",
            "wrong_success_bytes",
            "bytes_for_unattempted_phase",
        ):
            temporary = tempfile.TemporaryDirectory()
            root = Path(temporary.name) / "payload"
            root.mkdir()
            with temporary, self.subTest(mode=mode):
                make_complete_payload(root, expected_xml())
                admission_path = root / "logs" / "simulator-admission.log"
                environment_path = root / "environment.json"
                admission = json.loads(admission_path.read_text(encoding="utf-8"))
                if mode == "wrong_first_failed_phase":
                    admission["first_failed_phase"] = "post_state"
                elif mode == "missing_success_bytes":
                    admission["phases"]["bootstatus"].pop("log_bytes")
                elif mode == "wrong_success_bytes":
                    admission["phases"]["bootstatus"]["log_bytes"] += 1
                else:
                    admission["phases"]["failure_devices"]["log_bytes"] = 0
                admission_path.write_text(json.dumps(admission, sort_keys=True), encoding="utf-8")
                environment = json.loads(environment_path.read_text(encoding="utf-8"))
                environment["admission"] = admission
                environment_path.write_text(json.dumps(environment), encoding="utf-8")
                reseal_payload(root)
                with self.assertRaises(evidence.EvidenceError):
                    evidence._verify_directory(root)

    def test_failed_admission_collection_preserves_diagnostics_and_stays_nonpassing(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            factory = FakeSimctlFactory(FakeClock(), hang_phases={"bootstatus"})
            logs = root / "logs"
            logs.mkdir()
            (logs / "simctl-runtimes.log").write_text(
                json.dumps({"runtimes": simulator_inventory("Shutdown")["runtimes"]}),
                encoding="utf-8",
            )
            (root / "metadata").mkdir()
            admission = evidence._run_simulator_admission(
                selected_simulator(),
                logs,
                root / "metadata" / "admission.json",
                process_factory=factory,
                monotonic=factory.clock.monotonic,
                utc_now=factory.clock.utc_now,
                kill_group=factory.kill_group,
            )
            input_dir = root / "input"
            output = root / "payload"
            xml = input_dir / "xml"
            xml.mkdir(parents=True)
            identity_path = input_dir / "identity.json"
            environment_path = input_dir / "environment.json"
            task_log = input_dir / "missing-gradle.log"
            identity_path.write_text(json.dumps(valid_identity()), encoding="utf-8")
            environment_path.write_text(
                json.dumps(
                    {
                        "schema_version": 3,
                        "status": admission["status"],
                        "simulator": selected_simulator(),
                        "admission": admission,
                    }
                ),
                encoding="utf-8",
            )
            github_output = root / "github-output"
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
                    "exit_code": 125,
                    "simulator_udid": SIMULATOR_UUID,
                    "started_at": "",
                    "completed_at": "",
                },
            )()
            with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(github_output)}):
                evidence.collect(args)

            collected = json.loads(
                (output / "logs" / "simulator-admission.log").read_text(encoding="utf-8")
            )
            self.assertEqual(collected, admission)
            self.assertEqual(
                (output / "logs" / "simctl-devices-failure.log").read_bytes(),
                (logs / "simctl-devices-failure.log").read_bytes(),
            )
            evidence._verify_admission_diagnostics(
                output / "logs", collected, collected["phases"]
            )
            self.assertIn("validation_passed=false", github_output.read_text(encoding="utf-8"))
            self.assertFalse(json.loads((output / "cases.json").read_text(encoding="utf-8"))["passed"])

    def test_failed_admission_cannot_be_promoted_by_valid_binary_tasks_or_xml(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            make_complete_payload(source, expected_xml())
            admission_path = source / "logs" / "simulator-admission.log"
            environment_path = source / "environment.json"
            admission = json.loads(admission_path.read_text(encoding="utf-8"))
            admission["status"] = "timed_out"
            admission["first_failed_phase"] = "bootstatus"
            admission["phases"]["bootstatus"]["status"] = "timed_out"
            admission["phases"]["bootstatus"]["exit_code"] = None
            admission["phases"]["bootstatus"]["reason"] = "synthetic timeout"
            admission["phases"]["post_state"]["status"] = "not_attempted"
            admission["phases"]["post_state"]["log_bytes"] = None
            (source / "logs" / "simctl-devices-after.log").unlink()
            admission_path.write_text(json.dumps(admission, sort_keys=True), encoding="utf-8")
            environment = json.loads(environment_path.read_text(encoding="utf-8"))
            environment["status"] = "timed_out"
            environment["admission"] = admission
            environment_path.write_text(json.dumps(environment), encoding="utf-8")
            task_log = source / "logs" / "gradle-apple.log"
            outcomes = json.loads((source / "outcomes.json").read_text(encoding="utf-8"))
            github_output = root / "github-output"
            output = root / "collected"
            args = type(
                "Args",
                (),
                {
                    "output": output,
                    "identity": source / "identity.json",
                    "environment": environment_path,
                    "task_log": task_log,
                    "log_dir": source / "logs",
                    "xml_dir": source / "xml",
                    "exit_code": 0,
                    "simulator_udid": SIMULATOR_UUID,
                    "started_at": outcomes["started_at"],
                    "completed_at": outcomes["completed_at"],
                },
            )()
            with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(github_output)}):
                evidence.collect(args)

            self.assertTrue(json.loads((output / "cases.json").read_text(encoding="utf-8"))["passed"])
            self.assertTrue(
                json.loads((output / "environment.json").read_text(encoding="utf-8"))[
                    "test_binary"
                ]["sha256"]
            )
            self.assertIn("validation_passed=false", github_output.read_text(encoding="utf-8"))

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
            ("\n".join([*(f"> Task {task}" for task in evidence.EXPECTED_TASKS), "BUILD SUCCESSFUL in 1s"]), 1),
        ):
            temporary = tempfile.TemporaryDirectory()
            root = Path(temporary.name) / "payload"
            root.mkdir()
            with temporary:
                make_complete_payload(root, expected_xml(), task_log, exit_code)
                with self.assertRaises(evidence.EvidenceError):
                    evidence._verify_directory(root)

    def test_header_occurrences_and_build_summary_are_recomputed_from_raw_log(self):
        for field, mutate in (
            ("task_headers", lambda value: value[0].update({"line_number": 999})),
            ("task_headers", lambda value: value[0].update({"suffix": "FAILED"})),
            ("build_summaries", lambda value: value[0].update({"line_number": 999})),
            ("build_footer", lambda value: value[0].update({"line_number": 999})),
            ("build_footer", lambda value: value[0].update({"text": "1 actionable tasks: 1 executed"})),
            ("tasks", lambda value: value.update({evidence.EXPECTED_TASKS[0]: "MISSING"})),
            ("task_headers_after_summary", lambda value: not value),
        ):
            temporary = tempfile.TemporaryDirectory()
            root = Path(temporary.name) / "payload"
            root.mkdir()
            with temporary, self.subTest(field=field):
                make_complete_payload(root, expected_xml())
                outcomes_path = root / "outcomes.json"
                outcomes = json.loads(outcomes_path.read_text(encoding="utf-8"))
                changed = mutate(outcomes[field])
                if changed is not None:
                    outcomes[field] = changed
                outcomes_path.write_text(json.dumps(outcomes), encoding="utf-8")
                reseal_payload(root)
                with self.assertRaises(evidence.EvidenceError):
                    evidence._verify_directory(root)

    def test_binary_proof_rejects_wrong_arch_platform_load_commands_and_exit(self):
        observed_apple_output = (
            "Load command 10\n"
            "      cmd LC_BUILD_VERSION\n"
            "  cmdsize 32\n"
            " platform IOSSIMULATOR\n"
            "    minos 14.0\n"
            "      sdk 26.0\n"
            "   ntools 1\n"
            "     tool LD\n"
            "  version 1221.4\n"
        )
        observed_temporary = tempfile.TemporaryDirectory()
        observed_root = Path(observed_temporary.name) / "payload"
        observed_root.mkdir()
        with observed_temporary:
            make_complete_payload(observed_root, expected_xml())
            (observed_root / "logs" / "test-binary-build.log").write_text(
                observed_apple_output, encoding="utf-8"
            )
            reseal_payload(observed_root)
            self.assertTrue(evidence._verify_directory(observed_root)["passed"])

        variants = (
            ("x86_64\n", binary_build(), None),
            ("arm64 x86_64\n", binary_build(), None),
            ("arm64\n", binary_build("IOS"), None),
            ("arm64\n", binary_build("MACOS"), None),
            ("arm64\n", binary_build("IOSSIMULATOR EXTRA"), None),
            ("arm64\n", binary_build(tools="tool LD\n"), None),
            ("arm64\n", binary_build(tools="tool LD\nversion 1.2\nextra field\n"), None),
            ("arm64\n", binary_build(tools="tool UNKNOWN\nversion 1.2\n"), None),
            ("arm64\n", binary_build(tools="tool LD\nversion unknown\n"), None),
            ("arm64\n", "Load command 0\n cmd LC_SEGMENT_64\n platform IOSSIMULATOR\n minos 18.0\n sdk 26.0\n", None),
            ("arm64\n", binary_build() + binary_build().replace("Load command 0", "Load command 1"), None),
            ("", binary_build(), None),
            ("arm64\n", "unrecognized vtool output\n", None),
            ("arm64\n", binary_build(), {"lipo": {"tool_path": "/Applications/Xcode/usr/bin/lipo", "exit_code": 2}}),
            ("arm64\n", binary_build(), {"vtool": {"tool_path": "/Applications/Xcode/usr/bin/vtool", "exit_code": 1}}),
        )
        for archs, build, inspections in variants:
            temporary = tempfile.TemporaryDirectory()
            root = Path(temporary.name) / "payload"
            root.mkdir()
            with temporary, self.subTest(archs=archs, build=build[:40]):
                make_complete_payload(root, expected_xml())
                (root / "logs" / "test-binary-archs.log").write_text(archs, encoding="utf-8")
                (root / "logs" / "test-binary-build.log").write_text(build, encoding="utf-8")
                if inspections:
                    identity = binary_identity()
                    identity["inspections"].update(inspections)
                    (root / "logs" / "test-binary-identity.log").write_text(json.dumps(identity), encoding="utf-8")
                    environment = json.loads((root / "environment.json").read_text(encoding="utf-8"))
                    environment["test_binary"] = identity
                    (root / "environment.json").write_text(json.dumps(environment), encoding="utf-8")
                reseal_payload(root)
                with self.assertRaises(evidence.EvidenceError):
                    evidence._verify_directory(root)

    def test_binary_proof_rejects_invalid_identity_and_legacy_schema(self):
        variants = []
        for field, value in (
            ("path", "../test.kexe"),
            ("sha256", "not-a-hash"),
            ("size", 0),
        ):
            identity = binary_identity()
            identity[field] = value
            variants.append(identity)
        identity = binary_identity()
        identity["inspections"]["lipo"]["exit_code"] = 2
        variants.append(identity)
        for identity in variants:
            temporary = tempfile.TemporaryDirectory()
            root = Path(temporary.name) / "payload"
            root.mkdir()
            with temporary:
                make_complete_payload(root, expected_xml())
                (root / "logs" / "test-binary-identity.log").write_text(json.dumps(identity), encoding="utf-8")
                environment = json.loads((root / "environment.json").read_text(encoding="utf-8"))
                environment["test_binary"] = identity
                (root / "environment.json").write_text(json.dumps(environment), encoding="utf-8")
                reseal_payload(root)
                with self.assertRaises(evidence.EvidenceError):
                    evidence._verify_directory(root)

        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name) / "payload"
        root.mkdir()
        with temporary:
            make_complete_payload(root, expected_xml())
            environment = json.loads((root / "environment.json").read_text(encoding="utf-8"))
            environment["schema_version"] = 1
            environment.pop("test_binary")
            (root / "environment.json").write_text(json.dumps(environment), encoding="utf-8")
            (root / "logs" / "simulator-uname.log").write_text("arm64", encoding="utf-8")
            for name in ("test-binary-identity.log", "test-binary-archs.log", "test-binary-build.log"):
                (root / "logs" / name).unlink()
            reseal_payload(root)
            with self.assertRaises(evidence.EvidenceError):
                evidence._verify_directory(root)

    def test_binary_proof_checks_source_file_hash_size_and_symlink(self):
        for mode in ("valid", "missing", "hash", "size", "symlink"):
            temporary = tempfile.TemporaryDirectory()
            root = Path(temporary.name)
            source = root / "source"
            binary = source / evidence.TEST_BINARY_PATH
            binary.parent.mkdir(parents=True)
            binary.write_bytes(TEST_BINARY)
            binary.chmod(0o755)
            logs = root / "logs"
            logs.mkdir()
            identity = binary_identity()
            if mode == "missing":
                binary.unlink()
            elif mode == "hash":
                identity["sha256"] = "0" * 64
            elif mode == "size":
                identity["size"] += 1
            elif mode == "symlink":
                target = root / "target.kexe"
                target.write_bytes(TEST_BINARY)
                binary.unlink()
                try:
                    binary.symlink_to(target)
                except OSError:
                    self.skipTest("symlink creation unavailable")
            (logs / "test-binary-identity.log").write_text(json.dumps(identity), encoding="utf-8")
            (logs / "test-binary-archs.log").write_text("arm64\n", encoding="utf-8")
            (logs / "test-binary-build.log").write_text(binary_build(), encoding="utf-8")
            with temporary, self.subTest(mode=mode):
                if mode == "valid":
                    evidence._verify_binary_evidence(logs, {"schema_version": 3, "test_binary": identity}, source)
                else:
                    with self.assertRaises(evidence.EvidenceError):
                        evidence._verify_binary_evidence(logs, {"schema_version": 3, "test_binary": identity}, source)

    def test_binary_metadata_must_match_raw_identity_log(self):
        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name) / "payload"
        root.mkdir()
        with temporary:
            make_complete_payload(root, expected_xml())
            environment = json.loads((root / "environment.json").read_text(encoding="utf-8"))
            environment["test_binary"]["sha256"] = "0" * 64
            (root / "environment.json").write_text(json.dumps(environment), encoding="utf-8")
            reseal_payload(root)
            with self.assertRaisesRegex(evidence.EvidenceError, "differs from raw identity"):
                evidence._verify_directory(root)

    def test_xml_and_binary_are_independently_mandatory(self):
        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name) / "payload"
        root.mkdir()
        with temporary:
            make_complete_payload(root, expected_xml())
            for name in ("test-binary-identity.log", "test-binary-archs.log", "test-binary-build.log"):
                (root / "logs" / name).unlink()
            environment = json.loads((root / "environment.json").read_text(encoding="utf-8"))
            environment.pop("test_binary")
            (root / "environment.json").write_text(json.dumps(environment), encoding="utf-8")
            reseal_payload(root)
            with self.assertRaises(evidence.EvidenceError):
                evidence._verify_directory(root)

        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name) / "payload"
        root.mkdir()
        with temporary:
            make_complete_payload(root, expected_xml().replace("refreshTokenBody_serializesCorrectly", "missingRequiredCase"))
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

    def test_collection_does_not_authorize_run_without_terminal_build_summary(self):
        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name)
        logs = root / "logs"
        xml = root / "xml"
        logs.mkdir()
        xml.mkdir()
        identity_path = root / "identity.json"
        environment_path = root / "environment.json"
        task_log = logs / "gradle-apple.log"
        output = root / "payload"
        github_output = root / "github-output"
        identity_path.write_text(json.dumps(valid_identity()), encoding="utf-8")
        environment_path.write_text(
            json.dumps({"simulator": {"udid": SIMULATOR_UUID}}), encoding="utf-8"
        )
        task_log.write_text(
            "\n".join(f"> Task {task}" for task in evidence.EXPECTED_TASKS),
            encoding="utf-8",
        )
        (xml / "TEST-suite.xml").write_text(expected_xml(), encoding="utf-8")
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
            self.assertTrue(json.loads((output / "cases.json").read_text(encoding="utf-8"))["passed"])
            self.assertIn("validation_passed=false", github_output.read_text(encoding="utf-8"))


class WorkflowBinaryInvocationTests(unittest.TestCase):
    def test_binary_step_uses_sibling_ci_helper_and_propagates_verifier_failures(self):
        workflow_path = Path(__file__).resolve().parent.parent / "workflows" / "apple-sdk-exact-head.yml"
        workflow_lines = workflow_path.read_text(encoding="utf-8").splitlines()
        step_name = "      - name: Prove SDK test executable architecture and platform"
        step_starts = [index for index, line in enumerate(workflow_lines) if line == step_name]
        self.assertEqual(len(step_starts), 1)
        step_start = step_starts[0]
        step_end = next(
            (
                index
                for index in range(step_start + 1, len(workflow_lines))
                if workflow_lines[index].startswith("      - name: ")
            ),
            len(workflow_lines),
        )
        step_lines = workflow_lines[step_start:step_end]
        working_directories = [
            line.removeprefix("        working-directory: ")
            for line in step_lines
            if line.startswith("        working-directory: ")
        ]
        self.assertEqual(working_directories, ["source"])

        command_starts = [
            index
            for index, line in enumerate(step_lines)
            if line.startswith("          python3 -B ") and " verify-binary " in line
        ]
        self.assertEqual(len(command_starts), 1)
        command_lines = [step_lines[command_starts[0]][10:]]
        while command_lines[-1].endswith("\\"):
            next_line = step_lines[command_starts[0] + len(command_lines)]
            self.assertTrue(next_line.startswith("            "))
            command_lines.append(next_line[12:])
        workflow_command = "\n".join(command_lines)
        helper_reference = '"$GITHUB_WORKSPACE/ci/.github/scripts/apple_sdk_evidence.py"'
        self.assertEqual(workflow_command.count(helper_reference), 1)
        self.assertIn('--source-root "$PWD"', workflow_command)
        path_check_starts = [
            index
            for index, line in enumerate(step_lines)
            if line.startswith("          TEST_BINARY=")
        ]
        self.assertEqual(len(path_check_starts), 1)
        path_check_lines = []
        for line in step_lines[path_check_starts[0]:]:
            if line.startswith("          "):
                path_check_lines.append(line[10:])
            if line.strip() == 'test "$binary_path" = "$PWD/$TEST_BINARY"':
                break
        self.assertEqual(path_check_lines[-1], 'test "$binary_path" = "$PWD/$TEST_BINARY"')
        self.assertIn('Path(sys.argv[1]).resolve(strict=True)', "\n".join(path_check_lines))

        if os.name == "nt":
            bash = Path("C:/Program Files/Git/bin/bash.exe")
        else:
            bash = Path("/bin/bash")
        self.assertTrue(bash.is_file(), f"required Bash executable is unavailable: {bash}")
        interpreter = shlex.quote(sys.executable.replace("\\", "/"))
        executable_command = workflow_command.replace("python3 -B", f"{interpreter} -B", 1)
        if os.name == "nt":
            path_check_lines = [
                line
                for line in path_check_lines
                if line not in {'test -x "$TEST_BINARY"', 'test "$binary_path" = "$PWD/$TEST_BINARY"'}
            ]
        executable_path_checks = "\n".join(path_check_lines).replace(
            "python3 -c", f"{interpreter} -c", 1
        ) + '\nprintf "%s\\n" "$binary_path"'
        complete_command = f"{executable_path_checks}\n{executable_command}"

        def run_command(command, source, workspace, evidence_root, path_prefix=None):
            environment = os.environ.copy()
            environment.update(
                {
                    "GITHUB_WORKSPACE": str(workspace),
                    "EVIDENCE_SOURCE": str(evidence_root),
                    "REALPATH_MARKER": str(workspace / "realpath invoked.marker"),
                }
            )
            if path_prefix is not None:
                environment["PATH"] = str(path_prefix) + os.pathsep + environment["PATH"]
            return subprocess.run(
                [str(bash), "-e", "-u", "-o", "pipefail", "-c", command],
                cwd=source,
                env=environment,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )

        with tempfile.TemporaryDirectory(prefix="apple workflow invocation ") as temporary:
            workspace = Path(temporary) / "workspace with spaces"
            ci = workspace / "ci"
            source = workspace / "source"
            base_evidence = workspace / "base evidence with spaces"
            ci_helper = ci / ".github" / "scripts" / "apple_sdk_evidence.py"
            ci_helper.parent.mkdir(parents=True)
            source.mkdir(parents=True)
            shutil.copyfile(Path(evidence.__file__), ci_helper)
            self.assertFalse((source / "ci").exists())
            self.assertIn(" ", str(workspace))

            binary = source / evidence.TEST_BINARY_PATH
            binary.parent.mkdir(parents=True)
            binary.write_bytes(TEST_BINARY)
            subprocess.run(
                [str(bash), "-c", 'chmod +x "$1"', "fixture", str(binary)],
                check=True,
                capture_output=True,
                text=True,
            )
            realpath_stub = workspace / "bin with spaces"
            realpath_stub.mkdir()
            realpath = realpath_stub / "realpath"
            realpath.write_text(
                '#!/bin/sh\n: > "$REALPATH_MARKER"\nexit 91\n',
                encoding="utf-8",
            )
            subprocess.run(
                [str(bash), "-c", 'chmod +x "$1"', "fixture", str(realpath)],
                check=True,
                capture_output=True,
                text=True,
            )
            base_evidence.mkdir()
            make_complete_payload(base_evidence, expected_xml())

            valid = run_command(complete_command, source, workspace, base_evidence, realpath_stub)
            self.assertEqual(
                valid.returncode,
                0,
                f"command={complete_command!r}\nstdout={valid.stdout!r}\nstderr={valid.stderr!r}",
            )
            self.assertEqual(Path(valid.stdout.splitlines()[0]), binary.resolve())
            self.assertFalse((workspace / "realpath invoked.marker").exists())

            old_relative_command = executable_command.replace(
                helper_reference, "ci/.github/scripts/apple_sdk_evidence.py"
            )
            old_relative = run_command(old_relative_command, source, workspace, base_evidence)
            self.assertNotEqual(old_relative.returncode, 0)

            cases = [
                "wrong_source_root",
                "missing_binary",
                "directory_binary",
                "mutated_binary",
                "invalid_path",
                "wrong_hash",
                "wrong_platform",
                "wrong_architecture",
            ]
            if os.name != "nt":
                cases.append("nonexecutable_binary")
            components = (
                "meetings-sdk",
                "build",
                "bin",
                "iosSimulatorArm64",
                "debugTest",
                "test.kexe",
            )
            cases.extend(f"symlink_{component}" for component in components)
            for case in cases:
                evidence_root = workspace / f"evidence {case}"
                shutil.copytree(base_evidence, evidence_root)
                if source.exists():
                    shutil.rmtree(source)
                source.mkdir()
                binary = source / evidence.TEST_BINARY_PATH
                binary.parent.mkdir(parents=True)
                binary.write_bytes(TEST_BINARY)
                subprocess.run(
                    [str(bash), "-c", 'chmod +x "$1"', "fixture", str(binary)],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                command = complete_command
                if case == "directory_binary":
                    binary.unlink()
                    binary.mkdir()
                elif case == "nonexecutable_binary":
                    binary.chmod(0o644)
                elif case.startswith("symlink_"):
                    component = case.removeprefix("symlink_")
                    component_path = source.joinpath(
                        *components[: components.index(component) + 1]
                    )
                    target = workspace / "outside-root targets" / component
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(component_path), str(target))
                    try:
                        component_path.symlink_to(
                            target,
                            target_is_directory=target.is_dir(),
                        )
                    except OSError:
                        self.skipTest("symlink creation unavailable")
                if case == "wrong_source_root":
                    command = command.replace(
                        '--source-root "$PWD"', '--source-root "$PWD/not-source"', 1
                    )
                elif case == "missing_binary":
                    binary.unlink()
                elif case == "mutated_binary":
                    binary.write_bytes(b"not the approved binary fixture")
                elif case in ("invalid_path", "wrong_hash"):
                    identity_path = evidence_root / "logs" / "test-binary-identity.log"
                    environment_path = evidence_root / "environment.json"
                    identity = json.loads(identity_path.read_text(encoding="utf-8"))
                    environment = json.loads(environment_path.read_text(encoding="utf-8"))
                    if case == "invalid_path":
                        identity["path"] = "../test.kexe"
                    else:
                        identity["sha256"] = "0" * 64
                    environment["test_binary"] = identity
                    identity_path.write_text(json.dumps(identity), encoding="utf-8")
                    environment_path.write_text(json.dumps(environment), encoding="utf-8")
                elif case == "wrong_platform":
                    build_path = evidence_root / "logs" / "test-binary-build.log"
                    build_path.write_text(
                        build_path.read_text(encoding="utf-8").replace(
                            "platform IOSSIMULATOR", "platform IOS"
                        ),
                        encoding="utf-8",
                    )
                elif case == "wrong_architecture":
                    (evidence_root / "logs" / "test-binary-archs.log").write_text(
                        "x86_64\n", encoding="utf-8"
                    )

                with self.subTest(case=case):
                    result = run_command(command, source, workspace, evidence_root, realpath_stub)
                    self.assertNotEqual(result.returncode, 0, result.stderr)
                    if case in {"invalid_path", "wrong_hash", "wrong_platform", "wrong_architecture", "mutated_binary", "wrong_source_root"}:
                        self.assertIn("evidence validation failed:", result.stderr)


if __name__ == "__main__":
    unittest.main()
