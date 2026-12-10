"""Provisional abdominal records of the registry, against hand values.

A uniform dose gives gEUD equal to the dose for every volume parameter n, so
these checks test the conversion to the model's reference fractionation and the
probit, not the volume effect. Phi comes from math.erf.
"""

import math

import numpy as np
import pytest

from tps5d.evaluator.registry import REGISTRY, evaluate_dose

PROV = ['prov_stomach_bleed_pan', 'prov_duodenum_g2_murphy', 'prov_duodenum_g3_holyoake']


def phi(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))

def ntcp_uniform(name, dose, n_fx):
    return evaluate_dose(REGISTRY[name], np.full(64, dose), n_fx)


def test_every_provisional_record_says_so():
    for name in PROV:
        m = REGISTRY[name]
        assert m.name == name and name.startswith('prov_')
        assert m.site == 'adrenal'
        assert 'PROVISIONAL' in m.fitted_on
        assert 'doi:' in m.source

def test_rois_and_references():
    assert REGISTRY['prov_stomach_bleed_pan'].roi == 'Stomach'
    assert REGISTRY['prov_duodenum_g2_murphy'].roi == 'Duodenum'
    assert REGISTRY['prov_duodenum_g3_holyoake'].roi == 'Duodenum'
    assert REGISTRY['prov_stomach_bleed_pan'].d_ref == 2.0
    assert REGISTRY['prov_duodenum_g2_murphy'].n_ref == 1
    assert REGISTRY['prov_duodenum_g3_holyoake'].n_ref == 25

def test_stomach_pan_uniform_40_gy_in_5():
    """BED = 40 (1 + 8 / 2.5) = 168, EQD2 = 168 / 1.8 = 93.333 Gy,
    NTCP = Phi((93.333 - 180) / (0.49 180)) = 0.1629."""
    expect = phi((93.3333333333 - 180.0) / (0.49 * 180.0))
    assert ntcp_uniform('prov_stomach_bleed_pan', 40.0, 5) == pytest.approx(expect, abs = 1e-9)
    assert expect == pytest.approx(0.16290, abs = 5e-6)

def test_stomach_pan_uniform_50_gy_in_5():
    """BED = 50 (1 + 10 / 2.5) = 250, EQD2 = 250 / 1.8 = 138.889 Gy."""
    expect = phi((138.8888888889 - 180.0) / (0.49 * 180.0))
    assert ntcp_uniform('prov_stomach_bleed_pan', 50.0, 5) == pytest.approx(expect, abs = 1e-9)

def test_duodenum_murphy_uniform_40_gy_in_5():
    """BED 120, single-fraction equivalent 20 Gy (20 (1 + 20 / 4) = 120)."""
    expect = phi((20.0 - 24.6) / (0.23 * 24.6))
    assert ntcp_uniform('prov_duodenum_g2_murphy', 40.0, 5) == pytest.approx(expect, abs = 1e-9)
    assert expect == pytest.approx(0.20811, abs = 5e-6)

def test_duodenum_holyoake_uniform_40_gy_in_5():
    """BED 120, dose in 25 fractions 50 (sqrt(5.8) - 1) = 70.416 Gy."""
    d25 = 50.0 * (math.sqrt(5.8) - 1.0)
    expect = phi((d25 - 299.1) / (0.51 * 299.1))
    assert ntcp_uniform('prov_duodenum_g3_holyoake', 40.0, 5) == pytest.approx(expect, abs = 1e-9)
    assert expect == pytest.approx(0.06692, abs = 5e-6)

def test_murphy_at_its_own_fitting_schedule_is_a_single_fraction_dose():
    """The model's dose quantity is the physical dose of a single fraction:
    25 Gy in one fraction maps to 25 Gy, NTCP = Phi((25 - 24.6) / (0.23 24.6))."""
    expect = phi((25.0 - 24.6) / (0.23 * 24.6))
    assert ntcp_uniform('prov_duodenum_g2_murphy', 25.0, 1) == pytest.approx(expect, abs = 1e-9)

def test_holyoake_at_conventional_fractionation_is_the_physical_dose():
    """60 Gy in 25 fractions is its own equivalent dose in 25 fractions."""
    expect = phi((60.0 - 299.1) / (0.51 * 299.1))
    assert ntcp_uniform('prov_duodenum_g3_holyoake', 60.0, 25) == pytest.approx(expect, abs = 1e-9)
