"""NTCP from a cumulative DVH in course dose.

Expected values are worked by hand or from closed forms, not by the formula of
the module. The schedule of the two-level case is 40 Gy in 5 fractions at
alpha/beta 4 Gy, BED(D) = D (1 + D / 20).
"""

import math

import numpy as np
import pytest

from tps5d.evaluator.dvh_route import (geud_from_course_dvh, ntcp_from_course_dvh,
                                       scenario_range, NtcpRange)
from tps5d.evaluator.registry import Model, REGISTRY, evaluate_dose


def phi(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))

def lkb(n = 0.12, m = 0.23, td50 = 24.6, ab = 4.0, **kw):
    return Model(name = 'x', site = 'test', kind = 'lkb', roi = 'Organ', alpha_beta = ab,
                 params = {'n': n, 'm': m, 'td50': td50}, **kw)

def step_curve(width, *levels, top = 60.0):
    """Cumulative DVH (per cent) of equal-volume voxels at `levels` (Gy), sampled every `width`."""
    d = np.round(np.arange(0.0, top + 1e-9, width), 10)
    lv = np.asarray(levels, dtype = float)
    return d, np.array([100.0 * np.mean(lv >= x) for x in d])


# Uniform dose

def test_uniform_dose_gives_its_own_equivalent_dose_for_any_n():
    """All volume at 40 Gy in 5 fractions: EQD2 80 Gy for every n, to within half a
    sample (0.05 Gy of course dose) times the slope of the mapping at 40 Gy,
    dEQD2/dD = (1 + 2 D / (n_fx ab)) / (1 + 2 / ab) = 5 / 1.5."""
    d, v = step_curve(0.1, 40.0, 40.0)
    for n in (0.05, 0.5, 1.0):
        g = geud_from_course_dvh(d, v, 5, lkb(n = n))
        assert g == pytest.approx(80.0, abs = 0.05 * 5.0 / 1.5 + 1e-3)   # + curvature of the mapping, 1e-3 Gy

def test_ntcp_of_a_uniform_dose_for_the_murphy_record():
    d, v = step_curve(0.01, 40.0, 40.0)
    got = ntcp_from_course_dvh(d, v, 5, REGISTRY['prov_duodenum_g2_murphy'])
    assert got == pytest.approx(phi((20.0 - 24.6) / (0.23 * 24.6)), abs = 2e-3)


# Two-level DVH: the volume effect and the bin mapping

def test_two_level_dvh_gEUD():
    """Half the volume at 20 Gy and half at 40 Gy, 5 fractions, alpha/beta 4, EQD2.
    EQD2 values 20 (1 + 20/20) / 1.5 = 26.667 and 40 (1 + 40/20) / 1.5 = 80;
    gEUD = (0.5 26.667^(1/n) + 0.5 80^(1/n))^n with n = 0.12.
    A step in the DVH puts each level half a sample off: the allowed error is
    slope x width / 2, slope 1.333 and 3.333 Gy per Gy at the two levels,
    so at most 0.17 Gy for width 0.1 Gy and 0.017 Gy for 0.01 Gy."""
    n = 0.12
    expect = (0.5 * 26.6666666667 ** (1 / n) + 0.5 * 80.0 ** (1 / n)) ** n
    assert expect == pytest.approx(73.615, abs = 5e-3)
    for width, tol in ((0.1, 0.17), (0.01, 0.017)):
        d, v = step_curve(width, 20.0, 40.0)
        g = geud_from_course_dvh(d, v, 5, lkb(n = n))
        assert abs(g - expect) <= tol, (width, g)

def test_two_level_is_sensitive_to_the_volume_parameter():
    """At n = 1 gEUD is the mean (53.33 Gy EQD2); at n = 0.12 it is near the maximum."""
    d, v = step_curve(0.01, 20.0, 40.0)
    mean = geud_from_course_dvh(d, v, 5, lkb(n = 1.0))
    assert mean == pytest.approx(0.5 * (26.6666667 + 80.0), abs = 0.02)
    assert geud_from_course_dvh(d, v, 5, lkb(n = 0.12)) > 70.0


# Midpoint assignment against a closed form

def _uniform_distribution_dvh(a, b, width):
    """Doses uniformly distributed on [a, b]: V(D) = 100 (b - D) / (b - a) inside, 100 below, 0 above."""
    d = np.round(np.arange(0.0, 60.0 + 1e-9, width), 10)
    return d, 100.0 * np.clip((b - d) / (b - a), 0.0, 1.0)

def test_mean_dose_of_a_uniform_distribution_by_the_midpoint_rule():
    """At n = 1 gEUD is the mean equivalent dose. For doses uniform on [a, b] the
    mean EQD2 is [ (a + b)/2 + (a^2 + a b + b^2) / (3 n_fx ab) ] / (1 + 2/ab):
    here a = 10, b = 30 Gy in 5 fractions at alpha/beta 4."""
    a, b, n_fx, ab = 10.0, 30.0, 5, 4.0
    expect = ((a + b) / 2 + (a * a + a * b + b * b) / (3 * n_fx * ab)) / (1 + 2 / ab)
    d, v = _uniform_distribution_dvh(a, b, 0.1)
    got = geud_from_course_dvh(d, v, n_fx, lkb(n = 1.0))
    assert got == pytest.approx(expect, abs = 1e-3)

def test_the_test_above_can_fail_for_lower_sample_assignment():
    """The same DVH with the volume of each bin put on its lower sample (what the
    midpoint rule replaces) is biased low by about half a sample times the
    slope of the mapping, well outside the tolerance of the test above."""
    from tps5d.evaluator import ntcp
    a, b, n_fx, ab = 10.0, 30.0, 5, 4.0
    expect = ((a + b) / 2 + (a * a + a * b + b * b) / (3 * n_fx * ab)) / (1 + 2 / ab)
    d, v = _uniform_distribution_dvh(a, b, 0.1)
    low = ntcp.geud_from_cumulative_dvh(ntcp.eqd2_from_bed(ntcp.bed(d, n_fx, ab), ab), v, 1.0)
    assert expect - low > 0.05


# Scenario range and refusals

def test_scenario_range_is_nominal_min_max_and_carries_no_mean():
    d, nom = step_curve(0.05, 30.0, 30.0)
    _, lo = step_curve(0.05, 26.0, 26.0)
    _, hi = step_curve(0.05, 34.0, 34.0)
    r = scenario_range(d, nom, np.vstack([lo, hi, nom]), 5, REGISTRY['prov_stomach_bleed_pan'])
    assert isinstance(r, NtcpRange) and r.n_scenarios == 3
    assert r.minimum < r.nominal < r.maximum
    assert not hasattr(r, 'mean')
    assert r.nominal == pytest.approx(
        evaluate_dose(REGISTRY['prov_stomach_bleed_pan'], np.full(8, 30.0), 5), abs = 5e-4)

def test_refuses_a_truncated_dvh():
    d, v = step_curve(0.1, 20.0, 70.0, top = 60.0)
    with pytest.raises(ValueError, match = "truncated"):
        ntcp_from_course_dvh(d, v, 5, lkb())

def test_refuses_a_model_that_is_not_lkb():
    m = Model(name = 'rs', site = 'test', kind = 'rseriality', roi = 'Organ', alpha_beta = 3.0,
              params = {'d50': 50.0, 'gamma': 1.0, 's': 1.0})
    d, v = step_curve(0.1, 20.0, 30.0)
    with pytest.raises(ValueError, match = "only the 'lkb' form"):
        ntcp_from_course_dvh(d, v, 5, m)

def test_refuses_shape_mismatch_and_unsorted_dose():
    with pytest.raises(ValueError):
        ntcp_from_course_dvh([0.0, 1.0, 2.0], [100.0, 0.0], 5, lkb())
    with pytest.raises(ValueError, match = "increasing"):
        ntcp_from_course_dvh([0.0, 2.0, 1.0], [100.0, 50.0, 0.0], 5, lkb())
