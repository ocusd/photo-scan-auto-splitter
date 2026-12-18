#!/usr/bin/env python3
import argparse
import hashlib
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import warnings
from concurrent.futures import ProcessPoolExecutor

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from PIL import Image, ImageDraw, ImageFilter, ImageOps

from safe_output import (save_images_new, validate_output_directory,
                         copy_original_safe, write_manifest, atomic_write_new)

MAX_INPUT_PIXELS = 80_000_000
Image.MAX_IMAGE_PIXELS = MAX_INPUT_PIXELS

EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp"}

APP_NAME = "photo-scan-auto-splitter"
APP_VERSION = "1.9.0-dev"


def _runs(b):
    idx = np.flatnonzero(b)
    if idx.size == 0:
        return []
    sp = np.flatnonzero(np.diff(idx) > 1)
    starts = np.r_[idx[0], idx[sp + 1]]
    ends = np.r_[idx[sp], idx[-1]]
    return list(zip(starts.tolist(), ends.tolist()))


def _majority(m):
    mm = m.astype(np.uint8)
    acc = np.zeros_like(mm)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dy == 0 and dx == 0:
                continue
            acc += np.roll(np.roll(mm, dy, 0), dx, 1)
    return (mm + acc) >= 5


def _label(mask):
    h, w = mask.shape
    lab = np.zeros((h, w), np.int32)
    parent = [0]

    def find(x):
        r = x
        while parent[r] != r:
            r = parent[r]
        while parent[x] != r:
            parent[x], x = r, parent[x]
        return r

    nl = 1
    prev = []
    for y in range(h):
        idx = np.flatnonzero(mask[y])
        cur = []
        if idx.size:
            sp = np.flatnonzero(np.diff(idx) > 1)
            starts = np.r_[idx[0], idx[sp + 1]]
            ends = np.r_[idx[sp], idx[-1]]
            for s, e in zip(starts.tolist(), ends.tolist()):
                l = 0
                for ps, pe, pl in prev:
                    if s <= pe + 1 and ps <= e + 1:
                        if l == 0:
                            l = pl
                        elif l != pl:
                            ra, rb = find(l), find(pl)
                            if ra != rb:
                                parent[max(ra, rb)] = min(ra, rb)
                if l == 0:
                    l = nl
                    parent.append(nl)
                    nl += 1
                cur.append((s, e, l))
                lab[y, s:e + 1] = l
        prev = cur
    for l in np.unique(lab):
        if l == 0:
            continue
        r = find(int(l))
        if r != l:
            lab[lab == l] = r
    return lab


def _split(m, ox, oy):
    if not m.any():
        return []
    occ_r = m.any(axis=1)
    occ_c = m.any(axis=0)
    runs = _runs(occ_r)
    if len(runs) > 1:
        parts = []
        for a, b in runs:
            parts += _split(m[a:b + 1, :], ox, oy + a)
        return parts
    runs = _runs(occ_c)
    if len(runs) > 1:
        parts = []
        for a, b in runs:
            parts += _split(m[:, a:b + 1], ox + a, oy)
        return parts
    return [(m, ox, oy)]


def _erode(m):
    er = m.copy()
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dy == 0 and dx == 0:
                continue
            er &= np.roll(np.roll(m, dy, 0), dx, 1)
    return er


def _dist_tf(m):
    h, w = m.shape
    BIG = np.float32(3.0 * (h + w + 1))
    a = np.where(m, BIG, np.float32(0.0))
    xr = np.arange(w, dtype=np.float32) * 3.0
    for flip in (False, True):
        rows = range(h) if not flip else range(h - 1, -1, -1)
        for y in rows:
            row = a[y]
            if (not flip and y > 0) or (flip and y < h - 1):
                prev = a[y - 1] if not flip else a[y + 1]
                pl = np.empty(w, np.float32)
                pr = np.empty(w, np.float32)
                pl[1:] = prev[:-1]
                pl[0] = BIG
                pr[:-1] = prev[1:]
                pr[-1] = BIG
                row = np.minimum(row, prev + 3.0)
                row = np.minimum(row, pl + 4.0)
                row = np.minimum(row, pr + 4.0)
            if not flip:
                v = np.minimum.accumulate(row - xr)
                row = v + xr
            else:
                v = np.minimum.accumulate((row + xr)[::-1])[::-1]
                row = v - xr
            a[y] = row
    return a * (1.0 / 3.0)


def _dt_seeds(d, max_seeds=9):
    h, w = d.shape
    k = 4
    H = -(-h // k) * k
    W = -(-w // k) * k
    pad = np.zeros((H, W), np.float32)
    pad[:h, :w] = d
    dc = pad.reshape(H // k, k, W // k, k).mean(axis=(1, 3))
    ch, cw = dc.shape
    top = float(dc.max())
    if top <= 0:
        return []
    seeds = []
    for step in range(15):
        thr = top * (0.88 ** step)
        m = dc >= thr
        lab = _label(m)
        for l in np.unique(lab):
            if l == 0:
                continue
            has = False
            for fx, fy in seeds:
                cy = min(fy // k, ch - 1)
                cx = min(fx // k, cw - 1)
                for dy in (-1, 0, 1):
                    for dx in (-1, 0, 1):
                        yy = min(max(cy + dy, 0), ch - 1)
                        xx = min(max(cx + dx, 0), cw - 1)
                        if lab[yy, xx] == l:
                            has = True
                            break
                    if has:
                        break
                if has:
                    break
            if has:
                continue
            ys, xs = np.nonzero(lab == l)
            if xs.size < 3:
                continue
            vals = dc[ys, xs]
            i = int(np.argmax(vals))
            base_y = int(ys[i]) * k
            base_x = int(xs[i]) * k
            y0 = max(0, base_y - 2)
            y1 = min(h, base_y + k + 2)
            x0 = max(0, base_x - 2)
            x1 = min(w, base_x + k + 2)
            patch = d[y0:y1, x0:x1]
            py, px = np.unravel_index(int(np.argmax(patch)), patch.shape)
            seeds.append((x0 + int(px), y0 + int(py)))
            if len(seeds) >= max_seeds:
                return seeds
        if len(seeds) >= max_seeds:
            break
    if len(seeds) > 1:
        sorted_s = sorted(seeds, key=lambda s: -d[s[1], s[0]])
        filtered = []
        for s in sorted_s:
            sx, sy = s
            sd = d[sy, sx]
            if any(math.hypot(sx - fx, sy - fy) < 0.75 * max(sd, d[fy, fx]) for fx, fy in filtered):
                continue
            filtered.append(s)
        seeds = filtered
    return seeds


def _voronoi_parts(m, seeds):
    ys, xs = np.nonzero(m)
    d = np.stack([(xs - sx) ** 2.0 + (ys - sy) ** 2.0 for sx, sy in seeds])
    lab = np.argmin(d, axis=0).astype(np.int32) + 1
    assign = np.zeros(m.shape, np.int32)
    assign[ys, xs] = lab
    return _parts_from_assign(m, assign, len(seeds))


def _geodesic_dt(seed, barrier):
    h, w = barrier.shape
    BIG = np.float32(1e9)
    d = np.full((h, w), BIG, np.float32)
    d[seed[1], seed[0]] = 0.0
    xr3 = np.arange(w, dtype=np.float32) * 3.0
    xr4 = np.arange(w, dtype=np.float32) * 4.0
    for flip in (False, True):
        rows = range(h) if not flip else range(h - 1, -1, -1)
        for y in rows:
            row = d[y]
            if (not flip and y > 0) or (flip and y < h - 1):
                prev = d[y - 1] if not flip else d[y + 1]
                pl = np.empty(w, np.float32)
                pr = np.empty(w, np.float32)
                pl[1:] = prev[:-1]
                pl[0] = BIG
                pr[:-1] = prev[1:]
                pr[-1] = BIG
                row = np.minimum(row, prev + 3.0)
                row = np.minimum(row, pl + 4.0)
                row = np.minimum(row, pr + 4.0)
            if not flip:
                v = np.minimum.accumulate(row - xr3)
                row = np.minimum(v + xr3, row)
            else:
                v = np.minimum.accumulate((row + xr3)[::-1])[::-1]
                row = np.minimum(v - xr3, row)
            d[y] = np.where(barrier[y], BIG, row)
    return d


def _geodesic_parts(m, seeds):
    h, w = m.shape
    barrier = ~m
    maps = [_geodesic_dt(s, barrier) for s in seeds]
    stack = np.stack(maps)
    arg = np.argmin(stack, axis=0).astype(np.int32) + 1
    reach = stack.min(axis=0) < 1e8
    assign = np.zeros((h, w), np.int32)
    assign[reach] = arg[reach]
    return _parts_from_assign(m, assign, len(seeds))


def _parts_from_assign(m, assign, k):
    total = float(m.sum())
    out = []
    boxes = []
    for i in range(1, k + 1):
        pm = m & (assign == i)
        a = float(pm.sum())
        if a < max(0.05 * total, 300.0):
            continue
        pys, pxs = np.nonzero(pm)
        boxes.append((pxs.min(), pys.min(), pxs.max(), pys.max(), pm))
    for i, b1 in enumerate(boxes):
        good = True
        for j, b2 in enumerate(boxes):
            if i == j:
                continue
            ix = min(b1[2], b2[2]) - max(b1[0], b2[0])
            iy = min(b1[3], b2[3]) - max(b1[1], b2[1])
            if ix > 0 and iy > 0:
                a1 = (b1[2] - b1[0]) * (b1[3] - b1[1])
                a2 = (b2[2] - b2[0]) * (b2[3] - b2[1])
                if ix * iy / min(a1, a2) > 0.5:
                    good = False
                    break
        if good:
            out.append((b1[4], 0, 0))
    if len(out) < 2:
        return []
    return out


def _fill_holes(m):
    inv = ~m
    if not inv.any():
        return m.copy()
    lab = _label(inv)
    top = int(lab.max())
    border = np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]))
    outside = np.zeros(top + 1, bool)
    outside[border] = True
    return m | (inv & ~outside[lab])


def _watershed(m, ox, oy):
    mf = _fill_holes(m)
    seeds = _dt_seeds(_dist_tf(mf))
    if len(seeds) < 2:
        return []
    parts = _geodesic_parts(mf, seeds)
    if not parts:
        parts = _voronoi_parts(mf, seeds)
    out = []
    for pm, _, _ in parts:
        pm = pm & m
        ys, xs = np.nonzero(pm)
        if len(ys) == 0:
            return []
        bh = int(ys.max()) - int(ys.min()) + 1
        bw = int(xs.max()) - int(xs.min()) + 1
        # A ragged (low bbox-fill) part is a geodesic leak: the seed regions
        # interpenetrate instead of following real photo borders. Such a split
        # destroys blobs that _seam_split could cut cleanly (e.g. a dark
        # photobooth strip butted on top of two prints), so reject the whole
        # watershed result and let the seam machinery handle the component.
        if float(pm.sum()) / float(bh * bw) < 0.45:
            return []
        out.append((pm, ox, oy))
    # Coverage gate: kept parts must tile most of the component. The
    # area/overlap filters in _parts_from_assign can silently DELETE a whole
    # photo (Scan_20260918 (6) tol 20: the tilted print's two fragments' bboxes
    # overlap the neighbour's, so the neighbour is dropped and the print is
    # halved). A real grid partition covers ~everything; a lossy split must
    # fall through to _seam_split instead of eating pictures.
    if sum(float(p[0].sum()) for p in out) < 0.8 * float(m.sum()):
        return []
    return out


_SEAM_SPAN_FRAC = 0.10
_SEAM_EV_EDGE_FRAC = 0.12
_MAX_PIECE_AR = 6.0
_MIN_PIECE_FRAC = 0.001
_QUAD_LOCK_FILL = 0.92
_QUAD_LOCK_AREA = 0.33
# Real flatbed placement tilt is <~2.5 deg, but a genuinely tilted single print
# can reach ~5 deg and should still be deskewed. Fitted quad angles beyond this
# are silhouette-fit artifacts (ragged / white-merged masks), never a true
# rotation, so the piece is cropped axis-aligned instead of being spuriously
# deskewed (which tilted it and clipped its corners).
_MAX_DESKEW_DEG = 6.0


def _quad_lock(m, page_area):
    """True when a component is geometrically a single photo: near-perfect
    rectangular silhouette, 4 external corners, photo-like aspect ratio, and
    too small to be a butted grid. Only ever fires where the depth-0 elong/area
    gate would skip seam search anyway, so it can never block a real split."""
    total = float(m.sum())
    if total >= _QUAD_LOCK_AREA * page_area:
        return False
    nc = _ext_corners(m)
    if not 4 <= nc <= 8:
        return False
    if total / float(m.size) < _QUAD_LOCK_FILL:
        return False
    bh, bw = m.shape
    ar = max(bh, bw) / max(1.0, min(bh, bw))
    return ar < 2.2


def _find_seam(m, lum, lo=35.0, rgb=None):
    """Best near-horizontal seam line inside comp mask m (image coords aligned).
    Returns cut[x] row indices, or None."""
    h, w = m.shape
    ys, xs = np.nonzero(m)
    if len(ys) == 0:
        return None
    x0, x1 = int(xs.min()), int(xs.max())
    y0, y1 = int(ys.min()), int(ys.max())
    span = x1 - x0 + 1
    vext = y1 - y0 + 1
    if span < 80 or vext < 90:
        return None
    g = np.zeros((h, w), np.float32)
    if h > 5:
        g[2:h - 2] = (np.linalg.norm(rgb[4:h] - rgb[:h - 4], axis=2)
                        if rgb is not None else np.abs(lum[4:h] - lum[:h - 4]))
    mg = max(12, int(0.08 * vext))
    ya, yb = y0 + mg, y1 - mg
    if yb - ya < 40:
        return None
    win, half = 9, 4
    pxs, pys = [], []
    for x in range(x0, x1 + 1):
        col = g[ya:yb + 1, x]
        if col.size < win:
            continue
        sw = sliding_window_view(col, win)
        mx = sw.max(axis=1)
        c = col[half:half + sw.shape[0]]
        for i in np.flatnonzero((c >= lo) & (c >= mx)):
            pxs.append(x)
            pys.append(i + ya + half)
    if len(pxs) < 0.75 * span:
        return None
    pxs = np.asarray(pxs, np.float64)
    pys = np.asarray(pys, np.float64)
    edges = np.arange(ya - 8, yb + 9, 4.0)
    best = None
    for b in np.arange(-0.06, 0.061, 0.01):
        hist, _ = np.histogram(pys - b * pxs, bins=edges)
        sm = np.convolve(hist, np.ones(5, np.float64), "same")
        i = int(np.argmax(sm))
        a = 0.5 * (edges[i] + edges[i + 1])
        dd = np.abs(pys - (a + b * pxs))
        cols = np.unique(pxs[dd <= 9.0].astype(np.int64))
        if best is None or len(cols) > best[0]:
            best = (len(cols), b, a, cols.min(), cols.max())
    cov, b, a, c_lo, c_hi = best
    if cov < 0.68 * span or (c_hi - c_lo) < 0.7 * span:
        return None
    for _ in range(2):
        d = np.abs(pys - (a + b * pxs))
        inl = d <= 12.0
        if inl.sum() < 0.6 * span:
            break
        A = np.stack([np.ones(int(inl.sum())), pxs[inl]], 1)
        sol, *_ = np.linalg.lstsq(A, pys[inl], rcond=None)
        na, nb = float(sol[0]), float(sol[1])
        cols = np.unique(pxs[np.abs(pys - (na + nb * pxs)) <= 9.0].astype(np.int64))
        nc = len(cols)
        if nc >= cov:
            a, b, cov, c_lo, c_hi = na, nb, nc, cols.min(), cols.max()
        else:
            break
    if cov < 0.68 * span or (c_hi - c_lo) < 0.7 * span:
        return None
    ev_tol = max(4, int(round(_SEAM_EV_EDGE_FRAC * span)))
    if c_lo > x0 + ev_tol or c_hi < x1 - ev_tol:
        return None
    lo_y, hi_y = a + b * x0, a + b * x1
    lim = 0.06 * vext
    if not (y0 + lim <= min(lo_y, hi_y) and max(lo_y, hi_y) <= y1 - lim):
        return None
    cut = np.clip(np.round(a + b * np.arange(w, dtype=np.float64)), 0, h).astype(np.int32)
    xi = np.arange(x0, x1 + 1)
    if m[cut[xi], xi].mean() < _SEAM_SPAN_FRAC:
        return None
    # A strong edge against a background-colored hole can be scene content
    # (white clothing/wall/band), not a boundary between two touching prints.
    # Require photo-mask support on BOTH sides, not only on the chosen edge.
    # Real scanner gaps are handled by connected components/gutter repair.
    for offset in (-3, 3):
        if m[np.clip(cut[xi] + offset, 0, h - 1), xi].mean() < 0.5:
            return None
    return cut


def _crop_sub(m, ox, oy):
    ys, xs = np.nonzero(m)
    if len(ys) == 0:
        return None
    y0, y1, x0, x1 = int(ys.min()), int(ys.max()), int(xs.min()), int(xs.max())
    return m[y0:y1 + 1, x0:x1 + 1], ox + x0, oy + y0


def _crop_subs(m, ox, oy, page_area):
    lab_m = _label(m)
    res = []
    for l in np.unique(lab_m):
        if l == 0:
            continue
        ys, xs = np.nonzero(lab_m == l)
        area = xs.size
        if area < max(400, _MIN_PIECE_FRAC * page_area):
            continue
        sub_m = lab_m[ys.min():ys.max() + 1, xs.min():xs.max() + 1] == l
        res.append((sub_m, ox + int(xs.min()), oy + int(ys.min())))
    return res


def _frame_blobs(pa, cc, min_frac=0.06):
    """Count solid photo-frame blobs inside a band candidate.

    A real multi-frame strip (e.g. a dark maroon photobooth strip) carries
    several large solid rectangles whose color differs strongly from the band's
    own dominant color; a text/design band is flat except thin low-fill
    strokes. Uses color distance from the band median (luminance gradient
    fails on dark frames over a dark band)."""
    if pa.sum() < 3000:
        return 0
    med = np.median(cc[pa], axis=0)
    d = np.sqrt(((cc - med) ** 2).sum(axis=2))
    cont = pa & (d > 50.0)
    if cont.sum() < 0.08 * float(pa.sum()):
        return 0
    ci = Image.fromarray(cont.astype(np.uint8) * 255)
    ci = ci.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(15))
    cl = np.asarray(ci) > 127
    cl &= pa
    lab = _label(cl)
    tot = float(pa.sum())
    n = 0
    for l in np.unique(lab):
        if l == 0:
            continue
        ys, xs = np.nonzero(lab == l)
        if xs.size < min_frac * tot:
            continue
        bh = int(ys.max()) - int(ys.min()) + 1
        bw = int(xs.max()) - int(xs.min()) + 1
        if xs.size < 0.5 * bh * bw:
            continue
        n += 1
    return n


def _band_like(pa, pb, lc, axis, cc=None):
    if pa.sum() < 3000:
        return False
    if axis == 0:
        ea = int(pa.any(axis=1).sum())
        eb = int(pb.any(axis=1).sum())
    else:
        ea = int(pa.any(axis=0).sum())
        eb = int(pb.any(axis=0).sum())
    if ea >= 0.85 * eb:
        return False
    if float(np.median(lc[pa])) >= 0.62 * float(np.median(lc[pb])):
        return False
    if cc is not None and _frame_blobs(pa, cc) >= 2:
        return False
    return True


def _seg_dist(p, a, b):
    ab = b - a
    t = float(np.dot(p - a, ab)) / max(float(np.dot(ab, ab)), 1e-9)
    t = min(1.0, max(0.0, t))
    return float(math.hypot(*(p - (a + t * ab))))


def _hull(pts):
    p = pts[np.lexsort((pts[:, 1], pts[:, 0]))]

    def half(q):
        o = []
        for pt in q:
            while len(o) >= 2:
                a, b = o[-2], o[-1]
                if (b[0] - a[0]) * (pt[1] - a[1]) - (b[1] - a[1]) * (pt[0] - a[0]) <= 0:
                    o.pop()
                else:
                    break
            o.append(pt)
        return o

    hpts = half(p)[:-1] + half(p[::-1])[:-1]
    if len(hpts) < 3:
        return None
    return np.array(hpts, np.float64)


def _ext_corners(m, maxside=720.0):
    """Harris corner count on the convex hull of a candidate piece mask."""
    h, w = m.shape
    if h < 24 or w < 24:
        return 0
    s = maxside / max(h, w)
    if s < 1.0:
        img = Image.fromarray(m.astype(np.uint8) * 255).resize(
            (max(2, int(round(w * s))), max(2, int(round(h * s)))), Image.BILINEAR)
        a = np.asarray(img, np.float32) / 255.0
    else:
        a = m.astype(np.float32)
    hh, ww = a.shape
    diag = math.hypot(hh, ww)
    sm = max(2, int(round(0.004 * diag)))

    def box(arr, rb):
        ii = np.zeros((hh + 1, ww + 1), np.float64)
        ii[1:, 1:] = arr.cumsum(0, dtype=np.float64).cumsum(1)
        ya = np.minimum(np.arange(hh) + rb + 1, hh)
        yb = np.maximum(np.arange(hh) - rb, 0)
        xa = np.minimum(np.arange(ww) + rb + 1, ww)
        xb = np.maximum(np.arange(ww) - rb, 0)
        return ii[np.ix_(ya, xa)] - ii[np.ix_(yb, xa)] - ii[np.ix_(ya, xb)] + ii[np.ix_(yb, xb)]

    a = box(a, sm) / float((2 * sm + 1) ** 2)
    gx = np.zeros_like(a)
    gy = np.zeros_like(a)
    gx[:, 1:-1] = a[:, 2:] - a[:, :-2]
    gy[1:-1, :] = a[2:, :] - a[:-2, :]
    r = max(3, int(round(0.012 * diag)))
    sxx, syy, sxy = box(gx * gx, r), box(gy * gy, r), box(gx * gy, r)
    det = sxx * syy - sxy * sxy
    tr = sxx + syy
    disc = np.maximum(tr * tr - 4.0 * det, 0.0)
    R = 0.5 * (tr - np.sqrt(disc))
    top = float(R.max())
    if top <= 0.0:
        return 0
    pk = 2
    sw = sliding_window_view(np.pad(R, pk, constant_values=-1e30), (2 * pk + 1, 2 * pk + 1))
    cand = (R >= 0.05 * top) & (R >= sw.max(axis=(2, 3)))
    ys, xs = np.nonzero(cand)
    if ys.size == 0:
        return 0
    o = np.argsort(R[ys, xs])[::-1][:200]
    dmin2 = max(36.0, (0.045 * diag) ** 2)
    pts = []
    for i in o.tolist():
        y, x = float(ys[i]), float(xs[i])
        if all((y - q[0]) ** 2 + (x - q[1]) ** 2 >= dmin2 for q in pts):
            pts.append((y, x))
            if len(pts) >= 24:
                break
    bm = a >= 0.5
    by, bx = np.nonzero(bm & ~_erode(bm))
    hp = _hull(np.stack([bx, by], 1).astype(np.float64))
    if hp is None or len(hp) < 4:
        return 0
    dtol = max(2.5, 0.02 * diag)
    n = 0
    for py, px in pts:
        p = np.array([px, py])
        d = min(_seg_dist(p, hp[i], hp[(i + 1) % len(hp)]) for i in range(len(hp)))
        if d <= dtol:
            n += 1
    return n


def _clean_quad_side(m):
    ys, xs = np.nonzero(m)
    if len(ys) < 50:
        return False
    bh = int(ys.max()) - int(ys.min()) + 1
    bw = int(xs.max()) - int(xs.min()) + 1
    area = float(m.sum())
    fill = area / float(bh * bw)
    if fill < 0.92:
        return False
    nc = _ext_corners(m)
    if not 4 <= nc <= 8:
        return False
    ar = max(bh, bw) / max(1.0, min(bh, bw))
    return ar < 2.2


def _wedge_side(m, total):
    ys, xs = np.nonzero(m)
    if len(ys) == 0:
        return False
    bh = int(ys.max()) - int(ys.min()) + 1
    bw = int(xs.max()) - int(xs.min()) + 1
    area = float(m.sum())
    if area >= 0.25 * total or area < 0.12 * total:
        return False
    fill = area / float(bh * bw)
    if fill >= 0.80:
        return False
    nc = _ext_corners(m)
    ar = max(bh, bw) / max(1.0, min(bh, bw))
    return nc < 4 or nc > 10 or ar >= 2.0


def _seam_split(m, ox, oy, lum, page_area, depth=0, rgb=None):
    total = float(m.sum())
    h, w = m.shape
    if depth >= 5 or total < 4000.0 or h < 60 or w < 60:
        return [(m, ox, oy)]
    ys, xs = np.nonzero(m)
    bh = int(ys.max()) - int(ys.min()) + 1
    bw = int(xs.max()) - int(xs.min()) + 1
    elong = max(bh, bw) / max(1.0, min(bh, bw))
    if _quad_lock(m, page_area):
        return [(m, ox, oy)]
    if elong < 2.2 and total < 0.25 * page_area:
        return [(m, ox, oy)]
    lc = lum[oy:oy + h, ox:ox + w]
    rc = None if rgb is None else rgb[oy:oy + h, ox:ox + w]
    for axis in (0, 1):
        mm = m if axis == 0 else m.T
        ll = lc if axis == 0 else lc.T
        cut = _find_seam(np.ascontiguousarray(mm), np.ascontiguousarray(ll), lo=35.0,
                         rgb=None if rc is None else (rc if axis == 0 else rc.transpose(1, 0, 2)))
        if cut is None:
            cut = _find_seam(np.ascontiguousarray(mm), np.ascontiguousarray(ll), lo=25.0,
                             rgb=None if rc is None else (rc if axis == 0 else rc.transpose(1, 0, 2)))
        if cut is None:
            continue
        if axis == 0:
            rr = np.arange(h)[:, None]
            pa = m & (rr < cut[None, :])
            pb = m & (rr >= cut[None, :])
        else:
            cc = np.arange(w)[None, :]
            pa = m & (cc < cut[:, None])
            pb = m & (cc >= cut[:, None])
        sa, sb = float(pa.sum()), float(pb.sum())
        need = max(0.15 * total, 400.0)
        ba = _band_like(pa, pb, lc, axis, rc)
        bb = _band_like(pb, pa, lc, axis, rc)
        only_big = False
        if min(sa, sb) < need:
            ok = (sa < sb and ba and sb >= need) or (sb < sa and bb and sa >= need)
            if not ok:
                if sa > sb and sa >= need and _clean_quad_side(pa) and _wedge_side(pb, total):
                    sides = ((pa, ox, oy),)
                    only_big = True
                elif sb > sa and sb >= need and _clean_quad_side(pb) and _wedge_side(pa, total):
                    sides = ((pb, ox, oy),)
                    only_big = True
                else:
                    continue
        if not only_big:
            if ba and not bb and sb > sa:
                sides = ((pb, ox, oy),)
            elif bb and not ba and sa > sb:
                sides = ((pa, ox, oy),)
            else:
                sides = ((pa, ox, oy), (pb, ox, oy))
        out = []
        for pm, px, py in sides:
            cs_list = _crop_subs(pm, px, py, page_area)
            for cs in cs_list:
                nc = _ext_corners(cs[0])
                fill = float(cs[0].sum()) / float(cs[0].size)
                bh, bw = cs[0].shape
                ar = max(bh, bw) / max(1.0, min(bh, bw))
                if not ((4 <= nc <= 10 and fill >= 0.80) or (nc < 4 and fill >= 0.90)):
                    # A low-fill side with photo-like corner count is usually a
                    # still-butted multi-photo composite (e.g. half of a 2x2 grid
                    # whose own pair still has an internal gap). Recurse instead of
                    # rejecting the whole cut; the depth cap bounds recursion and
                    # the pre-extract sanity gate drops composites that refuse to
                    # sub-split.
                    if nc <= 14 and ar <= _MAX_PIECE_AR:
                        out += _seam_split(cs[0], cs[1], cs[2], lum, page_area, depth + 1, rgb)
                        continue
                    out = None
                    break
                if ar > _MAX_PIECE_AR or float(cs[0].sum()) < max(400.0, _MIN_PIECE_FRAC * total):
                    out = None
                    break
                out.append(cs)
            if out is None:
                break
        if out is None:
            continue
        parts = []
        for cm, cx, cy in out:
            parts += _seam_split(cm, cx, cy, lum, page_area, depth + 1, rgb)
        return parts or [(m, ox, oy)]
    return [(m, ox, oy)]


def _quad_corners(pts):
    s1 = pts[:, 0] + pts[:, 1]
    s2 = pts[:, 0] - pts[:, 1]
    tl = pts[np.argmin(s1)]
    br = pts[np.argmax(s1)]
    tr = pts[np.argmax(s2)]
    bl = pts[np.argmin(s2)]
    return np.array([tl, tr, br, bl], np.float64)


def _isect(n1, d1, n2, d2):
    try:
        return np.linalg.solve(np.array([n1, n2], np.float64), np.array([d1, d2], np.float64))
    except np.linalg.LinAlgError:
        return None


def _refine(pts, q, inset):
    """Minimum-area boundary rectangle; apply the requested inset only once.

    The old interior-band histogram moved a valid edge inward on each of three
    iterations. Enclosing the convex hull preserves boundary content instead.
    Coordinates are pixel centres, so the enclosure includes half a pixel on
    either side before any explicit inset. q is retained for API compatibility.
    """
    hull = _hull(np.asarray(pts, np.float64))
    if hull is None:
        return q.astype(np.float64).copy()
    edges = np.roll(hull, -1, axis=0) - hull
    angles = (np.arctan2(edges[:, 1], edges[:, 0]) + math.pi / 4) % (math.pi / 2) - math.pi / 4
    best = None
    for angle in np.unique(np.round(angles, 10)):
        e = np.array([math.cos(angle), math.sin(angle)])
        n = np.array([-e[1], e[0]])
        x, y = hull @ e, hull @ n
        area = (x.max() - x.min() + 1) * (y.max() - y.min() + 1)
        if best is None or area < best[0] - 1e-6:
            best = (area, e, n, x.min(), x.max(), y.min(), y.max())
    _, e, n, x0, x1, y0, y1 = best
    inset = max(0.0, float(inset))
    x0, x1 = x0 - 0.5 + inset, x1 + 0.5 - inset
    y0, y1 = y0 - 0.5 + inset, y1 + 0.5 - inset
    if x1 <= x0 or y1 <= y0:
        raise ValueError('Requested inset would remove the entire photo.')
    return np.array([x0 * e + y0 * n, x1 * e + y0 * n,
                     x1 * e + y1 * n, x0 * e + y1 * n])


def _desliver_side(mm, margin, rng):
    """Remove foreign wedges protruding beyond the dominant edge line.

    mm is oriented so the edge under test is the TOP. A butt-jointed neighbour
    whose straight edge crosses the (near-horizontal) seam cut leaves a
    triangular sliver attached to this piece; the quad fit then spans
    sliver-to-photo and the output carries an angled white band. RANSAC the
    dominant straight line through the per-column top profile and delete mask
    pixels above it. No-ops unless the line covers >=40% of columns and the
    removal is <=15% of area, so clean/tilted rectangles and ragged pieces are
    untouched."""
    h, w = mm.shape
    prof = np.full(w, -1, np.int64)
    for x in range(w):
        col = np.flatnonzero(mm[:, x])
        if col.size:
            prof[x] = col[0]
    valid = np.flatnonzero(prof >= 0)
    if valid.size < max(80, 0.5 * w):
        return mm
    vx = valid.astype(np.float64)
    vy = prof[valid].astype(np.float64)
    if vy.max() - vy.min() <= margin:
        return mm
    n = valid.size
    best_cnt, best_ab = -1, None
    for _ in range(300):
        i, j = rng.integers(n, size=2)
        if i == j:
            continue
        b = (vy[j] - vy[i]) / (vx[j] - vx[i]) if vx[j] != vx[i] else 0.0
        if abs(b) > 0.2:
            continue
        a = vy[i] - b * vx[i]
        cnt = int((np.abs(vy - (a + b * vx)) <= 4.0).sum())
        if cnt > best_cnt:
            best_cnt, best_ab = cnt, (a, b)
    if best_cnt < 0.4 * n:
        return mm
    a, b = best_ab
    for _ in range(2):
        inl = np.abs(vy - (a + b * vx)) <= 4.0
        if int(inl.sum()) < 40:
            return mm
        A = np.stack([np.ones(int(inl.sum())), vx[inl]], 1)
        sol, *_ = np.linalg.lstsq(A, vy[inl], rcond=None)
        a, b = float(sol[0]), float(sol[1])
    out = mm.copy()
    removed = 0
    for x in valid:
        cut = int(math.ceil(a + b * x))
        if prof[x] < cut - margin:
            out[prof[x]:cut - 1, x] = False
            removed += cut - 1 - prof[x]
    if removed > 0.15 * float(mm.sum()):
        return mm
    return out


def _desliver(m):
    rng = np.random.default_rng(12345)
    out = m.copy()
    for i in range(4):
        margin = max(3, int(round(0.006 * max(out.shape))))
        if i == 1:
            a = np.ascontiguousarray(out[::-1, :])
        elif i == 2:
            a = np.ascontiguousarray(out.T)
        elif i == 3:
            a = np.ascontiguousarray(out[::-1, :].T)
        else:
            a = out
        b = _desliver_side(a, margin, rng)
        if i == 1:
            out = np.ascontiguousarray(b[::-1, :])
        elif i == 2:
            out = np.ascontiguousarray(b.T)
        elif i == 3:
            out = np.ascontiguousarray(b.T[::-1, :])
        else:
            out = b
    return out


def _quad_side_diff(q):
    def L(a, b):
        return math.hypot(a[0] - b[0], a[1] - b[1])
    tl, tr, br, bl = q
    left = L(tl, bl)
    right = L(tr, br)
    top = L(tl, tr)
    bot = L(bl, br)
    lr = abs(left - right) / max(left, right, 1.0)
    tb = abs(top - bot) / max(top, bot, 1.0)
    return lr, tb


def _axis_crop(full, up, wsc, fx0, fy0, fx1, fy1, pts):
    """Group-5 fallback: a piece whose fitted quad angle was rejected as a
    silhouette artifact is cropped as a plain axis-aligned rectangle of its own
    mask extent. Never rotates (which is what produced tilted crops with white
    corner triangles and clipped content) and never masks by the ragged mask
    (which punched holes into photos that contain large white regions)."""
    bx0 = int(max(0, math.floor(pts[:, 0].min() / wsc)) + fx0)
    by0 = int(max(0, math.floor(pts[:, 1].min() / wsc)) + fy0)
    bx1 = int(min(full.width, math.ceil(pts[:, 0].max() / wsc)) + fx0)
    by1 = int(min(full.height, math.ceil(pts[:, 1].max() / wsc)) + fy0)
    if bx1 - bx0 < 100 or by1 - by0 < 100:
        return None
    return full.crop((bx0, by0, bx1, by1))


def _extract(full, part, inv_scale, bg, tol, inset_full):
    m, ox, oy = part
    ys, xs = np.nonzero(m)
    if len(ys) < 50:
        return None
    fx0 = max(0, int(math.floor((int(xs.min()) + ox - 4) * inv_scale)))
    fy0 = max(0, int(math.floor((int(ys.min()) + oy - 4) * inv_scale)))
    fx1 = min(full.width, int(math.ceil((int(xs.max()) + ox + 5) * inv_scale)))
    fy1 = min(full.height, int(math.ceil((int(ys.max()) + oy + 5) * inv_scale)))
    if fx1 - fx0 < 16 or fy1 - fy0 < 16:
        return None
    crop = full.crop((fx0, fy0, fx1, fy1))
    scale = min(1.0, 3200.0 / max(crop.size))
    work = crop.resize((max(1, round(crop.width * scale)),
                        max(1, round(crop.height * scale))), Image.Resampling.BILINEAR) if scale < 1 else crop
    # Map the mask at its actual origin; stretching its tight bbox over a
    # padded crop misaligns tilted boundaries and used to lose edge pixels.
    factor = 1.0 / (scale * inv_scale)
    mask = Image.fromarray(m.astype(np.uint8) * 255).transform(
        work.size, Image.Transform.AFFINE,
        (factor, 0, fx0 / inv_scale - ox, 0, factor, fy0 / inv_scale - oy),
        Image.Resampling.BILINEAR)
    up = np.asarray(mask) > 32
    # Keep the shape's outer boundary, not hundreds of thousands of interior
    # samples. Holes in pale image content must not become crop boundaries.
    boundary = up & ~np.asarray(Image.fromarray(up.astype(np.uint8) * 255)
                                 .filter(ImageFilter.MinFilter(3))).astype(bool)
    boundary[0] |= up[0]
    boundary[-1] |= up[-1]
    boundary[:, 0] |= up[:, 0]
    boundary[:, -1] |= up[:, -1]
    pts = np.argwhere(boundary)[:, ::-1].astype(np.float64)
    if len(pts) < 4:
        return None
    q = _refine(pts, _quad_corners(pts), max(0.0, inset_full * scale))
    q[:, 0] = q[:, 0] / scale + fx0
    q[:, 1] = q[:, 1] / scale + fy0
    e, n = q[1] - q[0], q[3] - q[0]
    width, height = float(np.linalg.norm(e)), float(np.linalg.norm(n))
    if min(width, height) < 16:
        return None
    e, n = e / width, n / height
    size = (max(1, int(math.ceil(width))), max(1, int(math.ceil(height))))
    # One local affine extraction avoids full-page masks/rotations per photo.
    out = full.transform(size, Image.Transform.AFFINE,
                         (e[0], n[0], q[0, 0], e[1], n[1], q[0, 1]),
                         Image.Resampling.BICUBIC, fillcolor=(255, 255, 255))
    for key in ('icc_profile', 'dpi'):
        if key in full.info:
            out.info[key] = full.info[key]
    return out


def _auto_upright(img):
    from orientation import orient_image
    output, decision = orient_image(img)
    output.info['photosplit_orientation'] = decision
    return output


def _orientation_ready():
    from orientation import preflight, OrientationUnavailable
    ready = preflight()
    if not ready['available']:
        raise OrientationUnavailable(ready['reason'])


class _ProcessedOutputs(list):
    """List-compatible paths plus decisions for exactly the committed crops."""
    def __init__(self, paths, images):
        super().__init__(paths)
        self.orientation = [dict(output=path, **image.info['photosplit_orientation'])
                            for path, image in zip(paths, images)
                            if 'photosplit_orientation' in image.info]


def _record_orientation(record, written):
    decisions = getattr(written, 'orientation', [])
    if not decisions:
        return 0
    record['orientation'] = decisions
    uncertain = sum(bool(item['abstained']) for item in decisions)
    record['orientation_review_required'] = bool(uncertain)
    return uncertain


def _scanner_background(arr):
    """Sample the actual scanner perimeter, not a wide strip of photo content.

    A 2%-of-page band can be mostly photographs on tightly packed sheets. Its
    median is then a scene color, reversing the foreground/background mask.
    Keep the band small and bounded at the analysis resolution. If prints cover
    the perimeter too, background inference is inherently ambiguous.
    """
    b = max(1, min(8, min(arr.shape[:2]) // 400))
    ring = np.concatenate([arr[:b].reshape(-1, 3), arr[-b:].reshape(-1, 3),
                           arr[:, :b].reshape(-1, 3), arr[:, -b:].reshape(-1, 3)])
    return np.median(ring, axis=0)


def _separate_sparse_gutters(mask):
    """Break tiny bridges across otherwise empty, page-spanning scanner gaps.

    Dust/JPEG shadows can join two prints over <2% of a gutter's length. Do not
    search color edges inside pictures: require an interior, >=3-pixel-wide
    near-background corridor with foreground on both sides. Remove just a thin
    centre line as a segmentation barrier, not the whole gutter or image data.
    Original pixels remain available to the enclosing-rectangle extraction.
    """
    result = mask.copy()
    for axis in (0, 1):
        occupancy = mask.mean(axis=axis)
        for start, end in _runs(occupancy < 0.02):
            if start == 0 or end == len(occupancy) - 1 or end - start + 1 < 3:
                continue
            # A pure gap is already disconnected. Do not change it or trim edges.
            if not occupancy[start:end + 1].any():
                continue
            if (occupancy[:start].max() < 0.1 or
                    occupancy[end + 1:].max() < 0.1):
                continue
            mid = (start + end) // 2
            if axis == 0:
                result[:, mid - 1:mid + 2] = False
            else:
                result[mid - 1:mid + 2, :] = False
    return result


def analyze_scan(path, tol=16.0, maxdim=3200, inset_full=0.0):
    if not math.isfinite(tol) or not 0 <= tol <= math.sqrt(3 * 255 ** 2):
        raise ValueError('Background tolerance must be finite and between 0 and 441.7.')
    if not isinstance(maxdim, int) or not 32 <= maxdim <= 3200:
        raise ValueError('Analysis dimension must be between 32 and 3200 pixels.')
    with warnings.catch_warnings():
        warnings.simplefilter('error', Image.DecompressionBombWarning)
        with Image.open(path) as source:
            if source.width * source.height > MAX_INPUT_PIXELS:
                raise ValueError('Image exceeds the configured pixel limit.')
            if getattr(source, 'n_frames', 1) != 1:
                raise ValueError('Multi-frame images are not supported; export each page first.')
            im = ImageOps.exif_transpose(source)
            if im.mode != 'RGB':
                im = im.convert('RGB')
            im.load()
    scale = min(1.0, maxdim / max(im.size))
    small = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))),
                      Image.Resampling.BILINEAR) if scale < 1 else im
    arr = np.asarray(small, np.float32)
    bg = _scanner_background(arr)
    dist = np.sqrt(((arr - bg) ** 2).sum(axis=2))
    # On an entirely low-contrast page a fixed threshold can turn one pale
    # print into disconnected stripes. Lower it before component detection,
    # not after fragments have already been accepted as separate photos.
    effective_tol = tol / 2 if tol > 4 and float(dist.max()) <= 2 * tol else tol
    mimg = Image.fromarray((dist > effective_tol).astype(np.uint8) * 255)
    padded = ImageOps.expand(mimg, border=4, fill=0)
    opened = padded.filter(ImageFilter.MinFilter(5)).filter(ImageFilter.MaxFilter(5))
    mask = _majority(np.asarray(ImageOps.crop(opened, border=4)) > 127)
    mask = _separate_sparse_gutters(mask)
    return {'path': path, 'im': im, 'small': small, 'scale': scale, 'bg': bg,
            'tol': tol, 'effective_tol': effective_tol, 'inset_full': inset_full, 'mask': mask}


def _piece_ok(qm, page_area):
    """Pre-extract sanity gate for a candidate piece mask (B1)."""
    ys, xs = np.nonzero(qm)
    if len(ys) == 0:
        return False
    bh = int(ys.max()) - int(ys.min()) + 1
    bw = int(xs.max()) - int(xs.min()) + 1
    ar = max(bh, bw) / max(1.0, min(bh, bw))
    fill = float(qm.sum()) / float(bh * bw)
    if ar > _MAX_PIECE_AR:
        return False
    if qm.sum() < max(400.0, _MIN_PIECE_FRAC * page_area):
        return False
    # low fill usually means a still-butted multi-photo composite; allow the
    # exotic large-butted case only for page-dominating components where the
    # seam split already tried its best (B1 keeps smaller low-fill shards out)
    if fill < 0.55 and qm.sum() < 0.5 * page_area:
        return False
    return True


def _dedupe_parts(parts, page_area, frac=0.5):
    """Drop pieces whose mask is mostly covered by already-kept pieces (A3).

    Sorts by area descending; a piece is a duplicate when > frac of its own
    mask overlaps the union of kept pieces. Guarantees every kept piece
    contributes mostly-unique pixels -- no photo is emitted twice.
    """
    kept = []
    kept_union = None
    for qm, qx, qy in sorted(parts, key=lambda p: -float(p[0].sum())):
        ys, xs = np.nonzero(qm)
        if len(ys) == 0:
            continue
        cand = np.zeros((int(ys.max() - ys.min()) + 1, int(xs.max() - xs.min()) + 1), bool)
        cand[ys - ys.min(), xs - xs.min()] = True
        cx = qx + int(xs.min())
        cy = qy + int(ys.min())
        overlap = 0
        if kept_union is not None:
            ox0 = max(cx, kept_union[1])
            oy0 = max(cy, kept_union[2])
            ox1 = min(cx + cand.shape[1], kept_union[1] + kept_union[0].shape[1])
            oy1 = min(cy + cand.shape[0], kept_union[2] + kept_union[0].shape[0])
            if ox1 > ox0 and oy1 > oy0:
                ov = kept_union[0][oy0 - kept_union[2]:oy1 - kept_union[2],
                                   ox0 - kept_union[1]:ox1 - kept_union[1]]
                cc = cand[oy0 - cy:oy1 - cy, ox0 - cx:ox1 - cx]
                overlap = int((ov & cc).sum())
        if overlap > frac * float(qm.sum()):
            continue
        kept.append((qm, qx, qy))
        if kept_union is None:
            kept_union = [cand.copy(), cx, cy]
        else:
            # widen union canvas
            ux0, uy0 = min(cx, kept_union[1]), min(cy, kept_union[2])
            ux1 = max(cx + cand.shape[1], kept_union[1] + kept_union[0].shape[1])
            uy1 = max(cy + cand.shape[0], kept_union[2] + kept_union[0].shape[0])
            nu = np.zeros((uy1 - uy0, ux1 - ux0), bool)
            nu[kept_union[2] - uy0:kept_union[2] - uy0 + kept_union[0].shape[0],
               kept_union[1] - ux0:kept_union[1] - ux0 + kept_union[0].shape[1]] |= kept_union[0]
            nu[cy - uy0:cy - uy0 + cand.shape[0], cx - ux0:cx - ux0 + cand.shape[1]] |= cand
            kept_union = [nu, ux0, uy0]
    return kept


def _extract_core(st, mask, rotate):
    """Component split + watershed + seam split + extraction for one mask."""
    im = st["im"]
    lab = _label(mask)
    min_area = 0.003 * mask.size
    comps = []
    for l in np.unique(lab):
        if l == 0:
            continue
        ys, xs = np.nonzero(lab == l)
        area = int(xs.size)
        if area < min_area:
            continue
        x0, x1, y0, y1 = int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())
        if area / max(1.0, (x1 - x0 + 1) * (y1 - y0 + 1)) < 0.35:
            continue
        cm = lab[y0:y1 + 1, x0:x1 + 1] == l
        comps.append((cm, x0, y0, area))
    parts = []
    page_area = float(mask.size)
    med = float(np.median([c[3] for c in comps]) if comps else 0.0)
    arr = np.asarray(st["small"], np.float32)
    lum = arr @ np.array([0.299, 0.587, 0.114], np.float32)
    for cm, x0, y0, area in comps:
        subs = _split(cm, x0, y0)
        if len(subs) == 1 and area >= 0.04 * page_area and area > 1.15 * med:
            subs = _watershed(*subs[0]) or subs
        for pm, px, py in subs:
            for qm, qx, qy in _seam_split(pm, px, py, lum, page_area, rgb=arr):
                if qm.sum() >= min_area * 0.5:
                    parts.append((qm, qx, qy))
    parts = _dedupe_parts([p for p in parts if _piece_ok(p[0], page_area)], page_area)
    inv = 1.0 / st["scale"]
    out = []
    for part in parts:
        img = _extract(im, part, inv, st["bg"], st["tol"], st["inset_full"])
        if img is None:
            continue
        # Pale scene content is not proof of an empty photo. Border trimming
        # is intentionally not automatic: an internal white band is ambiguous.
        out.append(_auto_upright(img) if rotate else img)
    return out, parts


def _mostly_blank(img, frac=0.95):
    """B2: drop extractions that are ~all background/white."""
    t = img.convert("RGB")
    t.thumbnail((200, 200))
    a = np.asarray(t, np.float32)
    # near-white OR near-gray-uniform background: count pixels close to white
    white = (a > 235).all(axis=2)
    return float(white.mean()) > frac


def extract_parts(st, mask=None, rotate=False):
    if rotate:
        _orientation_ready()
    if mask is None:
        mask = st['mask']
    out, _ = _extract_core(st, mask, rotate)
    # Retry only complete detection failure. The old page-area "coverage"
    # test reran almost every sparse page and selected extra false splits.
    if not out and mask is st['mask'] and st['tol'] > 4:
        st2 = analyze_scan(st['path'], tol=max(4.0, min(10.0, st['tol'] / 2)),
                           maxdim=3200, inset_full=st['inset_full'])
        out, _ = _extract_core(st2, st2['mask'], rotate)
    return out


def split_scan(path, tol=16.0, rotate=False, maxdim=3200, inset_full=0.0):
    st = analyze_scan(path, tol=tol, maxdim=maxdim, inset_full=inset_full)
    return extract_parts(st, rotate=rotate)


def process_state(st, mask, outdir, fmt, quality, rotate):
    validate_output_directory(outdir, [st['path']])
    imgs = extract_parts(st, mask, rotate=rotate)
    try:
        written = save_images_new(imgs, st['path'], outdir, fmt, quality)
    except Exception as exc:
        if hasattr(exc, 'written'):
            exc.written = _ProcessedOutputs(exc.written, imgs)
        raise
    return _ProcessedOutputs(written, imgs)


def process_file(path, outdir, fmt, quality, tol, rotate):
    st = analyze_scan(path, tol=tol)
    return process_state(st, st["mask"], outdir, fmt, quality, rotate)


_BT_MIN = 0.02
_BT_MAX = 0.35
_BT_BAND_MIN = 12
_BT_BAND_FRAC = 0.08
_BT_BAND_MEAN = 226.0
_BT_BAND_STD = 9.0
_BT_BAND_COVER = 0.85
_BT_STRIP_WHITE = 0.15
_BT_STRIP_MEAN = 215.0
_BT_LINE_GRAD = 12.0
_BT_LINE_COVER = 0.85


def _bt_side(a):
    """Trim depth for one side of a luminance array laid out so rows run
    inward from the piece edge, or None. Signature of a neighbor-photo bleed:
    [foreign content][photo's own flat white border band][photo content].
    A real photo never has content beyond its outer border, so the piece must
    start AT the border: strip rows must be non-white content, the band must
    be a full-width, near-zero-variance white run entered by a strong line,
    and content must resume after the band."""
    h = a.shape[0]
    white = a > 220.0
    wmask = white.mean(1)
    bmean = a.mean(1)
    bstd = a.std(1)
    lo, hi = int(_BT_MIN * h), int(_BT_MAX * h)
    for p in range(lo, hi):
        if wmask[p] < _BT_BAND_COVER or bmean[p] < _BT_BAND_MEAN or bstd[p] > _BT_BAND_STD:
            continue
        q = p
        while (q < h and wmask[q] >= _BT_BAND_COVER and bmean[q] >= _BT_BAND_MEAN
               and bstd[q] <= _BT_BAND_STD):
            q += 1
        fb = q - p
        if fb < _BT_BAND_MIN or fb > _BT_BAND_FRAC * h:
            continue
        strip = a[:p]
        if float(white[:p].mean()) > _BT_STRIP_WHITE or float(strip.mean()) > _BT_STRIP_MEAN:
            continue
        ok_content = False
        for r in range(q, min(h - 20, q + int(0.25 * h)), 4):
            if float(white[r:r + 20].mean()) <= 0.45:
                ok_content = True
                break
        if not ok_content:
            continue
        d = a[p + 1:p + 6].mean(0) - a[max(0, p - 5):p - 1].mean(0) if p >= 6 else None
        if d is None or float(d.mean()) < _BT_LINE_GRAD or float((d >= 6.0).mean()) < _BT_LINE_COVER:
            continue
        return p
    return None


def _border_trim(img):
    """Experimental bleed heuristic, deliberately NOT used by extraction.

    It cannot distinguish an internal white stripe from a physical print
    border. Retained for explicit experiments only, with symmetric geometry.
    """
    a = np.asarray(img.convert('L'), np.float32)
    H, W = a.shape
    if min(H, W) < 400:
        return img
    box = [0, 0, W, H]
    for _ in range(2):
        moved = False
        for side in ('t', 'b', 'l', 'r'):
            # Recompute after every crop: previous array views are stale.
            view = {'t': a, 'b': a[::-1, :], 'l': a.T, 'r': a.T[::-1, :]}[side]
            depth = _bt_side(np.ascontiguousarray(view))
            if depth is None:
                continue
            if side == 't':
                box[1] += depth; a = a[depth:, :]
            elif side == 'b':
                box[3] -= depth; a = a[:-depth, :]
            elif side == 'l':
                box[0] += depth; a = a[:, depth:]
            else:
                box[2] -= depth; a = a[:, :-depth]
            moved = True
        if not moved:
            break
    if min(box[2] - box[0], box[3] - box[1]) < 200:
        return img
    return img.crop(tuple(box))


def _reg_sig(path, tol):
    st = analyze_scan(path, tol=tol)
    out, parts = _extract_core(st, st["mask"], False)
    boxes = []
    for m, ox, oy in parts:
        ys, xs = np.nonzero(m)
        boxes.append([int(xs.min()) + ox, int(ys.min()) + oy,
                      int(xs.max()) + ox, int(ys.max()) + oy, int(m.sum())])
    boxes.sort()
    thumbs = []
    for img in out:
        t = img.copy()
        t.thumbnail((96, 96))
        thumbs.append(hashlib.md5(np.asarray(t).tobytes()).hexdigest()[:12])
    return {"n_parts": len(boxes), "boxes": boxes, "n_imgs": len(out),
            "thumbs": sorted(thumbs)}


def _reg_job(args):
    path, tol = args
    try:
        return args, _reg_sig(path, tol)
    except Exception as e:
        return args, {"error": repr(e)}


_OUT_RE = re.compile(r"_\d{1,2}\.(jpg|jpeg|png|tif|tiff|bmp|webp)$", re.I)


def run_regression(dirs, sig, compare):
    """Hidden dev mode: snapshot piece bboxes + output thumbnail hashes for
    every scan under DIRS at tol 16 and 20 (the gate-tuning regression set from
    AGENTS.md). Writes --sig; with --compare prints every signature difference
    and exits 1 if anything moved."""
    files = []
    for d in dirs:
        d = os.path.abspath(d)
        for root, _, fs in os.walk(d):
            for f in sorted(fs):
                if os.path.splitext(f)[1].lower() not in EXTS or _OUT_RE.search(f):
                    continue
                files.append(os.path.join(root, f))
    keys = {}
    for d in dirs:
        ad = os.path.abspath(d)
        tag = os.path.basename(ad)
        for p in files:
            if p.startswith(ad + os.sep):
                keys[p] = "%s/%s" % (tag, os.path.relpath(p, ad))
    jobs = [(p, tol) for p in files for tol in (16.0, 20.0)]
    res = {}
    if jobs:
        with ProcessPoolExecutor(max_workers=1) as ex:
            for (path, tol), v in ex.map(_reg_job, jobs):
                print("done %s @%d" % (os.path.basename(path), tol), file=sys.stderr)
                res["%s@%d" % (keys[path], tol)] = v
    if sig:
        atomic_write_new(sig, lambda tmp: tmp.write_text(
            json.dumps(res, indent=1, sort_keys=True), encoding='utf-8'))
        print("wrote %s (%d runs)" % (sig, len(res)))
    if compare:
        with open(compare) as f:
            ref = json.load(f)
        bad = 0
        for k in sorted(set(ref) | set(res)):
            if ref.get(k) != res.get(k):
                bad += 1
                print("DIFF %s" % k)
                a, b = ref.get(k) or {}, res.get(k) or {}
                if a.get("boxes") != b.get("boxes"):
                    sa, sb = set(map(tuple, a.get("boxes", []))), set(map(tuple, b.get("boxes", [])))
                    for x in sorted(sa - sb):
                        print("   -", list(x))
                    for x in sorted(sb - sa):
                        print("   +", list(x))
                if a.get("thumbs") != b.get("thumbs"):
                    print("   thumbs %s -> %s (n_imgs %s -> %s)"
                          % (len(a.get("thumbs", [])), len(b.get("thumbs", [])),
                             a.get("n_imgs"), b.get("n_imgs")))
        print("regression: %d/%d runs differ" % (bad, len(set(ref) | set(res))))
        return 1 if bad else 0
    return 0


def open_folder(path):
    # Never dispatch editable arbitrary targets to Windows shell handlers.
    target = os.path.abspath(os.fspath(path))
    if not os.path.isdir(target):
        raise ValueError('The completed output directory no longer exists.')
    validate_output_directory(target)
    if sys.platform.startswith('win'):
        os.startfile(target)
    elif sys.platform == 'darwin':
        subprocess.Popen(['open', target])
    else:
        subprocess.Popen(['xdg-open', target])


def _label_components(m):
    """Label 4-connected True regions of a boolean mask. Returns (labels, n)."""
    h, w = m.shape
    parent = []

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    runs = []
    prev = []
    for y in range(h):
        idx = np.flatnonzero(m[y])
        if idx.size == 0:
            prev = []
            continue
        brk = np.flatnonzero(np.diff(idx) > 1)
        starts = np.r_[idx[0], idx[brk + 1]]
        ends = np.r_[idx[brk], idx[-1]] + 1
        cur = []
        for s, e in zip(starts.tolist(), ends.tolist()):
            rid = len(parent)
            parent.append(rid)
            runs.append((y, s, e, rid))
            cur.append((s, e, rid))
        for ps, pe, prid in prev:
            for s, e, rid in cur:
                if s < pe and ps < e:
                    ra, rb = find(prid), find(rid)
                    if ra != rb:
                        parent[rb] = ra
        prev = cur
    lbl = np.zeros((h, w), np.int32)
    ids = {}
    for y, x0, x1, rid in runs:
        r = find(rid)
        if r not in ids:
            ids[r] = len(ids) + 1
        lbl[y, x0:x1] = ids[r]
    return lbl, len(ids)


def mask_editor(parent, st):
    """Modal mask review dialog. Returns (action, mask) with action in {"ok", "skip", "cancel"}."""
    import base64
    import io
    import tkinter as tk
    from tkinter import ttk, messagebox

    try:
        from PIL import ImageTk
    except ImportError:
        ImageTk = None

    small = st["small"]
    w0, h0 = small.size
    sw = max(320, parent.winfo_screenwidth() - 140)
    sh = max(240, parent.winfo_screenheight() - 260)
    dscale = min(sw / w0, sh / h0, 1.0)
    dw, dh = max(1, int(w0 * dscale)), max(1, int(h0 * dscale))

    base = np.asarray(small.resize((dw, dh), Image.BILINEAR), np.float32)
    orig = st["mask"].copy()
    mask = st["mask"].copy()
    red = np.array([255.0, 48.0, 48.0], np.float32)

    top = tk.Toplevel(parent)
    top.title("Review mask - %s" % os.path.basename(st["path"]))
    top.transient(parent)
    res = {"action": "cancel", "mask": None}

    tool = tk.StringVar(value="paint")
    brush = tk.IntVar(value=16)
    comps = []
    lbl = {"a": None}
    drag = {"i": None, "mode": None, "orig": None, "start": None,
            "rect": None, "ghost": None}

    photo = {"im": None}

    def make_photo(img):
        if ImageTk is not None:
            return ImageTk.PhotoImage(img)
        b = io.BytesIO()
        img.save(b, "PNG", compress_level=1)
        try:
            return tk.PhotoImage(data=base64.b64encode(b.getvalue()))
        except tk.TclError:
            b = io.BytesIO()
            img.save(b, "GIF")
            return tk.PhotoImage(data=base64.b64encode(b.getvalue()))

    def show(img):
        photo["im"] = make_photo(img)

    mid = ttk.Frame(top)
    mid.pack(fill="both", expand=True)
    canvas = tk.Canvas(mid, width=dw, height=dh, cursor="crosshair",
                       highlightthickness=0)
    canvas.pack(side="left", fill="both", expand=True, padx=(8, 4), pady=(8, 2))

    tw = 150
    side = tk.Canvas(mid, width=tw + 24, highlightthickness=0)
    sb = ttk.Scrollbar(mid, orient="vertical", command=side.yview)
    side.config(yscrollcommand=sb.set)
    sb.pack(side="right", fill="y", pady=(8, 2))
    side.pack(side="right", fill="y", pady=(8, 2))
    thumbs = []

    def set_cursor():
        canvas.config(cursor="fleur" if tool.get() == "move" else "crosshair")
        draw(compute=True)

    rect_id = {"id": None}

    def recompute_comps():
        comps.clear()
        lbl["a"] = None
        if not mask.any():
            return
        L, n = _label_components(mask)
        lbl["a"] = L
        for k in range(1, n + 1):
            ys, xs = np.nonzero(L == k)
            comps.append({"root": k,
                          "rect": [float(xs.min()) * dscale, float(ys.min()) * dscale,
                                   float(xs.max() + 1) * dscale,
                                   float(ys.max() + 1) * dscale]})

    def update_previews():
        side.delete("all")
        thumbs.clear()
        y = 6
        for i, c in enumerate(comps):
            xa = int(round(c["rect"][0] / dscale))
            ya = int(round(c["rect"][1] / dscale))
            xb = int(round(c["rect"][2] / dscale))
            yb = int(round(c["rect"][3] / dscale))
            pad = max(2, int(0.05 * max(xb - xa, yb - ya)))
            crop = small.crop((max(0, xa - pad), max(0, ya - pad),
                               min(w0, xb + pad), min(h0, yb + pad)))
            th = max(1, int(round(tw * crop.height / crop.width)))
            im = crop.resize((tw, th), Image.BILINEAR)
            pi = make_photo(im)
            thumbs.append(pi)
            side.create_image(12, y, image=pi, anchor="nw")
            side.create_text(tw + 12, y + th + 4, text=str(i + 1), anchor="n",
                             fill="#22d3ee", font="TkDefaultFont 10 bold")
            y += th + 26
        side.config(scrollregion=(0, 0, tw + 24, max(y, 1)))

    def draw(compute=False):
        md = np.asarray(Image.fromarray(mask.astype(np.uint8) * 255)
                        .resize((dw, dh), Image.BILINEAR)) > 100
        out = base.copy()
        out[md] = out[md] * 0.45 + red * 0.55
        show(Image.fromarray(out.astype(np.uint8)))
        canvas.delete("all")
        canvas.create_image(0, 0, image=photo["im"], anchor="nw")
        if compute:
            recompute_comps()
            update_previews()
        for i, c in enumerate(comps):
            r = c["rect"]
            t = "c%d" % i
            canvas.create_rectangle(*r, outline="#22d3ee", width=2,
                                    dash=(5, 4), tags=t)
            if r[1] >= 16:
                canvas.create_text(r[0] + 2, r[1] - 3, text=str(i + 1),
                                   anchor="sw", fill="#22d3ee",
                                   font="TkDefaultFont 10 bold", tags=t)
            else:
                canvas.create_text(r[0] + 2, r[1] + 3, text=str(i + 1),
                                   anchor="nw", fill="#22d3ee",
                                   font="TkDefaultFont 10 bold", tags=t)
            if tool.get() == "move":
                for _, hx, hy in rect_handles(r):
                    canvas.create_rectangle(hx - 4, hy - 4, hx + 4, hy + 4,
                                            fill="#22d3ee", outline="", tags=t)

    undo = []

    def push_undo():
        undo.append(mask.copy())
        if len(undo) > 8:
            undo.pop(0)

    cur = {"x": 0, "y": 0, "down": False}
    rstart = {"xy": None}

    def mxy(x, y):
        return (int(min(max(x / dscale, 0), w0 - 1)),
                int(min(max(y / dscale, 0), h0 - 1)))

    def rect_handles(r):
        x0, y0, x1, y1 = r
        return (("nw", x0, y0), ("n", (x0 + x1) / 2.0, y0), ("ne", x1, y0),
                ("w", x0, (y0 + y1) / 2.0), ("e", x1, (y0 + y1) / 2.0),
                ("sw", x0, y1), ("s", (x0 + x1) / 2.0, y1), ("se", x1, y1))

    def handle_at(r, x, y):
        for name, hx, hy in rect_handles(r):
            if abs(x - hx) <= 5 and abs(y - hy) <= 5:
                return name
        return None

    def hit_comp(x, y):
        best = None
        for i, c in enumerate(comps):
            r = c["rect"]
            h = handle_at(r, x, y)
            if h is not None:
                key = (0, (r[2] - r[0]) * (r[3] - r[1]))
            elif r[0] <= x <= r[2] and r[1] <= y <= r[3]:
                key = (1, (r[2] - r[0]) * (r[3] - r[1]))
            else:
                continue
            if best is None or key < best[0]:
                best = (key, i, h if h is not None else "move")
        if best is None:
            return None
        return best[1], best[2]

    def stamp(mx, my, val):
        r = max(1, int(round(brush.get() / dscale)))
        x0, x1 = max(0, mx - r), min(w0, mx + r + 1)
        y0, y1 = max(0, my - r), min(h0, my + r + 1)
        if x1 <= x0 or y1 <= y0:
            return
        yy, xx = np.ogrid[y0:y1, x0:x1]
        mask[y0:y1, x0:x1][(yy - my) ** 2 + (xx - mx) ** 2 <= r * r] = val

    def stroke(a, b, val):
        n = max(abs(b[0] - a[0]), abs(b[1] - a[1]))
        if n == 0:
            stamp(a[0], a[1], val)
            return
        for t in range(n + 1):
            stamp(int(round(a[0] + (b[0] - a[0]) * t / n)),
                  int(round(a[1] + (b[1] - a[1]) * t / n)), val)

    def painting():
        return tool.get() in ("paint", "erase")

    def on_press(ev):
        if tool.get() == "move":
            hit = hit_comp(ev.x, ev.y)
            if hit is None:
                return
            i, m = hit
            drag["i"] = i
            drag["mode"] = m
            drag["orig"] = list(comps[i]["rect"])
            drag["start"] = (ev.x, ev.y)
            canvas.itemconfigure("c%d" % i, state="hidden")
            return
        if painting():
            push_undo()
            cur["down"] = True
            cur["x"], cur["y"] = ev.x, ev.y
            stamp(*mxy(ev.x, ev.y), 1 if tool.get() == "paint" else 0)
            draw()
        else:
            rstart["xy"] = (ev.x, ev.y)

    def shape_rect(ev):
        ox0, oy0, ox1, oy1 = drag["orig"]
        m = drag["mode"]
        if m == "move":
            dx = min(max(ev.x - drag["start"][0], -ox0), dw - ox1)
            dy = min(max(ev.y - drag["start"][1], -oy0), dh - oy1)
            return [ox0 + dx, oy0 + dy, ox1 + dx, oy1 + dy]
        sep = max(4.0, 2 * dscale)
        r = [ox0, oy0, ox1, oy1]
        if "w" in m:
            r[0] = min(max(ev.x, 0), ox1 - sep)
        if "e" in m:
            r[2] = max(min(ev.x, dw), ox0 + sep)
        if "n" in m:
            r[1] = min(max(ev.y, 0), oy1 - sep)
        if "s" in m:
            r[3] = max(min(ev.y, dh), oy0 + sep)
        return r

    def update_ghost(r):
        if drag["ghost"] is None:
            items = [canvas.create_rectangle(*r, outline="#22d3ee", width=2,
                                             tags="ghost")]
            for _, hx, hy in rect_handles(r):
                items.append(canvas.create_rectangle(hx - 4, hy - 4, hx + 4, hy + 4,
                                                     fill="#22d3ee", outline="",
                                                     tags="ghost"))
            items.append(canvas.create_text(r[0] + 2, r[1], text=str(drag["i"] + 1),
                                            anchor="sw", fill="#22d3ee",
                                            font="TkDefaultFont 10 bold",
                                            tags="ghost"))
            drag["ghost"] = items
            return
        canvas.coords(drag["ghost"][0], *r)
        for i, (_, hx, hy) in enumerate(rect_handles(r), 1):
            canvas.coords(drag["ghost"][i], hx - 4, hy - 4, hx + 4, hy + 4)
        canvas.coords(drag["ghost"][-1], r[0] + 2, r[1])

    def on_drag(ev):
        if tool.get() == "move":
            if drag["start"] is None:
                return
            drag["rect"] = shape_rect(ev)
            update_ghost(drag["rect"])
            return
        if painting():
            if not cur["down"]:
                return
            stroke(mxy(cur["x"], cur["y"]), mxy(ev.x, ev.y),
                   1 if tool.get() == "paint" else 0)
            cur["x"], cur["y"] = ev.x, ev.y
            draw()
        elif rstart["xy"] is not None:
            x0, y0 = rstart["xy"]
            if rect_id["id"] is None:
                rect_id["id"] = canvas.create_rectangle(x0, y0, ev.x, ev.y,
                                                        outline="#22d3ee", width=2)
            else:
                canvas.coords(rect_id["id"], x0, y0, ev.x, ev.y)

    def on_release(ev):
        if tool.get() == "move":
            if drag["start"] is None:
                return
            i, orig = drag["i"], drag["orig"]
            drag["i"] = drag["mode"] = drag["orig"] = drag["start"] = None
            if drag["ghost"] is not None:
                canvas.delete("ghost")
                drag["ghost"] = None
            r = drag["rect"]
            drag["rect"] = None
            if r is None or r == orig:
                draw(compute=True)
                return
            xa, xb = sorted((int(round(r[0] / dscale)), int(round(r[2] / dscale))))
            ya, yb = sorted((int(round(r[1] / dscale)), int(round(r[3] / dscale))))
            xa, xb = max(0, min(xa, w0)), max(0, min(xb, w0))
            ya, yb = max(0, min(ya, h0)), max(0, min(yb, h0))
            if xb - xa < 2 or yb - ya < 2:
                draw(compute=True)
                return
            push_undo()
            mask[lbl["a"] == comps[i]["root"]] = 0
            mask[ya:yb, xa:xb] = 1
            draw(compute=True)
            return
        if painting():
            cur["down"] = False
            draw(compute=True)
            return
        if rstart["xy"] is None:
            return
        x0, y0 = rstart["xy"]
        rstart["xy"] = None
        if rect_id["id"] is not None:
            canvas.delete(rect_id["id"])
            rect_id["id"] = None
        ax, ay = mxy(x0, y0)
        bx, by = mxy(ev.x, ev.y)
        xa, xb = sorted((ax, bx))
        ya, yb = sorted((ay, by))
        if xb - xa < 2 or yb - ya < 2:
            return
        push_undo()
        mask[ya:yb + 1, xa:xb + 1] = 1 if tool.get() == "rectadd" else 0
        draw(compute=True)

    canvas.bind("<ButtonPress-1>", on_press)
    canvas.bind("<B1-Motion>", on_drag)
    canvas.bind("<ButtonRelease-1>", on_release)

    def undo_last():
        if undo:
            mask[:] = undo.pop()
            draw(compute=True)

    def reset():
        push_undo()
        mask[:] = orig
        draw(compute=True)

    bar = ttk.Frame(top, padding=(8, 2))
    bar.pack(fill="x")
    ttk.Radiobutton(bar, text="Paint", value="paint", variable=tool,
                    command=set_cursor).pack(side="left")
    ttk.Radiobutton(bar, text="Erase", value="erase", variable=tool,
                    command=set_cursor).pack(side="left", padx=(6, 0))
    ttk.Radiobutton(bar, text="Add rectangle", value="rectadd", variable=tool,
                    command=set_cursor).pack(side="left", padx=(12, 0))
    ttk.Radiobutton(bar, text="Remove rectangle", value="rectdel", variable=tool,
                    command=set_cursor).pack(side="left", padx=(6, 0))
    ttk.Radiobutton(bar, text="Shape mask", value="move", variable=tool,
                    command=set_cursor).pack(side="left", padx=(12, 0))
    ttk.Label(bar, text="Brush size:").pack(side="left", padx=(12, 2))
    ttk.Spinbox(bar, from_=2, to=120, textvariable=brush, width=5).pack(side="left")
    ttk.Button(bar, text="Undo", command=undo_last).pack(side="left", padx=(12, 0))
    ttk.Button(bar, text="Reset mask", command=reset).pack(side="left", padx=(6, 0))

    ttk.Label(top, text="Red = photo areas; one dashed numbered box per detected picture "
                        "(previews on the right). Paint or erase with the brush, add/remove "
                        "whole rectangles, or use Shape mask to drag each box and its "
                        "edge/corner handles so the red covers exactly that picture. "
                        "Click OK to split this scan with the mask shown.",
              wraplength=max(320, dw), justify="left", padding=(8, 0)).pack(fill="x")

    bot = ttk.Frame(top, padding=(8, 6))
    bot.pack(fill="x")

    def ok():
        if not mask.any():
            messagebox.showwarning(APP_NAME, "The mask is empty. Paint or add a rectangle first, "
                                                 "or use Skip to leave this scan unsplit.", parent=top)
            return
        res["action"] = "ok"
        res["mask"] = mask.copy()
        top.destroy()

    def skip():
        res["action"] = "skip"
        top.destroy()

    def cancel():
        res["action"] = "cancel"
        top.destroy()

    ttk.Button(bot, text="Cancel batch", command=cancel).pack(side="right")
    ttk.Button(bot, text="Skip this scan", command=skip).pack(side="right", padx=6)
    ttk.Button(bot, text="OK - split with this mask", command=ok).pack(side="right", padx=6)

    top.protocol("WM_DELETE_WINDOW", cancel)
    top.bind("<Return>", lambda e: ok())
    top.bind("<Escape>", lambda e: cancel())
    set_cursor()
    top.update_idletasks()
    top.geometry("+%d+%d" % (max(0, parent.winfo_rootx() + (parent.winfo_width() - top.winfo_width()) // 2),
                             max(0, parent.winfo_rooty() + 60)))

    def grab(n=0):
        if not top.winfo_exists():
            return
        try:
            top.grab_set()
        except tk.TclError:
            if n < 40:
                top.after(50, lambda: grab(n + 1))

    grab()
    try:
        top.wait_window()
    except tk.TclError:
        pass
    return res["action"], res["mask"]


def collect_inputs(inputs):
    files, seen = [], set()
    for value in inputs:
        if os.path.isdir(value):
            candidates = [os.path.join(value, name) for name in sorted(os.listdir(value))
                          if os.path.splitext(name)[1].lower() in EXTS and
                          os.path.isfile(os.path.join(value, name))]
        else:
            candidates = [value]  # Missing explicit paths must report an error.
        for path in candidates:
            key = os.path.normcase(os.path.abspath(path))
            if key not in seen:
                files.append(path); seen.add(key)
    return files


def run_cli(a):
    files = collect_inputs(a.inputs)
    if not files:
        print('No image files found.')
        return 1
    total, failures = 0, 0
    records = {}
    for path in files:
        outdir = a.out or os.path.join(os.path.dirname(os.path.abspath(path)), 'split')
        outdir = os.path.abspath(outdir)
        record = {'input': os.path.abspath(path), 'outputs': [], 'status': 'error'}
        records.setdefault(outdir, []).append(record)
        try:
            validate_output_directory(outdir, files)
            written = process_file(path, outdir, a.format, a.quality, a.tolerance, a.rotate)
            record['outputs'] = written
            record['status'] = 'ok' if written else 'no_photos'
            uncertain = _record_orientation(record, written)
            if uncertain:
                failures += 1
                print('%s -> REVIEW REQUIRED: orientation uncertain for %d photo(s); kept unchanged' %
                      (os.path.basename(path), uncertain))
            if not written:
                failures += 1
            total += len(written)
            print('%s -> %d photos -> %s%s' % (os.path.basename(path), len(written), outdir,
                  '' if written else ' (REVIEW REQUIRED: no photos detected)'))
        except Exception as exc:
            failures += 1
            record['outputs'] = getattr(exc, 'written', [])
            _record_orientation(record, record['outputs'])
            total += len(record['outputs'])
            record['error'] = str(exc)
            print('%s -> ERROR: %s' % (path, exc))
    for outdir, items in records.items():
        try:
            validate_output_directory(outdir, files)
            print('Manifest: ' + write_manifest(outdir, items))
        except Exception as exc:
            failures += 1
            print('Manifest ERROR: %s' % exc)
    print('Done: %d photos; %d failed/review-required operations.' % (total, failures))
    return 1 if failures else 0


def run_gui():
    try:
        import tkinter as tk
        from tkinter import ttk, filedialog, messagebox
    except ImportError:
        print("tkinter is not available.\n"
              "  Debian/Ubuntu: sudo apt install python3-tk\n"
              "  Or use the command line:  python photosplit.py <files-or-folder>")
        return 1
    from collections import namedtuple

    root = tk.Tk()
    root.title("%s v%s" % (APP_NAME, APP_VERSION))
    root.minsize(560, 480)
    files = []
    top = ttk.Frame(root, padding=8)
    top.pack(fill="x")
    lb = tk.Listbox(top, height=10, selectmode="extended", activestyle="none")
    sb = ttk.Scrollbar(top, orient="vertical", command=lb.yview)
    lb.configure(yscrollcommand=sb.set)
    lb.pack(side="left", fill="both", expand=True)
    sb.pack(side="left", fill="y")
    btns = ttk.Frame(root, padding=(8, 0))
    btns.pack(fill="x")
    b_add = ttk.Button(btns, text="Add images...")
    b_rem = ttk.Button(btns, text="Remove selected")
    b_clr = ttk.Button(btns, text="Clear")
    b_add.pack(side="left")
    b_rem.pack(side="left", padx=6)
    b_clr.pack(side="left")
    opts = ttk.Frame(root, padding=8)
    opts.pack(fill="x")
    ttk.Label(opts, text="Output folder:").grid(row=0, column=0, sticky="w")
    out_var = tk.StringVar()
    e_out = ttk.Entry(opts, textvariable=out_var)
    e_out.grid(row=0, column=1, sticky="ew", padx=6)
    b_out = ttk.Button(opts, text="Browse...")
    b_out.grid(row=0, column=2)
    opts.columnconfigure(1, weight=1)
    ttk.Label(opts, text="Format:").grid(row=1, column=0, sticky="w", pady=(6, 0))
    fmt = tk.StringVar(value="PNG (lossless)")
    cb = ttk.Combobox(opts, textvariable=fmt, state="readonly", width=22,
                      values=["PNG (lossless)", "JPEG (quality 95)", "JPEG (quality 88)"])
    cb.grid(row=1, column=1, sticky="w", padx=6, pady=(6, 0))
    rot = tk.BooleanVar(value=False)
    c_rot = ttk.Checkbutton(opts, text="Guess upright orientation (optional offline model)", variable=rot)
    c_rot.grid(row=2, column=0, columnspan=3, sticky="w", pady=(6, 0))
    ttk.Label(opts, text="Background tolerance:").grid(row=3, column=0, sticky="w", pady=(6, 0))
    # StringVar deliberately accepts unfinished/invalid edits; validate once at Start.
    tol = tk.StringVar(value="20")
    s_tol = ttk.Spinbox(opts, from_=0, to=441.7, increment=1, textvariable=tol, width=8)
    s_tol.grid(row=3, column=1, sticky="w", padx=6, pady=(6, 0))
    step = tk.BooleanVar(value=False)
    c_step = ttk.Checkbutton(opts, text="Pause per scan (review and correct each mask before splitting)",
                            variable=step)
    c_step.grid(row=4, column=0, columnspan=3, sticky="w", pady=(6, 0))
    sub = tk.BooleanVar(value=False)
    c_sub = ttk.Checkbutton(opts, text="One subfolder per scan", variable=sub)
    c_sub.grid(row=5, column=0, columnspan=3, sticky="w", pady=(6, 0))
    orig = tk.BooleanVar(value=False)
    c_orig = ttk.Checkbutton(opts, text="Also copy the original scan", variable=orig)
    c_orig.grid(row=6, column=0, columnspan=3, sticky="w", pady=(6, 0))
    act = ttk.Frame(root, padding=8)
    act.pack(fill="x")
    b_go = ttk.Button(act, text="Split photos")
    b_go.pack(side="left")
    b_pause = ttk.Button(act, text="Pause", state="disabled")
    b_pause.pack(side="left", padx=(6, 0))
    b_cancel = ttk.Button(act, text="Cancel batch", state="disabled")
    b_cancel.pack(side="left", padx=(6, 0))
    pb = ttk.Progressbar(act, length=180, maximum=1)
    pb.pack(side="left", padx=10)
    b_open = ttk.Button(act, text="Open output folder", state="disabled")
    b_open.pack(side="left")
    status_var = tk.StringVar(value="Add scanned images, choose an output folder, then Split.")
    ttk.Label(root, textvariable=status_var, padding=(8, 4), wraplength=650, justify="left").pack(fill="x")

    Batch = namedtuple("Batch", "paths outdir fmt quality tolerance rotate step sub original")
    q = queue.Queue()
    pause_flag = threading.Event()
    abort = threading.Event()
    review_lock = threading.Lock()
    pending_review = [None]
    worker_thread = [None]
    busy = [False]
    closing = [False]
    destroyed = [False]
    in_review = [False]
    review_windows_before = [None]
    completion = [None]
    completed_output = [None]
    gui_errors = []

    def refresh():
        lb.delete(0, "end")
        for f, n in files:
            lb.insert("end", f + ("   -> %d photos" % n if n is not None else ""))

    def set_busy(value):
        busy[0] = value
        state = "disabled" if value or closing[0] else "normal"
        for widget in (b_add, b_rem, b_clr, b_go, b_out, e_out, s_tol,
                       c_rot, c_step, c_sub, c_orig):
            widget.configure(state=state)
        cb.configure(state="disabled" if value or closing[0] else "readonly")
        b_pause.configure(state="normal" if value and not abort.is_set() else "disabled", text="Pause")
        b_cancel.configure(state="normal" if value and not abort.is_set() else "disabled")
        b_open.configure(state="normal" if completed_output[0] and not value and not closing[0] else "disabled")
        if not value:
            pause_flag.clear()

    def add():
        if busy[0] or closing[0]:
            return
        paths = filedialog.askopenfilenames(parent=root, title="Choose scans",
                    filetypes=[("Images", "*.jpg *.jpeg *.png *.tif *.tiff *.bmp *.webp"), ("All files", "*.*")])
        for path in paths:
            files.append([path, None])
        if files and not out_var.get():
            out_var.set(os.path.join(os.path.dirname(files[0][0]), "split"))
        refresh()

    def rem():
        if busy[0] or closing[0]:
            return
        for i in sorted(lb.curselection(), reverse=True):
            del files[i]
        refresh()

    def clr():
        if not busy[0] and not closing[0]:
            files.clear()
            refresh()

    def browse():
        if busy[0] or closing[0]:
            return
        directory = filedialog.askdirectory(parent=root)
        if directory:
            out_var.set(directory)

    def release_review():
        # Serialize registration and cancellation: no lost wakeup if Close races
        # with the worker just about to publish its review request.
        with review_lock:
            request = pending_review[0]
            if request is not None:
                request["result"] = ("cancel", None)
                request["event"].set()

    def dismiss_review_windows():
        before = review_windows_before[0]
        if before is not None:
            for child in root.winfo_children():
                if isinstance(child, tk.Toplevel) and child not in before:
                    try:
                        child.destroy()
                    except tk.TclError:
                        pass

    def cancel_batch():
        if not busy[0]:
            return
        abort.set()
        pause_flag.clear()
        release_review()
        dismiss_review_windows()
        b_pause.configure(state="disabled")
        b_cancel.configure(state="disabled")
        status_var.set("Cancelling safely; waiting for the current operation to finish...")

    def worker(batch):
        # No Tk objects or mutable GUI settings are read here.
        total = 0
        copied = 0
        errors = []
        records = [{"input": path, "outputs": [], "status": "not_processed"}
                   for path in batch.paths]
        cancelled = False
        try:
            for i, path in enumerate(batch.paths):
                if abort.is_set():
                    cancelled = True
                    break
                name = os.path.basename(path)
                record = records[i]
                record["status"] = "cancelled"
                count = 0
                try:
                    q.put(("status", "Analyzing %s..." % name))
                    st = analyze_scan(path, tol=batch.tolerance)
                    if abort.is_set():
                        cancelled = True
                        break
                    mask = st["mask"]
                    if batch.step or pause_flag.is_set():
                        request = {"st": st, "result": ("cancel", None), "event": threading.Event()}
                        with review_lock:
                            if abort.is_set():
                                cancelled = True
                                break
                            pending_review[0] = request
                        try:
                            q.put(("review", i, name, request))
                            request["event"].wait()
                            action, edited_mask = request["result"]
                        finally:
                            with review_lock:
                                if pending_review[0] is request:
                                    pending_review[0] = None
                            pause_flag.clear()
                        if abort.is_set() or action == "cancel":
                            cancelled = True
                            break
                        if action == "skip":
                            record["status"] = "skipped"
                            q.put(("status", "Skipped %s." % name))
                            continue
                        mask = edited_mask
                    if abort.is_set():
                        cancelled = True
                        break
                    destdir = batch.outdir
                    if batch.sub:
                        destdir = os.path.join(destdir, os.path.splitext(name)[0])
                    # Recheck before creation/writes, including per-scan folders.
                    validate_output_directory(destdir, batch.paths)
                    os.makedirs(destdir, exist_ok=True)
                    if abort.is_set():
                        cancelled = True
                        break
                    q.put(("status", "Splitting %s..." % name))
                    written = process_state(st, mask, destdir, batch.fmt, batch.quality, batch.rotate)
                    record["outputs"] = written
                    record["status"] = "ok" if written else "no_photos"
                    uncertain = _record_orientation(record, written)
                    if uncertain:
                        errors.append('%s: orientation uncertain for %d photo(s); kept unchanged; review required' %
                                      (name, uncertain))
                    if not written:
                        errors.append(name + ": no photos detected; review required")
                    count = len(written)
                    total += count
                    if batch.original and not abort.is_set():
                        copy_original_safe(path, destdir)
                        copied += 1
                except Exception as exc:
                    # process_state may fail after committing earlier crops.
                    # Preserve their count and completed-output destination.
                    # A later original-copy failure must not count them twice.
                    if not count:
                        count = len(getattr(exc, "written", []) or [])
                        total += count
                    record["status"] = "error"
                    record["error"] = str(exc)
                    if not record["outputs"]:
                        partial = getattr(exc, "written", []) or []
                        record["outputs"] = list(partial)
                        _record_orientation(record, partial)
                    errors.append("%s: %s" % (name, exc))
                finally:
                    q.put(("file", i, count))
        except Exception as exc:
            errors.append("Batch failed: %s" % exc)
        finally:
            cancelled = cancelled or abort.is_set()
            manifest = None
            try:
                manifest = write_manifest(batch.outdir, records)
            except Exception as exc:
                errors.append("Manifest: %s" % exc)
            prefix = "Cancelled" if cancelled else "Done"
            msg = "%s: %d photos saved to %s." % (prefix, total, batch.outdir)
            if manifest:
                msg += "\nManifest: " + manifest
            if copied:
                msg += " %d original scans copied." % copied
            if errors:
                msg += "\nErrors: " + "; ".join(errors)
            q.put(("done", total, (batch.outdir, batch.paths) if total or copied else None, msg))

    def go():
        if busy[0] or closing[0]:
            return
        if not files:
            messagebox.showinfo(APP_NAME, "Add some images first.", parent=root)
            return
        try:
            tolerance = float(tol.get())
            if not math.isfinite(tolerance) or not 0.0 <= tolerance <= 441.7:
                raise ValueError("Background tolerance must be a finite number from 0 to 441.7.")
            fmtmap = {"PNG (lossless)": ("png", 95), "JPEG (quality 95)": ("jpeg", 95),
                      "JPEG (quality 88)": ("jpeg", 88)}
            if fmt.get() not in fmtmap:
                raise ValueError("Choose one of the supported output formats.")
            output_format, quality = fmtmap[fmt.get()]
            paths = tuple(os.path.abspath(path) for path, _ in files)
            text = out_var.get().strip() or os.path.join(os.path.dirname(paths[0]), "split")
            if "://" in text or text.startswith(("\\\\", "//")):
                raise ValueError("Choose a local output directory, not a URL or UNC path.")
            outdir = os.path.abspath(text)
            # Do not depend on the validator returning a path; its contract is to reject unsafe paths.
            validate_output_directory(outdir, paths)
            batch = Batch(paths, outdir, output_format, quality, tolerance,
                          bool(rot.get()), bool(step.get()), bool(sub.get()), bool(orig.get()))
            os.makedirs(outdir, exist_ok=True)
        except Exception as exc:
            status_var.set("Cannot start: %s" % exc)
            return
        abort.clear()
        pause_flag.clear()
        completion[0] = None
        completed_output[0] = None
        gui_errors.clear()
        for entry in files:
            entry[1] = None
        refresh()
        set_busy(True)
        status_var.set("Working...")
        pb.configure(maximum=len(batch.paths), value=0)
        thread = threading.Thread(target=worker, args=(batch,), name="PhotoSplit worker", daemon=False)
        worker_thread[0] = thread
        try:
            thread.start()
        except Exception as exc:
            worker_thread[0] = None
            set_busy(False)
            status_var.set("Cannot start worker: %s" % exc)

    def toggle_pause():
        if not busy[0] or abort.is_set() or closing[0]:
            return
        if pause_flag.is_set():
            pause_flag.clear()
            b_pause.configure(text="Pause")
            status_var.set("Resumed - continuing automatically.")
        else:
            pause_flag.set()
            b_pause.configure(text="Resume")
            status_var.set("Pause armed: the next scan will open for review.")

    def record_gui_error(exc):
        text = "GUI error: %s" % exc
        gui_errors.append(text)
        cancel_batch()
        status_var.set(text + ("\nCancelling safely..." if busy[0] else ""))

    def callback_error(exc_type, exc_value, traceback):
        # Tk normally swallows callback exceptions inside the modal editor.
        # Convert them into a visible batch cancellation and release its waiter.
        record_gui_error(exc_value)

    def handle_review(item):
        _, i, name, request = item
        result = ("cancel", None)
        before = None
        try:
            if closing[0] or abort.is_set() or request["event"].is_set():
                return
            before = set(root.winfo_children())
            review_windows_before[0] = before
            in_review[0] = True
            b_pause.configure(text="Pause")
            status_var.set("Reviewing %s - correct the mask, then click OK to split." % name)
            pb.configure(value=i)
            result = mask_editor(root, request["st"])
            if (not isinstance(result, (tuple, list)) or len(result) != 2
                    or result[0] not in ("ok", "skip", "cancel")
                    or (result[0] == "ok" and result[1] is None)):
                raise ValueError("Mask editor returned an invalid result.")
        except Exception as exc:
            result = ("cancel", None)
            record_gui_error(exc)
        finally:
            # Set the event before any cleanup that itself could raise.
            with review_lock:
                request["result"] = ("cancel", None) if abort.is_set() or closing[0] else result
                request["event"].set()
            try:
                if before is not None:
                    dismiss_review_windows()
            finally:
                review_windows_before[0] = None
                in_review[0] = False

    def finish_if_stopped():
        thread = worker_thread[0]
        if thread is not None and thread.is_alive():
            return
        # The worker can enqueue its final message between get_nowait() and
        # is_alive(); consume that queued completion on the next tick first.
        if busy[0] and completion[0] is None and not q.empty():
            return
        if thread is not None:
            thread.join()
            worker_thread[0] = None
        if busy[0] and not in_review[0]:
            done = completion[0]
            if done is None:
                status_var.set("Worker stopped without a completion report.")
            else:
                _, total, output, msg = done
                completed_output[0] = output
                if gui_errors:
                    msg += "\n" + "\n".join(gui_errors)
                status_var.set(msg)
                root.title("%s v%s - %d photos" % (APP_NAME, APP_VERSION, total))
            set_busy(False)
        if closing[0] and not in_review[0]:
            destroyed[0] = True
            root.destroy()

    def poll():
        try:
            while True:
                try:
                    item = q.get_nowait()
                except queue.Empty:
                    break
                try:
                    if item[0] == "file":
                        _, i, count = item
                        files[i][1] = count
                        pb.configure(value=i + 1)
                        refresh()
                    elif item[0] == "status":
                        if not abort.is_set() and not closing[0]:
                            status_var.set(item[1])
                    elif item[0] == "review":
                        handle_review(item)
                    elif item[0] == "done":
                        completion[0] = item
                except Exception as exc:
                    record_gui_error(exc)
            finish_if_stopped()
        except Exception as exc:
            record_gui_error(exc)
        finally:
            # Never read editable settings here. Even a failed queue/UI handler
            # must not permanently stop polling or strand the non-daemon worker.
            if not destroyed[0]:
                try:
                    root.after(120, poll)
                except tk.TclError:
                    abort.set()
                    release_review()

    def on_close():
        if closing[0]:
            return
        if busy[0] and not messagebox.askyesno(APP_NAME, "A batch is running. Abort and quit?", parent=root):
            return
        closing[0] = True
        abort.set()
        release_review()
        cancel_batch()
        set_busy(busy[0])
        status_var.set("Closing safely; waiting for the worker to finish...")
        # poll() joins only a stopped worker, then destroys the root. If a
        # review is modal, dismissing it lets that poll callback unwind first.

    def open_completed():
        if busy[0] or closing[0] or completed_output[0] is None:
            return
        directory, input_paths = completed_output[0]
        try:
            validate_output_directory(directory, input_paths)
            if not os.path.isdir(directory):
                raise ValueError("The completed output directory no longer exists.")
            open_folder(directory)
        except Exception as exc:
            status_var.set("Cannot open completed output folder: %s" % exc)

    b_add.configure(command=add)
    b_rem.configure(command=rem)
    b_clr.configure(command=clr)
    b_out.configure(command=browse)
    b_go.configure(command=go)
    b_pause.configure(command=toggle_pause)
    b_cancel.configure(command=cancel_batch)
    b_open.configure(command=open_completed)
    root.report_callback_exception = callback_error
    root.protocol("WM_DELETE_WINDOW", on_close)
    poll()
    try:
        root.mainloop()
    finally:
        # Covers an unexpected mainloop exit too; never abandon a live writer.
        abort.set()
        release_review()
        thread = worker_thread[0]
        if thread is not None:
            thread.join()
        if not destroyed[0]:
            destroyed[0] = True
            try:
                root.destroy()
            except tk.TclError:
                pass
    return 0


def main():
    ap = argparse.ArgumentParser(prog="photosplit",
                                 description="Split scanned pages containing one or more photos into individual photos.")
    ap.add_argument("inputs", nargs="*", help="image files and/or folders (no args = open the GUI)")
    ap.add_argument("-o", "--out", help="output folder (default: <folder of each image>/split)")
    ap.add_argument("--format", choices=["png", "jpeg"], default="png")
    ap.add_argument("--quality", type=int, default=95, help="JPEG quality (default 95)")
    ap.add_argument("--tolerance", type=float, default=16.0,
                    help="background color tolerance, higher = more aggressive (default 16)")
    ap.add_argument("--rotate", action="store_true", help="guess upright quarter-turn orientation with the optional offline model; uncertain results need review")
    ap.add_argument("--regression", nargs="+", metavar="DIR", help=argparse.SUPPRESS)
    ap.add_argument("--sig", metavar="FILE", help=argparse.SUPPRESS)
    ap.add_argument("--compare", metavar="FILE", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.regression:
        sys.exit(run_regression(a.regression, a.sig, a.compare))
    if a.inputs:
        sys.exit(run_cli(a))
    sys.exit(run_gui())


if __name__ == "__main__":
    from multiprocessing import freeze_support
    freeze_support()
    main()
