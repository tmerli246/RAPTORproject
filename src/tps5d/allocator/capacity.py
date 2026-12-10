"""Allocation across a sweep of proton capacity.

For a cohort that is small or built from real plans, the question the capacity
axis answers is not a population statement but a solver-path check: at which
capacities does each patient move to a proton arm, and what does the shadow
price do. `report.sweep` sweeps the adaptation time at one capacity; this
sweeps the capacity at one cohort.

The axis is the fraction of the capacity that would put every patient on the
proton option that occupies the machine longest, so that 0 is the reference
arm for everyone and 1 admits every patient to it. The photon adaptation
budget is zero.
"""

from tps5d.core.schema import Facility
from tps5d.allocator.policies import POLICIES
from tps5d.allocator.report import summarise, dominance_counts, admissibility_counts
from tps5d.allocator.solve import solve_lp

def full_occupancy_min(cohort):
    """Proton machine minutes over the course if every patient takes their
    longest-occupancy assignable option."""
    return sum(max((s.occ_pt for s in opts), default = 0.0)
               for opts in cohort.by_patient().values())

def capacity_sweep(cohort, fractions, policies = None, days = 1):
    """Run every policy at each proton capacity.

    fractions  proton budget over the horizon as fractions of
               full_occupancy_min(cohort)
    policies   dict name -> callable (cohort, facility) -> Allocation;
               default policies.POLICIES
    days       treatment days in the horizon; the budget is spread over them

    Returns a list of dicts, one per (fraction, policy), with the flat fields
    of report.summarise plus 'cap_frac', 'cap_pt_min' (the budget), 'policy',
    the shadow price 'lambda_pt' of the linear relaxation at that capacity
    and the LP dominance count of the cohort.
    """
    policies = policies or POLICIES
    full = full_occupancy_min(cohort)
    _, dom = dominance_counts(cohort)
    adm = admissibility_counts(cohort)
    out = []
    for f in fractions:
        fac = Facility(f * full / days, 0.0, days)
        lp = solve_lp(cohort, fac)
        for name, fn in policies.items():
            rec = {'cap_frac': f, 'cap_pt_min': fac.budget_pt, 'policy': name,
                   'lambda_pt': lp.lam_pt}
            rec.update(summarise(cohort, fn(cohort, fac), fac))
            rec.update({'n_lp_dominated': dom['n_lp'], 'n_pareto_dominated': dom['n_pareto']})
            rec.update({k: adm[k] for k in ('n_inadmissible', 'n_dntcp_le0', 'n_no_free_option')})
            out.append(rec)
    return out
