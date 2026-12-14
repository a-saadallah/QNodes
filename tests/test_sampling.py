import pytest

from qnodes.core.sampling import (
    SamplingMode,
    SamplingSettings,
    centred_region,
    estimate_full_runtime,
    keep_feature,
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
