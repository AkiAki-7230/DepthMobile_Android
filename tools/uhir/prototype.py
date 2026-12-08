"""UHIR v1 offline prototype: uncertainty-aware hierarchical isodepth reconstruction.

Compares three contour extractors on the same (synthetic or captured) inverse-depth
field:
    A. marching squares baseline (per-cell linear interpolation + edge linking)
    B. UHIR with fixed-distance association (current Android behaviour)
    C. UHIR with uncertainty-weighted association (proposed)

Everything works on inverse depth W = 1 / Z, which is what the phone pipeline fits.

Usage:
    python tools/uhir/prototype.py --synthetic --noise 0.10 --missing 0.1
"""

import argparse
import math
import cv2
import numpy as np

LEVELS = (0.5, 1.0, 1.5, 2.0, 3.0, 5.0)

# --------------------------------------------------------------------------- scene


def scene_z(u, v, f, cx, cy, wall=5.0, wall_tilt=0.0, cam_h=1.35, box=None, near_box=None):
    """Analytic axial depth for a room with floor, back wall and an optional box."""
    z = np.full(u.shape, np.inf, dtype=np.float64)
    dx = (u - cx) / f
    dy = (v - cy) / f

    with np.errstate(divide="ignore", invalid="ignore"):
        z_floor = np.where(dy > 1e-6, cam_h / dy, np.inf)
    z = np.minimum(z, z_floor)

    z_wall = wall + wall_tilt * dx * wall
    z = np.minimum(z, z_wall)

    for box in (box, near_box):
        if box is None:
            continue
        bx0, bx1, by0, by1, bz0, bz1 = box
        with np.errstate(divide="ignore", invalid="ignore"):
            zx0 = np.where(dx != 0, bx0 / dx, -np.inf)
            zx1 = np.where(dx != 0, bx1 / dx, np.inf)
            zy0 = np.where(dy != 0, by0 / dy, -np.inf)
            zy1 = np.where(dy != 0, by1 / dy, np.inf)
        xlo = np.minimum(zx0, zx1)
        xhi = np.maximum(zx0, zx1)
        ylo = np.minimum(zy0, zy1)
        yhi = np.maximum(zy0, zy1)
        lo = np.maximum(np.maximum(xlo, ylo), bz0)
        hi = np.minimum(np.minimum(xhi, yhi), bz1)
        inside = lo <= hi
        z = np.where(inside & (lo > 0), np.minimum(z, lo), z)
    return z


def smooth_noise(shape, sigma, rng, blur=9):
    n = rng.normal(0.0, 1.0, shape)
    if blur > 1:
        k = np.ones(blur) / blur
        n = np.apply_along_axis(lambda r: np.convolve(r, k, mode="same"), 1, n)
        n = np.apply_along_axis(lambda c: np.convolve(c, k, mode="same"), 0, n)
    return n * sigma


# --------------------------------------------------------------- field -> segments


def marching_segments(w, level):
    """Classic marching squares: inverse-interpolated crossings on cell edges."""
    h, wd = w.shape
    inv = 1.0 / level
    above = w >= inv
    segs, keys = [], []

    def edge_point(i, j, vertical, a, b):
        if abs(b - a) < 1e-12:
            t = 0.5
        else:
            t = float((inv - a) / (b - a))
            t = min(max(t, 0.0), 1.0)
        if vertical:
            return (j + 0.5, i + t), ("V", i, j)
        return (j + t, i + 0.5), ("H", i, j)

    for i in range(h - 1):
        for j in range(wd - 1):
            corners = (above[i, j], above[i, j + 1], above[i + 1, j + 1], above[i + 1, j])
            n = sum(corners)
            if n in (0, 4):
                continue
            vals = (w[i, j], w[i, j + 1], w[i + 1, j + 1], w[i + 1, j])
            pts = []
            if corners[0] != corners[1]:
                pts.append(edge_point(i, j, False, vals[0], vals[1]))
            if corners[1] != corners[2]:
                pts.append(edge_point(i, j, True, vals[1], vals[2]))
            if corners[2] != corners[3]:
                pts.append(edge_point(i + 1, j + 1, False, vals[2], vals[3]))
            if corners[3] != corners[0]:
                pts.append(edge_point(i, j, True, vals[3], vals[0]))
            if len(pts) == 2:
                segs.append((pts[0][0], pts[1][0]))
                keys.append((pts[0][1], pts[1][1]))
            elif len(pts) == 4:
                segs.append((pts[0][0], pts[1][0]))
                segs.append((pts[2][0], pts[3][0]))
                keys.append((pts[0][1], pts[1][1]))
                keys.append((pts[2][1], pts[3][1]))
    return segs, keys


def chain_segments(segs, keys):
    if not segs:
        return []
    adj = {}
    for idx, (k0, k1) in enumerate(keys):
        adj.setdefault(k0, []).append((idx, 0))
        adj.setdefault(k1, []).append((idx, 1))
    used = [False] * len(segs)
    lines = []
    for start in range(len(segs)):
        if used[start]:
            continue
        pts = [segs[start][0], segs[start][1]]
        used[start] = True
        cur = keys[start][1]
        while True:
            nxt = [(k, e) for k, e in adj.get(cur, []) if not used[k]]
            if not nxt:
                break
            k, e = nxt[0]
            used[k] = True
            pts.append(segs[k][1] if e == 0 else segs[k][0])
            cur = keys[k][1 - e]
        if len(pts) >= 2:
            lines.append(np.array(pts))
    return lines


def field_to_segments(w, level):
    segs, keys = marching_segments(w, level)
    return chain_segments(segs, keys)


# ----------------------------------------------------------------------- UHIR core


class Patch:
    __slots__ = ("x0", "y0", "size", "theta", "cov", "sigma_perp", "n")

    def __init__(self, x0, y0, size, theta, cov, sigma_perp, n):
        self.x0, self.y0, self.size = x0, y0, size
        self.theta, self.cov, self.sigma_perp, self.n = theta, cov, sigma_perp, n


def fit_patch(w, valid, x0, y0, size, max_rel_err=0.065, min_frac=0.5, sigma_max=None):
    ys, xs = np.mgrid[y0:y0 + size, x0:x0 + size]
    m = valid[y0:y0 + size, x0:x0 + size]
    if m.sum() < max(6, int(min_frac * size * size)):
        return None
    x = xs[m].astype(np.float64)
    y = ys[m].astype(np.float64)
    z = w[y0:y0 + size, x0:x0 + size][m].astype(np.float64)
    if not np.all(np.isfinite(z)):
        return None
    A = np.stack([x, y, np.ones_like(x)], axis=1)
    theta, *_ = np.linalg.lstsq(A, z, rcond=None)
    res = A @ theta - z
    rss = float(res @ res)
    n = len(z)
    if n <= 3:
        return None
    sigma2 = rss / (n - 3)
    try:
        cov = sigma2 * np.linalg.inv(A.T @ A)
    except np.linalg.LinAlgError:
        return None
    mean_w = float(np.mean(z))
    if mean_w <= 0:
        return None
    rel = math.sqrt(max(rss / n, 0.0)) / mean_w
    if rel > max_rel_err and sigma_max is None:
        return None
    grad = math.hypot(theta[0], theta[1])
    if grad < 1e-9:
        return None
    jac = np.array([theta[0], theta[1], 0.0])
    sigma_line = math.sqrt(max(float(jac @ cov @ jac), 0.0)) / grad
    sigma_line = max(sigma_line, 0.05)
    if sigma_max is not None and sigma_line > sigma_max:
        return None
    return Patch(x0, y0, size, theta, cov, sigma_line, n)


def patches_multi_scale(w, valid, sizes=(32, 16, 8), **kw):
    h, wd = w.shape
    out = []
    for size in sizes:
        for y0 in range(0, h - size + 1, size):
            for x0 in range(0, wd - size + 1, size):
                p = fit_patch(w, valid, x0, y0, size, **kw)
                if p is not None:
                    out.append(p)
                elif size > sizes[-1]:
                    half = size // 2
                    for dy in (0, half):
                        for dx in (0, half):
                            sub = fit_patch(w, valid, x0 + dx, y0 + dy, half, **kw)
                            if sub is not None:
                                out.append(sub)
    return out


def patch_segment(p, level):
    a, b, c = p.theta
    target = 1.0 / level - c
    x0, y0, s = p.x0, p.y0, p.size
    pts = []
    if abs(b) > 1e-9:
        for yy in (y0, y0 + s):
            xx = (target - b * yy) / a if abs(a) > 1e-9 else None
            if xx is not None and x0 - 1e-6 <= xx <= x0 + s + 1e-6:
                pts.append((xx, yy))
    if abs(a) > 1e-9:
        for xx in (x0, x0 + s):
            yy = (target - a * xx) / b if abs(b) > 1e-9 else None
            if yy is not None and y0 - 1e-6 <= yy <= y0 + s + 1e-6:
                pts.append((xx, yy))
    if len(pts) < 2:
        return None
    # keep the two extreme points
    best, pair = -1.0, None
    for i in range(len(pts)):
        for j in range(i + 1, len(pts)):
            d = (pts[i][0] - pts[j][0]) ** 2 + (pts[i][1] - pts[j][1]) ** 2
            if d > best:
                best, pair = d, (pts[i], pts[j])
    if pair is None or best < 1e-12:
        return None
    return np.array(pair[0]), np.array(pair[1])


def segments_with_sigma(patches, level):
    out = []
    for p in patches:
        seg = patch_segment(p, level)
        if seg is not None:
            out.append((seg[0], seg[1], p.sigma_perp))
    return out


def associate(segs, max_gap, tangent_cos=0.5, use_uncertainty=True):
    if not segs:
        return []
    ends = []
    for i, (p0, p1, s) in enumerate(segs):
        d = p1 - p0
        L = np.linalg.norm(d)
        if L < 1e-9:
            continue
        ends.append((i, 0, p0, d / L, s))
        ends.append((i, 1, p1, -d / L, s))
    cand = []
    for a in range(len(ends)):
        ia, ea, pa, da, sa = ends[a]
        for b in range(a + 1, len(ends)):
            ib, eb, pb, db, sb = ends[b]
            if ia == ib:
                continue
            gap = float(np.linalg.norm(pa - pb))
            if gap > max_gap:
                continue
            cos_t = float(abs(np.dot(da, -db)))
            if cos_t < tangent_cos:
                continue
            if use_uncertainty:
                sc = math.hypot(sa, sb)
                cost = gap / max(sc, 0.05) + 2.0 * (1.0 - cos_t)
            else:
                cost = gap + 4.0 * (1.0 - cos_t)
            cand.append((cost, a, b))
    cand.sort(key=lambda r: r[0])
    pairs = {}
    for _, a, b in cand:
        if a in pairs or b in pairs:
            continue
        pairs[a] = b
        pairs[b] = a
    adj = {}
    for a, b in pairs.items():
        adj.setdefault(ends[a][0], []).append((ends[a][1], ends[b][0], ends[b][1]))
    used = set()
    lines = []
    for i in range(len(segs)):
        if i in used:
            continue
        pts = [segs[i][0], segs[i][1]]
        used.add(i)
        # extend forward from end 1
        cur, cur_end = i, 1
        while True:
            nxt = None
            for e, j, je in adj.get(cur, []):
                if e == cur_end and j not in used:
                    nxt = (j, je)
                    break
            if nxt is None:
                break
            j, je = nxt
            used.add(j)
            pts.append(segs[j][1] if je == 1 else segs[j][0])
            cur, cur_end = j, je
        # extend backward from end 0
        cur, cur_end = i, 0
        while True:
            nxt = None
            for e, j, je in adj.get(cur, []):
                if e == cur_end and j not in used:
                    nxt = (j, je)
                    break
            if nxt is None:
                break
            j, je = nxt
            used.add(j)
            pts.insert(0, segs[j][1] if je == 1 else segs[j][0])
            cur, cur_end = j, je
        if len(pts) >= 2:
            lines.append(np.array(pts))
    return lines


# ------------------------------------------------------------------------ metrics


def resample(poly, step=1.0):
    poly = np.asarray(poly, dtype=float)
    if len(poly) < 2:
        return poly
    out = [poly[0]]
    for a, b in zip(poly[:-1], poly[1:]):
        d = np.linalg.norm(b - a)
        if d < 1e-9:
            continue
        n = max(1, int(d / step))
        for k in range(1, n + 1):
            out.append(a + (b - a) * k / n)
    return np.array(out)


def chamfer(pred_lines, truth_lines):
    if not pred_lines or not truth_lines:
        return float("nan"), float("nan")
    p = np.concatenate([resample(l) for l in pred_lines])
    t = np.concatenate([resample(l) for l in truth_lines])
    d = np.linalg.norm(p[:, None, :] - t[None, :, :], axis=2)
    return float(d.min(axis=1).mean()), float(d.min(axis=0).mean())


def recall_precision(pred_lines, truth_lines, tol=3.0):
    if not pred_lines or not truth_lines:
        return 0.0, 0.0
    p = np.concatenate([resample(l) for l in pred_lines])
    t = np.concatenate([resample(l) for l in truth_lines])
    d = np.linalg.norm(p[:, None, :] - t[None, :, :], axis=2)
    return float((d.min(axis=0) <= tol).mean()), float((d.min(axis=1) <= tol).mean())


def total_length(lines):
    return float(sum(np.linalg.norm(np.diff(np.asarray(l), axis=0), axis=1).sum() for l in lines))


# ------------------------------------------------------------------- experiment


def fill_missing(w_obs, valid):
    mask = (~valid).astype(np.uint8) * 255
    filled = cv2.inpaint(np.nan_to_num(w_obs, nan=0.0).astype(np.float32), mask, 5,
                         cv2.INPAINT_TELEA)
    return filled.astype(np.float64)


def run_synthetic(noise, missing, seed=0):
    h, wd = 320, 240
    f = 207.8
    cx, cy = wd / 2.0 - 0.5, h / 2.0 - 0.5
    u, v = np.meshgrid(np.arange(wd, dtype=float), np.arange(h, dtype=float))
    mid_box = (-0.45, 0.35, -0.55, 0.55, 2.60, 3.40)
    near_box = (-0.55, -0.05, 0.05, 0.60, 0.90, 1.30)
    z_true = scene_z(u, v, f, cx, cy, wall=6.0, wall_tilt=0.002, cam_h=1.35,
                     box=mid_box, near_box=near_box)
    w_true = 1.0 / z_true
    rng = np.random.default_rng(seed)
    w_obs = w_true * (1.0 + smooth_noise(w_true.shape, noise, rng))
    valid = np.ones_like(w_true, dtype=bool)
    if missing > 0:
        valid &= rng.random(w_true.shape) >= missing
    w_obs = np.where(valid, w_obs, np.nan)
    w_fill = fill_missing(w_obs, valid)
    w_blur = cv2.GaussianBlur(w_fill.astype(np.float32), (5, 5), 0).astype(np.float64)

    patches_fixed = patches_multi_scale(w_fill, valid)
    patches_adapt = patches_multi_scale(w_fill, valid, max_rel_err=0.20, sigma_max=5.0)

    rows = []
    for level in LEVELS:
        truth = field_to_segments(w_true, level)
        variants = {
            "MS-raw": field_to_segments(w_fill, level),
            "MS-blur": field_to_segments(w_blur, level),
            "UHIR-fixed": associate(segments_with_sigma(patches_fixed, level), max_gap=3.0,
                                    use_uncertainty=False),
            "UHIR-unc": associate(segments_with_sigma(patches_adapt, level), max_gap=6.0,
                                  use_uncertainty=True),
        }
        for name, lines in variants.items():
            if not lines:
                rows.append((level, name, 0, float("nan"), 0.0, 0.0, 0.0))
                continue
            c1, _ = chamfer(lines, truth)
            rec, prec = recall_precision(lines, truth)
            rows.append((level, name, len(lines), c1, rec, prec, total_length(lines)))
    return rows, (len(patches_fixed), len(patches_adapt))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--noise", type=float, default=0.10)
    ap.add_argument("--missing", type=float, default=0.10)
    args = ap.parse_args()
    rows, n_patch = run_synthetic(args.noise, args.missing)
    print(f"noise={args.noise:.2f} missing={args.missing:.2f} "
          f"patches(fixed/adapt)={n_patch}")
    print(f"{'lvl':>4} {'method':>11} {'frag':>5} {'chamfer':>8} {'recall':>7} {'prec':>6} {'len':>8}")
    for level, name, frag, ch, rec, prec, ln in rows:
        print(f"{level:4.1f} {name:>11} {frag:5d} {ch:8.2f} {rec:7.3f} {prec:6.3f} {ln:8.1f}")
    print()
    for name in ("MS-raw", "MS-blur", "UHIR-fixed", "UHIR-unc"):
        sub = [r for r in rows if r[1] == name and r[3] == r[3]]
        if not sub:
            continue
        print(f"{name:>11}: mean chamfer={sum(r[3] for r in sub)/len(sub):6.2f}px "
              f"mean recall={sum(r[4] for r in sub)/len(sub):.3f} "
              f"mean prec={sum(r[5] for r in sub)/len(sub):.3f} "
              f"frag={sum(r[2] for r in sub)}")


if __name__ == "__main__":
    main()
