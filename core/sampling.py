"""Partial-data ("preview") sampling.

Sampling is applied where data enters: layer inputs, and nodes that make data
without inputs (random points; see NodeRegistry.output_sampler). Downstream nodes
receive smaller data and need no special handling. The sampling settings are
part of every node's cache key, so preview and full results never mix.
"""

from __future__ import annotations

import hashlib
import math
import struct
from dataclasses import dataclass
from enum import Enum

Extent = tuple[float, float, float, float]  # xmin, ymin, xmax, ymax


class SamplingMode(str, Enum):
    NONE = "none"  # full data
    REGION = "region"  # all inputs clipped to the same extent (default)
    RANDOM = "random"  # deterministic random subset of features / points
    FIRST_N = "first_n"  # first N features
    LOW_RES = "low_res"  # raster overviews / point thinning


@dataclass(frozen=True)
class SamplingSettings:
    mode: SamplingMode = SamplingMode.REGION
    fraction: float = 0.1  # 0 < fraction <= 1
    seed: int = 42
    region: Extent | None = None  # explicit region; None = centred box
    region_crs: str | None = None  # authid of `region`, e.g. "EPSG:3857"
    first_n: int = 1000

    def __post_init__(self) -> None:
        if not 0.0 < self.fraction <= 1.0:
            raise ValueError(f"fraction must be in (0, 1], got {self.fraction}")
        if self.first_n < 1:
            raise ValueError("first_n must be >= 1")

    @classmethod
    def full(cls) -> SamplingSettings:
        return cls(mode=SamplingMode.NONE, fraction=1.0)

    @property
    def is_full(self) -> bool:
        return self.mode == SamplingMode.NONE or (
            self.mode in (SamplingMode.REGION, SamplingMode.RANDOM, SamplingMode.LOW_RES)
            and self.fraction >= 1.0
            and self.region is None
        )

    def cache_key(self) -> str:
        """Stable string that identifies the sampled data set."""
        if self.is_full:
            return "full"
        parts = [self.mode.value]
        if self.mode == SamplingMode.FIRST_N:
            parts.append(str(self.first_n))
        else:
            parts.append(f"{self.fraction:.6g}")
        if self.mode == SamplingMode.RANDOM:
            parts.append(str(self.seed))
        if self.mode == SamplingMode.REGION and self.region is not None:
            parts.append(",".join(f"{v:.9g}" for v in self.region))
            parts.append(self.region_crs or "")
        return ":".join(parts)

    def label(self) -> str:
        """Short tag shown on nodes and preview layer names."""
        if self.is_full:
            return ""
        if self.mode == SamplingMode.FIRST_N:
            return f"PREVIEW first {self.first_n}"
        return f"PREVIEW {self.fraction * 100:g}%"


def keep_feature(fid: int | str, fraction: float, seed: int) -> bool:
    """Deterministic per-feature decision for RANDOM sampling.

    The same feature id and seed always give the same answer, so repeated
    preview runs work on the same subset (and the cache stays valid).
    """
    if fraction >= 1.0:
        return True
    digest = hashlib.blake2b(f"{seed}:{fid}".encode(), digest_size=8).digest()
    value = struct.unpack(">Q", digest)[0] / 2**64
    return value < fraction


def centred_region(extent: Extent, fraction: float) -> Extent:
    """Box centred in `extent` that covers `fraction` of its area."""
    xmin, ymin, xmax, ymax = extent
    scale = math.sqrt(fraction)
    cx, cy = (xmin + xmax) / 2, (ymin + ymax) / 2
    hw, hh = (xmax - xmin) * scale / 2, (ymax - ymin) * scale / 2
    return (cx - hw, cy - hh, cx + hw, cy + hh)


def region_for_share(centres: list[tuple[float, float]], extent: Extent, fraction: float) -> Extent:
    """Box centred in `extent` that holds about `fraction` of the features.

    `centres` are the features' (bounding box) centres. A box covering `fraction`
    of the area holds far more features when the data is dense in the middle
    (a town in its district), so the box grows from the centre until it holds
    the wanted share. Without features it falls back to the area share.
    """
    if not centres or fraction >= 1.0:
        return centred_region(extent, fraction)
    xmin, ymin, xmax, ymax = extent
    cx, cy = (xmin + xmax) / 2, (ymin + ymax) / 2
    hw, hh = (xmax - xmin) / 2, (ymax - ymin) / 2

    def reach(x: float, y: float) -> float:  # 0 at the centre, 1 at the extent's edge
        dx = abs(x - cx) / hw if hw > 0 else 0.0
        dy = abs(y - cy) / hh if hh > 0 else 0.0
        return max(dx, dy)

    reaches = sorted(reach(x, y) for x, y in centres)
    keep = max(1, math.ceil(fraction * len(reaches)))
    r = reaches[keep - 1]
    # A hair larger, so features right on the edge (and single points) are inside.
    pad = 1e-9 * max(1.0, abs(cx), abs(cy), hw, hh)
    return (cx - r * hw - pad, cy - r * hh - pad, cx + r * hw + pad, cy + r * hh + pad)


def resolve_region(settings: SamplingSettings, data_extent: Extent) -> Extent:
    """Region to clip to: the explicit one, else a centred box."""
    if settings.region is not None:
        return settings.region
    return centred_region(data_extent, settings.fraction)


def estimate_full_runtime(
    preview_seconds: float,
    settings: SamplingSettings,
    full_count: int | None = None,
    sample_count: int | None = None,
) -> float | None:
    """Rough linear extrapolation of a full run from a preview run.

    Uses actual feature counts when known, else the sampling fraction.
    Returns None when no sensible estimate is possible.
    """
    if settings.is_full:
        return preview_seconds
    if full_count and sample_count:
        return preview_seconds * full_count / sample_count
    if settings.mode == SamplingMode.FIRST_N:
        return None
    return preview_seconds / settings.fraction
