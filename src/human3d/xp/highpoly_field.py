"""Disk-backed HighPoly field evaluator adapted from the CPU grid experiment."""
from time import perf_counter

import numpy as np


def evaluate(n, field, query, batch, coarse, tolerance, margin, notify, *, isovalue=0.5):
    dirty = np.ones((n, n, n), dtype=bool)
    # Match the pinned octree's open boundary convention.
    dirty[-1, :, :] = dirty[:, -1, :] = dirty[:, :, -1] = False
    total_queries = 0
    stride = n // coarse
    while stride:
        started = perf_counter()
        before = total_queries
        view = dirty[::stride, ::stride, ::stride]
        for slab in range(0, len(view), 8):
            x, y, z = np.nonzero(view[slab:slab + 8])
            for start in range(0, len(x), batch):
                stop = start + batch
                indices = ((x[start:stop] + slab) * stride, y[start:stop] * stride, z[start:stop] * stride)
                coords = np.asarray(indices, dtype=np.float32) * (2 / n) - 1
                coords[1] *= -1
                field[indices] = query(coords)
                dirty[indices] = False
                total_queries += len(coords[0])
        del view
        skipped = 0
        if stride > 1:
            values = field[::stride, ::stride, ::stride]
            center = dirty[stride // 2:n-stride // 2:stride,
                           stride // 2:n-stride // 2:stride, stride // 2:n-stride // 2:stride]
            # Compute decisions from the level's samples before making any
            # overlapping writes, just as the pinned octree does. Retain all
            # cells whose corners straddle or lie near the requested isovalue.
            fill = np.full(center.shape, np.nan, np.float32)
            for x0 in range(0, len(center), 8):
                x1 = min(x0 + 8, len(center))
                corners = [values[x0+i:x1+i, j:len(values)-1+j, k:len(values)-1+k]
                           for i in (0, 1) for j in (0, 1) for k in (0, 1)]
                low, high = corners[0].copy(), corners[0].copy()
                for corner in corners[1:]:
                    np.minimum(low, corner, out=low)
                    np.maximum(high, corner, out=high)
                skip = center[x0:x1] & (high-low < tolerance) & ((high < isovalue - margin) | (low > isovalue + margin))
                np.copyto(fill[x0:x1], (low+high)*.5, where=skip)
            del values, center, corners, low, high, skip
            # Iterate in the pinned implementation's lexicographic write order.
            for x0 in range(len(fill)):
                y, z = np.nonzero(np.isfinite(fill[x0]))
                skipped += len(y)
                for j, k in zip(y, z):
                    i0, j0, k0 = x0 * stride, j * stride, k * stride
                    box = np.s_[i0:i0+stride+1, j0:j0+stride+1, k0:k0+stride+1]
                    field[box] = fill[x0, j, k]
                    dirty[box] = False
            del fill
        notify(f"Sampling stride {stride}: {total_queries-before:,} queries, {skipped:,} filled cells, {perf_counter()-started:.1f}s")
        stride //= 2
    return total_queries

