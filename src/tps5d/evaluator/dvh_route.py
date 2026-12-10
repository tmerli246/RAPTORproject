"""NTCP from a cumulative DVH in course dose: the one-block DVH route.

**Valid for one block with one fraction count only.** If every voxel of a
course receives dose per fraction D / n, the equivalent dose at the model's
reference fractionation, EQD_ref(D), is a strictly increasing function of the
physical course dose D. The volume receiving at least EQD_ref(D) is then
exactly the volume receiving at least D, so the DVH in equivalent dose is the
physical DVH with its dose axis mapped sample by sample. This stops being true
as soon as a course has several blocks with different dose per fraction, or
needs deformation: a DVH has lost voxel identity, which is why the design
accumulates voxel-wise (evaluator design 4). This module is a bootstrap and
verification path for a first calculation with real dose, not a replacement
for `compose.py`.

The route is the cumulative-DVH analogue of the voxel route
(BED, convert once, gEUD, probit), and calls the same functions of `ntcp.py`:
`bed`, the reference-fractionation conversion through `registry.to_model_dose`,
`geud_from_cumulative_dvh` and `lkb_from_geud`.

Binning. A cumulative DVH sampled at doses D_0 < D_1 < ... gives the volume
fraction V_i - V_{i+1} between D_i and D_{i+1}. `geud_from_cumulative_dvh`
assigns each differential volume to the dose it is given, so this module
passes the **midpoint** of the two mapped doses. Assigning the volume to the
lower sample would bias gEUD low by up to one sample width (0.1 Gy of course
dose in the RayStation exports), a first-order error; the midpoint rule is
second order for a smooth DVH. For a step in the DVH the midpoint is off by
half a sample width at most.

Scenario NTCP. The scenarios of a RayStation robustness export are the
vertices of a setup and density box, not samples of a probability
distribution, so their mean has no probabilistic meaning. `scenario_range`
returns the nominal value, the minimum and the maximum, and no mean.
"""

from dataclasses import dataclass

import numpy as np

from . import ntcp
from .registry import to_model_dose

TRUNCATION_TOL_PCT = 1e-6


@dataclass(frozen=True)
class NtcpRange:
    """NTCP of the nominal dose and the extremes over the scenario doses.

    Descriptive only: no mean is carried, because the scenarios are not
    samples of a distribution."""
    nominal: float
    minimum: float
    maximum: float
    n_scenarios: int


def _check_model(model):
    if model.kind != 'lkb':
        raise ValueError(f"{model.name}: the DVH route supports only the 'lkb' form, got "
                         f"'{model.kind}'; relative seriality needs voxels")


def geud_from_course_dvh(dose_gy, volume_pct, n_fx, model):
    """gEUD (Gy, at the model's reference fractionation) from a cumulative DVH.

    dose_gy     sample doses (Gy of course dose), increasing, from 0
    volume_pct  volume receiving at least that dose (per cent), non-increasing,
                ending at zero (an untruncated DVH)
    n_fx        number of fractions of the course, one block
    model       registry Model of kind 'lkb'
    """
    _check_model(model)
    d = np.asarray(dose_gy, dtype = float)
    v = np.asarray(volume_pct, dtype = float)
    if d.shape != v.shape or d.ndim != 1 or d.size < 2:
        raise ValueError("dose and volume must be 1-D arrays of the same length (at least 2)")
    if np.any(np.diff(d) <= 0.0):
        raise ValueError("dose samples must be increasing")
    if v[-1] > TRUNCATION_TOL_PCT:
        raise ValueError(f"the DVH is still {v[-1]:g} per cent at the last sample: truncated")
    eq = to_model_dose(model, ntcp.bed(d, n_fx, model.alpha_beta))
    # Volume between sample i and i+1 sits at the midpoint of the mapped doses;
    # the last sample carries the (zero) remainder and is dropped by the gEUD
    # function because its volume fraction is zero.
    bins = np.append(0.5 * (eq[:-1] + eq[1:]), eq[-1])
    return ntcp.geud_from_cumulative_dvh(bins, v, model.params['n'])


def ntcp_from_course_dvh(dose_gy, volume_pct, n_fx, model):
    """LKB NTCP from a cumulative DVH in course dose; see the module docstring."""
    g = geud_from_course_dvh(dose_gy, volume_pct, n_fx, model)
    return float(ntcp.lkb_from_geud(g, model.params['td50'], model.params['m']))


def scenario_range(dose_gy, nominal_pct, scenarios_pct, n_fx, model):
    """NTCP of the nominal DVH and its minimum and maximum over the scenario DVHs.

    scenarios_pct  array (n_scenarios, n_dose)
    """
    sc = np.atleast_2d(np.asarray(scenarios_pct, dtype = float))
    vals = [ntcp_from_course_dvh(dose_gy, c, n_fx, model) for c in sc]
    return NtcpRange(nominal = ntcp_from_course_dvh(dose_gy, nominal_pct, n_fx, model),
                     minimum = min(vals), maximum = max(vals), n_scenarios = len(vals))
