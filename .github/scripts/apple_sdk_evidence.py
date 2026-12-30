#!/usr/bin/env python3
"""Fail-closed collection and verification for exact-source Apple SDK runs."""

from __future__ import annotations

import argparse
import contextlib
import errno
import hashlib
import json
import os
import re
import select
import shutil
import subprocess
import signal
import stat
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Callable, Iterator

MAX_XML_FILES = 100
MAX_XML_FILE_BYTES = 10 * 1024 * 1024
MAX_XML_TOTAL_BYTES = 50 * 1024 * 1024
MAX_TESTCASES = 10_000
MAX_LOG_BYTES = 100 * 1024 * 1024
MAX_ADMISSION_LOG_BYTES = 10 * 1024 * 1024
MAX_ADMISSION_SUMMARY_BYTES = 8 * 1024
SCHEMA_VERSION = 3
TEST_BINARY_PATH = "meetings-sdk/build/bin/iosSimulatorArm64/debugTest/test.kexe"
SIMCTL = ("/usr/bin/xcrun", "simctl")
SIGKILL = getattr(signal, "SIGKILL", 9)
ADMISSION_BUDGET_SECONDS = 720
BOOT_TIMEOUT_SECONDS = 120
BOOTSTATUS_TIMEOUT_SECONDS = 480
POST_STATE_TIMEOUT_SECONDS = 30
DIAGNOSTIC_TIMEOUT_SECONDS = 15
SHUTDOWN_TIMEOUT_SECONDS = 30
TERMINATE_GRACE_SECONDS = 5
KILL_REAP_SECONDS = 5
PROCESS_POLL_SECONDS = 0.1
GROUP_OBSERVATION_TIMEOUT_SECONDS = 1
MAX_GROUP_OBSERVATION_BYTES = 64 * 1024
MAX_GROUP_MEMBERS = 128
MAX_GROUP_OBSERVATIONS = 3
LIVE_PROCESS_STATES = frozenset({"R", "S", "I", "T", "U"})
ADMISSION_PHASE_NAMES = (
    "boot",
    "bootstatus",
    "post_state",
    "failure_devices",
    "failure_runtimes",
)
PRIMARY_ADMISSION_PHASE_NAMES = ("boot", "bootstatus", "post_state")
EXPECTED_TASKS = (
    ":meetings-sdk:compileKotlinIosArm64",
    ":meetings-sdk:compileKotlinIosSimulatorArm64",
    ":meetings-shared:linkDebugFrameworkIosSimulatorArm64",
    ":meetings-sdk:iosSimulatorArm64Test",
)
EXPECTED_CASES = {
    "dev.whysoezzy.meetingssdk.models.ModelsSerializationTest": (
        "refreshTokenBody_serializesCorrectly",
        "adBlock_hasCorrectDefaults",
        "adBlock_withCommunities_hasCorrectData",
        "errorResponse_hasCorrectFields",
        "errorResponse_detailsDefaultToNull",
        "paginatedResponse_hasCorrectFields",
        "paginatedResponse_cursorDefaultsToNull",
        "meetingDto_deserialization_withoutNewFields_defaultsCorrect",
        "meetingDto_deserialization_withTimepadFields_mapsCorrectly",
        "meetingDto_deserialization_partialNewFields_defaultsMissing",
        "meetingDto_roundTrip_preservesAllPublicFieldsAndNestedValues",
        "meetingDto_deserialization_capacityDefaultsAndValuesArePreserved",
        "meetingDto_deserialization_preservesExplicitSourceValues",
        "meetingDto_deserialization_invalidRequiredValuesThrowSerializationException",
    ),
    "dev.whysoezzy.meetings.data.mapper.MeetingDtoMapperTest": (
        "meetingDto_toDomain_mapsInternalMeetingCorrectly",
        "meetingDto_toDomain_internalMeeting_hasLocation",
        "meetingDto_toDomain_timepadMeeting_mapsCorrectly",
        "meetingDto_jsonToDomain_preservesExplicitMetadataAndTimeDate",
        "meetingDto_jsonToDomain_omittedMetadataDefaultsCorrectly",
        "meetingDto_toDomain_timepadOnlineMeeting_noLocation",
        "meetingDto_toDomain_timepadMeeting_nullHostAndEmptyParticipants",
        "meetingDto_toDomain_nullHostsAndNonEmptyParticipants_preservesConversions",
        "meetingDto_toDomain_offlineMeetingWithoutCoordinates_noLocation",
        "meetingDto_toDomain_onlineMeetingWithCoordinates_noLocation",
        "meetingDto_defaults_sourceIsInternal",
        "meetingDto_toDomain_capacityNull_defaultsToZero",
        "meetingDto_toDomain_mapsPersonHost",
        "meetingDto_toDomain_mapsCommunityHost",
        "meetingStatus_stringMapping_isCorrect",
    ),
}
EXPECTED_COUNT = sum(map(len, EXPECTED_CASES.values()))
TASK_LINE = re.compile(
    r"^> Task (?P<task>:[A-Za-z0-9_:.-]+)(?: (?P<suffix>.*))?$"
)
BUILD_SUMMARY_LINE = re.compile(r"^BUILD (?P<status>SUCCESSFUL|FAILED) in .+$")
SW_VERS_FIELD_LINE = re.compile(r"^(?P<key>[A-Za-z]+):[ \t]+(?P<value>[^ \t]+)[ \t]*$")
ACTIONABLE_TASKS_LINE = re.compile(
    r"^(?P<count>[0-9]+) actionable tasks: (?P=count) executed$"
)
XML_FILE = re.compile(r"TEST-[A-Za-z0-9_.-]+\.xml$")
SIMULATOR_UDID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
PAYLOAD_FILES = {
    "identity.json",
    "environment.json",
    "outcomes.json",
    "cases.json",
    "SHA256SUMS",
}


class EvidenceError(ValueError):
    """Raised when evidence is absent, malformed, unsafe, or inconsistent."""


def _json_file(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise EvidenceError(f"cannot read JSON input: {path.name}") from error


def _write_json(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _atomic_write_json(path: Path, data: object) -> None:
    if path.parent.is_symlink() or not path.parent.is_dir() or path.is_symlink():
        raise EvidenceError(f"unsafe admission metadata path: {path.name}")
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary_path = Path(stream.name)
            stream.write(json.dumps(data, indent=2, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
    except OSError as error:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        raise EvidenceError(f"cannot persist admission metadata: {path.name}") from error


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _phase_specs(udid: str) -> dict[str, dict[str, object]]:
    return {
        "boot": {
            "argv": [*SIMCTL, "boot", udid],
            "log": "simulator-boot.log",
            "timeout_seconds": BOOT_TIMEOUT_SECONDS,
        },
        "bootstatus": {
            "argv": [*SIMCTL, "bootstatus", udid, "-b"],
            "log": "simulator-bootstatus.log",
            "timeout_seconds": BOOTSTATUS_TIMEOUT_SECONDS,
        },
        "post_state": {
            "argv": [*SIMCTL, "list", "devices", "available", "--json"],
            "log": "simctl-devices-after.log",
            "timeout_seconds": POST_STATE_TIMEOUT_SECONDS,
        },
        "failure_devices": {
            "argv": [*SIMCTL, "list", "devices", "available", "--json"],
            "log": "simctl-devices-failure.log",
            "timeout_seconds": DIAGNOSTIC_TIMEOUT_SECONDS,
        },
        "failure_runtimes": {
            "argv": [*SIMCTL, "list", "runtimes", "--json"],
            "log": "simctl-runtimes-failure.log",
            "timeout_seconds": DIAGNOSTIC_TIMEOUT_SECONDS,
        },
        "shutdown": {
            "argv": [*SIMCTL, "shutdown", udid],
            "log": "simulator-shutdown.log",
            "timeout_seconds": SHUTDOWN_TIMEOUT_SECONDS,
        },
    }


def _kill_process_group(pid: int, signum: int) -> None:
    os.killpg(pid, signum)


def _phase_record(name: str, spec: dict[str, object]) -> dict[str, object]:
    return {
        "phase": name,
        "status": "not_attempted",
        "argv": spec["argv"],
        "log": spec["log"],
        "timeout_seconds": spec["timeout_seconds"],
        "started_at": None,
        "completed_at": None,
        "deadline_monotonic": None,
        "elapsed_seconds": 0.0,
        "log_bytes": None,
        "exit_code": None,
        "signal": None,
        "reason": None,
        "termination": None,
    }


def _persist_admission(record: dict[str, object], log_path: Path, output_path: Path) -> None:
    record["first_failed_phase"] = _first_failed_admission_phase(record["phases"])
    _atomic_write_json(log_path, record)
    _atomic_write_json(output_path, record)


def _first_failed_admission_phase(phases: object) -> str | None:
    if not isinstance(phases, dict):
        return None
    for name in PRIMARY_ADMISSION_PHASE_NAMES:
        phase = phases.get(name)
        if isinstance(phase, dict) and phase.get("status") in {
            "failed",
            "timed_out",
            "cancelled",
        }:
            return name
    return None


def _phase_log_bytes(log_dir: Path, name: str) -> int | None:
    path = log_dir / str(_phase_specs("00000000-0000-0000-0000-000000000000")[name]["log"])
    try:
        file_status = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise EvidenceError("cannot inspect admission command log") from error
    if stat.S_ISLNK(file_status.st_mode):
        raise EvidenceError("admission command log is a symlink")
    if not stat.S_ISREG(file_status.st_mode):
        raise EvidenceError("admission command log is not a regular file")
    return file_status.st_size


def _record_phase_log_bytes(phase: dict[str, object], log_dir: Path, name: str) -> None:
    try:
        phase["log_bytes"] = _phase_log_bytes(log_dir, name)
    except EvidenceError as error:
        phase["status"] = "failed"
        phase["reason"] = str(error)
        phase["log_bytes"] = None


def _append_boot_attempted() -> None:
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as output:
            output.write("simulator_boot_attempted=true\n")


def _admission_log_bytes(log_dir: Path) -> int:
    total = 0
    for spec in _phase_specs("00000000-0000-0000-0000-000000000000").values():
        path = log_dir / str(spec["log"])
        if path.is_symlink():
            raise EvidenceError("admission command log is a symlink")
        if path.exists():
            if not path.is_file():
                raise EvidenceError("admission command log is not a regular file")
            total += path.stat().st_size
    return total


def _wait_for_owned_process(
    process: subprocess.Popen[bytes],
    deadline: float,
    monotonic: Callable[[], float],
) -> bool:
    while process.poll() is None:
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        try:
            process.wait(timeout=min(PROCESS_POLL_SECONDS, remaining))
        except subprocess.TimeoutExpired:
            continue
    return process.poll() is not None


def _ps_group_snapshot(
    pgid: int,
    deadline: float,
    monotonic: Callable[[], float],
) -> dict[str, object]:
    argv = ["/bin/ps", "-g", str(pgid), "-o", "pid=,ppid=,pgid=,stat="]
    started = monotonic()
    timeout = min(GROUP_OBSERVATION_TIMEOUT_SECONDS, max(0.0, deadline - started))
    result: dict[str, object] = {
        "argv": argv,
        "exit_code": None,
        "errno": None,
        "elapsed_seconds": 0.0,
        "rows": [],
        "stdout_bytes": 0,
        "stderr": "",
        "status": "unknown",
    }
    if timeout <= 0:
        result["reason"] = "observation deadline expired"
        return result

    process: subprocess.Popen[bytes] | None = None
    streams: dict[int, tuple[object, str]] = {}
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    try:
        process = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
        )
        assert process.stdout is not None and process.stderr is not None
        streams = {
            process.stdout.fileno(): (process.stdout, "stdout"),
            process.stderr.fileno(): (process.stderr, "stderr"),
        }
        while streams:
            remaining = min(started + timeout - monotonic(), deadline - monotonic())
            if remaining <= 0:
                result["reason"] = "observation timed out"
                break
            readable, _, _ = select.select(list(streams), [], [], remaining)
            if not readable:
                result["reason"] = "observation timed out"
                break
            for fd in readable:
                stream, name = streams[fd]
                total_bytes = sum(len(data) for data in buffers.values())
                chunk = os.read(fd, min(4096, MAX_GROUP_OBSERVATION_BYTES + 1 - total_bytes))
                if not chunk:
                    stream.close()
                    del streams[fd]
                    continue
                buffers[name].extend(chunk)
                total_bytes += len(chunk)
                result["stdout_bytes"] = len(buffers["stdout"])
                if total_bytes > MAX_GROUP_OBSERVATION_BYTES:
                    result["reason"] = "observation output exceeded 64 KiB"
                    break
            if result.get("reason"):
                break
        if result.get("reason"):
            process.kill()
        try:
            wait_timeout = max(0.0, min(0.1, deadline - monotonic()))
            result["exit_code"] = process.wait(timeout=wait_timeout)
        except subprocess.TimeoutExpired:
            result["reason"] = result.get("reason", "observation process did not exit")
            process.kill()
            try:
                process.wait(timeout=max(0.0, min(0.1, deadline - monotonic())))
            except subprocess.TimeoutExpired:
                result["reason"] = "observation process cleanup timed out"
        stdout_data = bytes(buffers["stdout"])
        stderr_data = bytes(buffers["stderr"])
        result["stdout_bytes"] = len(stdout_data)
        result["stderr"] = stderr_data.decode("utf-8", errors="replace")[:512]
        if len(stdout_data) + len(stderr_data) > MAX_GROUP_OBSERVATION_BYTES:
            result["reason"] = "observation output exceeded 64 KiB"
        elif not result.get("reason"):
            rows = []
            text = stdout_data.decode("ascii", errors="strict")
            for line in text.splitlines():
                fields = line.split()
                if len(fields) != 4 or not all(field.isdecimal() for field in fields[:3]):
                    result["reason"] = "malformed process-group row"
                    break
                pid, ppid, row_pgid = map(int, fields[:3])
                state = fields[3]
                if pid <= 0 or ppid < 0 or row_pgid != pgid or not state:
                    result["reason"] = "process-group row identity is invalid"
                    break
                if len(rows) >= MAX_GROUP_MEMBERS:
                    result["reason"] = "process-group row limit exceeded"
                    break
                rows.append({"pid": pid, "ppid": ppid, "pgid": row_pgid, "state": state})
            result["rows"] = rows
            if (
                not result.get("reason")
                and not stderr_data
                and (
                    result["exit_code"] == 0
                    or (result["exit_code"] == 1 and not rows)
                )
            ):
                result["status"] = "valid"
        return result
    except (OSError, UnicodeError, ValueError, subprocess.SubprocessError) as error:
        if isinstance(error, OSError):
            result["errno"] = error.errno
        result["reason"] = f"process-group observation failed: {type(error).__name__}"
        return result
    finally:
        if process is not None:
            for stream in (process.stdout, process.stderr):
                if stream is not None and not stream.closed:
                    stream.close()
        result["elapsed_seconds"] = max(0.0, monotonic() - started)


def _group_state(pgid: int, signal_errno: int | None, snapshot: dict[str, object]) -> str:
    if snapshot.get("status") != "valid":
        return "unknown"
    rows = snapshot.get("rows")
    if not isinstance(rows, list):
        return "unknown"
    if not rows:
        return "absent" if signal_errno == errno.ESRCH else "unknown"
    if len(rows) > MAX_GROUP_MEMBERS:
        return "unknown"
    states = []
    for row in rows:
        if not isinstance(row, dict):
            return "unknown"
        state = row.get("state")
        pid = row.get("pid")
        ppid = row.get("ppid")
        row_pgid = row.get("pgid")
        if (
            not isinstance(state, str)
            or not state
            or not isinstance(pid, int)
            or isinstance(pid, bool)
            or pid <= 0
            or not isinstance(ppid, int)
            or isinstance(ppid, bool)
            or ppid < 0
            or not isinstance(row_pgid, int)
            or isinstance(row_pgid, bool)
            or row_pgid != pgid
        ):
            return "unknown"
        states.append(state[0])
    if all(state == "Z" for state in states):
        return "zombie_only"
    if all(state in LIVE_PROCESS_STATES | {"Z"} for state in states):
        return "live"
    return "unknown"


def _terminate_owned_process(
    process: subprocess.Popen[bytes],
    monotonic: Callable[[], float],
    kill_group: Callable[[int, int], None],
    total_deadline: float,
    observe_group: Callable[[int, float, Callable[[], float]], dict[str, object]] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    started = monotonic()
    termination: dict[str, object] = {
        "term_sent": False,
        "kill_sent": False,
        "reaped": False,
        "group_gone": False,
        "group_state": "unknown",
        "members": [],
        "observations": [],
        "errors": [],
        "leader_returncode": None,
        "leader_reaped": False,
    }
    signal_errno: int | None = None
    termination["signal_results"] = []

    def signal_group(signum: int, name: str) -> int | None:
        try:
            kill_group(process.pid, signum)
            termination["signal_results"].append({"signal": name, "errno": None})
            return None
        except OSError as error:
            termination["signal_results"].append({"signal": name, "errno": error.errno})
            if error.errno != errno.ESRCH:
                termination["errors"].append(f"{name} failed: errno={error.errno}")
            return error.errno

    def observe() -> tuple[str, dict[str, object]]:
        nonlocal signal_errno
        signal_errno = signal_group(0, "probe")
        observer = observe_group or _ps_group_snapshot
        snapshot_record = observer(process.pid, min(kill_deadline, total_deadline), monotonic)
        snapshot_record["probe_errno"] = signal_errno
        termination["observations"].append(snapshot_record)
        return _group_state(process.pid, signal_errno, snapshot_record), snapshot_record

    signal_errno = signal_group(signal.SIGTERM, "SIGTERM")
    termination["term_sent"] = signal_errno is None
    term_deadline = min(monotonic() + TERMINATE_GRACE_SECONDS, total_deadline)
    leader_reaped = _wait_for_owned_process(process, term_deadline, monotonic)
    if leader_reaped and monotonic() < term_deadline:
        sleep(term_deadline - monotonic())

    kill_deadline = min(monotonic() + KILL_REAP_SECONDS, total_deadline)
    state, snapshot = observe()
    termination["group_state"] = state
    termination["members"] = snapshot.get("rows", [])
    termination["group_gone"] = state == "absent"
    if (
        state not in {"absent", "zombie_only"}
        and signal_errno != errno.ESRCH
        and monotonic() < kill_deadline
    ):
        termination["kill_sent"] = signal_group(SIGKILL, "SIGKILL") is None

    while (
        state not in {"absent", "zombie_only"}
        and len(termination["observations"]) < MAX_GROUP_OBSERVATIONS
        and monotonic() < kill_deadline
    ):
        remaining = min(PROCESS_POLL_SECONDS, kill_deadline - monotonic())
        if process.poll() is None:
            try:
                process.wait(timeout=remaining)
            except (subprocess.TimeoutExpired, ChildProcessError):
                pass
        else:
            sleep(remaining)
        if monotonic() >= kill_deadline:
            break
        state, snapshot = observe()
        termination["group_state"] = state
        termination["members"] = snapshot.get("rows", [])
        termination["group_gone"] = state == "absent"
    termination["reaped"] = leader_reaped or process.poll() is not None
    termination["leader_reaped"] = termination["reaped"]
    termination["leader_returncode"] = process.returncode
    termination["cleanup_complete"] = (
        termination["reaped"] and state in {"absent", "zombie_only"}
    )
    termination["elapsed_seconds"] = max(0.0, monotonic() - started)
    return termination


def _run_admission_phase(
    record: dict[str, object],
    name: str,
    log_dir: Path,
    log_path: Path,
    output_path: Path,
    total_deadline: float,
    cancellation: Callable[[], str | None],
    process_factory: Callable[..., subprocess.Popen[bytes]],
    monotonic: Callable[[], float],
    utc_now: Callable[[], str],
    kill_group: Callable[[int, int], None],
) -> bool:
    phases = record["phases"]
    phase = phases[name]
    spec = _phase_specs(str(record["udid"]))[name]
    started = monotonic()
    phase_timeout = float(spec["timeout_seconds"])
    deadline = min(started + phase_timeout, total_deadline)
    phase["deadline_monotonic"] = deadline
    phase["started_at"] = utc_now()
    phase["timeout_seconds"] = max(0.0, deadline - started)
    phase["status"] = "running"
    _persist_admission(record, log_path, output_path)

    cancellation_reason = cancellation()
    remaining = deadline - monotonic()
    if cancellation_reason:
        phase["status"] = "cancelled"
        phase["reason"] = cancellation_reason
        phase["completed_at"] = utc_now()
        phase["elapsed_seconds"] = max(0.0, monotonic() - started)
        _record_phase_log_bytes(phase, log_dir, name)
        _persist_admission(record, log_path, output_path)
        return False
    if remaining <= 0:
        phase["status"] = "timed_out"
        phase["reason"] = "overall admission deadline expired before command start"
        phase["completed_at"] = utc_now()
        phase["elapsed_seconds"] = max(0.0, monotonic() - started)
        _record_phase_log_bytes(phase, log_dir, name)
        _persist_admission(record, log_path, output_path)
        return False

    command_path = log_dir / str(spec["log"])
    if command_path.is_symlink():
        phase["status"] = "failed"
        phase["reason"] = "command log path is a symlink"
        phase["completed_at"] = utc_now()
        phase["elapsed_seconds"] = max(0.0, monotonic() - started)
        phase["log_bytes"] = None
        _persist_admission(record, log_path, output_path)
        return False

    process: subprocess.Popen[bytes] | None = None
    terminal_status = "failed"
    terminal_reason: str | None = None
    termination: dict[str, object] | None = None
    try:
        with command_path.open("wb") as stream:
            if name == "boot":
                record["boot_attempted"] = True
                _append_boot_attempted()
                _persist_admission(record, log_path, output_path)
            process = process_factory(
                list(spec["argv"]),
                stdout=stream,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                shell=False,
            )
            while True:
                cancellation_reason = cancellation()
                if cancellation_reason:
                    terminal_status = "cancelled"
                    terminal_reason = cancellation_reason
                    break
                try:
                    combined_log_bytes = _admission_log_bytes(log_dir)
                except EvidenceError as error:
                    terminal_status = "failed"
                    terminal_reason = str(error)
                    break
                if combined_log_bytes > MAX_ADMISSION_LOG_BYTES:
                    terminal_status = "failed"
                    terminal_reason = "combined simulator admission log limit exceeded"
                    break
                exit_code = process.poll()
                if exit_code is not None:
                    phase["exit_code"] = exit_code
                    if monotonic() >= deadline or monotonic() >= total_deadline:
                        terminal_status = "timed_out"
                        terminal_reason = "command completed after its deadline"
                    elif exit_code == 0:
                        terminal_status = "success"
                    else:
                        terminal_status = "failed"
                        terminal_reason = f"command exited with status {exit_code}"
                        if exit_code < 0:
                            phase["signal"] = -exit_code
                    break
                remaining = min(deadline - monotonic(), total_deadline - monotonic())
                if remaining <= 0:
                    terminal_status = "timed_out"
                    terminal_reason = "command deadline expired"
                    break
                try:
                    process.wait(timeout=min(PROCESS_POLL_SECONDS, remaining))
                except subprocess.TimeoutExpired:
                    continue
            if terminal_status != "success":
                termination = _terminate_owned_process(process, monotonic, kill_group, total_deadline)
                phase["exit_code"] = process.returncode
                if process.returncode is not None and process.returncode < 0:
                    phase["signal"] = -process.returncode
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        terminal_status = "failed"
        terminal_reason = f"command could not be supervised: {error}"
        if process is not None:
            termination = _terminate_owned_process(process, monotonic, kill_group, total_deadline)
            phase["exit_code"] = process.returncode
            if process.returncode is not None and process.returncode < 0:
                phase["signal"] = -process.returncode

    phase["status"] = terminal_status
    phase["reason"] = terminal_reason
    _record_phase_log_bytes(phase, log_dir, name)
    if phase["status"] == "failed":
        terminal_status = "failed"
        terminal_reason = phase["reason"]
    phase["status"] = terminal_status
    phase["reason"] = terminal_reason
    phase["termination"] = termination
    phase["completed_at"] = utc_now()
    phase["elapsed_seconds"] = max(0.0, monotonic() - started)
    _persist_admission(record, log_path, output_path)
    return terminal_status == "success"


def _run_simulator_admission(
    selection: object,
    log_dir: Path,
    output_path: Path,
    process_factory: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen,
    monotonic: Callable[[], float] = time.monotonic,
    utc_now: Callable[[], str] = _utc_now,
    kill_group: Callable[[int, int], None] = _kill_process_group,
    cancellation: Callable[[], str | None] = lambda: None,
) -> dict[str, object]:
    if not isinstance(selection, dict):
        raise EvidenceError("selected simulator metadata must be a JSON object")
    udid = selection.get("udid")
    runtime_id = selection.get("runtime_identifier")
    if not isinstance(udid, str) or not SIMULATOR_UDID.fullmatch(udid):
        raise EvidenceError("selected simulator UDID is invalid")
    if (
        runtime_id != "com.apple.CoreSimulator.SimRuntime.iOS-26-0"
        or selection.get("runtime_version") not in {"26.0", "26.0.1"}
        or not isinstance(selection.get("runtime_buildversion"), str)
        or not selection["runtime_buildversion"]
    ):
        raise EvidenceError("selected simulator runtime identity is invalid")

    specs = _phase_specs(udid)
    record: dict[str, object] = {
        "schema_version": 1,
        "status": "admission_incomplete",
        "udid": udid,
        "runtime_identifier": runtime_id,
        "runtime_version": selection["runtime_version"],
        "runtime_buildversion": selection["runtime_buildversion"],
        "state_before_boot": selection.get("state_before_boot"),
        "boot_attempted": False,
        "already_booted": False,
        "started_at": utc_now(),
        "completed_at": None,
        "monotonic_deadline": None,
        "elapsed_seconds": 0.0,
        "first_failed_phase": None,
        "total_budget_seconds": ADMISSION_BUDGET_SECONDS,
        "phases": {
            name: _phase_record(name, specs[name])
            for name in ADMISSION_PHASE_NAMES
        },
    }
    started = monotonic()
    total_deadline = started + ADMISSION_BUDGET_SECONDS
    record["monotonic_deadline"] = total_deadline
    log_dir.mkdir(parents=True, exist_ok=True)
    if log_dir.is_symlink() or output_path.parent.is_symlink():
        raise EvidenceError("simulator admission directory is a symlink")
    log_path = log_dir / "simulator-admission.log"
    _persist_admission(record, log_path, output_path)

    state = record["state_before_boot"]
    if state not in {"Shutdown", "Booted"}:
        record["status"] = "failed"
        record["reason"] = f"unsupported initial simulator state: {state}"
        boot = record["phases"]["boot"]
        boot["status"] = "failed"
        boot["reason"] = "unsupported initial simulator state"
        _persist_admission(record, log_path, output_path)
        for name in ("failure_devices", "failure_runtimes"):
            _run_admission_phase(
                record, name, log_dir, log_path, output_path, total_deadline,
                cancellation, process_factory, monotonic, utc_now, kill_group,
            )
    else:
        if state == "Booted":
            record["already_booted"] = True
            boot = record["phases"]["boot"]
            boot["reason"] = "already_booted"
            _persist_admission(record, log_path, output_path)
            boot_succeeded = True
        else:
            boot_succeeded = _run_admission_phase(
                record, "boot", log_dir, log_path, output_path, total_deadline,
                cancellation, process_factory, monotonic, utc_now, kill_group,
            )
        if boot_succeeded:
            bootstatus_succeeded = _run_admission_phase(
                record, "bootstatus", log_dir, log_path, output_path, total_deadline,
                cancellation, process_factory, monotonic, utc_now, kill_group,
            )
            if bootstatus_succeeded:
                post_state_succeeded = _run_admission_phase(
                    record, "post_state", log_dir, log_path, output_path, total_deadline,
                    cancellation, process_factory, monotonic, utc_now, kill_group,
                )
                if post_state_succeeded:
                    try:
                        post_state = _device_from_simctl(
                            _json_file(log_dir / "simctl-runtimes.log"),
                            _json_file(log_dir / "simctl-devices-after.log"),
                        )
                    except EvidenceError as error:
                        record["phases"]["post_state"]["status"] = "failed"
                        record["phases"]["post_state"]["reason"] = str(error)
                        _persist_admission(record, log_path, output_path)
                        post_state_succeeded = False
                    else:
                        expected_runtime = (
                            post_state["runtime_identifier"],
                            post_state["runtime_version"],
                            post_state["runtime_buildversion"],
                        )
                        selected_runtime = (
                            record["runtime_identifier"],
                            record["runtime_version"],
                            record["runtime_buildversion"],
                        )
                        if (
                            post_state["udid"] != udid
                            or expected_runtime != selected_runtime
                            or post_state["state_before_boot"] != "Booted"
                        ):
                            record["phases"]["post_state"]["status"] = "failed"
                            record["phases"]["post_state"]["reason"] = (
                                "post-admission inventory does not show the same available Booted simulator"
                            )
                            _persist_admission(record, log_path, output_path)
                            post_state_succeeded = False
            else:
                post_state_succeeded = False
        else:
            bootstatus_succeeded = False
            post_state_succeeded = False

        if boot_succeeded and bootstatus_succeeded and post_state_succeeded:
            record["status"] = "ready"
        else:
            failed_phase = record["phases"][record["first_failed_phase"]]
            record["status"] = failed_phase["status"]

        if record["status"] != "ready":
            for name in ("failure_devices", "failure_runtimes"):
                _run_admission_phase(
                    record, name, log_dir, log_path, output_path, total_deadline,
                    cancellation, process_factory, monotonic, utc_now, kill_group,
                )

    record["completed_at"] = utc_now()
    record["elapsed_seconds"] = max(0.0, monotonic() - started)
    if record["status"] == "admission_incomplete":
        record["status"] = "failed"
    _persist_admission(record, log_path, output_path)
    return record


def _run_simulator_shutdown(
    udid: str,
    log_dir: Path,
    output_path: Path,
    process_factory: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen,
    monotonic: Callable[[], float] = time.monotonic,
    utc_now: Callable[[], str] = _utc_now,
    kill_group: Callable[[int, int], None] = _kill_process_group,
    cancellation: Callable[[], str | None] = lambda: None,
) -> dict[str, object]:
    if not SIMULATOR_UDID.fullmatch(udid):
        raise EvidenceError("shutdown simulator UDID is invalid")
    log_dir.mkdir(parents=True, exist_ok=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    started = monotonic()
    record: dict[str, object] = {
        "schema_version": 1,
        "phase": "shutdown",
        "status": "not_attempted",
        "udid": udid,
        "argv": [*SIMCTL, "shutdown", udid],
        "timeout_seconds": SHUTDOWN_TIMEOUT_SECONDS,
        "started_at": None,
        "completed_at": None,
        "elapsed_seconds": 0.0,
        "exit_code": None,
        "signal": None,
        "reason": None,
        "termination": None,
    }
    _atomic_write_json(output_path, record)
    phase_record = {
        "phases": {
            "shutdown": record,
        },
        "udid": udid,
    }
    success = _run_admission_phase(
        phase_record,
        "shutdown",
        log_dir,
        log_dir / "simulator-admission.log",
        output_path,
        started + SHUTDOWN_TIMEOUT_SECONDS + TERMINATE_GRACE_SECONDS + KILL_REAP_SECONDS,
        cancellation,
        process_factory,
        monotonic,
        utc_now,
        kill_group,
    )
    record.update(phase_record["phases"]["shutdown"])
    record["phase"] = "shutdown"
    record["status"] = "success" if success else record["status"]
    record["elapsed_seconds"] = max(0.0, monotonic() - started)
    _atomic_write_json(output_path, record)
    return record


@contextlib.contextmanager
def _capture_cancellation() -> Iterator[Callable[[], str | None]]:
    received: dict[str, str | None] = {"reason": None}
    original_handlers = {}

    def handle(signum: int, _frame: object) -> None:
        try:
            name = signal.Signals(signum).name
        except ValueError:
            name = str(signum)
        received["reason"] = f"received {name}"

    for signum in (signal.SIGINT, signal.SIGTERM):
        original_handlers[signum] = signal.signal(signum, handle)
    try:
        yield lambda: received["reason"]
    finally:
        for signum, handler in original_handlers.items():
            signal.signal(signum, handler)


def _check_plain_file(path: Path, root: Path) -> None:
    if path.is_symlink() or not path.is_file():
        raise EvidenceError(f"required regular file is missing or unsafe: {path.name}")
    try:
        path.resolve(strict=True).relative_to(root.resolve(strict=True))
    except (OSError, ValueError) as error:
        raise EvidenceError(f"file escapes evidence root: {path.name}") from error


def _device_from_simctl(runtimes: object, devices: object) -> dict[str, str]:
    if not isinstance(runtimes, dict) or not isinstance(devices, dict):
        raise EvidenceError("simulator inventory must be JSON objects")
    runtime_id = "com.apple.CoreSimulator.SimRuntime.iOS-26-0"
    runtime = runtimes.get("runtimes")
    device_map = devices.get("devices")
    if not isinstance(runtime, list) or not isinstance(device_map, dict):
        raise EvidenceError("simulator inventory has an unfamiliar shape")
    matching_runtime = [
        item
        for item in runtime
        if isinstance(item, dict)
        and item.get("identifier") == runtime_id
        and item.get("isAvailable") is True
        and item.get("version") in {"26.0", "26.0.1"}
        and isinstance(item.get("buildversion"), str)
        and bool(item["buildversion"])
    ]
    if len(matching_runtime) != 1:
        raise EvidenceError("required available iOS 26.0-family runtime is not unique")
    candidates = []
    for item in device_map.get(runtime_id, []):
        if (
            isinstance(item, dict)
            and item.get("name") == "iPhone 16"
            and item.get("isAvailable") is True
            and isinstance(item.get("udid"), str)
            and SIMULATOR_UDID.fullmatch(item["udid"])
        ):
            candidates.append(item)
    if len(candidates) != 1:
        raise EvidenceError("required available iPhone 16 simulator is not unique")
    selected = candidates[0]
    return {
        "name": selected["name"],
        "udid": selected["udid"],
        "runtime_identifier": runtime_id,
        "runtime_version": matching_runtime[0]["version"],
        "runtime_buildversion": str(matching_runtime[0].get("buildversion", "")),
        "state_before_boot": str(selected.get("state", "unknown")),
    }


def _parse_task_log(log_text: str) -> dict[str, object]:
    observed: dict[str, list[str]] = {task: [] for task in EXPECTED_TASKS}
    headers: list[dict[str, object]] = []
    summaries: list[dict[str, object]] = []
    lines = log_text.splitlines()
    for line_number, line in enumerate(lines, start=1):
        match = TASK_LINE.fullmatch(line)
        if match and match["task"] in observed:
            suffix = match["suffix"] or ""
            observed[match["task"]].append(suffix)
            headers.append(
                {"task": match["task"], "suffix": suffix, "line_number": line_number}
            )
        if line.startswith("BUILD "):
            summary_match = BUILD_SUMMARY_LINE.fullmatch(line)
            summaries.append(
                {
                    "status": summary_match["status"] if summary_match else "INVALID",
                    "text": line,
                    "line_number": line_number,
                }
            )
    outcomes = {
        task: (
            "MISSING"
            if not suffixes
            else "ADVERSE_OR_UNKNOWN"
            if any(suffixes)
            else "EXECUTED"
        )
        for task, suffixes in observed.items()
    }
    successful_summaries = [summary for summary in summaries if summary["status"] == "SUCCESSFUL"]
    summary_line = successful_summaries[0]["line_number"] if len(successful_summaries) == 1 else None
    footer = (
        [
            {"line_number": line_number, "text": line}
            for line_number, line in enumerate(lines[summary_line:], start=summary_line + 1)
            if line.strip()
        ]
        if summary_line is not None
        else []
    )
    footer_valid = True
    expected_footer_index = 0
    count_match = (
        ACTIONABLE_TASKS_LINE.fullmatch(str(footer[0]["text"])) if footer else None
    )
    if count_match is not None:
        footer_valid = any(digit != "0" for digit in count_match["count"])
        expected_footer_index += 1
    if (
        len(footer) > expected_footer_index
        and footer[expected_footer_index]["text"] == "Configuration cache entry stored."
    ):
        expected_footer_index += 1
    footer_valid = footer_valid and expected_footer_index == len(footer)
    return {
        "tasks": outcomes,
        "task_headers": headers,
        "build_summaries": summaries,
        "build_footer": footer,
        "build_summary_terminal": summary_line is not None and footer_valid,
        "task_headers_after_summary": (
            summary_line is not None
            and any(line.startswith("> Task ") for line in lines[summary_line:])
        ),
    }


def _verify_task_log(log_text: str, outcomes: dict[str, object]) -> None:
    parsed = _parse_task_log(log_text)
    if any(
        outcomes.get(key) != parsed[key]
        for key in (
            "tasks",
            "task_headers",
            "build_summaries",
            "build_footer",
            "build_summary_terminal",
            "task_headers_after_summary",
        )
    ):
        raise EvidenceError("recorded Gradle task observations differ from the actual log")
    if parsed["tasks"] != {task: "EXECUTED" for task in EXPECTED_TASKS}:
        raise EvidenceError("required Gradle tasks have missing, adverse, or unknown outcomes")
    summaries = parsed["build_summaries"]
    if (
        not isinstance(summaries, list)
        or len(summaries) != 1
        or summaries[0]["status"] != "SUCCESSFUL"
        or parsed["build_summary_terminal"] is not True
        or parsed["task_headers_after_summary"] is not False
    ):
        raise EvidenceError("Gradle log does not prove one successful terminal build summary")


def _gradle_command(simulator_udid: str) -> list[str]:
    return [
        "./gradlew",
        *EXPECTED_TASKS,
        "--device",
        simulator_udid,
        "--rerun-tasks",
        "--console=plain",
    ]


def _valid_utc_interval(started_at: object, completed_at: object) -> bool:
    if not isinstance(started_at, str) or not isinstance(completed_at, str):
        return False
    try:
        start = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
        end = datetime.fromisoformat(completed_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    return (
        start.tzinfo is not None
        and end.tzinfo is not None
        and start.utcoffset() == timezone.utc.utcoffset(start)
        and end.utcoffset() == timezone.utc.utcoffset(end)
        and end >= start
    )


def _read_log(root: Path, name: str) -> str:
    path = root / "logs" / name
    _check_plain_file(path, root)
    return path.read_text(encoding="utf-8")


def _verify_binary_evidence(
    log_dir: Path,
    environment: dict[str, object],
    source_root: Path | None = None,
) -> None:
    if environment.get("schema_version") != SCHEMA_VERSION:
        raise EvidenceError("environment schema is not the current binary-proof schema")
    identity_path = log_dir / "test-binary-identity.log"
    archs_path = log_dir / "test-binary-archs.log"
    build_path = log_dir / "test-binary-build.log"
    for path in (identity_path, archs_path, build_path):
        if path.is_symlink() or not path.is_file():
            raise EvidenceError(f"test executable evidence is missing or unsafe: {path.name}")
    try:
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise EvidenceError("test executable identity log is malformed") from error
    if not isinstance(identity, dict):
        raise EvidenceError("test executable identity must be a JSON object")
    if (
        identity.get("path") != TEST_BINARY_PATH
        or not isinstance(identity.get("size"), int)
        or isinstance(identity.get("size"), bool)
        or identity["size"] <= 0
        or not isinstance(identity.get("sha256"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", identity["sha256"])
    ):
        raise EvidenceError("test executable path, size, or SHA-256 is invalid")
    inspections = identity.get("inspections")
    if not isinstance(inspections, dict):
        raise EvidenceError("test executable inspection metadata is missing")
    for name in ("lipo", "vtool"):
        inspection = inspections.get(name)
        if (
            not isinstance(inspection, dict)
            or type(inspection.get("exit_code")) is not int
            or inspection["exit_code"] != 0
            or not isinstance(inspection.get("tool_path"), str)
            or not inspection["tool_path"].startswith("/")
        ):
            raise EvidenceError(f"{name} inspection did not complete successfully")
    recorded = environment.get("test_binary")
    if recorded != identity:
        raise EvidenceError("environment executable identity differs from raw identity log")

    archs = archs_path.read_text(encoding="utf-8")
    if archs.strip().split() != ["arm64"]:
        raise EvidenceError("SDK test executable is not exclusively arm64")
    build = build_path.read_text(encoding="utf-8")
    build_commands = list(re.finditer(r"(?m)^\s*cmd LC_BUILD_VERSION\s*$", build))
    if len(build_commands) != 1:
        raise EvidenceError("vtool output must contain exactly one LC_BUILD_VERSION")
    command_start = build_commands[0].start()
    load_command = list(re.finditer(r"(?m)^\s*Load command \d+\s*$", build[:command_start]))
    if not load_command or build[load_command[-1].end() : command_start].strip():
        raise EvidenceError("vtool output does not identify the load command")
    block_start = load_command[-1].start()
    following_command = re.search(r"(?m)^\s*Load command \d+\s*$", build[command_start + 1 :])
    block_end = command_start + 1 + following_command.start() if following_command else len(build)
    command = build[block_start:block_end]
    lines = [line.strip() for line in command.splitlines() if line.strip()]
    if (
        len(lines) < 7
        or not re.fullmatch(r"Load command \d+", lines[0])
        or lines[1] != "cmd LC_BUILD_VERSION"
        or not re.fullmatch(r"cmdsize \d+", lines[2])
        or not re.fullmatch(r"platform \S+", lines[3])
        or not re.fullmatch(r"minos \d+(?:\.\d+)*", lines[4])
        or not re.fullmatch(r"sdk \d+(?:\.\d+)*", lines[5])
        or not re.fullmatch(r"ntools \d+", lines[6])
    ):
        raise EvidenceError("vtool output has an unknown LC_BUILD_VERSION format")
    tool_count = int(lines[6].split()[1])
    tool_lines = lines[7:]
    if len(tool_lines) != tool_count * 2:
        raise EvidenceError("vtool tool/version entries do not match ntools")
    for index in range(tool_count):
        tool_line, version_line = tool_lines[index * 2 : index * 2 + 2]
        if (
            tool_line != "tool LD"
            or not re.fullmatch(r"version \d+(?:\.\d+)*", version_line)
        ):
            raise EvidenceError("vtool output has an unknown tool/version entry")
    if lines[3] != "platform IOSSIMULATOR":
        raise EvidenceError("SDK test executable is not proven for IOSSIMULATOR")

    if source_root is not None:
        if source_root.is_symlink():
            raise EvidenceError("source checkout root is a symlink")
        binary = source_root / TEST_BINARY_PATH
        current = source_root
        for component in Path(TEST_BINARY_PATH).parts:
            current = current / component
            if current.is_symlink():
                raise EvidenceError("SDK test executable path contains a symlink")
        try:
            resolved_root = source_root.resolve(strict=True)
            resolved_binary = binary.resolve(strict=True)
            resolved_binary.relative_to(resolved_root)
        except (OSError, ValueError) as error:
            raise EvidenceError("SDK test executable is missing or escapes source checkout") from error
        if not binary.is_file() or not os.access(binary, os.X_OK):
            raise EvidenceError("SDK test executable is not a regular executable file")
        if binary.stat().st_size != identity["size"]:
            raise EvidenceError("SDK test executable size differs from recorded identity")
        hasher = hashlib.sha256()
        with binary.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                hasher.update(chunk)
        digest = hasher.hexdigest()
        if digest != identity["sha256"]:
            raise EvidenceError("SDK test executable hash differs from recorded identity")


def _verify_admission_evidence(
    root: Path,
    environment: dict[str, object],
    simulator: dict[str, object],
) -> None:
    try:
        admission = json.loads(_read_log(root, "simulator-admission.log"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise EvidenceError("simulator admission record is malformed") from error
    if not isinstance(admission, dict) or environment.get("admission") != admission:
        raise EvidenceError("environment admission metadata differs from raw admission record")
    if (
        admission.get("schema_version") != 1
        or admission.get("udid") != simulator.get("udid")
        or admission.get("runtime_identifier") != simulator.get("runtime_identifier")
        or admission.get("runtime_version") != simulator.get("runtime_version")
        or admission.get("runtime_buildversion") != simulator.get("runtime_buildversion")
        or admission.get("state_before_boot") != simulator.get("state_before_boot")
        or not _valid_utc_interval(admission.get("started_at"), admission.get("completed_at"))
    ):
        raise EvidenceError("simulator admission identity or terminal state is invalid")
    phases = admission.get("phases")
    if not isinstance(phases, dict) or set(phases) != set(ADMISSION_PHASE_NAMES):
        raise EvidenceError("simulator admission phase inventory is incomplete")
    _verify_admission_diagnostics(root / "logs", admission, phases)
    if (
        admission.get("status") != "ready"
        or environment.get("status") != "ready"
        or admission.get("first_failed_phase") is not None
    ):
        raise EvidenceError("simulator admission did not pass its primary readiness phases")
    elapsed = admission.get("elapsed_seconds")
    if (
        not isinstance(elapsed, (int, float))
        or isinstance(elapsed, bool)
        or elapsed < 0
        or elapsed > ADMISSION_BUDGET_SECONDS
        or admission.get("total_budget_seconds") != ADMISSION_BUDGET_SECONDS
        or not isinstance(admission.get("monotonic_deadline"), (int, float))
    ):
        raise EvidenceError("simulator admission exceeded or omitted its total deadline")

    initial_state = simulator.get("state_before_boot")
    if initial_state == "Shutdown":
        if admission.get("boot_attempted") is not True or admission.get("already_booted") is not False:
            raise EvidenceError("initially shutdown simulator was not booted by this job")
        _verify_successful_phase(phases["boot"], _phase_specs(str(simulator["udid"]))["boot"])
        _read_log(root, "simulator-boot.log")
    elif initial_state == "Booted":
        boot = phases["boot"]
        if (
            admission.get("boot_attempted") is not False
            or admission.get("already_booted") is not True
            or not isinstance(boot, dict)
            or boot.get("status") != "not_attempted"
            or boot.get("reason") != "already_booted"
            or boot.get("argv") != _phase_specs(str(simulator["udid"]))["boot"]["argv"]
        ):
            raise EvidenceError("already-Booted simulator handling is not explicit")
    else:
        raise EvidenceError("simulator initial state is not supported")
    for name in ("bootstatus", "post_state"):
        _verify_successful_phase(phases[name], _phase_specs(str(simulator["udid"]))[name])
    for name in ("failure_devices", "failure_runtimes"):
        phase = phases[name]
        if not isinstance(phase, dict) or phase.get("status") != "not_attempted":
            raise EvidenceError("successful admission unexpectedly contains failure diagnostics")

    try:
        after = _device_from_simctl(
            _json_file(root / "logs" / "simctl-runtimes.log"),
            _json_file(root / "logs" / "simctl-devices-after.log"),
        )
    except EvidenceError as error:
        raise EvidenceError("post-admission simulator inventory is invalid") from error
    if (
        after["udid"] != simulator.get("udid")
        or after["runtime_identifier"] != simulator.get("runtime_identifier")
        or after["runtime_version"] != simulator.get("runtime_version")
        or after["runtime_buildversion"] != simulator.get("runtime_buildversion")
        or after["state_before_boot"] != "Booted"
    ):
        raise EvidenceError("post-admission inventory does not show the same Booted simulator")


def _verify_successful_phase(phase: object, spec: dict[str, object]) -> None:
    if not isinstance(phase, dict):
        raise EvidenceError("simulator admission phase is malformed")
    if (
        phase.get("status") != "success"
        or phase.get("argv") != spec["argv"]
        or phase.get("log") != spec["log"]
        or phase.get("exit_code") != 0
        or phase.get("signal") is not None
        or phase.get("reason") is not None
        or phase.get("termination") is not None
        or not isinstance(phase.get("log_bytes"), int)
        or isinstance(phase.get("log_bytes"), bool)
        or not _valid_utc_interval(phase.get("started_at"), phase.get("completed_at"))
    ):
        raise EvidenceError("simulator admission command did not complete successfully")
    elapsed = phase.get("elapsed_seconds")
    deadline = phase.get("deadline_monotonic")
    timeout = phase.get("timeout_seconds")
    if (
        not isinstance(elapsed, (int, float))
        or isinstance(elapsed, bool)
        or elapsed < 0
        or not isinstance(deadline, (int, float))
        or not isinstance(timeout, (int, float))
        or isinstance(timeout, bool)
        or timeout <= 0
        or timeout > float(spec["timeout_seconds"])
        or elapsed > timeout
    ):
        raise EvidenceError("simulator admission phase deadline evidence is invalid")


def _admission_summary(record: dict[str, object]) -> dict[str, object]:
    phases = record.get("phases")
    summary_phases = []
    for name in ADMISSION_PHASE_NAMES:
        phase = phases.get(name) if isinstance(phases, dict) else None
        if not isinstance(phase, dict):
            phase = {}
        status = phase.get("status")
        if status not in {
            "not_attempted",
            "running",
            "success",
            "failed",
            "timed_out",
            "cancelled",
        }:
            status = "invalid"
        termination = phase.get("termination")
        cleanup = None
        if isinstance(termination, dict):
            group_state = termination.get("group_state")
            cleanup = {
                "cleanup_complete": termination.get("cleanup_complete")
                if isinstance(termination.get("cleanup_complete"), bool)
                else None,
                "group_state": group_state
                if group_state in {"absent", "zombie_only", "live", "unknown"}
                else "invalid",
                "reaped": termination.get("reaped")
                if isinstance(termination.get("reaped"), bool)
                else None,
            }
        summary_phases.append(
            {
                "cleanup": cleanup,
                "elapsed_seconds": phase.get("elapsed_seconds")
                if isinstance(phase.get("elapsed_seconds"), (int, float))
                and not isinstance(phase.get("elapsed_seconds"), bool)
                else None,
                "exit_code": phase.get("exit_code")
                if isinstance(phase.get("exit_code"), int)
                and not isinstance(phase.get("exit_code"), bool)
                else None,
                "log_bytes": phase.get("log_bytes")
                if isinstance(phase.get("log_bytes"), int)
                and not isinstance(phase.get("log_bytes"), bool)
                else None,
                "name": name,
                "signal": phase.get("signal")
                if isinstance(phase.get("signal"), int)
                and not isinstance(phase.get("signal"), bool)
                else None,
                "status": status,
                "timeout_seconds": phase.get("timeout_seconds")
                if isinstance(phase.get("timeout_seconds"), (int, float))
                and not isinstance(phase.get("timeout_seconds"), bool)
                else None,
            }
        )
    return {
        "first_failed_phase": record.get("first_failed_phase")
        if record.get("first_failed_phase") in PRIMARY_ADMISSION_PHASE_NAMES
        else None,
        "phases": summary_phases,
        "status": record.get("status")
        if record.get("status") in {"ready", "failed", "timed_out", "cancelled"}
        else "admission_incomplete",
    }


def _verify_admission_diagnostics(
    log_dir: Path,
    admission: dict[str, object],
    phases: dict[str, object],
) -> None:
    if admission.get("first_failed_phase") != _first_failed_admission_phase(phases):
        raise EvidenceError("first failed admission phase does not match primary phase records")
    specs = _phase_specs(str(admission.get("udid", "")))
    for name in ADMISSION_PHASE_NAMES:
        phase = phases[name]
        if not isinstance(phase, dict):
            raise EvidenceError("simulator admission phase is malformed")
        if phase.get("phase") != name or phase.get("log") != specs[name]["log"]:
            raise EvidenceError("simulator admission phase identity is invalid")
        status = phase.get("status")
        if status not in {
            "not_attempted",
            "running",
            "success",
            "failed",
            "timed_out",
            "cancelled",
        }:
            raise EvidenceError("simulator admission phase status is invalid")
        observed_bytes = phase.get("log_bytes")
        if status in {"not_attempted", "running"}:
            if observed_bytes is not None:
                raise EvidenceError("uncompleted admission phase has a log byte observation")
            continue
        expected_bytes = _phase_log_bytes(log_dir, name)
        if observed_bytes != expected_bytes or (
            observed_bytes is not None
            and (not isinstance(observed_bytes, int) or isinstance(observed_bytes, bool))
        ):
            raise EvidenceError(
                f"admission phase log byte observation is inconsistent: {name} "
                f"(recorded={observed_bytes!r}, observed={expected_bytes!r})"
            )


def _verify_execution_logs(root: Path, identity: dict[str, object], environment: dict[str, object], outcomes: dict[str, object]) -> None:
    required_logs = {
        "reviewed-blobs.log",
        "source-commit.log",
        "uname.log",
        "sw_vers.log",
        "java.log",
        "xcode.log",
        "sdks.log",
        "simctl-runtimes.log",
        "simctl-devices.log",
        "simulator-admission.log",
        "simulator-bootstatus.log",
        "simctl-devices-after.log",
        "lipo-path.log",
        "vtool-path.log",
        "test-binary-identity.log",
        "test-binary-archs.log",
        "test-binary-build.log",
        "gradle-version.log",
        "gradle-tasks.log",
        *(
            f"gradle-help-{task.rsplit(':', 1)[1]}.log"
            for task in EXPECTED_TASKS
        ),
        "gradle-apple.log",
    }
    if not required_logs <= {path.name for path in (root / "logs").glob("*.log")}:
        raise EvidenceError("artifact is missing required execution logs")

    expected_blobs = {
        ".github/workflows/apple-sdk-exact-head.yml",
        ".github/scripts/apple_sdk_evidence.py",
        ".github/scripts/test_apple_sdk_evidence.py",
    }
    observed_blobs = {}
    for line in _read_log(root, "reviewed-blobs.log").splitlines():
        match = re.fullmatch(r"(\S+) W=([0-9a-f]{40}) H=([0-9a-f]{40})", line)
        if not match:
            raise EvidenceError("malformed reviewed workflow/helper blob identity")
        path, workflow_blob, head_blob = match.groups()
        if workflow_blob != head_blob or path in observed_blobs:
            raise EvidenceError("workflow and head blob identities differ or repeat")
        observed_blobs[path] = workflow_blob
    if set(observed_blobs) != expected_blobs:
        raise EvidenceError("reviewed blob inventory is incomplete")

    if _read_log(root, "source-commit.log").strip() != identity["S"]:
        raise EvidenceError("source checkout log does not match approved source S")
    if _read_log(root, "uname.log").strip() != "arm64":
        raise EvidenceError("host is not native arm64")
    macos_log = _read_log(root, "sw_vers.log")
    macos_fields: dict[str, str] = {}
    for line in macos_log.splitlines():
        if not line.strip(" \t"):
            continue
        match = SW_VERS_FIELD_LINE.fullmatch(line)
        if not match:
            raise EvidenceError("macOS inventory contains a malformed field")
        key, value = match.groups()
        if key not in {"ProductName", "ProductVersion", "BuildVersion"}:
            raise EvidenceError("macOS inventory contains an unknown field")
        if key in macos_fields:
            raise EvidenceError("macOS inventory contains a duplicate field")
        macos_fields[key] = value
    if set(macos_fields) != {"ProductName", "ProductVersion", "BuildVersion"}:
        raise EvidenceError("macOS inventory is missing a required field")
    if macos_fields["ProductName"] != "macOS" or macos_fields["ProductVersion"] != environment["macos"]:
        raise EvidenceError("macOS inventory log disagrees with environment metadata")
    java_log = _read_log(root, "java.log")
    if "java.specification.version = 21" not in java_log or "os.arch = aarch64" not in java_log:
        raise EvidenceError("JDK inventory does not prove Java 21 arm64")
    if "Temurin" not in java_log:
        raise EvidenceError("JDK inventory does not prove the approved Temurin distribution")
    xcode_log = _read_log(root, "xcode.log")
    if "Xcode 26.0.1" not in xcode_log or "Build version 17A400" not in xcode_log:
        raise EvidenceError("Xcode inventory does not match the admitted image")
    if "iOS Simulator" not in _read_log(root, "sdks.log"):
        raise EvidenceError("Xcode SDK inventory is missing iOS Simulator SDK")
    for task in EXPECTED_TASKS:
        task_help = _read_log(root, f"gradle-help-{task.rsplit(':', 1)[1]}.log")
        if f"Detailed task information for {task}" not in task_help:
            raise EvidenceError(f"source task discovery did not prove {task}")
    if "--device" not in _read_log(root, "gradle-help-iosSimulatorArm64Test.log"):
        raise EvidenceError("Gradle task help does not expose the selected-device option")
    _verify_task_log(_read_log(root, "gradle-apple.log"), outcomes)

    selected = _device_from_simctl(
        _json_file(root / "logs" / "simctl-runtimes.log"),
        _json_file(root / "logs" / "simctl-devices.log"),
    )
    if selected != environment.get("simulator"):
        raise EvidenceError("selected simulator metadata differs from simctl inventory")
    simulator = environment.get("simulator")
    if not isinstance(simulator, dict):
        raise EvidenceError("admitted simulator metadata is malformed")
    _verify_admission_evidence(root, environment, simulator)
    try:
        binary_identity = json.loads(_read_log(root, "test-binary-identity.log"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise EvidenceError("test executable identity log is malformed") from error
    if not isinstance(binary_identity, dict) or not isinstance(binary_identity.get("inspections"), dict):
        raise EvidenceError("test executable identity log is malformed")
    for tool in ("lipo", "vtool"):
        inspection = binary_identity["inspections"].get(tool)
        if not isinstance(inspection, dict) or inspection.get("tool_path") != _read_log(
            root, f"{tool}-path.log"
        ).strip():
            raise EvidenceError(f"{tool} command path differs from admitted tool inventory")
    _verify_binary_evidence(root / "logs", environment)


def _xml_reports(root: Path) -> list[Path]:
    xml_dir = root / "xml"
    if xml_dir.is_symlink() or not xml_dir.is_dir():
        return []
    reports = []
    for entry in xml_dir.iterdir():
        if entry.is_symlink():
            raise EvidenceError("XML directory contains a symlink")
        if XML_FILE.fullmatch(entry.name):
            _check_plain_file(entry, root)
            reports.append(entry)
        else:
            raise EvidenceError(f"unexpected file in XML directory: {entry.name}")
    if len(reports) > MAX_XML_FILES:
        raise EvidenceError("XML file-count limit exceeded")
    return sorted(reports)


def _parse_xml(root: Path) -> dict[str, object]:
    reports = _xml_reports(root)
    if not reports:
        raise EvidenceError("no simulator JUnit XML reports found")
    total_bytes = sum(path.stat().st_size for path in reports)
    if total_bytes > MAX_XML_TOTAL_BYTES:
        raise EvidenceError("total XML size limit exceeded")
    all_cases: list[dict[str, str]] = []
    suite_totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    for path in reports:
        if path.stat().st_size > MAX_XML_FILE_BYTES:
            raise EvidenceError(f"XML size limit exceeded: {path.name}")
        data = path.read_bytes()
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise EvidenceError(f"JUnit XML must use UTF-8: {path.name}") from error
        if re.search(r"<!\s*(DOCTYPE|ENTITY)\b", text, re.IGNORECASE):
            raise EvidenceError(f"DTD/entity declarations are forbidden: {path.name}")
        try:
            document = ET.fromstring(text)
        except ET.ParseError as error:
            raise EvidenceError(f"malformed XML: {path.name}") from error
        if document.tag != "testsuite":
            raise EvidenceError(f"unrecognized JUnit root element: {path.name}")
        cases = list(document.findall("testcase"))
        if not cases:
            raise EvidenceError(f"empty JUnit report: {path.name}")
        declared = {}
        for key in suite_totals:
            try:
                declared[key] = int(document.attrib[key])
            except (KeyError, ValueError) as error:
                raise EvidenceError(f"missing/invalid JUnit count {key}: {path.name}") from error
        computed = {
            "tests": len(cases),
            "failures": sum(1 for case in cases if case.find("failure") is not None),
            "errors": sum(1 for case in cases if case.find("error") is not None),
            "skipped": sum(1 for case in cases if case.find("skipped") is not None),
        }
        if declared != computed:
            raise EvidenceError(f"JUnit totals disagree with testcases: {path.name}")
        for key in suite_totals:
            suite_totals[key] += computed[key]
        for case in cases:
            classname, name = case.get("classname"), case.get("name")
            if not classname or not name:
                raise EvidenceError(f"incomplete testcase identity: {path.name}")
            suffix = "[iosSimulatorArm64]"
            if name.endswith(suffix):
                name = name[: -len(suffix)]
            all_cases.append(
                {
                    "classname": classname,
                    "name": name,
                    "failure": str(case.find("failure") is not None).lower(),
                    "error": str(case.find("error") is not None).lower(),
                    "skipped": str(case.find("skipped") is not None).lower(),
                }
            )
            if len(all_cases) > MAX_TESTCASES:
                raise EvidenceError("testcase-count limit exceeded")
    identities = [(case["classname"], case["name"]) for case in all_cases]
    if len(identities) != len(set(identities)):
        raise EvidenceError("duplicate testcase identity")
    expected = {(classname, name) for classname, names in EXPECTED_CASES.items() for name in names}
    actual = set(identities)
    missing, unexpected = expected - actual, actual - expected
    expected_results = [
        case
        for case in all_cases
        if (case["classname"], case["name"]) in expected
    ]
    bad_cases = [case for case in all_cases if "true" in (case["failure"], case["error"], case["skipped"])]
    return {
        "schema_version": SCHEMA_VERSION,
        "reports": len(reports),
        "totals": suite_totals,
        "observed_case_count": len(all_cases),
        "expected_case_count": EXPECTED_COUNT,
        "expected_cases_present": len(expected_results) == EXPECTED_COUNT and not missing,
        "missing_cases": [f"{cls}::{name}" for cls, name in sorted(missing)],
        "unexpected_cases": [f"{cls}::{name}" for cls, name in sorted(unexpected)],
        "bad_cases": [f"{case['classname']}::{case['name']}" for case in bad_cases],
        "cases": sorted(all_cases, key=lambda case: (case["classname"], case["name"])),
        "passed": (
            len(expected_results) == EXPECTED_COUNT
            and not missing
            and not bad_cases
            and suite_totals["failures"] == 0
            and suite_totals["errors"] == 0
            and suite_totals["skipped"] == 0
        ),
    }


def _required_identity(identity: object) -> dict[str, object]:
    if not isinstance(identity, dict):
        raise EvidenceError("identity must be a JSON object")
    required = (
        "H",
        "E",
        "W",
        "S",
        "base_sha",
        "workflow_ref",
        "workflow_path",
        "repository",
        "event",
        "run_id",
        "run_attempt",
        "run_url",
    )
    if any(not isinstance(identity.get(key), (str, int)) or not str(identity[key]) for key in required):
        raise EvidenceError("identity is missing required nonempty fields")
    if identity["S"] != "ba67e3c7f3e2cdfadabcfe1de0689156ce3bd7f3":
        raise EvidenceError("tested source S does not match approved MEE6-14 commit")
    for key in ("H", "E", "W", "base_sha"):
        if not isinstance(identity[key], str) or not re.fullmatch(r"[0-9a-f]{40}", identity[key]):
            raise EvidenceError(f"identity field {key} is not a full lowercase commit SHA")
    for key in ("run_id", "run_attempt"):
        if not re.fullmatch(r"[0-9]+", str(identity[key])):
            raise EvidenceError(f"identity field {key} is not numeric")
    if identity.get("head_repository") != "NickolayMamonov/MeetingsMP":
        raise EvidenceError("head repository identity is not the approved repository")
    if identity.get("head_ref") != "MEE6-52" or identity.get("base_ref") != "develop":
        raise EvidenceError("pull request branch identity is not approved")
    if identity.get("repository") != "NickolayMamonov/MeetingsMP" or identity.get("event") != "pull_request":
        raise EvidenceError("workflow repository or event identity is not approved")
    workflow_path = ".github/workflows/apple-sdk-exact-head.yml"
    if identity.get("workflow_path") != workflow_path or not str(identity["workflow_ref"]).startswith(
        f"NickolayMamonov/MeetingsMP/{workflow_path}@"
    ):
        raise EvidenceError("workflow reference does not identify the approved workflow file")
    expected_run_url = (
        "https://github.com/NickolayMamonov/MeetingsMP/actions/runs/"
        f"{identity['run_id']}/attempts/{identity['run_attempt']}"
    )
    if identity.get("run_url") != expected_run_url:
        raise EvidenceError("run URL does not match the recorded run and attempt")
    return identity


def _inventory(root: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    xml_count = 0
    xml_bytes = 0
    log_count = 0
    log_bytes = 0
    for current, dirs, names in os.walk(root, followlinks=False):
        current_path = Path(current)
        for directory in dirs:
            child = current_path / directory
            if child.is_symlink():
                raise EvidenceError("artifact contains a symlink")
        for name in names:
            path = current_path / name
            relative = path.relative_to(root).as_posix()
            pure = PurePosixPath(relative)
            if pure.is_absolute() or ".." in pure.parts or path.is_symlink() or not path.is_file():
                raise EvidenceError("artifact contains unsafe path or non-regular file")
            if relative == "SHA256SUMS":
                continue
            allowed_log = relative.startswith("logs/") and len(pure.parts) == 2 and relative.endswith(".log")
            allowed_xml = relative.startswith("xml/") and len(pure.parts) == 2 and XML_FILE.fullmatch(pure.name)
            if not (relative in PAYLOAD_FILES - {"SHA256SUMS"} or allowed_log or allowed_xml):
                raise EvidenceError(f"unlisted artifact file: {relative}")
            size = path.stat().st_size
            if allowed_xml:
                xml_count += 1
                xml_bytes += size
                if size > MAX_XML_FILE_BYTES or xml_count > MAX_XML_FILES or xml_bytes > MAX_XML_TOTAL_BYTES:
                    raise EvidenceError("XML evidence size or count limit exceeded")
            elif allowed_log:
                log_count += 1
                log_bytes += size
                if log_count > 100 or log_bytes > MAX_LOG_BYTES:
                    raise EvidenceError("command log size or count limit exceeded")
            elif size > 1024 * 1024:
                raise EvidenceError(f"metadata file exceeds size limit: {relative}")
            files[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    if not {"identity.json", "environment.json", "outcomes.json", "cases.json"} <= files.keys():
        raise EvidenceError("artifact is missing required evidence metadata")
    log_files = [path for path in files if path.startswith("logs/") and path.endswith(".log")]
    if not log_files or len(log_files) > 100:
        raise EvidenceError("artifact is missing command logs")
    if sum((root / path).stat().st_size for path in log_files) > MAX_LOG_BYTES:
        raise EvidenceError("command log size limit exceeded")
    return files


def _verify_directory(root: Path) -> dict[str, object]:
    if root.is_symlink() or not root.is_dir():
        raise EvidenceError("artifact root is missing or unsafe")
    inventory = _inventory(root)
    sums_path = root / "SHA256SUMS"
    _check_plain_file(sums_path, root)
    if sums_path.stat().st_size > 1024 * 1024:
        raise EvidenceError("SHA256SUMS size limit exceeded")
    listed = {}
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([A-Za-z0-9_./-]+)", line)
        if not match:
            raise EvidenceError("malformed SHA256SUMS entry")
        digest, relative = match.groups()
        if relative in listed:
            raise EvidenceError("duplicate SHA256SUMS entry")
        listed[relative] = digest
    if len(listed) > 200 or listed != inventory:
        raise EvidenceError("payload inventory/hash mismatch")
    identity = _required_identity(_json_file(root / "identity.json"))
    environment = _json_file(root / "environment.json")
    outcomes = _json_file(root / "outcomes.json")
    cases = _json_file(root / "cases.json")
    if not isinstance(environment, dict) or not isinstance(outcomes, dict) or not isinstance(cases, dict):
        raise EvidenceError("evidence metadata has invalid shape")
    if environment.get("schema_version") != SCHEMA_VERSION:
        raise EvidenceError("environment schema is not the current binary-proof schema")
    if outcomes.get("exit_code") != 0:
        raise EvidenceError("Gradle command did not exit successfully")
    if outcomes.get("tasks") != {task: "EXECUTED" for task in EXPECTED_TASKS}:
        raise EvidenceError("required Gradle task outcomes are not all executed")
    if outcomes.get("all_required_tasks_executed") is not True:
        raise EvidenceError("recorded required-task aggregate is not passing")
    if (
        environment.get("architecture") != "arm64"
        or not str(environment.get("macos", "")).startswith("15.")
        or "Xcode 26.0.1" not in str(environment.get("xcode", ""))
        or "Build version 17A400" not in str(environment.get("xcode", ""))
        or not re.match(r"^(?:openjdk|java) version \"21(?:\.|\")", str(environment.get("java", "")), re.IGNORECASE)
        or not re.match(r"^Python 3\.(?:1[1-9]|[2-9][0-9])(?:\.|$)", str(environment.get("python", "")))
        or not environment.get("runner_image")
        or not isinstance(environment.get("simulator"), dict)
    ):
        raise EvidenceError("recorded hosted Apple environment does not match admission")
    simulator = environment.get("simulator")
    if (
        not isinstance(simulator, dict)
        or simulator.get("name") != "iPhone 16"
        or simulator.get("runtime_identifier") != "com.apple.CoreSimulator.SimRuntime.iOS-26-0"
        or simulator.get("runtime_version") not in {"26.0", "26.0.1"}
        or not simulator.get("runtime_buildversion")
        or not isinstance(simulator.get("udid"), str)
        or not SIMULATOR_UDID.fullmatch(simulator["udid"])
    ):
        raise EvidenceError("admitted simulator identity is missing")
    if outcomes.get("command") != _gradle_command(simulator["udid"]):
        raise EvidenceError("recorded Gradle command does not match the approved invocation")
    if not _valid_utc_interval(outcomes.get("started_at"), outcomes.get("completed_at")):
        raise EvidenceError("Gradle command timestamps are missing or invalid")
    _verify_execution_logs(root, identity, environment, outcomes)
    if cases.get("passed") is not True or cases.get("expected_case_count") != EXPECTED_COUNT:
        raise EvidenceError("required XML case validation did not pass")
    xml = _parse_xml(root)
    if not xml["passed"] or xml != cases:
        raise EvidenceError("XML does not reproduce the recorded case validation")
    return {"passed": True, "identity": identity, "payload_sha256": inventory, "cases": cases}


def admit(args: argparse.Namespace) -> None:
    selection = _device_from_simctl(_json_file(args.runtimes), _json_file(args.devices))
    _write_json(args.output, selection)
    print(f"Admitted simulator {selection['name']} ({selection['udid']})")


def boot(args: argparse.Namespace) -> None:
    selection = _json_file(args.selection)
    with _capture_cancellation() as cancellation:
        record = _run_simulator_admission(
            selection,
            args.log_dir,
            args.output,
            cancellation=cancellation,
        )
    print(f"Simulator admission status: {record['status']}")
    if record["status"] != "ready":
        summary_text = json.dumps(
            _admission_summary(record), sort_keys=True, separators=(",", ":")
        )
        if len(summary_text.encode("utf-8")) > MAX_ADMISSION_SUMMARY_BYTES:
            raise EvidenceError("simulator admission diagnostic summary exceeded its fixed bound")
        print(
            "Simulator admission diagnostics: " + summary_text
        )
        raise EvidenceError("simulator admission did not reach a verified ready state")


def shutdown(args: argparse.Namespace) -> None:
    with _capture_cancellation() as cancellation:
        record = _run_simulator_shutdown(
            args.udid,
            args.log_dir,
            args.output,
            cancellation=cancellation,
        )
    print(f"Simulator shutdown status: {record['status']}")
    if record["status"] != "success":
        raise EvidenceError("selected simulator shutdown did not complete successfully")


def collect(args: argparse.Namespace) -> None:
    out = args.output
    if out.exists():
        raise EvidenceError("evidence output directory must be new")
    out.mkdir(parents=True)
    _write_json(out / "identity.json", _json_file(args.identity))
    environment = _json_file(args.environment)
    _write_json(out / "environment.json", environment)
    log = args.task_log
    if log.is_symlink() or (log.exists() and not log.is_file()):
        raise EvidenceError("Gradle task log is unsafe")
    (out / "logs").mkdir()
    if log.is_file():
        if log.stat().st_size > MAX_LOG_BYTES:
            raise EvidenceError("Gradle task log is oversized")
        shutil.copyfile(log, out / "logs/gradle-apple.log")
        log_text = log.read_text(encoding="utf-8", errors="replace")
    else:
        (out / "logs/gradle-apple.log").write_text("Gradle task gate was not reached.\n", encoding="utf-8")
        log_text = ""
    log_dir = args.log_dir
    if log_dir.is_symlink():
        raise EvidenceError("log source directory is a symlink")
    if log_dir.is_dir():
        for path in sorted(log_dir.iterdir()):
            if path.suffix != ".log":
                continue
            if path.is_symlink() or not path.is_file():
                raise EvidenceError("log source contains an unsafe entry")
            target = out / "logs" / path.name
            if target.exists():
                continue
            if path.stat().st_size > MAX_LOG_BYTES:
                raise EvidenceError(f"command log is oversized: {path.name}")
            shutil.copyfile(path, target)
    task_observations = _parse_task_log(log_text)
    _write_json(
        out / "outcomes.json",
        {
            "exit_code": args.exit_code,
            **task_observations,
            "all_required_tasks_executed": task_observations["tasks"]
            == {task: "EXECUTED" for task in EXPECTED_TASKS},
            "command": _gradle_command(args.simulator_udid)
            if SIMULATOR_UDID.fullmatch(args.simulator_udid)
            else None,
            "started_at": args.started_at or None,
            "completed_at": args.completed_at or None,
        },
    )
    (out / "xml").mkdir()
    source_xml = args.xml_dir
    if source_xml.is_symlink():
        raise EvidenceError("XML source directory is a symlink")
    if source_xml.is_dir():
        xml_files = sorted(path for path in source_xml.iterdir() if path.name.startswith("TEST-") and path.suffix == ".xml")
        if len(xml_files) > MAX_XML_FILES:
            raise EvidenceError("XML file-count limit exceeded")
        if sum(path.stat().st_size for path in xml_files if path.is_file() and not path.is_symlink()) > MAX_XML_TOTAL_BYTES:
            raise EvidenceError("total XML size limit exceeded")
        for path in xml_files:
            if path.name.startswith("TEST-") and path.suffix == ".xml":
                if path.is_symlink() or not path.is_file():
                    raise EvidenceError("XML source contains an unsafe entry")
                if path.stat().st_size > MAX_XML_FILE_BYTES:
                    raise EvidenceError(f"XML size limit exceeded: {path.name}")
                shutil.copyfile(path, out / "xml" / path.name)
    cases: dict[str, object]
    try:
        cases = _parse_xml(out)
    except EvidenceError as error:
        cases = {
            "schema_version": SCHEMA_VERSION,
            "passed": False,
            "validation_error": str(error),
            "expected_case_count": EXPECTED_COUNT,
        }
    _write_json(out / "cases.json", cases)
    inventory = _inventory(out)
    (out / "SHA256SUMS").write_text(
        "".join(f"{digest}  {name}\n" for name, digest in sorted(inventory.items())),
        encoding="utf-8",
    )
    print(f"Evidence collected; XML validation {'passed' if cases.get('passed') else 'failed'}")
    validation_passed = (
        args.exit_code == 0
        and task_observations["tasks"] == {task: "EXECUTED" for task in EXPECTED_TASKS}
        and cases.get("passed") is True
        and SIMULATOR_UDID.fullmatch(args.simulator_udid) is not None
        and isinstance(environment, dict)
        and isinstance(environment.get("simulator"), dict)
        and environment["simulator"].get("udid") == args.simulator_udid
        and _valid_utc_interval(args.started_at, args.completed_at)
    )
    try:
        collected_identity = _required_identity(_json_file(out / "identity.json"))
        _verify_execution_logs(
            out,
            collected_identity,
            environment,
            json.loads((out / "outcomes.json").read_text(encoding="utf-8")),
        )
    except EvidenceError:
        validation_passed = False
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError):
        validation_passed = False
    print(f"Evidence validation {'passed' if validation_passed else 'failed'}")
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as output:
            output.write(f"validation_passed={str(validation_passed).lower()}\n")


def verify(args: argparse.Namespace) -> None:
    result = _verify_directory(args.directory)
    print(json.dumps(result, indent=2, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    admit_parser = commands.add_parser("admit")
    admit_parser.add_argument("--runtimes", type=Path, required=True)
    admit_parser.add_argument("--devices", type=Path, required=True)
    admit_parser.add_argument("--output", type=Path, required=True)
    admit_parser.set_defaults(run=admit)
    boot_parser = commands.add_parser("boot")
    boot_parser.add_argument("--selection", type=Path, required=True)
    boot_parser.add_argument("--log-dir", type=Path, required=True)
    boot_parser.add_argument("--output", type=Path, required=True)
    boot_parser.set_defaults(run=boot)
    shutdown_parser = commands.add_parser("shutdown")
    shutdown_parser.add_argument("--udid", required=True)
    shutdown_parser.add_argument("--log-dir", type=Path, required=True)
    shutdown_parser.add_argument("--output", type=Path, required=True)
    shutdown_parser.set_defaults(run=shutdown)
    collect_parser = commands.add_parser("collect")
    collect_parser.add_argument("--identity", type=Path, required=True)
    collect_parser.add_argument("--environment", type=Path, required=True)
    collect_parser.add_argument("--task-log", type=Path, required=True)
    collect_parser.add_argument("--simulator-udid", required=True)
    collect_parser.add_argument("--started-at", default="")
    collect_parser.add_argument("--completed-at", default="")
    collect_parser.add_argument("--log-dir", type=Path, required=True)
    collect_parser.add_argument("--xml-dir", type=Path, required=True)
    collect_parser.add_argument("--output", type=Path, required=True)
    collect_parser.add_argument("--exit-code", type=int, required=True)
    collect_parser.set_defaults(run=collect)
    verify_parser = commands.add_parser("verify")
    verify_parser.add_argument("directory", type=Path)
    verify_parser.set_defaults(run=verify)
    binary_parser = commands.add_parser("verify-binary")
    binary_parser.add_argument("--source-root", type=Path, required=True)
    binary_parser.add_argument("--log-dir", type=Path, required=True)
    binary_parser.add_argument("--environment", type=Path, required=True)

    def verify_binary(args: argparse.Namespace) -> None:
        environment = _json_file(args.environment)
        if not isinstance(environment, dict):
            raise EvidenceError("environment must be a JSON object")
        _verify_binary_evidence(args.log_dir, environment, args.source_root)

    binary_parser.set_defaults(run=verify_binary)
    args = parser.parse_args(argv)
    try:
        args.run(args)
    except (EvidenceError, OSError, UnicodeError) as error:
        print(f"evidence validation failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
