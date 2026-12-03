"""Summarize per-frame DEPTH_PERF logs from a continuous phone capture."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re

import numpy as np


FRAME = re.compile(
    r"frame=(\d+) inference=(\d+)ms contour=(-?\d+)ms mode=(\w+) endToEnd=(\d+)ms interval=(\d+)ms"
)
MEMORY = re.compile(r"frame=(\d+) mode=(\w+) pssKiB=(\d+)")


def duration(values):
    if not values:
        return None
    return {
        "count": len(values), "median_ms": float(np.median(values)),
        "p95_ms": float(np.percentile(values, 95)),
    }


def summarize(lines, warmup):
    sessions = []
    current = None
    for line in lines:
        frame = FRAME.search(line)
        if frame:
            n, inference, contour, mode, end_to_end, interval = frame.groups()
            n = int(n)
            if current is None or n <= current["last_frame"] or current["mode"] != mode:
                current = {"mode": mode, "first_frame": n, "last_frame": n,
                           "frames": [], "pss": []}
                sessions.append(current)
            current["last_frame"] = n
            if n - current["first_frame"] >= warmup:
                current["frames"].append((n, int(inference), int(contour), int(end_to_end), int(interval)))
            continue
        memory = MEMORY.search(line)
        if memory and current and current["frames"]:
            n, mode, value = memory.groups()
            if current["mode"] == mode and current["frames"][-1][0] == int(n):
                current["pss"].append(int(value))

    reports = []
    for session in sessions:
        frames = session["frames"]
        if not frames:
            continue
        intervals = [b[4] for a, b in zip(frames, frames[1:]) if b[0] == a[0] + 1 and b[4] > 0]
        reports.append({
            "mode": session["mode"],
            "first_measured_frame": frames[0][0],
            "last_measured_frame": frames[-1][0],
            "frame_count": len(frames),
            "processed_fps": 1000 * len(intervals) / sum(intervals) if intervals else None,
            "inference": duration([row[1] for row in frames]),
            "contour_updates": duration([row[2] for row in frames if row[2] >= 0]),
            "end_to_end_before_render": duration([row[3] for row in frames]),
            "pss_samples": len(session["pss"]),
            "max_sampled_pss_kib": max(session["pss"], default=None),
        })
    return reports


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--warmup-frames", type=int, default=30)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.warmup_frames < 0:
        parser.error("Warm-up must be nonnegative")
    reports = summarize(args.log.read_text(encoding="utf-8-sig", errors="replace").splitlines(),
                        args.warmup_frames)
    if not reports or not any(run["processed_fps"] is not None for run in reports):
        parser.error("No consecutive frame measurements. Capture with profile_contours=true.")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(reports, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
