"""Install, validate, pull or profile a DepthMobile debug build over ADB."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

from mobile_metrics import summarize


HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
PACKAGE = "com.example.depthmobile"
DEVICE_FILES = f"/sdcard/Android/data/{PACKAGE}/files"


def find_adb():
    direct = shutil.which("adb")
    if direct:
        return direct
    sdk = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    if not sdk and os.environ.get("LOCALAPPDATA"):
        sdk = Path(os.environ["LOCALAPPDATA"]) / "Android/Sdk"
    if sdk:
        path = Path(sdk) / "platform-tools" / ("adb.exe" if os.name == "nt" else "adb")
        if path.is_file():
            return str(path)
    raise ValueError("ADB was not found. Install Android Platform Tools or use --adb.")


def analyze(session, args):
    command = [sys.executable, "-B", str(HERE / "phone_report.py"), str(session),
               "--output", str(session / "report.json"), "--preview", str(session / "paired-preview.png")]
    if args.fixed_view:
        command.append("--fixed-view")
    if args.truth_manifest:
        command.extend(["--truth-manifest", str(args.truth_manifest)])
    if args.wall_m is not None:
        command.extend(["--wall-m", str(args.wall_m)])
    subprocess.run(command, check=True)


def run(args):
    if args.action == "analyze":
        if not args.capture_dir:
            raise ValueError("Specify --capture-dir")
        analyze(args.capture_dir, args)
        return

    prefix = [args.adb or find_adb()]
    if args.serial:
        prefix.extend(["-s", args.serial])

    def adb(*command, capture=False, check=True):
        return subprocess.run([*prefix, *map(str, command)], check=check, capture_output=capture,
                              encoding="utf-8", errors="replace")

    def start(*extra, wait=False):
        launch = ["shell", "am", "start"]
        if wait:
            launch.append("-W")
        adb(*launch, "-n", f"{PACKAGE}/.MainActivity", *extra)

    if args.action == "install":
        apk = args.apk or PROJECT / "build/phone/DepthMobile-capture-debug.apk"
        if not args.apk and not apk.is_file():
            apk = PROJECT / "app/build/outputs/apk/debug/app-debug.apk"
        if not apk.is_file():
            raise ValueError(f"APK not found: {apk}")
        adb("install", "-r", apk)
        start()
        return

    args.output_root.mkdir(parents=True, exist_ok=True)
    if args.action == "validate":
        token = str(time.time_ns() // 1_000_000)
        filename = f"isodepth-check-{token}.json"
        remote = f"{DEVICE_FILES}/{filename}"
        adb("shell", "am", "force-stop", PACKAGE)
        start("--es", "validate_contours", token, wait=True)
        until = time.monotonic() + 30
        while adb("shell", "test", "-f", remote, capture=True, check=False).returncode:
            if time.monotonic() > until:
                raise ValueError("Native validation report did not appear within 30 seconds")
            time.sleep(0.5)
        output = args.output_root / filename
        adb("pull", remote, output)
        result = json.loads(output.read_text(encoding="utf-8"))
        for entry in result["checks"]:
            print(entry["name"], "PASS" if entry["passed"] else f"FAIL {entry['error']}")
        if not result["passed"]:
            raise ValueError(f"Native validation failed. See {output}")
        print(output)
    elif args.action == "pull":
        remote = f"{DEVICE_FILES}/isodepth-captures"
        folders = adb("shell", "ls", "-1t", remote, capture=True).stdout.splitlines()
        latest = next((folder for folder in folders if re.fullmatch(r"\d{13}-[a-f0-9]{8}", folder)), None)
        if latest is None:
            raise ValueError("No capture found. First tap the capture button on the phone.")
        adb("pull", f"{remote}/{latest}", args.output_root)
        analyze(args.output_root / latest, args)
    elif args.action == "profile":
        output = args.output_root / datetime.now().strftime("profile-%Y%m%d-%H%M%S")
        output.mkdir()
        for mode in ("legacy", "spline_raw", "tracked"):
            adb("shell", "am", "force-stop", PACKAGE)
            start("--es", "contours", mode, "--ez", "profile_contours", "true", wait=True)
            print(f"Recording {mode} for {args.seconds}s. Keep the camera and scene fixed.", flush=True)
            time.sleep(args.seconds)
            pid = adb("shell", "pidof", "-s", PACKAGE, capture=True).stdout.strip()
            if not pid.isdigit():
                raise ValueError(f"App process unavailable for {mode}")
            log = adb("logcat", "-d", f"--pid={pid}", "-s", "DEPTH_PERF:D", "*:S", capture=True).stdout
            (output / f"{mode}.log").write_text(log, encoding="utf-8")
            report = summarize(log.splitlines(), 30)
            if not any(run["processed_fps"] is not None for run in report):
                raise ValueError(f"No consecutive frames for {mode}. See {output}")
            (output / f"{mode}.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "validate", "pull", "analyze", "profile"))
    parser.add_argument("--apk", type=Path)
    parser.add_argument("--capture-dir", type=Path)
    parser.add_argument("--output-root", type=Path, default=PROJECT / "build/phone")
    parser.add_argument("--truth-manifest", type=Path)
    parser.add_argument("--serial")
    parser.add_argument("--adb")
    parser.add_argument("--fixed-view", action="store_true")
    parser.add_argument("--wall-m", type=float)
    parser.add_argument("--seconds", type=int, default=25)
    args = parser.parse_args()
    if not 15 <= args.seconds <= 300:
        parser.error("--seconds must be between 15 and 300")
    try:
        run(args)
    except subprocess.CalledProcessError as error:
        parser.error(error.stderr.strip() if error.stderr else str(error))
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
