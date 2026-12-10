"""Reader for RayStation DVH-band exports (RayStation DVH route).

No OpenTPS import. The file is the JSON written by the project's
`export_dvh_bands.py` RayStation script: for one plan and one scenario group,
the cumulative DVH of the nominal dose and of each scenario dose, per ROI, on
one dose axis in course dose (Gy, Gy(RBE) for protons), volume in per cent.

This is the entry point of the one-block DVH route (`evaluator/dvh_route.py`).
It is a bootstrap and verification path, not a replacement for the voxel-wise
extractor: a DVH has lost voxel identity.

What the reader refuses, naming the file and the ROI, so that a bad export
cannot become a plausible number:

- a curve that does not start at 100 per cent: the DVH is of a different
  volume, or the axis does not start at zero;
- a curve that increases: not a cumulative DVH;
- a curve whose last sample is above zero: the dose axis ends before the ROI's
  maximum dose, so the DVH is truncated and every gEUD read off it is biased
  low (the export limit of the first Saint-Luc files, 55 Gy, would clip a
  plan with a maximum of 57 Gy);
- a scenario count that differs from the file's `n_scenarios`;
- a dose axis that is not increasing and uniform, or non-finite values.

The fraction count is **not** taken from the file. A recomputed plan can carry
a fraction count that is an artefact of how it was made (the halved-MU,
10-fraction photon recompute of one Saint-Luc case, planning log SL-Q14), while
the course dose in the file is the dose of the delivered schedule. The caller
passes the delivered `n_fx` to `check_n_fx`, which records any difference as an
assumption instead of continuing silently.

The scenarios are an ordered list with no parameters attached, so scenario i
of one plan is not known to be the same shift as scenario i of another plan.
"""

import hashlib
import json
from dataclasses import dataclass, field
from types import SimpleNamespace

import numpy as np

from .provenance import ProvenanceRecord
from .roi_mapping import RoiMapping, resolve_dicom_name

START_TOL_PCT = 1e-6
END_TOL_PCT = 1e-6
INCREASE_TOL_PCT = 1e-9
AXIS_TOL_GY = 1e-6


@dataclass(frozen=True)
class RoiCurves:
    """Cumulative DVHs of one ROI: `nominal` (n_dose,) and `scenarios`
    (n_scenarios, n_dose), volume receiving at least the dose, per cent."""
    name: str
    nominal: np.ndarray
    scenarios: np.ndarray


@dataclass(frozen=True)
class RsDvhExport:
    """One export file: one plan, one scenario group.

    n_fx_file is the fraction count written in the file. It is a record of
    the file, not the delivered schedule: see `check_n_fx`.
    """
    path: str
    case_label: str
    tag: str
    modality: str
    scenario_group: str
    n_fx_file: int
    n_scenarios: int
    dose_gy: np.ndarray
    rois: dict = field(default_factory = dict)

    @property
    def sample_gy(self) -> float:
        """Dose sample width (Gy)."""
        return float(self.dose_gy[1] - self.dose_gy[0])

    @property
    def max_dose_gy(self) -> float:
        """Upper end of the dose axis (Gy)."""
        return float(self.dose_gy[-1])


def _fail(path, roi, what):
    where = f"{path}, ROI {roi!r}" if roi else str(path)
    raise ValueError(f"{where}: {what}")


def _check_curve(curve, path, roi, label):
    if not np.all(np.isfinite(curve)):
        _fail(path, roi, f"{label}: non-finite volume")
    if abs(curve[0] - 100.0) > START_TOL_PCT:
        _fail(path, roi, f"{label}: starts at {curve[0]:g} per cent, not 100 "
                         f"(a cumulative DVH of the whole ROI starts at 100 at zero dose)")
    if np.diff(curve).max() > INCREASE_TOL_PCT:
        _fail(path, roi, f"{label}: increases with dose, so it is not a cumulative DVH")
    if curve[-1] > END_TOL_PCT:
        _fail(path, roi, f"{label}: still {curve[-1]:g} per cent at the last sample; the "
                         f"dose axis ends before the ROI's maximum dose and the DVH is "
                         f"truncated. Re-export with a larger dose limit")


def read_rs_dvh(path: str) -> RsDvhExport:
    """Read and validate one RayStation DVH-band export.

    Raises ValueError, naming the file and the ROI, on any of the conditions
    in the module docstring, and on a missing field.
    """
    with open(path, encoding = 'utf-8') as f:
        raw = json.load(f)
    for key in ('case_label', 'tag', 'modality', 'n_fx', 'scenario_group',
                'n_scenarios', 'dose_Gy', 'rois'):
        if key not in raw:
            _fail(path, None, f"missing field {key!r}")

    dose = np.asarray(raw['dose_Gy'], dtype = float)
    if dose.ndim != 1 or dose.size < 3 or not np.all(np.isfinite(dose)):
        _fail(path, None, "dose axis must be a finite 1-D array of at least 3 samples")
    step = np.diff(dose)
    if abs(dose[0]) > AXIS_TOL_GY or step.min() <= 0 or np.ptp(step) > AXIS_TOL_GY:
        _fail(path, None, "dose axis must start at 0 Gy and be increasing and uniformly sampled")

    n_scen = int(raw['n_scenarios'])
    rois = {}
    for name, body in raw['rois'].items():
        nominal = np.asarray(body['nominal'], dtype = float)
        scen = np.asarray(body['scenarios'], dtype = float)
        if nominal.shape != dose.shape:
            _fail(path, name, f"nominal DVH has {nominal.size} samples, dose axis {dose.size}")
        if scen.ndim != 2 or scen.shape[0] != n_scen:
            _fail(path, name, f"{scen.shape[0] if scen.ndim == 2 else 'malformed'} scenario "
                              f"curves, file says n_scenarios = {n_scen}")
        if scen.shape[1] != dose.size:
            _fail(path, name, f"scenario DVHs have {scen.shape[1]} samples, dose axis {dose.size}")
        _check_curve(nominal, path, name, "nominal")
        for i, c in enumerate(scen):
            _check_curve(c, path, name, f"scenario {i}")
        rois[name] = RoiCurves(name = name, nominal = nominal, scenarios = scen)

    return RsDvhExport(path = str(path), case_label = raw['case_label'], tag = raw['tag'],
                       modality = raw['modality'], scenario_group = raw['scenario_group'],
                       n_fx_file = int(raw['n_fx']), n_scenarios = n_scen,
                       dose_gy = dose, rois = rois)


def resolve_roi(export: RsDvhExport, canonical_name: str, mapping: RoiMapping) -> RoiCurves:
    """Curves of the ROI a TG-263 canonical name maps to in this export.

    Goes through the extractor's mapping file and its failure behaviour
    (extractor design 9): normalisation is case and surrounding whitespace
    only, so an accented RayStation name needs its own row, and an unmapped
    or absent structure raises, never a near match.
    """
    probe = SimpleNamespace(contours = [SimpleNamespace(name = n) for n in export.rois])
    return export.rois[resolve_dicom_name(probe, canonical_name, mapping)]


def check_n_fx(export: RsDvhExport, n_fx: int, accepted_exceptions = (), *, key: str = None):
    """Compare the file's fraction count with the delivered one.

    n_fx                 delivered number of fractions, from the case configuration
    accepted_exceptions  plan tags the configuration lists as known artefacts
    key                  provenance key; default 'n_fx:<case_label>/<tag>'

    Returns None when they agree. When they differ and the plan's tag is an
    accepted exception, returns an 'assumed' ProvenanceRecord that names both
    values, for the caller to add to the provenance table. When they differ
    and the tag is not listed, raises: the course dose cannot be trusted to be
    that of the delivered schedule.
    """
    if int(n_fx) <= 0:
        raise ValueError(f"n_fx must be positive, got {n_fx!r}")
    if export.n_fx_file == int(n_fx):
        return None
    if export.tag not in accepted_exceptions:
        raise ValueError(
            f"{export.path}: the file says n_fx = {export.n_fx_file} but the case "
            f"configuration says {n_fx}, and {export.tag!r} is not listed as an accepted "
            f"exception. Check the plan before using its course dose.")
    key = key or f"n_fx:{export.case_label}/{export.tag}"
    digest = hashlib.sha256(repr((export.case_label, export.tag, export.n_fx_file,
                                  int(n_fx))).encode('utf-8')).hexdigest()[:16]
    return ProvenanceRecord(
        key = key, kind = 'assumed',
        source = f"SL-Q14: file n_fx = {export.n_fx_file}, delivered n_fx = {int(n_fx)}; "
                 f"course dose taken as that of the delivered schedule",
        content_hash = digest)
