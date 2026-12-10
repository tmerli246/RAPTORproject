"""Reader of RayStation DVH-band exports, on synthetic JSON with the export's schema.

No Saint-Luc data is used or derived here: curves are step functions built from
chosen doses, so the expected content is known by construction.
"""

import json

import numpy as np
import pytest

from tps5d.extractor.provenance import ProvenanceTable
from tps5d.extractor.roi_mapping import load_roi_mapping
from tps5d.extractor.rs_dvh import read_rs_dvh, resolve_roi, check_n_fx

AXIS = np.round(np.arange(0.0, 20.0 + 1e-9, 0.5), 10)     # Gy, 41 samples


def step_dvh(*levels):
    """Cumulative DVH (per cent) of equal-volume voxels at the given doses (Gy)."""
    d = np.asarray(levels, dtype = float)
    return [100.0 * float(np.mean(d >= x)) for x in AXIS]


def write(tmp_path, *, rois = None, n_fx = 5, n_scenarios = 2, axis = None, drop = None,
          name = 'export.json', tag = 'photon_0R'):
    rois = rois if rois is not None else {
        'Stomach': {'nominal': step_dvh(4.0, 8.0),
                    'scenarios': [step_dvh(5.0, 8.0), step_dvh(3.0, 9.0)]},
        'Duodénum': {'nominal': step_dvh(6.0, 6.0),
                     'scenarios': [step_dvh(6.0, 7.0), step_dvh(5.0, 6.0)]},
    }
    doc = {'case_label': 'Synthetic', 'tag': tag, 'modality': 'Photons', 'n_fx': n_fx,
           'scenario_group': 'rob_0R', 'n_scenarios': n_scenarios,
           'dose_Gy': list(AXIS if axis is None else axis), 'rois': rois}
    if drop:
        del doc[drop]
    p = tmp_path / name
    p.write_text(json.dumps(doc), encoding = 'utf-8')
    return str(p)


def test_reads_a_well_formed_export(tmp_path):
    ex = read_rs_dvh(write(tmp_path))
    assert (ex.case_label, ex.tag, ex.n_fx_file, ex.n_scenarios) == ('Synthetic', 'photon_0R', 5, 2)
    assert ex.sample_gy == pytest.approx(0.5) and ex.max_dose_gy == pytest.approx(20.0)
    st = ex.rois['Stomach']
    assert st.nominal.shape == (41,) and st.scenarios.shape == (2, 41)
    # Half of the volume at 4 Gy and half at 8 Gy: 100 per cent up to 4 Gy, 50 up to 8, then 0.
    assert st.nominal[int(4.0 / 0.5)] == pytest.approx(100.0)
    assert st.nominal[int(4.5 / 0.5)] == pytest.approx(50.0)
    assert st.nominal[int(8.5 / 0.5)] == pytest.approx(0.0)

def test_refuses_a_curve_that_does_not_start_at_100(tmp_path):
    bad = step_dvh(4.0, 8.0)
    bad[0] = 80.0
    p = write(tmp_path, rois = {'Stomach': {'nominal': bad, 'scenarios': [step_dvh(4.0), step_dvh(5.0)]}})
    with pytest.raises(ValueError, match = r"export.json, ROI 'Stomach': nominal: starts at 80"):
        read_rs_dvh(p)

def test_refuses_an_increasing_curve_and_names_the_scenario(tmp_path):
    bad = step_dvh(4.0, 8.0)
    bad[10], bad[11] = 40.0, 60.0
    p = write(tmp_path, rois = {'Stomach': {'nominal': step_dvh(4.0),
                                            'scenarios': [step_dvh(5.0), bad]}})
    with pytest.raises(ValueError, match = r"ROI 'Stomach': scenario 1: increases"):
        read_rs_dvh(p)

def test_refuses_a_truncated_dvh(tmp_path):
    """A voxel at 25 Gy on a 20 Gy axis: the curve is still above zero at the end."""
    p = write(tmp_path, rois = {'Stomach': {'nominal': step_dvh(4.0, 25.0),
                                            'scenarios': [step_dvh(4.0, 8.0), step_dvh(5.0, 8.0)]}})
    with pytest.raises(ValueError, match = r"ROI 'Stomach': nominal: still 50 per cent at the last sample"):
        read_rs_dvh(p)

def test_refuses_a_scenario_count_that_differs_from_the_file(tmp_path):
    with pytest.raises(ValueError, match = r"2 scenario curves, file says n_scenarios = 3"):
        read_rs_dvh(write(tmp_path, n_scenarios = 3))

def test_refuses_a_non_uniform_dose_axis(tmp_path):
    axis = AXIS.copy()
    axis[5] += 0.1
    with pytest.raises(ValueError, match = "uniformly sampled"):
        read_rs_dvh(write(tmp_path, axis = axis))

def test_refuses_a_missing_field(tmp_path):
    with pytest.raises(ValueError, match = "missing field 'tag'"):
        read_rs_dvh(write(tmp_path, drop = 'tag'))

def test_refuses_non_finite_volume(tmp_path):
    bad = step_dvh(4.0, 8.0)
    bad[3] = float('nan')
    p = write(tmp_path, rois = {'Stomach': {'nominal': bad,
                                            'scenarios': [step_dvh(4.0), step_dvh(5.0)]}})
    with pytest.raises(ValueError, match = "non-finite"):
        read_rs_dvh(p)


# ROI mapping

def _mapping(tmp_path, text):
    p = tmp_path / 'map.csv'
    p.write_text(text, encoding = 'utf-8')
    return load_roi_mapping(str(p))

def test_resolve_roi_through_the_mapping_file_with_an_accented_name(tmp_path):
    ex = read_rs_dvh(write(tmp_path))
    m = _mapping(tmp_path, "canonical_name,dicom_name\nStomach,Stomach\nDuodenum,Duodénum\n")
    assert resolve_roi(ex, 'Duodenum', m).name == 'Duodénum'
    assert resolve_roi(ex, 'Stomach', m).name == 'Stomach'

def test_resolve_roi_is_not_fuzzy(tmp_path):
    """Without a row for the accented name, 'Duodenum' does not find 'Duodénum'."""
    ex = read_rs_dvh(write(tmp_path))
    m = _mapping(tmp_path, "canonical_name,dicom_name\nDuodenum,Duodenum\n")
    with pytest.raises(KeyError, match = "no contour there matches"):
        resolve_roi(ex, 'Duodenum', m)

def test_resolve_roi_unmapped_name_raises(tmp_path):
    ex = read_rs_dvh(write(tmp_path))
    m = _mapping(tmp_path, "canonical_name,dicom_name\nStomach,Stomach\n")
    with pytest.raises(KeyError, match = "not in the ROI mapping"):
        resolve_roi(ex, 'Duodenum', m)


# Fraction count

def test_matching_n_fx_returns_nothing(tmp_path):
    assert check_n_fx(read_rs_dvh(write(tmp_path)), 5) is None

def test_a_different_n_fx_that_is_not_listed_raises(tmp_path):
    ex = read_rs_dvh(write(tmp_path, n_fx = 10))
    with pytest.raises(ValueError, match = "n_fx = 10 but the case configuration says 5"):
        check_n_fx(ex, 5)

def test_a_listed_exception_is_recorded_as_an_assumption(tmp_path):
    ex = read_rs_dvh(write(tmp_path, n_fx = 10))
    rec = check_n_fx(ex, 5, accepted_exceptions = ['photon_0R'])
    assert rec.kind == 'assumed' and 'SL-Q14' in rec.source
    assert 'file n_fx = 10' in rec.source and 'delivered n_fx = 5' in rec.source
    table = ProvenanceTable()
    table.add(rec)
    assert [r.key for r in table.query(kind = 'assumed')] == ['n_fx:Synthetic/photon_0R']

def test_exception_for_another_tag_does_not_apply(tmp_path):
    ex = read_rs_dvh(write(tmp_path, n_fx = 10))
    with pytest.raises(ValueError):
        check_n_fx(ex, 5, accepted_exceptions = ['proton_T7'])
