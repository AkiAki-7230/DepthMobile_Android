"""Evaluate paired Android captures. Inputs and image coordinates are described in README.md."""

import argparse
from collections import Counter, defaultdict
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


def tracking_geometry(curve):
    points = np.asarray(curve["points"], dtype=np.float32).reshape(-1, 2)
    pieces = (len(points) - 1) // 3
    knot = (pieces // 2) * 3
    middle = points[knot]
    if pieces % 2:
        a, b, c, d = points[knot:knot + 4]
        middle = (a + 3 * b + 3 * c + d) / 8
    return points[[0, -1]], middle, np.linalg.norm(points[0] - points[-1]) < 0.1


def tracking_diagnostics(raw, tracked, previous, frame_gap_ms, same_size):
    # Historical captures store the tracker input and the accepted IDs.
    # Replay the candidate gates, then use device IDs and flags for the outcome.
    counts = Counter(dict.fromkeys((
        "reset", "no_same_depth", "open_closed_mismatch", "endpoint_gate", "midpoint_gate",
        "no_reciprocal_match", "control_count", "control_displacement", "depth_support", "smoothed"
    ), 0))
    if not same_size or not 0 < frame_gap_ms <= 500:
        counts["reset"] = len(raw)
        return dict(counts)
    by_level = defaultdict(list)
    by_id = {}
    for curve in previous:
        by_level[curve["meters"]].append(tracking_geometry(curve))
        by_id[curve["id"]] = curve
    for curve, output in zip(raw, tracked):
        prior = by_id.get(output["id"])
        if output["smoothed"]:
            counts["smoothed"] += 1
        elif prior is not None:
            # An accepted output without smoothing stores the oriented input controls.
            points = np.asarray(output["points"], dtype=np.float32).reshape(-1, 2)
            old_points = np.asarray(prior["points"], dtype=np.float32).reshape(-1, 2)
            if points.shape != old_points.shape:
                counts["control_count"] += 1
            elif np.any(np.linalg.norm(points - old_points, axis=1) > 4):
                counts["control_displacement"] += 1
            else:
                counts["depth_support"] += 1
        else:
            ends, middle, closed = tracking_geometry(curve)
            same_depth = by_level[curve["meters"]]
            same_topology = [(e, m) for e, m, c in same_depth if c == closed]
            close_ends = [m for e, m in same_topology if min(
                np.linalg.norm(ends - e, axis=1).max(),
                np.linalg.norm(ends - e[::-1], axis=1).max()
            ) <= 10]
            if not same_depth:
                counts["no_same_depth"] += 1
            elif not same_topology:
                counts["open_closed_mismatch"] += 1
            elif not close_ends:
                counts["endpoint_gate"] += 1
            elif not any(np.linalg.norm(middle - m) <= 10 for m in close_ends):
                counts["midpoint_gate"] += 1
            else:
                counts["no_reciprocal_match"] += 1
    return dict(counts)


def layer_samples(methods, levels):
    return {name: {
        level: [sample_path(path) for curve, path in entries if curve["meters"] == level]
        for level in levels
    } for name, entries in methods.items()}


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
    for method in paths:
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
    tracking_totals = Counter()
    depth_gate_totals = Counter()
    truth_coverage = Counter(dict.fromkeys(("depth_reference_frames", "contour_reference_frames"), 0))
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
        methods = {key: [(curve, curve_path(curve)) for curve in frame[key]]
                   for key in ("spline", "tracked", "spline_gated_depth") if key in frame}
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
        if "spline_gated_depth" in methods:
            row["depth_gate"] = frame["depth_gate"]
            row["depth_alpha"] = frame["depth_alpha"]
            depth_gate_totals.update([frame["depth_gate"]])
            for name in ("depth_stabilization", "spline_gated_depth"):
                row["contour_ms"][name] = paired_times[name]
            row["contour_ms"]["gated_depth_total"] = (
                paired_times["spline_gated_depth"] + paired_times["depth_stabilization"])
        by_layer = layer_samples(methods, frame["levels_m"])
        sample_sets = {name: combined([part for parts in layers.values() for part in parts])
                       for name, layers in by_layer.items()}
        sample_sets["legacy"] = legacy
        ids = {curve["id"]: curve["meters"] for curve, _ in tracked}
        if previous and frame["frame"] == previous["frame"] + 1:
            row["frame_gap_ms"] = (frame["camera_timestamp_ns"] - previous["timestamp"]) / 1e6
            row["retained_tracks"] = len(ids.keys() & previous["ids"].keys())
            if frame.get("tracking_diagnostics_version") == 2 or any(
                    "tracking_outcome" in curve for curve in frame["tracked"]):
                gates = dict(Counter(curve["tracking_outcome"] for curve in frame["tracked"]))
            else:
                gates = tracking_diagnostics(frame["spline"], frame["tracked"], previous["tracked"],
                                             row["frame_gap_ms"], previous["roi"][2:] == frame["roi"][2:])
            row["tracking_gates"] = gates
            tracking_totals.update(gates)
            if fixed_view and previous["roi"] == frame["roi"]:
                row["fixed_view_temporal_px"] = {name: displacement(points, previous["points"][name])
                                                  for name, points in sample_sets.items()
                                                  if name in previous["points"]}
                row["fixed_view_by_level"] = []
                for level in frame["levels_m"]:
                    entry = {"level_m": level}
                    for name, layers in by_layer.items():
                        current_parts = layers[level]
                        prior_parts = previous["layers"].get(name, {}).get(level, [])
                        entry[name] = {
                            "curves": len(current_parts),
                            "previous_curves": len(prior_parts),
                            "temporal_px": displacement(combined(current_parts), combined(prior_parts)),
                        }
                    row["fixed_view_by_level"].append(entry)
        previous = {"frame": frame["frame"], "timestamp": frame["camera_timestamp_ns"],
                    "roi": frame["roi"], "ids": ids, "points": sample_sets,
                    "tracked": frame["tracked"], "layers": by_layer}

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
            truth_coverage["depth_reference_frames"] += 1
            row["depth_vs_independent_reference"] = depth_metrics(depth, refs)
        if "contours" in spec:
            reference = json.loads((truth_path.parent / spec["contours"]).read_text(encoding="utf-8"))
            truth_coverage["contour_reference_frames"] += bool(reference)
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
    for method in dict.fromkeys(name for row in rows for name in row["contour_ms"]):
        values = [row["contour_ms"][method] for row in rows if method in row["contour_ms"]]
        timings[method] = {"median_ms": float(np.median(values)), "p95_ms": float(np.percentile(values, 95))}
    temporal_samples = defaultdict(lambda: defaultdict(list))
    layer_counts = defaultdict(list)
    presence_changes = Counter()
    for row in rows:
        for layer in row.get("fixed_view_by_level", []):
            for method in (key for key in layer if key != "level_m"):
                level = layer["level_m"]
                samples = temporal_samples[level][method]
                key = level, method
                stats = layer[method]
                if not layer_counts[key]:
                    layer_counts[key].append(stats["previous_curves"])
                layer_counts[key].append(stats["curves"])
                presence_changes[key] += bool(stats["curves"]) != bool(stats["previous_curves"])
                distance_px = stats["temporal_px"]
                if distance_px is not None:
                    samples.append(distance_px)
    temporal_summary = [
        {"level_m": level, **{method: {
            "pairs": len(samples),
            "p50_px": float(np.median(samples)) if samples else None,
            "p95_px": float(np.percentile(samples, 95)) if samples else None,
            "curve_count_std": float(np.std(layer_counts[level, method])),
            "layer_presence_changes": presence_changes[level, method],
        } for method, samples in methods.items()}}
        for level, methods in sorted(temporal_samples.items())
    ]
    return {"session": session, "recorded_frames": len(rows),
            "complete": (folder / "complete").is_file() and len(rows) == session["planned_frames"],
            "fixed_view": fixed_view,
            "paired_contour_timings": timings,
            "tracking_gate_totals": dict(tracking_totals),
            "depth_gate_totals": dict(depth_gate_totals),
            "fixed_view_by_level_summary": temporal_summary,
            "independent_truth_coverage": dict(truth_coverage),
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
