"""Strategy records from a case configuration, on synthetic exports.

Hand values. Uniform doses in 5 fractions. Stomach, Pan record (alpha/beta 2.5,
EQD2): 30 Gy has BED 30 (1 + 6 / 2.5) = 102 and EQD2 56.667 Gy; 20 Gy has BED
20 (1 + 4 / 2.5) = 52 and EQD2 28.889 Gy. Duodenum, Murphy record (alpha/beta 4,
single-fraction equivalent): 30 Gy has BED 75, D (1 + D / 4) = 75 gives
D = sqrt(304) - 2 = 15.4356 Gy; 20 Gy has BED 40, D = sqrt(164) - 2 = 10.8062 Gy.
"""

import copy
import json
import math

import numpy as np
import pytest

from tps5d.core.schema import Cohort
from tps5d.evaluator.rs_strategies import build_strategies, check_config

AXIS = np.round(np.arange(0.0, 40.0 + 1e-9, 0.01), 10)


def phi(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))

def uniform(d):
    """Cumulative DVH (per cent) of a ROI wholly at d Gy."""
    return [100.0 * float(d >= x) for x in AXIS]

def write_export(tmp_path, name, tag, *, stomach, duodenum, scen = (-2.0, 2.0), n_fx = 5,
                 case = 'Synth_1', stomach_name = 'Stomach', duo_name = 'Duodenum', nom_shift = 0.0):
    def roi(d):
        return {'nominal': uniform(d + nom_shift),
                'scenarios': [uniform(d + s) for s in scen]}
    doc = {'case_label': case, 'tag': tag, 'modality': 'x', 'n_fx': n_fx,
           'scenario_group': f"grp_{name}", 'n_scenarios': len(scen), 'dose_Gy': list(AXIS),
           'rois': {stomach_name: roi(stomach), duo_name: roi(duodenum)}}
    (tmp_path / f"{name}.json").write_text(json.dumps(doc), encoding = 'utf-8')
    return f"{name}.json"

def config(tmp_path, **over):
    (tmp_path / 'map.csv').write_text("canonical_name,dicom_name\nStomach,Stomach\nDuodenum,Duodenum\n")
    files = {
        'photon_0R': {'rob': write_export(tmp_path, 'x_rob', 'photon_0R', stomach = 30.0, duodenum = 30.0),
                      'rob85': write_export(tmp_path, 'x_rob85', 'photon_0R', stomach = 30.0, duodenum = 30.0,
                                            scen = (-1.0, 1.0))},
        'proton_T1': {'rob': write_export(tmp_path, 'p_rob', 'proton_T1', stomach = 20.0, duodenum = 20.0)},
    }
    cfg = {'label': 'synthetic', 'tau0_min': 34.2, 'dvh_dir': str(tmp_path),
           'endpoints': {'Stomach': 'prov_stomach_bleed_pan', 'Duodenum': 'prov_duodenum_g2_murphy'},
           'cases': [{'pid': 'p1', 'case_label': 'Synth_1', 'n_fx': 5, 'roi_mapping': 'map.csv',
                      'arms': {'XT-NA': 'photon_0R', 'PT-NA': 'proton_T1'}, 'files': files,
                      'nominal_group': 'rob'}]}
    cfg.update(over)
    return cfg


def test_strategy_records_for_a_two_arm_case(tmp_path):
    strategies, results, table = build_strategies(config(tmp_path))
    by = {s.sid: s for s in strategies}
    assert set(by) == {'XT-NA', 'PT-NA'}
    xt, pt = by['XT-NA'], by['PT-NA']
    assert (xt.baseline, xt.modality, xt.tau_pt, xt.scheme, xt.n_fx) == (True, 'xt', 0.0, 'std', 5)
    assert (pt.baseline, pt.modality, pt.tau_pt, pt.scheme, pt.adapted) == (False, 'pt', 34.2, 'std', False)
    assert (xt.arm, pt.arm) == ('XT-NA', 'PT-NA')
    assert [bp.role for bp in pt.block_plans] == ['planned'] and pt.block_plans[0].source_image == 'pCT'
    assert pt.occ_pt == pytest.approx(5 * 34.2)
    Cohort(strategies)        # exactly one baseline per patient

def test_ntcp_values_against_hand_calculation(tmp_path):
    """Sampling 0.01 Gy: the half-sample bias moves NTCP by far less than 5e-4."""
    strategies, _, _ = build_strategies(config(tmp_path))
    by = {s.sid: s for s in strategies}
    pan, mur = 'prov_stomach_bleed_pan', 'prov_duodenum_g2_murphy'
    assert by['XT-NA'].ntcp[pan] == pytest.approx(phi((56.6666667 - 180.0) / (0.49 * 180.0)), abs = 5e-4)
    assert by['PT-NA'].ntcp[pan] == pytest.approx(phi((28.8888889 - 180.0) / (0.49 * 180.0)), abs = 5e-4)
    assert by['XT-NA'].ntcp[mur] == pytest.approx(phi((math.sqrt(304) - 2 - 24.6) / (0.23 * 24.6)), abs = 5e-4)
    assert by['PT-NA'].ntcp[mur] == pytest.approx(phi((math.sqrt(164) - 2 - 24.6) / (0.23 * 24.6)), abs = 5e-4)
    assert all(by['PT-NA'].ntcp[k] < by['XT-NA'].ntcp[k] for k in (pan, mur))

def test_scenario_ranges_are_descriptive_and_per_group(tmp_path):
    _, results, _ = build_strategies(config(tmp_path))
    r = results[('p1', 'XT-NA')].ranges
    pan = 'prov_stomach_bleed_pan'
    wide, narrow = r[(pan, 'rob')], r[(pan, 'rob85')]
    assert wide.minimum < narrow.minimum < wide.nominal < narrow.maximum < wide.maximum
    assert wide.nominal == pytest.approx(narrow.nominal, abs = 1e-12)
    assert wide.n_scenarios == 2

def test_nominal_ntcp_does_not_depend_on_the_scenarios(tmp_path):
    cfg = config(tmp_path)
    a, _, _ = build_strategies(cfg)
    cfg['cases'][0]['files']['photon_0R']['rob'] = write_export(
        tmp_path, 'x_rob', 'photon_0R', stomach = 30.0, duodenum = 30.0, scen = (-9.0, 9.0))
    cfg['cases'][0]['files']['photon_0R'].pop('rob85')
    b, _, _ = build_strategies(cfg)
    assert a[0].ntcp == b[0].ntcp

def test_fraction_count_from_the_configuration_not_the_file(tmp_path):
    cfg = config(tmp_path)
    cfg['cases'][0]['files']['photon_0R'] = {
        'rob': write_export(tmp_path, 'x_rob', 'photon_0R', stomach = 30.0, duodenum = 30.0, n_fx = 10)}
    with pytest.raises(ValueError, match = "n_fx = 10 but the case configuration says 5"):
        build_strategies(cfg)
    cfg['cases'][0]['accepted_n_fx_exceptions'] = ['photon_0R']
    strategies, _, table = build_strategies(cfg)
    assert {s.sid: s for s in strategies}['XT-NA'].n_fx == 5
    rec = table.get('n_fx:p1/photon_0R')
    assert rec.kind == 'assumed' and 'SL-Q14' in rec.source

def test_provenance_lists_models_and_placeholders(tmp_path):
    _, _, table = build_strategies(config(tmp_path))
    assert [r.key for r in table.query(kind = 'published')] == [
        'model:prov_duodenum_g2_murphy', 'model:prov_stomach_bleed_pan']
    assert [r.key for r in table.query(kind = 'assumed')] == ['mapping:p1', 'tau_pt:p1/PT-NA']

def test_swapped_file_is_caught_by_case_label_and_tag(tmp_path):
    cfg = config(tmp_path)
    cfg['cases'][0]['case_label'] = 'Other'
    with pytest.raises(ValueError, match = "holds 'Synth_1'/'photon_0R', the configuration expects 'Other'"):
        build_strategies(cfg)

def test_groups_with_different_nominal_curves_are_refused(tmp_path):
    cfg = config(tmp_path)
    cfg['cases'][0]['files']['photon_0R']['rob85'] = write_export(
        tmp_path, 'x_rob85', 'photon_0R', stomach = 30.0, duodenum = 30.0, nom_shift = 1.0)
    with pytest.raises(ValueError, match = "nominal DVH of 'Stomach' differs"):
        build_strategies(cfg)

def test_an_export_whose_roi_name_is_not_in_the_mapping_raises(tmp_path):
    cfg = config(tmp_path)
    cfg['cases'][0]['files']['proton_T1'] = {'rob': write_export(
        tmp_path, 'p_rob', 'proton_T1', stomach = 20.0, duodenum = 20.0, duo_name = 'Duodénum')}
    with pytest.raises(KeyError, match = "no contour there matches"):
        build_strategies(cfg)

def test_configuration_checks():
    base = {'tau0_min': 1.0, 'endpoints': {'Stomach': 'prov_stomach_bleed_pan'},
            'cases': [{'pid': 'a', 'case_label': 'x', 'n_fx': 5, 'roi_mapping': 'm.csv',
                       'arms': {'XT-NA': 't'}, 'files': {'t': {'rob': 'f'}}}]}
    check_config(base)
    c = copy.deepcopy(base); c['cases'][0]['arms'] = {'PT-NA': 't'}
    with pytest.raises(ValueError, match = "XT-NA is required"):
        check_config(c)
    c = copy.deepcopy(base); c['endpoints'] = {'Duodenum': 'prov_stomach_bleed_pan'}
    with pytest.raises(ValueError, match = "reads 'Stomach'"):
        check_config(c)
    c = copy.deepcopy(base); c['endpoints'] = {'Stomach': 'no_such_model'}
    with pytest.raises(ValueError, match = "not in the registry"):
        check_config(c)
    c = copy.deepcopy(base); c['cases'][0]['arms'] = {'XT-NA': 't', 'PT-NA': 'u'}
    with pytest.raises(ValueError, match = "uses plan 'u'"):
        check_config(c)
    c = copy.deepcopy(base); c['cases'].append(dict(c['cases'][0]))
    with pytest.raises(ValueError, match = "unique 'pid'"):
        check_config(c)


def test_adapted_arms_are_refused_not_built_free(tmp_path):
    cfg = config(tmp_path)
    cfg['cases'][0]['arms']['XT-A'] = 'proton_T1'
    with pytest.raises(ValueError, match = "not built by this route"):
        build_strategies(cfg)

def test_provenance_lists_the_export_files_and_the_mapping(tmp_path):
    _, _, table = build_strategies(config(tmp_path))
    keys = [r.key for r in table]
    assert 'dvh:p1/photon_0R/rob85' in keys and 'mapping:p1' in keys
    assert 'RayStation cumulative DVH' in table.get('dvh:p1/proton_T1/rob').source
    assert table.get('dvh:p1/proton_T1/rob').kind == 'measured'

def test_dose_axis_mismatch_is_reported_before_roi_resolution(tmp_path):
    import json as _json
    cfg = config(tmp_path)
    f = tmp_path / cfg['cases'][0]['files']['photon_0R']['rob85']
    doc = _json.loads(f.read_text())
    doc['dose_Gy'] = [x * 1.001 for x in doc['dose_Gy']]
    doc['rois'] = {}
    f.write_text(_json.dumps(doc))
    with pytest.raises(ValueError, match = "dose axis differs"):
        build_strategies(cfg)
