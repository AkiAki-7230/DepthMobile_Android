"""Evaluate paired Android captures. Inputs and image coordinates are described in README.md."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

import cv2
import numpy as np

from benchmark import combined, confidence_metrics, decode_curve, depth_metrics, measure, nearest, sample_path


def curve_path(curve):
    points = np.asarray(curve["points"], dtype=float).reshape(-1, 2) - 0.5
    pieces = [{"first_control": a, "second_control": b, "end": c}
              for a, b, c in points[1:].reshape(-1, 3, 2)]
    return decode_curve({"start": points[0], "pieces": pieces})


def displacement(paths, previous):
    forward = nearest(paths, previous)
    return float((forward.mean() + nearest(previous, paths).mean()) / 2) if forward.size else None


def depth_supported_edges(depth, levels, tracked):
    """Measure only supported, unambiguous links between open curves in adjacent layers."""
    by_level = {level: [] for level in levels}
    for curve, path in tracked:
        if np.linalg.norm(path[-1] - path[0]) > 0.1 and len(path) >= 5:
            by_level[curve["meters"]].append((curve["id"], sample_path(path)))
    layers = []
    for near, far in zip(levels, levels[1:]):
        first, second = by_level[near], by_level[far]
        candidates = defaultdict(list)
        reverse = defaultdict(list)
        for a_id, a in first:
            a_ends = a[[0, -1]]
            a_tangent = a[[1, -2]] - a_ends
            for b_id, b in second:
                direct = np.linalg.norm(a_ends - b[[0, -1]], axis=1).mean()
                flipped = np.linalg.norm(a_ends - b[[-1, 0]], axis=1).mean()
                if flipped < direct:
                    b = b[::-1]
                b_ends = b[[0, -1]]
                gap = np.linalg.norm(a_ends - b_ends, axis=1)
                if gap.min() < 1 or gap.max() > 24:
                    continue
                b_tangent = b[[1, -2]] - b_ends
                norm = np.linalg.norm(a_tangent, axis=1) * np.linalg.norm(b_tangent, axis=1)
                if np.any(norm <= 1e-6):
                    continue
                angle = np.sum(a_tangent * b_tangent, axis=1) / norm
                if angle.min() < 0.75:
                    continue
                positions = np.rint(np.linspace(a_ends, b_ends, 7)).astype(int)
                x, y = positions[..., 0], positions[..., 1]
                if np.any((x < 0) | (x >= depth.shape[1]) | (y < 0) | (y >= depth.shape[0])):
                    continue
                observed = depth[y, x]
                difference = np.diff(observed, axis=0)
                if (not np.isfinite(observed).all() or np.any(observed <= 0)
                        or np.any(np.abs(observed[0] - near) > 0.08 * near + 0.05)
                        or np.any(np.abs(observed[-1] - far) > 0.08 * far + 0.05)
                        or np.any(difference < -0.08 * (far - near))
                        or np.any(difference > 0.65 * (far - near))):
                    continue
                cost = float(gap.mean() + 6 * (1 - angle.mean()))
                candidates[a_id].append((cost, b_id))
                reverse[b_id].append((cost, a_id))

        def unique_best(ranked):
            ranked.sort()
            return ranked[0][1] if len(ranked) == 1 or ranked[0][0] * 1.2 < ranked[1][0] else None

        backward = {uid: unique_best(ranked) for uid, ranked in reverse.items()}
        links = []
        for uid, ranked in candidates.items():
            match = unique_best(ranked)
            if backward.get(match) == uid:
                links.append([uid, match])
        eligible = len(first)
        layers.append({"near_m": near, "far_m": far, "near_open": eligible, "far_open": len(second),
                       "supported_candidates": sum(len(group) for group in candidates.values()),
                       "accepted_fraction_of_near_open": len(links) / eligible if eligible else None,
                       "links": links})
    return layers


def legacy_crop(folder, frame, shape, roi):
    width, height = frame["legacy_width"], frame["legacy_height"]
    rgba = np.fromfile(folder / "legacy.rgba", dtype=np.uint8).reshape(height, width, 4)
    x, y, w, h = roi
    return cv2.resize(rgba, shape[::-1], interpolation=cv2.INTER_NEAREST)[y:y+h, x:x+w]


def preview_frame(folder, paths, legacy, output, undistorted):
    height, width = legacy.shape[:2]
    rgb = cv2.imdecode(np.fromfile(folder / "rgb.jpg", dtype=np.uint8), cv2.IMREAD_COLOR)
    if rgb is None:
        raise ValueError(f"Unreadable RGB in {folder}")
    base = cv2.resize(rgb, (width, height), interpolation=cv2.INTER_AREA)
    alpha = legacy[:, :, 3:4] / 255
    legacy_color = legacy[:, :, :3][:, :, ::-1]
    # Calibrated legacy is rendered back into the original view, while RGB is model input.
    backdrop = np.zeros_like(base) if undistorted else base
    panels = [(backdrop * (1 - alpha) + legacy_color * alpha).astype(np.uint8)]
    for method in ("spline", "tracked"):
        panel = base.copy()
        for curve, path in paths[method]:
            points = np.rint(path * 16).astype(np.int32)
            cv2.polylines(panel, [points], False, (50, 230, 255) if curve["smoothed"] else (100, 255, 100),
                          1, cv2.LINE_AA, shift=4)
        panels.append(panel)
    success, image = cv2.imencode(".png", np.hstack(panels))
    if not success:
        raise ValueError("Unable to encode paired preview")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(image.tobytes())


def session_report(folder, fixed_view, tolerance, truth_path=None, wall_m=None, preview=None):
    session = json.loads((folder / "session.json").read_text(encoding="utf-8"))
    if session["format_version"] != 1:
        raise ValueError("Unsupported capture format")
    truth = json.loads(truth_path.read_text(encoding="utf-8")) if truth_path else {}
    rows, confidence = [], defaultdict(list)
    previous = None
    for frame_folder in sorted(folder.iterdir()):
        if not frame_folder.name.isdigit() or not (frame_folder / "frame.json").is_file():
            continue
        frame = json.loads((frame_folder / "frame.json").read_text(encoding="utf-8"))
        raw_depth = np.fromfile(frame_folder / "depth.f32", dtype="<f4").reshape(frame["depth_height"], frame["depth_width"])
        x, y, w, h = frame["roi"]
        depth = raw_depth[y:y+h, x:x+w]
        if depth.shape != (h, w) or not (frame_folder / "rgb.jpg").is_file():
            raise ValueError(f"Invalid depth ROI or missing RGB in {frame_folder}")
        legacy_image = legacy_crop(frame_folder, frame, raw_depth.shape, frame["roi"])
        legacy = np.argwhere(legacy_image[:, :, 3] > 0)[:, ::-1]
        methods = {key: [(curve, curve_path(curve)) for curve in frame[key]] for key in ("spline", "tracked")}
        if preview and not rows:
            preview_frame(frame_folder, methods, legacy_image, preview, frame["undistorted"])
        tracked = methods["tracked"]
        paired_times = frame["contour_ms"]
        row = {"frame": frame["frame"], "camera_timestamp_ns": frame["camera_timestamp_ns"],
               "processing_order": frame["processing_order"],
               "contour_ms": {"legacy": paired_times["legacy"], "spline": paired_times["spline"],
                              "tracking": paired_times["tracking"],
                              "tracked_total": paired_times["spline"] + paired_times["tracking"]},
               "legacy_nonzero_alpha_pixels": len(legacy),
               "spline_curves": len(methods["spline"]), "tracked_curves": len(tracked),
               "smoothed_curves": sum(curve["smoothed"] for curve, _ in tracked),
               "adjacent_layers": depth_supported_edges(depth, frame["levels_m"], tracked)}
        sample_sets = {name: combined([sample_path(path) for _, path in entries]) for name, entries in methods.items()}
        sample_sets["legacy"] = legacy
        ids = {curve["id"]: curve["meters"] for curve, _ in tracked}
        if previous and frame["frame"] == previous["frame"] + 1:
            row["frame_gap_ms"] = (frame["camera_timestamp_ns"] - previous["timestamp"]) / 1e6
            row["retained_tracks"] = len(ids.keys() & previous["ids"].keys())
            if fixed_view and previous["roi"] == frame["roi"]:
                row["fixed_view_temporal_px"] = {name: displacement(points, previous["points"][name])
                                                  for name, points in sample_sets.items()}
        previous = {"frame": frame["frame"], "timestamp": frame["camera_timestamp_ns"],
                    "roi": frame["roi"], "ids": ids, "points": sample_sets}

        spec = truth.get(frame_folder.name, {})
        refs = {name: np.load(truth_path.parent / spec[name], allow_pickle=False)
                for name in ("axial_depth", "ray_range") if name in spec}
        if wall_m is not None:
            wall = np.full(depth.shape, np.nan, dtype=np.float32)
            ry, rx = max(1, depth.shape[0] // 4), max(1, depth.shape[1] // 4)
            wall[ry:-ry, rx:-rx] = wall_m
            refs["axial_depth"] = wall
        if any(ref.shape != depth.shape for ref in refs.values()):
            raise ValueError(f"Depth reference for {frame_folder.name} must match the unpadded depth grid")
        if refs:
            row["depth_vs_independent_reference"] = depth_metrics(depth, refs)
        if "contours" in spec:
            reference = json.loads((truth_path.parent / spec["contours"]).read_text(encoding="utf-8"))
            row["curve_vs_independent_reference"] = []
            for level_str, paths in reference.items():
                level = float(level_str)
                target = [np.asarray(path, dtype=float) for path in paths]
                for method, entries in methods.items():
                    group = [(curve, path) for curve, path in entries if abs(curve["meters"] - level) < 1e-5]
                    metrics, events, _ = measure([path for _, path in group], target, tolerance)
                    confidence[method].extend((curve["confidence"], event) for (curve, _), event in zip(group, events))
                    row["curve_vs_independent_reference"].append({"method": method, "level_m": level, **metrics})
                    if method == "spline":
                        for gate in (0.4, 0.6, 0.8):
                            gated, _, _ = measure([path for curve, path in group if curve["confidence"] >= gate],
                                                  target, tolerance)
                            row["curve_vs_independent_reference"].append(
                                {"method": "spline_gated", "threshold": gate, "level_m": level, **gated})
        rows.append(row)
    if not rows:
        raise ValueError("Capture has no completed frames")
    timings = {}
    for method in rows[0]["contour_ms"]:
        values = [row["contour_ms"][method] for row in rows]
        timings[method] = {"median_ms": float(np.median(values)), "p95_ms": float(np.percentile(values, 95))}
    return {"session": session, "recorded_frames": len(rows),
            "complete": (folder / "complete").is_file() and len(rows) == session["planned_frames"],
            "fixed_view": fixed_view,
            "paired_contour_timings": timings,
            "confidence_vs_independent_contours": {method: confidence_metrics(samples) for method, samples in confidence.items()},
            "frames": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--fixed-view", action="store_true", help="Camera and scene remained fixed")
    parser.add_argument("--truth-manifest", type=Path)
    parser.add_argument("--preview", type=Path, help="Save first frame as legacy, spline and tracked panels")
    parser.add_argument("--wall-m", type=float, help="Measured axial distance to a flat fronto-parallel wall filling the central ROI")
    parser.add_argument("--tolerance", type=float, default=2)
    args = parser.parse_args()
    if args.wall_m is not None and (args.truth_manifest or not args.fixed_view or not 0 < args.wall_m < np.inf):
        parser.error("--wall-m requires a positive finite distance and --fixed-view, without --truth-manifest")
    if not 0 < args.tolerance < np.inf:
        parser.error("--tolerance must be positive and finite")
    try:
        report = session_report(args.session, args.fixed_view, args.tolerance, args.truth_manifest, args.wall_m, args.preview)
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(f"{report['recorded_frames']} paired frames -> {args.output}")


if __name__ == "__main__":
    main()
