#!/usr/bin/env python3
"""Fail-closed collection and verification for exact-source Apple SDK runs."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

MAX_XML_FILES = 100
MAX_XML_FILE_BYTES = 10 * 1024 * 1024
MAX_XML_TOTAL_BYTES = 50 * 1024 * 1024
MAX_TESTCASES = 10_000
MAX_LOG_BYTES = 100 * 1024 * 1024
SCHEMA_VERSION = 1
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
    r"^> Task (?P<task>:[A-Za-z0-9_:.-]+)(?: (?P<outcome>FAILED|SKIPPED|NO-SOURCE|UP-TO-DATE|FROM-CACHE))?$"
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


def _task_outcomes(log_text: str) -> dict[str, str]:
    observed: dict[str, list[str]] = {task: [] for task in EXPECTED_TASKS}
    for line in log_text.splitlines():
        match = TASK_LINE.fullmatch(line.strip())
        if match and match["task"] in observed:
            observed[match["task"]].append(match["outcome"] or "EXECUTED")
    outcomes = {}
    for task, results in observed.items():
        if len(results) != 1:
            outcomes[task] = "MISSING_OR_DUPLICATE"
        else:
            outcomes[task] = results[0]
    return outcomes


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
        "simulator-bootstatus.log",
        "simulator-uname.log",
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
    if _read_log(root, "uname.log").strip() != "arm64" or _read_log(root, "simulator-uname.log").strip() != "arm64":
        raise EvidenceError("host or simulator is not native arm64")
    macos_log = _read_log(root, "sw_vers.log")
    if "ProductName:	macOS" not in macos_log or f"ProductVersion:	{environment['macos']}" not in macos_log:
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
    if _task_outcomes(_read_log(root, "gradle-apple.log")) != outcomes.get("tasks"):
        raise EvidenceError("recorded task outcomes differ from the actual Gradle log")

    selected = _device_from_simctl(
        _json_file(root / "logs" / "simctl-runtimes.log"),
        _json_file(root / "logs" / "simctl-devices.log"),
    )
    if selected != environment.get("simulator"):
        raise EvidenceError("selected simulator metadata differs from simctl inventory")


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
        if re.search(rb"<!\s*(DOCTYPE|ENTITY)\b", data, re.IGNORECASE):
            raise EvidenceError(f"DTD/entity declarations are forbidden: {path.name}")
        try:
            document = ET.fromstring(data)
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
    if outcomes.get("exit_code") != 0:
        raise EvidenceError("Gradle command did not exit successfully")
    if outcomes.get("tasks") != {task: "EXECUTED" for task in EXPECTED_TASKS}:
        raise EvidenceError("required Gradle task outcomes are not all executed")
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
    tasks = _task_outcomes(log_text)
    _write_json(
        out / "outcomes.json",
        {
            "exit_code": args.exit_code,
            "tasks": tasks,
            "all_required_tasks_executed": tasks == {task: "EXECUTED" for task in EXPECTED_TASKS},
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
        and tasks == {task: "EXECUTED" for task in EXPECTED_TASKS}
        and cases.get("passed") is True
        and SIMULATOR_UDID.fullmatch(args.simulator_udid) is not None
        and isinstance(environment, dict)
        and isinstance(environment.get("simulator"), dict)
        and environment["simulator"].get("udid") == args.simulator_udid
        and _valid_utc_interval(args.started_at, args.completed_at)
    )
    try:
        _required_identity(_json_file(out / "identity.json"))
    except EvidenceError:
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
    args = parser.parse_args(argv)
    try:
        args.run(args)
    except (EvidenceError, OSError, UnicodeError) as error:
        print(f"evidence validation failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
