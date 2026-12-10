"""The run script end to end on a synthetic configuration (tests/test_rs_strategies.config)."""

import copy
import csv
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))

import first_calculation as fc          # noqa: E402
from test_rs_strategies import config   # noqa: E402


def test_script_writes_numbers_only_and_agrees_with_the_solvers(tmp_path):
    cfg = config(tmp_path)
    second = copy.deepcopy(cfg['cases'][0])
    second['pid'] = 'p2'
    cfg['cases'].append(second)
    (tmp_path / 'cfg.json').write_text(json.dumps(cfg))
    out = tmp_path / 'out'
    info = fc.main(str(tmp_path / 'cfg.json'), str(out))
    assert info['patients'] == 2 and info['max_abs_diff_exact_vs_dp'] < 1e-9
    assert sorted(os.listdir(out)) == ['allocation_sweep.csv', 'capacity_sweep.pdf', 'capacity_sweep.png',
                                       'delta_ntcp.csv', 'plans_ntcp.csv', 'provenance.csv', 'run_info.json']
    rows = list(csv.DictReader(open(out / 'plans_ntcp.csv')))
    assert {r['scenario_group'] for r in rows} == {'rob', 'rob85'}
    # Only scalar NTCP values are written: no column holds a DVH.
    assert set(rows[0]) == {'pid', 'arm', 'plan', 'endpoint', 'scenario_group', 'n_fx', 'ntcp_nominal',
                            'ntcp_scenario_min', 'ntcp_scenario_max', 'n_scenarios'}
    sweep = list(csv.DictReader(open(out / 'allocation_sweep.csv')))
    p3 = {float(r['cap_frac']): int(r['n_pt']) for r in sweep if r['policy'] == 'P3'}
    assert p3[0.0] == 0 and p3[1.0] == 2 and p3[0.5] == 1
