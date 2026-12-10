"""First end-to-end calculation from RayStation DVH-band exports.

Run from the repository root, with the package importable:

    python scripts/first_calculation.py CONFIG.json OUTDIR

CONFIG.json is a case configuration (see tps5d.evaluator.rs_strategies). The
script reads the DVH-band exports it names, evaluates NTCP per plan and
endpoint, builds the Strategy records, runs the allocator across a sweep of
proton capacity, and writes numbers only to OUTDIR:

    plans_ntcp.csv         nominal NTCP and scenario min and max, per plan, endpoint, group
    delta_ntcp.csv         nominal NTCP of each arm against the reference arm
    allocation_sweep.csv   every policy at every capacity, with the shadow price
    provenance.csv         models, placeholders and fraction-count exceptions
    capacity_sweep.pdf/png the policy curves, labelled as placeholder and provisional
    run_info.json          configuration label and the allocator cross-checks

The output is a test of the pipeline, not a result: the NTCP models are
provisional transfers from other sites and the time parameters are placeholders.
Scenario NTCP is a range, never a mean. No DVH curve is written out.
"""

import csv
import json
import os
import subprocess
import sys

import numpy as np

from tps5d.allocator import figures
from tps5d.allocator.capacity import capacity_sweep, full_occupancy_min
from tps5d.allocator.report import dominance_counts, to_csv
from tps5d.allocator.solve import solve_dp, solve_exact
from tps5d.core.schema import Cohort, Facility
from tps5d.evaluator.rs_strategies import build_strategies, load_case_config

FRACTIONS = [i / 8 for i in range(0, 17)]     # 0 to 2 times the full proton occupancy, in eighths


def plan_rows(results):
    rows = []
    for (pid, arm), res in sorted(results.items()):
        for (endpoint, group), r in sorted(res.ranges.items()):
            rows.append({'pid': pid, 'arm': arm, 'plan': res.tag, 'endpoint': endpoint,
                         'scenario_group': group, 'n_fx': res.n_fx, 'ntcp_nominal': r.nominal,
                         'ntcp_scenario_min': r.minimum, 'ntcp_scenario_max': r.maximum,
                         'n_scenarios': r.n_scenarios})
    return rows


def delta_rows(cohort):
    rows = []
    base = cohort.baseline()
    for s in cohort.strategies:
        if s.baseline:
            continue
        b = base[s.pid]
        for k in sorted(s.ntcp):
            rows.append({'pid': s.pid, 'arm': s.arm, 'endpoint': k, 'ntcp_reference_XT-NA': b.ntcp[k],
                         'ntcp_arm': s.ntcp[k], 'delta_ntcp': b.ntcp[k] - s.ntcp[k]})
        rows.append({'pid': s.pid, 'arm': s.arm, 'endpoint': 'union', 'ntcp_reference_XT-NA': b.ntcp_tot,
                     'ntcp_arm': s.ntcp_tot, 'delta_ntcp': cohort.dntcp(s)})
    return rows


def plot_sweep(records, path, label):
    figures.use_style()
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize = (figures.COL1, 70 * figures.MM))
    for p in [p for p in figures.COLORS if p in {r['policy'] for r in records}]:
        pts = sorted((r['cap_frac'], r['mean_dntcp']) for r in records if r['policy'] == p)
        ax.plot([x for x, _ in pts], [100.0 * y for _, y in pts], color = figures.COLORS[p],
                ls = figures.LINESTYLES[p], lw = figures.LINEWIDTHS.get(p), drawstyle = 'steps-post',
                label = p)
    ax.set_xlabel('proton capacity (fraction of the occupancy of every patient on PT-NA)')
    ax.set_ylabel(r'cohort mean $\Delta$NTCP  (%)')
    ax.grid(axis = 'y')
    ax.legend(loc = 'best')
    ax.set_title(label, loc = 'left', fontsize = 5.5, color = '#B03A2E')
    fig.tight_layout()
    for ext in ('pdf', 'png'):
        fig.savefig(f"{path}.{ext}", metadata = {'CreationDate': None} if ext == 'pdf' else None)
    plt.close(fig)


def main(config_path, outdir):
    cfg = load_case_config(config_path)
    os.makedirs(outdir, exist_ok = True)
    strategies, results, table = build_strategies(cfg)
    cohort = Cohort(strategies)

    to_csv(plan_rows(results), os.path.join(outdir, 'plans_ntcp.csv'))
    to_csv(delta_rows(cohort), os.path.join(outdir, 'delta_ntcp.csv'))
    table.write_csv(os.path.join(outdir, 'provenance.csv'))

    records = capacity_sweep(cohort, FRACTIONS)
    to_csv(records, os.path.join(outdir, 'allocation_sweep.csv'))
    n_pat = len(cohort.pids)
    label = (f"PLACEHOLDER time parameters, PROVISIONAL NTCP models, {n_pat} patient"
             f"{'s' if n_pat != 1 else ''}: pipeline test, not a result")
    plot_sweep(records, os.path.join(outdir, 'capacity_sweep'), label)

    # Solver cross-checks at each capacity: the exact ILP against the dynamic
    # program, which are independent implementations of the same problem.
    full = full_occupancy_min(cohort)
    gaps = []
    for f in FRACTIONS:
        fac = Facility(f * full, 0.0, 1)
        gaps.append(abs(solve_exact(cohort, fac).mean_dntcp - solve_dp(cohort, fac).mean_dntcp))
    _, dom = dominance_counts(cohort)
    try:
        commit = subprocess.run(['git', 'rev-parse', '--short', 'HEAD'], capture_output = True, text = True,
                                cwd = os.path.dirname(os.path.abspath(__file__))).stdout.strip() or 'unknown'
    except OSError:
        commit = 'unknown'
    info = {'label': cfg.get('label'), 'git_commit': commit, 'patients': n_pat,
            'strategies': len(strategies), 'max_abs_diff_exact_vs_dp': float(max(gaps)),
            # the DP rounds machine time up to 0.1 min; at the capacities swept here every
            # occupancy is exact, so any gap above 1e-9 is a disagreement to look at
            'solvers_agree': bool(max(gaps) <= 1e-9),
            'lp_dominated_options': dom['n_lp'], 'pareto_dominated_options': dom['n_pareto'],
            'tau0_min_placeholder': cfg['tau0_min'], 'endpoints': cfg['endpoints']}
    with open(os.path.join(outdir, 'run_info.json'), 'w') as f:
        json.dump(info, f, indent = 2)
    return info


if __name__ == '__main__':
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    print(json.dumps(main(sys.argv[1], sys.argv[2]), indent = 2))
