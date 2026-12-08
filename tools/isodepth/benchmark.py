"""Evaluate metric contours against independent geometry in depth-map coordinates."""

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import subprocess
import tempfile
import time

import cv2
import numpy as np


def join_paths(segments):
    """Follow edges with the same endpoint, leaving ambiguous junctions open."""
    adjacency = defaultdict(list)
    points = {}
    edges = []
    for a, b in segments:
        a_key, b_key = tuple(np.round(a, 7)), tuple(np.round(b, 7))
        if a_key == b_key:
            continue
        i = len(edges)
        edges.append((a_key, b_key))
        for key, point in ((a_key, a), (b_key, b)):
            points[key] = point
            adjacency[key].append(i)
    used = set()
    paths = []

    def follow(key, edge):
        path = [points[key]]
        while edge not in used:
            used.add(edge)
            a, b = edges[edge]
            key = b if key == a else a
            path.append(points[key])
            if len(adjacency[key]) != 2:
                break
            edge = next(candidate for candidate in adjacency[key] if candidate != edge)
        return np.asarray(path, dtype=float)

    for key, incident in adjacency.items():
        if len(incident) != 2:
            paths.extend(follow(key, edge) for edge in incident if edge not in used)
    paths.extend(follow(a, i) for i, (a, _) in enumerate(edges) if i not in used)
    return paths


def marching_squares(depth, level):
    # Tie-break exact level hits consistently before edge interpolation.
    signed = depth.astype(np.float64) - level
    signed[~np.isfinite(depth) | (depth <= 0)] = np.nan
    signed[signed == 0] = np.finfo(float).eps * max(1, level) * 1024
    corners = np.stack((signed[:-1, :-1], signed[:-1, 1:], signed[1:, 1:], signed[1:, :-1]), axis=-1)
    signs = corners > 0
    mixed = np.all(np.isfinite(corners), axis=-1) & np.any(signs, axis=-1) & ~np.all(signs, axis=-1)
    offsets = np.array(((0, 0), (1, 0), (1, 1), (0, 1)))
    segments = []
    for y, x in np.argwhere(mixed):
        values = corners[y, x]
        crossings = {}
        for i in range(4):
            j = (i + 1) % 4
            if signs[y, x, i] != signs[y, x, j]:
                t = values[i] / (values[i] - values[j])
                crossings[i] = np.array((x, y)) + offsets[i] + t * (offsets[j] - offsets[i])
        if len(crossings) == 2:
            segments.append(tuple(crossings.values()))
        else:
            determinant = values[0] * values[2] - values[1] * values[3]
            pairs = ((0, 1), (2, 3)) if determinant >= 0 else ((0, 3), (1, 2))
            segments.extend((crossings[i], crossings[j]) for i, j in pairs)
    return join_paths(segments)


def find_contours(depth, level):
    valid = np.isfinite(depth) & (depth > 0)
    mask = (valid & (depth <= level)).astype(np.uint8)
    if not mask.any() or np.array_equal(mask, valid):
        return []
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    mask[~valid] = 0
    contours, _ = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    height, width = depth.shape
    segments = []
    for contour in contours:
        points = contour.reshape((-1, 2))
        if len(points) < 2:
            continue
        for a, b in zip(points, np.roll(points, -1, axis=0)):
            if (a[0] == b[0] and a[0] in (0, width - 1)) or (
                    a[1] == b[1] and a[1] in (0, height - 1)):
                continue
            segments.append((a, b))
    return join_paths(segments)


def sample_path(path, step=1.0):
    path = np.asarray(path, dtype=float)
    if len(path) < 2:
        return path
    length = np.r_[0, np.cumsum(np.linalg.norm(np.diff(path, axis=0), axis=-1))]
    keep = np.r_[True, np.diff(length) > 1e-9]
    count = max(2, math.ceil(length[-1] / step) + 1)
    positions = np.linspace(0, length[-1], count)
    if np.linalg.norm(path[-1] - path[0]) <= 1e-5:
        positions = positions[:-1]
    return np.column_stack([np.interp(positions, length[keep], path[keep, axis]) for axis in (0, 1)])


def nearest(source, target):
    # Chunk both axes to bound temporary memory for dense or noisy input.
    if not len(source) or not len(target):
        return np.empty(0)
    result = np.full(len(source), np.inf)
    for i in range(0, len(source), 256):
        block = source[i:i + 256]
        best = result[i:i + len(block)]
        for j in range(0, len(target), 2048):
            difference = block[:, None] - target[None, j:j + 2048]
            best[:] = np.minimum(best, np.einsum("...i,...i->...", difference, difference).min(axis=1))
    return np.sqrt(result)


def combined(paths):
    return np.concatenate(paths) if paths else np.empty((0, 2))


def closed_count(paths):
    return sum(1 for path in paths if len(path) > 2 and np.linalg.norm(path[-1] - path[0]) <= 1e-5)


def measure(paths, truth, tolerance):
    predicted_samples = [sample_path(path) for path in paths]
    truth_samples = [sample_path(path) for path in truth]
    predicted, target = combined(predicted_samples), combined(truth_samples)
    forward, reverse = nearest(predicted, target), nearest(target, predicted)
    precision = float(np.mean(forward <= tolerance)) if forward.size else float(not len(predicted))
    recall = float(np.mean(reverse <= tolerance)) if reverse.size else float(not len(target))
    assignments = defaultdict(int)
    unmatched = 0
    merge_candidates = 0
    events = []
    for part in predicted_samples:
        scores = [float(np.mean(nearest(part, t) <= tolerance)) for t in truth_samples]
        best = max(scores, default=0)
        if best >= 0.5:
            assignments[scores.index(best)] += 1
        else:
            unmatched += 1
        if len(truth_samples) > 1:
            covered_components = sum(
                np.mean(nearest(target_part, part) <= tolerance) >= 0.5
                for target_part in truth_samples
            )
            merge_candidates += int(covered_components > 1)
        distances = nearest(part, target)
        events.append(bool(distances.size and np.mean(distances <= tolerance) >= 0.9))
    return {
        "chamfer_px": float((forward.mean() + reverse.mean()) / 2) if forward.size else None,
        "mcd_truth_to_prediction_px": float(reverse.mean()) if reverse.size else None,
        "precision_at_tolerance": precision,
        "recall_at_tolerance": recall,
        "ground_truth_components": len(truth),
        "predicted_components": len(paths),
        "extra_fragments": sum(n - 1 for n in assignments.values()),
        "unmatched_components": unmatched,
        "merge_candidates": merge_candidates,
        "missing_components": len(truth) - len(assignments),
        "component_count_error": abs(len(paths) - len(truth)),
        "closed_loop_count_error": abs(closed_count(paths) - closed_count(truth)),
    }, events, predicted


def decode_curve(curve):
    start = np.asarray(curve["start"], dtype=float)
    points = [start]
    for piece in curve["pieces"]:
        a, b, end = [np.asarray(piece[name], dtype=float)
                     for name in ("first_control", "second_control", "end")]
        bound = np.linalg.norm(a-start) + np.linalg.norm(b-a) + np.linalg.norm(end-b)
        t = np.linspace(0, 1, max(2, math.ceil(bound * 2) + 1))[1:, None]
        u = 1 - t
        points.extend(u**3*start + 3*u*u*t*a + 3*u*t*t*b + t**3*end)
        start = end
    return np.asarray(points)


def synthetic_cases(repeats):
    size = 129
    y, x = np.mgrid[:size, :size]
    rng = np.random.default_rng(2027)
    line_x = [26.25, 58.5, 92.75]
    plane = 1 / (0.20 + x * 0.006)
    plane_truth = {1 / (0.20 + q*0.006): [np.array(((q, 0), (q, size - 1)))] for q in line_x}
    r = np.hypot(x - 64, y - 64)
    bowl = 1 / (0.35 + r*r / 6400)
    angle = np.linspace(0, 2*np.pi, 1001)
    bowl_truth = {1 / (0.35 + q*q / 6400):
                  [np.column_stack((64 + q*np.cos(angle), 64 + q*np.sin(angle)))]
                  for q in (19, 30, 43)}
    occluded = plane.copy()
    occluded[45:79] = 4
    occlusion_truth = {level: [np.array(((q, 0), (q, 44))), np.array(((q, 79), (q, size - 1)))]
                       for q, level in zip(line_x, plane_truth)}
    yield "plane_clean", 0, None, plane, plane_truth, {}
    yield "bowl_clean", 0, None, bowl, bowl_truth, {}
    yield "occlusion", 0, None, occluded, occlusion_truth, {}
    yield "depth_step", 0, None, np.where(x < 63, 1.0, 3.0), {2.0: []}, {}
    yield "missing", 0, None, np.where((y >= 45) & (y < 79), np.nan, plane), occlusion_truth, {}
    for i in range(repeats):
        noise = rng.normal(0, 0.004, size=plane.shape)
        yield "plane_static_noisy", i, "plane_static_noisy", plane * (1 + noise), plane_truth, {}


def manifest_cases(manifest):
    root = manifest.parent
    for case in json.loads(manifest.read_text(encoding="utf-8")):
        depth = np.load(root / case["depth"], allow_pickle=False)
        if depth.ndim != 2 or min(depth.shape) < 2:
            raise ValueError("Each depth frame must be a two-dimensional array")
        raw_truth = json.loads((root / case["truth"]).read_text(encoding="utf-8"))
        truth = {float(level): [np.asarray(path, dtype=float) for path in paths]
                 for level, paths in raw_truth.items()}
        if not truth or any(not math.isfinite(level) or level <= 0 for level in truth):
            raise ValueError("Ground truth must specify positive finite levels")
        if any(path.ndim != 2 or path.shape[1] != 2 or len(path) < 2 or not np.isfinite(path).all()
               for paths in truth.values() for path in paths):
            raise ValueError("Each ground-truth path must have at least two finite (x, y) points")
        references = {kind: np.load(root / case[kind], allow_pickle=False)
                      for kind in ("axial_depth", "ray_range") if kind in case}
        if any(reference.shape != depth.shape for reference in references.values()):
            raise ValueError("Depth references must match the prediction grid")
        yield case["scene"], int(case["frame"]), case.get("registered_sequence"), depth, truth, references


def depth_metrics(prediction, references):
    if not references:
        return {}
    mask = np.isfinite(prediction) & (prediction > 0)
    for reference in references.values():
        mask &= np.isfinite(reference) & (reference > 0)
    values = prediction[mask]
    if not len(values):
        return {"samples": 0, "comparison": {}}
    comparison = {}
    for kind, reference in references.items():
        target = reference[mask]
        absolute = np.abs(values - target)
        ratio = np.maximum(values / target, target / values)
        comparison[kind] = {
            "mae_m": float(absolute.mean()),
            "rmse_m": float(np.sqrt(np.mean(absolute**2))),
            "abs_rel": float((absolute / target).mean()),
            "delta1": float(np.mean(ratio < 1.25)),
        }
    return {"samples": len(values), "comparison": comparison}


def run_native(executable, folder, depth, levels, method, repeats):
    source = folder / "depth.txt"
    prefix = folder / method
    np.savetxt(source, depth.astype(np.float32), fmt="%.9g", header=f"{depth.shape[1]} {depth.shape[0]}",
               comments="")
    subprocess.run([str(executable), str(source), str(prefix), f"--method={method}",
                    f"--repeat={repeats}", *(str(level) for level in levels)], check=True)
    result = json.loads(prefix.with_suffix(".json").read_text(encoding="utf-8"))
    groups = {level: [] for level in levels}
    for curve in result["curves"]:
        level = min(levels, key=lambda value: abs(value - curve["meters"]))
        if not math.isclose(level, curve["meters"], rel_tol=1e-6):
            raise ValueError(f"Exporter returned unexpected depth layer {curve['meters']}")
        groups[level].append(curve)
    return groups, result["reconstruct_ms"]


def confidence_metrics(samples):
    if not samples:
        return None
    scores, success = np.asarray(samples, dtype=float).T
    bins = np.minimum((scores * 10).astype(int), 9)
    calibration = 0.0
    details = []
    for i in range(10):
        selected = bins == i
        count = int(selected.sum())
        if count:
            average, frequency = float(scores[selected].mean()), float(success[selected].mean())
            calibration += count * abs(average - frequency) / len(scores)
            details.append({"bin": i, "count": count, "mean_score": average, "success_rate": frequency})
    return {"count": len(samples), "ece": calibration, "brier": float(np.mean((scores - success)**2)),
            "bins": details}


def evaluate(cases, executable, folder, tolerance, repeats):
    rows, timings, depth_validation = [], [], []
    reliability, previous = defaultdict(list), {}
    baselines = {"findcontours_metric": find_contours, "marching_squares": marching_squares}
    for scene, frame, sequence, depth, truth, references in cases:
        depth = np.asarray(depth, dtype=np.float32)
        if references:
            depth_validation.append({"scene": scene, "frame": frame, **depth_metrics(depth, references)})
        levels = sorted(truth)
        modes = {}
        for name, function in baselines.items():
            durations = []
            for _ in range(repeats):
                started = time.perf_counter()
                paths = {level: function(depth, level) for level in levels}
                durations.append((time.perf_counter() - started) * 1000)
            modes[name] = (paths, None, durations)
        if executable:
            for method in ("segments", "linked", "spline"):
                groups, durations = run_native(executable, folder, depth, levels, method, repeats)
                modes[method] = ({level: [decode_curve(curve) for curve in curves]
                                  for level, curves in groups.items()}, groups, durations)
        for method, (paths, groups, durations) in modes.items():
            timings.append({"scene": scene, "frame": frame, "method": method, "milliseconds": durations})
            for level in levels:
                metrics, events, points = measure(paths[level], truth[level], tolerance)
                row = {"scene": scene, "frame": frame, "method": method, "level_m": level, **metrics}
                if groups is not None:
                    row["accepted_splines"] = sum(bool(curve["spline"]) for curve in groups[level])
                    reliability[method].extend((curve["confidence"], event)
                                               for curve, event in zip(groups[level], events))
                key = (scene, sequence, method, level)
                if sequence is not None:
                    if key in previous and previous[key][0] + 1 == frame:
                        last = previous[key][1]
                        distances = nearest(points, last)
                        row["temporal_chamfer_px"] = (
                            float((distances.mean() + nearest(last, points).mean()) / 2)
                            if distances.size else None)
                    previous[key] = (frame, points)
                rows.append(row)
    return {"per_level": rows, "timings": timings, "depth_validation": depth_validation,
            "confidence": {method: confidence_metrics(samples) for method, samples in reliability.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exporter", type=Path, help="Path to the native isodepth_export executable")
    parser.add_argument("--baselines-only", action="store_true", help="Explicitly skip the native variants")
    parser.add_argument("--manifest", type=Path, help="External depth/truth manifest. Default: analytic scenes")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--tolerance", type=float, default=2.0)
    args = parser.parse_args()
    if (args.exporter is None) == (not args.baselines_only):
        parser.error("Specify either --exporter or --baselines-only")
    if not (1 <= args.repeats <= 1000 and 0 < args.tolerance < math.inf):
        parser.error("Need 1–1000 repeats and a positive finite tolerance")
    if args.exporter and not args.exporter.is_file():
        parser.error("Exporter executable does not exist")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    cases = manifest_cases(args.manifest) if args.manifest else synthetic_cases(5)
    with tempfile.TemporaryDirectory(dir=str(args.output.resolve().parent)) as temp:
        result = evaluate(cases, args.exporter.resolve() if args.exporter else None, Path(temp),
                          args.tolerance, args.repeats)
    result["protocol"] = {"tolerance_px": args.tolerance, "repeats": args.repeats,
                          "source": str(args.manifest) if args.manifest else "analytic_synthetic",
                          "opencv": cv2.__version__, "numpy": np.__version__}
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
