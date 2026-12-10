"""Route B on synthetic DICOM: manifest to Strategy records, uniform dose.

Uniform dose makes every ROI voxel carry the same dose whatever the mask, so
the expected NTCP is the hand value of the model at that dose, with no
rasterisation effect. Stomach, Pan record: 30 Gy in 5 fractions has EQD2
56.667 Gy; Duodenum, Murphy record: single-fraction equivalent 15.4356 Gy
(D (1 + D/4) = 75). At 20 Gy: Pan EQD2 28.889 Gy; Murphy 10.8062 Gy.
The dose files are tagged PLAN, as RayStation is expected to write them, so the
division by n_fx is exercised.
"""

import math
import os

import numpy as np
import pytest

from tps5d.evaluator.dvh_route import ntcp_from_course_dvh
from tps5d.evaluator.pipeline import evaluate_patient, load_mapping
from tps5d.evaluator.registry import REGISTRY
from dicom_builders import write_dose, write_proton_plan, write_struct

GRID, SPACING, ORIGIN = (10, 10, 8), (2.0, 2.0, 2.0), (0.0, 0.0, 0.0)
PAN, MUR = REGISTRY['prov_stomach_bleed_pan'], REGISTRY['prov_duodenum_g2_murphy']


def phi(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def make_case(tmp_path, doses, *, n_fx = 5, extra_rows = (), struct_rois = None, summation = 'PLAN'):
    """Write one struct, then a plan and a dose per arm; return the manifest path.
    doses: {arm: course dose (Gy)}."""
    rois = struct_rois or {'Stomach': (9.0, 9.0, [4.0, 6.0, 8.0, 10.0], 4.0),
                           'Duodénum': (9.0, 9.0, [5.0, 7.0, 9.0], 3.0)}
    _, struct_uid, frame_uid = write_struct(rois, str(tmp_path), 'struct.dcm')
    lines = ["plan_uid,path,block_index,arm,role,source_image_uid,n_fx,dose_per_fx_gy"]
    for arm, d in doses.items():
        plan_path, plan_uid = write_proton_plan(str(tmp_path), f'plan_{arm}.dcm',
                                                referenced_struct_sop_uid = struct_uid,
                                                frame_of_reference_uid = frame_uid)
        dose_path = write_dose(d, GRID, SPACING, ORIGIN, str(tmp_path), f'dose_{arm}.dcm',
                               plan_sop_uid = plan_uid, summation_type = summation)
        lines.append(f"{plan_uid},{os.path.basename(dose_path)},0,{arm},planned,pCT,{n_fx},{d / n_fx}")
    lines += list(extra_rows)
    mpath = tmp_path / 'manifest.csv'
    mpath.write_text("\n".join(lines) + "\n", encoding = 'utf-8')
    (tmp_path / 'map.csv').write_text("canonical_name,dicom_name\nStomach,Stomach\nDuodenum,Duodénum\n",
                                      encoding = 'utf-8')
    return str(mpath), load_mapping(str(tmp_path / 'map.csv'))


def test_strategies_from_a_two_arm_manifest(tmp_path):
    manifest, mapping = make_case(tmp_path, {'XT-NA': 30.0, 'PT-NA': 20.0})
    strategies, table = evaluate_patient(manifest, [PAN, MUR], mapping, pid = 'p1', tau0_min = 34.2)
    by = {s.sid: s for s in strategies}
    assert (by['XT-NA'].baseline, by['XT-NA'].tau_pt, by['PT-NA'].tau_pt) == (True, 0.0, 34.2)
    assert by['XT-NA'].n_fx == 5 and by['XT-NA'].scheme == 'std'
    assert by['XT-NA'].ntcp[PAN.name] == pytest.approx(phi((56.6666667 - 180.0) / (0.49 * 180.0)), abs = 2e-4)
    assert by['PT-NA'].ntcp[PAN.name] == pytest.approx(phi((28.8888889 - 180.0) / (0.49 * 180.0)), abs = 2e-4)
    assert by['XT-NA'].ntcp[MUR.name] == pytest.approx(phi((math.sqrt(304) - 2 - 24.6) / (0.23 * 24.6)), abs = 2e-4)
    assert by['PT-NA'].ntcp[MUR.name] == pytest.approx(phi((math.sqrt(164) - 2 - 24.6) / (0.23 * 24.6)), abs = 2e-4)

def test_agrees_with_route_a_on_the_same_dose(tmp_path):
    """The voxel route and the DVH route are independent computations of the same
    nominal NTCP; for a uniform dose they agree to the DVH sampling."""
    manifest, mapping = make_case(tmp_path, {'XT-NA': 30.0})
    (xt,), _ = evaluate_patient(manifest, [PAN], mapping, pid = 'p1', tau0_min = 0.0)
    axis = np.round(np.arange(0.0, 60.0 + 1e-9, 0.01), 10)
    dvh = 100.0 * (axis <= 30.0)
    route_a = ntcp_from_course_dvh(axis, dvh, 5, PAN)
    assert xt.ntcp[PAN.name] == pytest.approx(route_a, abs = 1e-4)

def test_provenance_records_the_header_the_grid_and_the_placeholder(tmp_path):
    manifest, mapping = make_case(tmp_path, {'XT-NA': 30.0, 'PT-NA': 20.0})
    _, table = evaluate_patient(manifest, [PAN], mapping, pid = 'p1', tau0_min = 34.2)
    keys = [r.key for r in table]
    assert 'dose:p1/PT-NA/header' in keys and 'grid:p1/XT-NA' in keys and 'mask:p1/XT-NA' in keys
    assert table.get('tau_pt:p1/PT-NA').kind == 'assumed'
    assert 'PLAN' in table.get('dose:p1/XT-NA/header').source
    assert 'X5' in table.get('grid:p1/XT-NA').source

def test_a_plan_dose_is_divided_by_n_fx_and_a_fraction_dose_is_not(tmp_path):
    """The same file content tagged FRACTION is read as 30 Gy per fraction."""
    manifest, mapping = make_case(tmp_path, {'XT-NA': 30.0}, summation = 'FRACTION')
    (xt,), _ = evaluate_patient(manifest, [PAN], mapping, pid = 'p1', tau0_min = 0.0)
    plan_reading = phi((56.6666667 - 180.0) / (0.49 * 180.0))
    assert xt.ntcp[PAN.name] > 0.99 > plan_reading        # 150 Gy in 5 fractions: far above TD50

def test_a_second_block_is_refused(tmp_path):
    manifest, mapping = make_case(tmp_path, {'XT-NA': 30.0})
    with open(manifest, 'a') as f:
        f.write("uid-x,dose_XT-NA.dcm,1,XT-NA,planned,rCT1,5,6.0\n")
    with pytest.raises(ValueError, match = r"blocks \[1\] present"):
        evaluate_patient(manifest, [PAN], mapping, pid = 'p1', tau0_min = 0.0)

def test_two_plans_for_one_arm_are_refused(tmp_path):
    manifest, mapping = make_case(tmp_path, {'XT-NA': 30.0})
    p2, uid2 = write_proton_plan(str(tmp_path), 'plan2.dcm')
    write_dose(25.0, GRID, SPACING, ORIGIN, str(tmp_path), 'dose2.dcm', plan_sop_uid = uid2, summation_type = 'PLAN')
    with open(manifest, 'a') as f:
        f.write(f"{uid2},dose2.dcm,0,XT-NA,planned,pCT,5,5.0\n")
    with pytest.raises(ValueError, match = "more than one row for arm"):
        evaluate_patient(manifest, [PAN], mapping, pid = 'p1', tau0_min = 0.0)

def test_the_reference_arm_is_required(tmp_path):
    manifest, mapping = make_case(tmp_path, {'PT-NA': 20.0})
    with pytest.raises(ValueError, match = "XT-NA is required"):
        evaluate_patient(manifest, [PAN], mapping, pid = 'p1', tau0_min = 34.2)

def test_a_dose_that_is_not_per_fraction_fails_the_scale_check(tmp_path):
    """Manifest says 6 Gy per fraction, the file holds a 30 Gy plan dose tagged FRACTION: ratio 5."""
    manifest, mapping = make_case(tmp_path, {'XT-NA': 30.0}, summation = 'FRACTION')
    with pytest.raises(ValueError, match = "ratio"):
        evaluate_patient(manifest, [PAN], mapping, pid = 'p1', tau0_min = 0.0, target = 'Stomach')
    manifest, mapping = make_case(tmp_path, {'XT-NA': 30.0}, summation = 'PLAN')
    evaluate_patient(manifest, [PAN], mapping, pid = 'p1', tau0_min = 0.0, target = 'Stomach')

def test_a_structure_outside_the_dose_grid_is_refused_not_padded(tmp_path):
    rois = {'Stomach': (9.0, 9.0, [4.0, 6.0, 8.0, 10.0], 12.0), 'Duodénum': (9.0, 9.0, [5.0, 7.0], 3.0)}
    manifest, mapping = make_case(tmp_path, {'XT-NA': 30.0}, struct_rois = rois)
    with pytest.raises(ValueError, match = "working grid does not contain"):
        evaluate_patient(manifest, [PAN], mapping, pid = 'p1', tau0_min = 0.0)

def test_a_logistic_model_is_refused(tmp_path):
    from tps5d.evaluator.registry import Model
    logi = Model(name = 'l', site = 't', kind = 'logistic', roi = 'Stomach', params = {'b0': 0.0, 'terms': {}})
    manifest, mapping = make_case(tmp_path, {'XT-NA': 30.0})
    with pytest.raises(ValueError, match = "needs dose metrics"):
        evaluate_patient(manifest, [logi], mapping, pid = 'p1', tau0_min = 0.0)


def test_adapted_arm_and_a_shared_plan_uid_are_refused(tmp_path):
    manifest, mapping = make_case(tmp_path, {'XT-NA': 30.0, 'PT-A': 20.0})
    with pytest.raises(ValueError, match = "not built by this driver"):
        evaluate_patient(manifest, [PAN], mapping, pid = 'p1', tau0_min = 34.2)
    manifest, mapping = make_case(tmp_path, {'XT-NA': 30.0, 'PT-NA': 20.0})
    rows = open(manifest).read().splitlines()
    uid = rows[1].split(',')[0]
    rows[2] = ','.join([uid] + rows[2].split(',')[1:])
    open(manifest, 'w').write('\n'.join(rows) + '\n')
    with pytest.raises(ValueError, match = "already has a dose for block 0"):
        evaluate_patient(manifest, [PAN], mapping, pid = 'p1', tau0_min = 34.2)

def test_an_unmapped_roi_fails_before_dose_work_and_the_mapping_is_in_provenance(tmp_path):
    manifest, _ = make_case(tmp_path, {'XT-NA': 30.0})
    (tmp_path / 'map2.csv').write_text("canonical_name,dicom_name\nStomach,Stomach\n", encoding = 'utf-8')
    with pytest.raises(KeyError, match = "not in the ROI mapping"):
        evaluate_patient(manifest, [PAN, MUR], load_mapping(str(tmp_path / 'map2.csv')),
                         pid = 'p1', tau0_min = 0.0)
    manifest, mapping = make_case(tmp_path, {'XT-NA': 30.0})
    _, table = evaluate_patient(manifest, [PAN], mapping, pid = 'p1', tau0_min = 0.0)
    assert table.get('mapping:p1').content_hash == mapping.content_hash
