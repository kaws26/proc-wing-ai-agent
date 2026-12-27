#!/usr/bin/env python3
"""Run the project's tests using only the Python standard library."""

from __future__ import annotations

import argparse
import fnmatch
import importlib.util
import os
import shlex
import subprocess
import sys
import time
import trace
import unittest
from pathlib import Path
from typing import Sequence


ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"
TESTS = ROOT / "tests"
GROUPS = ("unit", "integration", "e2e")
REEXEC_ENV = "PROC_WING_TEST_REEXEC"
LIVE_GROQ_ENV = "PROC_WING_TEST_LIVE_GROQ"
FAST_ENV = "PROC_WING_TEST_FAST"
REQUIRED_MODULES = ("fastapi", "groq", "pydantic", "dotenv")
SAFE_EMAIL_ENV = (
    "SMTP_HOST",
    "SMTP_PORT",
    "SMTP_USER",
    "SMTP_PASS",
    "FROM_EMAIL",
    "IMAP_HOST",
    "IMAP_PORT",
    "IMAP_USER",
    "IMAP_PASS",
    "TEST_EMAIL_OVERRIDE",
)


class SummaryResult(unittest.TextTestResult):
    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)
        self.passed = 0

    def addSuccess(self, test: unittest.case.TestCase) -> None:
        self.passed += 1
        super().addSuccess(test)


class SummaryRunner(unittest.TextTestRunner):
    resultclass = SummaryResult


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    for group in GROUPS:
        parser.add_argument(f"--{group}", action="store_true", help=f"run only {group} tests (groups may be combined)")
    parser.add_argument("--fast", action="store_true", help="skip slow and network-dependent tests")
    parser.add_argument("-k", dest="pattern", help="filter test names (unittest pattern)")
    parser.add_argument("-v", "--verbose", action="store_true", help="show each test name")
    parser.add_argument("--coverage", action="store_true", help="write standard-library trace coverage to coverage/")
    parser.add_argument("--network", action="store_true", help="opt in to the live Groq evaluation (requires a key)")
    return parser.parse_args(argv)


def venv_python() -> Path:
    if os.name == "nt":
        return BACKEND / ".venv" / "Scripts" / "python.exe"
    return BACKEND / ".venv" / "bin" / "python"


def quote_command(command: Sequence[str]) -> str:
    if os.name == "nt":
        return subprocess.list2cmdline(list(command))
    return shlex.join(command)


def reexec_in_venv(argv: Sequence[str]) -> int | None:
    interpreter = venv_python()
    if (
        os.environ.get(REEXEC_ENV) == "1"
        or not interpreter.is_file()
        or Path(sys.executable).resolve() == interpreter.resolve()
    ):
        return None

    command = [str(interpreter), str(Path(__file__).resolve()), *argv]
    env = os.environ.copy()
    env[REEXEC_ENV] = "1"
    print(f"Using project interpreter: {interpreter}", flush=True)
    print(f"Command: {quote_command(command)}", flush=True)
    return subprocess.run(command, cwd=ROOT, env=env, check=False).returncode


def configure_test_environment(include_network: bool, fast: bool) -> None:
    for name in SAFE_EMAIL_ENV:
        os.environ[name] = ""
    os.environ["SEND_REAL_EMAILS"] = "false"
    os.environ[LIVE_GROQ_ENV] = "1" if include_network else "0"
    os.environ[FAST_ENV] = "1" if fast else "0"
    if not include_network:
        os.environ["GROQ_API_KEY"] = ""


def check_prerequisites(include_network: bool) -> str | None:
    if sys.version_info < (3, 10):
        return "Python 3.10 or later is required. Install a supported Python and rerun `python setup.py`."

    sys.path.insert(0, str(BACKEND))
    missing = [name for name in REQUIRED_MODULES if importlib.util.find_spec(name) is None]
    if missing:
        return (
            f"Missing Python dependencies: {', '.join(missing)}. "
            "From the repository root, run `python setup.py`, then `python test.py`."
        )

    required_data = ("invoices.csv", "playbook.json", "sample_replies.md")
    missing_data = [name for name in required_data if not (ROOT / name).is_file()]
    if missing_data:
        return f"Missing project data files: {', '.join(missing_data)}."

    if include_network:
        key = os.environ.get("GROQ_API_KEY", "").strip()
        if not key or key.lower().startswith(("your_", "example.com", "changeme", "replace_")):
            return (
                "The live Groq evaluation needs GROQ_API_KEY in the process environment. "
                "The runner does not load keys from backend/.env for network tests."
            )
    return None


def selected_groups(args: argparse.Namespace) -> list[str]:
    selected = [group for group in GROUPS if getattr(args, group)]
    return selected or list(GROUPS)


def build_suite(groups: Sequence[str]) -> unittest.TestSuite:
    loader = unittest.TestLoader()
    suites = [
        loader.discover(
            start_dir=str(TESTS / group),
            pattern="test_*.py",
            top_level_dir=str(ROOT),
        )
        for group in groups
    ]
    return unittest.TestSuite(suites)


def filter_suite(suite: unittest.TestSuite, expression: str | None) -> unittest.TestSuite:
    if not expression:
        return suite

    selected: list[unittest.case.TestCase] = []
    wildcard = any(character in expression for character in "*?[")

    def collect(current: unittest.TestSuite) -> None:
        for test in current:
            if isinstance(test, unittest.TestSuite):
                collect(test)
                continue
            test_id = test.id()
            method_name = getattr(test, "_testMethodName", "")
            if wildcard:
                matched = fnmatch.fnmatchcase(test_id, expression) or fnmatch.fnmatchcase(
                    method_name, expression
                )
            else:
                matched = expression.casefold() in test_id.casefold()
            if matched:
                selected.append(test)

    collect(suite)
    return unittest.TestSuite(selected)


def main(argv: Sequence[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    args = parse_args(raw_args)

    if args.network and args.fast:
        print("Error: --network cannot be combined with --fast.", file=sys.stderr)
        return 2
    groups = selected_groups(args)
    if args.network and "e2e" not in groups:
        print("Error: --network requires --e2e or no group selector.", file=sys.stderr)
        return 2

    child_status = reexec_in_venv(raw_args)
    if child_status is not None:
        return child_status

    configure_test_environment(args.network, args.fast)
    error = check_prerequisites(args.network)
    if error:
        print(f"Prerequisite check failed: {error}", file=sys.stderr)
        return 2

    command = [sys.executable, str(Path(__file__).resolve()), *raw_args]
    print(f"Command: {quote_command(command)}")
    print("Underlying runner: standard-library unittest discovery and TextTestRunner.")
    for group in groups:
        print(f"Discovery: tests/{group}/test_*.py")
    if args.pattern:
        print(f"Test filter: -k {args.pattern}")
    if args.network:
        print("Live Groq evaluation enabled; no SMTP or IMAP credentials are passed to tests.")
    elif "e2e" in groups:
        print("Live Groq evaluation is skipped by default; use --e2e --network to opt in.")

    suite = filter_suite(build_suite(groups), args.pattern)
    if suite.countTestCases() == 0:
        print("No tests matched the selected groups and filter.", file=sys.stderr)
        return 2

    runner = SummaryRunner(verbosity=2 if args.verbose else 1)
    started = time.monotonic()
    if args.coverage:
        tracer = trace.Trace(count=True, trace=False)
        result = tracer.runfunc(runner.run, suite)
        tracer.results().write_results(summary=True, coverdir=str(ROOT / "coverage"))
        print(f"Coverage files written to {ROOT / 'coverage'}")
    else:
        result = runner.run(suite)
    duration = time.monotonic() - started

    failed = len(result.failures) + len(result.errors)
    skipped = len(result.skipped)
    print(
        "Summary: "
        f"passed={result.passed} failed={failed} skipped={skipped} "
        f"duration={duration:.2f}s"
    )
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
