import pytest

from qnodes.core.sampling import (
    SamplingMode,
    SamplingSettings,
    centred_region,
    estimate_full_runtime,
    keep_feature,
    region_for_share,
)


def test_keep_feature_is_deterministic_and_close_to_fraction():
    picked = [i for i in range(20000) if keep_feature(i, 0.1, seed=7)]
    assert picked == [i for i in range(20000) if keep_feature(i, 0.1, seed=7)]
    assert 1800 < len(picked) < 2200
    other_seed = [i for i in range(20000) if keep_feature(i, 0.1, seed=8)]
    assert picked != other_seed


def test_centred_region_area():
    xmin, ymin, xmax, ymax = centred_region((0, 0, 100, 50), 0.25)
    assert (xmax - xmin) * (ymax - ymin) == pytest.approx(100 * 50 * 0.25)
    assert ((xmin + xmax) / 2, (ymin + ymax) / 2) == (50, 25)


def test_cache_keys_differ():
    a = SamplingSettings(mode=SamplingMode.RANDOM, fraction=0.1, seed=1)
    b = SamplingSettings(mode=SamplingMode.RANDOM, fraction=0.1, seed=2)
    c = SamplingSettings(mode=SamplingMode.REGION, fraction=0.1)
    assert len({a.cache_key(), b.cache_key(), c.cache_key()}) == 3
    assert SamplingSettings.full().cache_key() == "full"
    assert SamplingSettings(mode=SamplingMode.RANDOM, fraction=1.0).cache_key() == "full"


def test_invalid_fraction():
    with pytest.raises(ValueError):
        SamplingSettings(fraction=0)


def test_estimate():
    s = SamplingSettings(mode=SamplingMode.REGION, fraction=0.1)
    assert estimate_full_runtime(12, s) == pytest.approx(120)
    assert estimate_full_runtime(12, s, full_count=1000, sample_count=50) == pytest.approx(240)
    assert estimate_full_runtime(1, SamplingSettings(mode=SamplingMode.FIRST_N)) is None


def _inside(box, pts):
    return [p for p in pts if box[0] <= p[0] <= box[2] and box[1] <= p[1] <= box[3]]


def test_region_holds_the_share_of_features_when_data_is_dense_in_the_middle():
    import random

    rnd = random.Random(1)
    # 900 points packed near the middle, 100 spread over the whole extent
    pts = [(rnd.gauss(500, 20), rnd.gauss(500, 20)) for _ in range(900)]
    pts += [(rnd.uniform(0, 1000), rnd.uniform(0, 1000)) for _ in range(100)]
    extent = (0.0, 0.0, 1000.0, 1000.0)
    by_area = _inside(centred_region(extent, 0.1), pts)
    assert len(by_area) > 800  # the old box: 10 % of the area, most of the features
    box = region_for_share(pts, extent, 0.1)
    assert 100 <= len(_inside(box, pts)) <= 110


def test_region_for_share_edge_cases():
    extent = (0.0, 0.0, 10.0, 10.0)
    assert region_for_share([], extent, 0.5) == centred_region(extent, 0.5)
    one = region_for_share([(5.0, 5.0)], extent, 0.1)
    assert one[0] <= 5.0 <= one[2] and one[1] <= 5.0 <= one[3]
    line = [(float(x), 3.0) for x in range(11)]  # zero height
    box = region_for_share(line, (0.0, 3.0, 10.0, 3.0), 0.27)  # 3 of 11
    assert len(_inside(box, line)) == 3
