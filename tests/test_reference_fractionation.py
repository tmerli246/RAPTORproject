"""Reference fractionation of a model: d_ref and n_ref.

Expected values are worked by hand from the linear-quadratic relation
BED = D (1 + D / (n ab)), with the Phi values from math.erf and not from the
code under test. The worked schedule is 40 Gy in 5 fractions at alpha/beta
4 Gy: BED = 40 (1 + 8 / 4) = 120 Gy.
"""

import math

import numpy as np
import pytest

from opentps.core.data.images import DoseImage

from tps5d.evaluator.ntcp import bed, eqd2_from_bed, eqd_from_bed
from tps5d.evaluator.compose import compute_bed, bed_to_eqd, bed_to_eqd2
from tps5d.evaluator.registry import Model, evaluate_dose, to_model_dose


def phi(x):
    """Standard normal CDF through erf, independent of scipy."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


# eqd_from_bed against hand values

def test_worked_schedule_at_the_three_references():
    """BED 120 Gy at alpha/beta 4 Gy: EQD2 = 120 / 2 = 80; in 25 fractions
    D (1 + D / 100) = 120 gives D = 50 (sqrt(5.8) - 1) = 70.416; in one
    fraction D (1 + D / 4) = 120 gives D = 20, since 20 (1 + 5) = 120."""
    assert eqd_from_bed(120.0, 4.0) == pytest.approx(80.0, abs = 1e-12)
    assert eqd_from_bed(120.0, 4.0, d_ref = 2.0) == pytest.approx(80.0, abs = 1e-12)
    assert eqd_from_bed(120.0, 4.0, n_ref = 25) == pytest.approx(70.416, abs = 5e-4)
    assert eqd_from_bed(120.0, 4.0, n_ref = 1) == pytest.approx(20.0, abs = 1e-12)

def test_default_is_eqd2():
    b = np.linspace(0.0, 300.0, 31)
    assert np.allclose(eqd_from_bed(b, 2.5), eqd2_from_bed(b, 2.5), rtol = 1e-14)

def test_other_dose_per_fraction():
    """d_ref = 5 Gy at alpha/beta 4: 120 / (1 + 5 / 4) = 53.333 Gy."""
    assert eqd_from_bed(120.0, 4.0, d_ref = 5.0) == pytest.approx(53.3333333, abs = 1e-6)

def test_the_two_references_coincide_only_at_one_dose():
    """25 Gy in one fraction at alpha/beta 4 has BED 25 (1 + 25 / 4) = 181.25.
    Its equivalent is 25 Gy both at d_ref = 25 and at n_ref = 1. At BED 120
    the same two references give 16.55 and 20.0 Gy."""
    assert eqd_from_bed(181.25, 4.0, d_ref = 25.0) == pytest.approx(25.0, abs = 1e-12)
    assert eqd_from_bed(181.25, 4.0, n_ref = 1) == pytest.approx(25.0, abs = 1e-12)
    assert eqd_from_bed(120.0, 4.0, d_ref = 25.0) == pytest.approx(120.0 / 7.25, abs = 1e-12)
    assert eqd_from_bed(120.0, 4.0, n_ref = 1) == pytest.approx(20.0, abs = 1e-12)

@pytest.mark.parametrize('n_ref', [1, 3, 5, 25, 35])
@pytest.mark.parametrize('ab', [2.5, 4.0, 10.0])
def test_n_ref_inverts_the_bed_of_a_course_in_n_ref_fractions(n_ref, ab):
    """A course of D Gy in n_ref fractions is its own equivalent dose."""
    dose = np.linspace(0.0, 80.0, 17)
    out = eqd_from_bed(bed(dose, n_ref, ab), ab, n_ref = n_ref)
    assert np.allclose(out, dose, rtol = 1e-12, atol = 1e-12)

def test_n_ref_is_precise_at_small_bed():
    """For BED << n_ref alpha/beta, D = BED (1 - BED / k + ...) with k = 4 here.
    The difference of square roots form would lose about eight digits."""
    b = 1e-9
    expect = b * (1.0 - b / 4.0)
    assert eqd_from_bed(b, 4.0, n_ref = 1) == pytest.approx(expect, rel = 1e-12)

def test_n_ref_is_increasing_in_bed():
    b = np.linspace(0.0, 500.0, 2001)
    d = eqd_from_bed(b, 3.0, n_ref = 5)
    assert np.all(np.diff(d) > 0.0)

def test_both_references_raise():
    with pytest.raises(ValueError, match = "not both"):
        eqd_from_bed(120.0, 4.0, d_ref = 2.0, n_ref = 5)

@pytest.mark.parametrize('kw', [{'d_ref': 0.0}, {'d_ref': -2.0}, {'n_ref': 0}, {'n_ref': -1}])
def test_non_positive_reference_raises(kw):
    with pytest.raises(ValueError, match = "must be positive"):
        eqd_from_bed(120.0, 4.0, **kw)

def test_non_positive_alpha_beta_raises():
    with pytest.raises(ValueError, match = "alpha/beta"):
        eqd_from_bed(120.0, 0.0, n_ref = 5)


# Model record

def _lkb(**kw):
    return Model(name = 'x', site = 'test', kind = 'lkb', roi = 'Organ',
                 alpha_beta = 4.0, params = {'n': 0.12, 'm': 0.23, 'td50': 24.6}, **kw)

def test_model_rejects_both_references():
    with pytest.raises(ValueError, match = "not both"):
        _lkb(d_ref = 2.0, n_ref = 1)

def test_model_rejects_non_positive_reference():
    with pytest.raises(ValueError, match = "n_ref must be positive"):
        _lkb(n_ref = 0)

def test_metric_based_form_has_no_reference_fractionation():
    with pytest.raises(ValueError, match = "no reference fractionation"):
        Model(name = 'y', site = 'test', kind = 'logistic', roi = 'Organ',
              params = {'b0': -3.0, 'terms': {'mld': 0.1}}, n_ref = 1)

def test_to_model_dose_follows_the_record():
    assert to_model_dose(_lkb(), 120.0) == pytest.approx(80.0)
    assert to_model_dose(_lkb(d_ref = 2.0), 120.0) == pytest.approx(80.0)
    assert to_model_dose(_lkb(n_ref = 1), 120.0) == pytest.approx(20.0)

def test_evaluate_dose_at_n_ref_one():
    """Uniform 40 Gy in 5 fractions: dose quantity 20 Gy, so gEUD = 20 Gy for
    any n and NTCP = Phi((20 - 24.6) / (0.23 24.6))."""
    got = evaluate_dose(_lkb(n_ref = 1), np.full(100, 40.0), 5)
    assert got == pytest.approx(phi((20.0 - 24.6) / (0.23 * 24.6)), abs = 1e-9)
    assert got == pytest.approx(0.2081, abs = 5e-5)

def test_evaluate_dose_default_is_unchanged_eqd2():
    """Same record without a reference: EQD2 = 80 Gy, far above TD50 here."""
    got = evaluate_dose(_lkb(), np.full(100, 40.0), 5)
    assert got == pytest.approx(phi((80.0 - 24.6) / (0.23 * 24.6)), abs = 1e-9)

def test_reference_changes_the_result():
    """Guard against a record whose reference is silently ignored."""
    a = evaluate_dose(_lkb(), np.full(100, 40.0), 5)
    b = evaluate_dose(_lkb(n_ref = 1), np.full(100, 40.0), 5)
    assert a > 0.99 and b < 0.25


# Compose layer

def _field(value):
    return DoseImage(imageArray = np.full((4, 4, 4), value, dtype = np.float32),
                     origin = (0.0, 0.0, 0.0), spacing = (2.0, 2.0, 2.0))

def test_bed_to_eqd_on_a_dose_image():
    """8 Gy per fraction, 5 fractions: BED 120 Gy at alpha/beta 4."""
    b = compute_bed(_field(8.0), n_b = 5, alpha_beta = 4.0)
    assert np.allclose(bed_to_eqd(b, 4.0, n_ref = 25).imageArray, 70.416, atol = 1e-3)
    assert np.allclose(bed_to_eqd(b, 4.0, n_ref = 1).imageArray, 20.0, atol = 1e-4)
    assert np.allclose(bed_to_eqd(b, 4.0).imageArray, bed_to_eqd2(b, 4.0).imageArray)

def test_bed_to_eqd_does_not_mutate_input():
    b = compute_bed(_field(8.0), n_b = 5, alpha_beta = 4.0)
    before = b.imageArray.copy()
    bed_to_eqd(b, 4.0, n_ref = 1)
    assert np.array_equal(b.imageArray, before)
