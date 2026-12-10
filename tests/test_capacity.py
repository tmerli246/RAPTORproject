"""Capacity sweep on a hand-built two-patient cohort with two options each.

Each patient has the reference arm and one proton arm of 5 fractions at 30 min,
so 150 min per course. Patient a gains 0.10 and patient b 0.04 in union NTCP
(a: 0.30 -> 0.20, b: 0.10 -> 0.06, one endpoint each). The best allocation at
a budget of one course gives the proton arm to a, at two courses to both.
"""

import pytest

from tps5d.core.schema import Cohort, Strategy
from tps5d.allocator.capacity import capacity_sweep, full_occupancy_min

def cohort():
    s = []
    for pid, ref, pt in (('a', 0.30, 0.20), ('b', 0.10, 0.06)):
        s.append(Strategy(pid, 'XT-NA', 'xt', 5, 0.0, ntcp = {'e': ref}, baseline = True))
        s.append(Strategy(pid, 'PT-NA', 'pt', 5, 30.0, ntcp = {'e': pt}))
    return Cohort(s)

def by(recs, frac, policy):
    return next(r for r in recs if r['cap_frac'] == frac and r['policy'] == policy)

def test_full_occupancy():
    assert full_occupancy_min(cohort()) == pytest.approx(300.0)

def test_every_policy_follows_the_hand_allocation():
    recs = capacity_sweep(cohort(), [0.0, 0.25, 0.5, 1.0, 1.5])
    for pol in ('P0', 'P1', 'P2a', 'P2b', 'P3'):
        assert by(recs, 0.0, pol)['n_pt'] == 0
        assert by(recs, 0.0, pol)['mean_dntcp'] == pytest.approx(0.0)
        assert by(recs, 0.25, pol)['n_pt'] == 0          # 75 min cannot hold a 150 min course
        assert by(recs, 1.0, pol)['n_pt'] == 2
        assert by(recs, 1.0, pol)['mean_dntcp'] == pytest.approx((0.10 + 0.04) / 2)
    p3 = by(recs, 0.5, 'P3')                             # one course: a, the larger gain
    assert p3['n_pt'] == 1 and p3['mean_dntcp'] == pytest.approx(0.10 / 2)
    assert p3['used_pt_min'] == pytest.approx(150.0) and p3['cap_pt_min'] == pytest.approx(150.0)

def test_the_shadow_price_is_the_gain_per_minute_of_the_marginal_patient():
    """At a budget of one course the LP is full on a and takes b fractionally
    only once the budget exceeds a course: at exactly one course the marginal
    gain per minute is the larger of the two, 0.10 / 150 for a, or 0 below it.
    Between one and two courses it is b's, 0.04 / 150."""
    recs = capacity_sweep(cohort(), [0.75])
    assert by(recs, 0.75, 'P3')['lambda_pt'] == pytest.approx(0.04 / 150.0)

def test_no_policy_exceeds_p3():
    recs = capacity_sweep(cohort(), [0.0, 0.5, 0.75, 1.0])
    for f in (0.0, 0.5, 0.75, 1.0):
        top = by(recs, f, 'P3')['mean_dntcp']
        assert all(r['mean_dntcp'] <= top + 1e-12 for r in recs if r['cap_frac'] == f)
