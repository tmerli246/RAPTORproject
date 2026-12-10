"""Strategy records from a case configuration and RayStation DVH-band exports.

The seam between a real plan's dose and the allocator, for the one-block DVH
route of `dvh_route.py`: from per-case plan tags and export files to the
`Strategy` records the allocator consumes. Valid for the restricted
first calculation only: one block (the planning anatomy for the whole course),
one schedule per case, the arms the configuration lists.

Case configuration (JSON; it holds case labels, schedules, plan tags and file
names, never DVH values, and lives outside the repository):

    {
      "label": "config A",                      free text, copied to the results
      "tau0_min": 34.2,                         proton occupancy per fraction, placeholder
      "endpoints": {"Stomach": "prov_stomach_bleed_pan",     canonical ROI -> registry model
                    "Duodenum": "prov_duodenum_g2_murphy"},
      "dvh_dir": "/path/to/exports",            directory the file names are relative to
      "cases": [
        {"pid": "p1",                           patient identifier in the Strategy records
         "case_label": "Case_1",                 must equal the label inside every export file
         "n_fx": 5,                             delivered fractions (never read from the files)
         "roi_mapping": "map_p1.csv",           canonical_name,dicom_name CSV, relative to dvh_dir
         "accepted_n_fx_exceptions": ["photon_0R"],   plan tags whose file n_fx may differ
         "arms": {"XT-NA": "photon_0R",         arm -> plan tag; XT-NA is required
                  "PT-NA": "proton_T15"},
         "files": {"photon_0R": {"rob": "<file>", "rob85": "<file>"},
                   "proton_T15": {"rob": "<file>", "rob85": "<file>"}},
         "nominal_group": "rob"}                group whose nominal curve gives the Strategy NTCP
      ]
    }

Strategy NTCP is that of the **nominal** dose, as the design prescribes (utility
from the nominal dose); scenario NTCP is returned as a descriptive range
(`PlanResult.ranges`), never averaged and never used for selection.

The scheme label is 'std' for the one schedule of each case, not 'hypo': the
policies that consider only the standard schedule must see both arms.
"""

import hashlib
import json
import os
from dataclasses import dataclass, field

import numpy as np

from tps5d.core.schema import ARM_OF, BlockPlan, Strategy
from tps5d.extractor.provenance import ProvenanceRecord, ProvenanceTable
from tps5d.extractor.roi_mapping import load_roi_mapping
from tps5d.extractor.rs_dvh import check_n_fx, read_rs_dvh, resolve_roi

from .dvh_route import NtcpRange, ntcp_from_course_dvh, scenario_range
from .registry import REGISTRY

ARMS = tuple(ARM_OF.values())
# Arms this route can build: an adapted arm needs the adaptation increment of
# the time parameters (tau0 + dtau, dtau), which are not defined for the first
# calculation, so it is refused rather than built with a zero cost.
SUPPORTED_ARMS = ('XT-NA', 'PT-NA')
NOMINAL_TOL_PCT = 1e-6


@dataclass
class PlanResult:
    """NTCP of one plan of one case.

    ntcp    {endpoint: nominal NTCP}, the endpoint being the registry model name
    ranges  {(endpoint, scenario group): NtcpRange}, descriptive only
    files   export files read, for the record
    """
    pid: str
    arm: str
    tag: str
    n_fx: int
    ntcp: dict
    ranges: dict = field(default_factory = dict)
    files: list = field(default_factory = list)


def load_case_config(path):
    """Read a case configuration (JSON) and check its structure."""
    with open(path, encoding = 'utf-8') as f:
        cfg = json.load(f)
    check_config(cfg)
    return cfg


def check_config(cfg):
    """Structural checks that do not need the export files. Raises ValueError."""
    for key in ('tau0_min', 'endpoints', 'cases'):
        if key not in cfg:
            raise ValueError(f"case configuration: missing {key!r}")
    if not cfg['tau0_min'] >= 0.0:
        raise ValueError("case configuration: tau0_min must be non-negative")
    if not cfg['endpoints']:
        raise ValueError("case configuration: no endpoints")
    for roi, name in cfg['endpoints'].items():
        if name not in REGISTRY:
            raise ValueError(f"case configuration: endpoint model {name!r} is not in the registry")
        if REGISTRY[name].roi != roi:
            raise ValueError(f"case configuration: model {name!r} reads {REGISTRY[name].roi!r}, "
                             f"not {roi!r}")
        if REGISTRY[name].kind != 'lkb':
            raise ValueError(f"case configuration: {name!r} is not an 'lkb' model; the DVH route "
                             f"cannot evaluate it")
    pids = [c.get('pid') for c in cfg['cases']]
    if len(set(pids)) != len(pids) or None in pids:
        raise ValueError("case configuration: every case needs a unique 'pid'")
    for c in cfg['cases']:
        for key in ('case_label', 'n_fx', 'roi_mapping', 'arms', 'files'):
            if key not in c:
                raise ValueError(f"case configuration: case {c['pid']!r}: missing {key!r}")
        if int(c['n_fx']) <= 0:
            raise ValueError(f"case {c['pid']!r}: n_fx must be positive")
        if 'XT-NA' not in c['arms']:
            raise ValueError(f"case {c['pid']!r}: the reference arm XT-NA is required")
        bad = sorted(set(c['arms']) - set(ARMS))
        if bad:
            raise ValueError(f"case {c['pid']!r}: unknown arms {bad}; known: {list(ARMS)}")
        unsupported = sorted(set(c['arms']) - set(SUPPORTED_ARMS))
        if unsupported:
            raise ValueError(f"case {c['pid']!r}: arms {unsupported} are not built by this route "
                             f"(adapted arms need adaptation time parameters that are not "
                             f"defined); supported: {list(SUPPORTED_ARMS)}")
        for arm, tag in c['arms'].items():
            if tag not in c['files'] or not c['files'][tag]:
                raise ValueError(f"case {c['pid']!r}: arm {arm} uses plan {tag!r}, which has no files")
        if c.get('nominal_group', None) is not None:
            for arm, tag in c['arms'].items():
                if c['nominal_group'] not in c['files'][tag]:
                    raise ValueError(f"case {c['pid']!r}: plan {tag!r} has no scenario group "
                                     f"{c['nominal_group']!r}")


def _path(root, name):
    return name if os.path.isabs(name) or not root else os.path.join(root, name)


def evaluate_plan(case, arm, cfg, table = None):
    """NTCP of the plan of one arm of one case, per endpoint.

    Reads every scenario group of the plan, checks case label, plan tag and
    that the nominal curve is the same in every group, resolves each ROI through
    the case's mapping file, and returns nominal NTCP and the scenario ranges.
    Provenance records (fraction-count exceptions) are added to `table` when
    one is given.
    """
    root = cfg.get('dvh_dir', '')
    pid, tag, n_fx = case['pid'], case['arms'][arm], int(case['n_fx'])
    mapping = load_roi_mapping(_path(root, case['roi_mapping']))
    exceptions = case.get('accepted_n_fx_exceptions', [])
    nominal_group = case.get('nominal_group') or sorted(case['files'][tag])[0]

    exports = {}
    for group, fname in case['files'][tag].items():
        ex = read_rs_dvh(_path(root, fname))
        if ex.case_label != case['case_label'] or ex.tag != tag:
            raise ValueError(f"{ex.path}: holds {ex.case_label!r}/{ex.tag!r}, the configuration "
                             f"expects {case['case_label']!r}/{tag!r} for arm {arm}")
        rec = check_n_fx(ex, n_fx, exceptions, key = f"n_fx:{pid}/{tag}")
        if rec is not None and table is not None:
            table.update(rec)
        exports[group] = ex
    if nominal_group not in exports:
        raise ValueError(f"case {pid!r}: plan {tag!r} has no scenario group {nominal_group!r}")

    ref = exports[nominal_group]
    for g, ex in exports.items():
        if not np.allclose(ex.dose_gy, ref.dose_gy, atol = 1e-9):
            raise ValueError(f"{ex.path}: dose axis differs from that of {ref.path}")
        if table is not None:
            table.update(_export_record(f"dvh:{pid}/{tag}/{g}", ex))
    if table is not None:
        table.update(_mapping_record(f"mapping:{pid}", mapping))
    ntcp, ranges = {}, {}
    for roi, model_name in cfg['endpoints'].items():
        model = REGISTRY[model_name]
        curves = {g: resolve_roi(ex, roi, mapping) for g, ex in exports.items()}
        for g, ex in exports.items():
            if np.max(np.abs(curves[g].nominal - curves[nominal_group].nominal)) > NOMINAL_TOL_PCT:
                raise ValueError(f"{ex.path}: nominal DVH of {roi!r} differs from that of "
                                 f"{ref.path}; the groups should share one nominal dose")
        ntcp[model_name] = ntcp_from_course_dvh(ref.dose_gy, curves[nominal_group].nominal, n_fx, model)
        for g, ex in exports.items():
            ranges[(model_name, g)] = scenario_range(ex.dose_gy, curves[g].nominal,
                                                     curves[g].scenarios, n_fx, model)
    return PlanResult(pid = pid, arm = arm, tag = tag, n_fx = n_fx, ntcp = ntcp, ranges = ranges,
                      files = [e.path for e in exports.values()])


def _export_record(key, ex):
    """Provenance of one export file: the DVH is RayStation's own, not computed here."""
    with open(ex.path, 'rb') as f:
        digest = hashlib.sha256(f.read()).hexdigest()[:16]
    return ProvenanceRecord(
        key = key, kind = 'measured',
        source = f"RayStation cumulative DVH export ({ex.scenario_group}, {ex.n_scenarios} scenarios); "
                 f"course dose axis 0 to {ex.max_dose_gy:g} Gy in steps of {ex.sample_gy:g} Gy",
        content_hash = digest)


def _mapping_record(key, mapping):
    return ProvenanceRecord(key = key, kind = 'assumed',
                            source = "ROI mapping file (extractor design 9), set by hand",
                            content_hash = mapping.content_hash)


def _model_record(model):
    digest = hashlib.sha256(repr((model.name, sorted(model.params.items()), model.alpha_beta,
                                  model.d_ref, model.n_ref)).encode('utf-8')).hexdigest()[:16]
    return ProvenanceRecord(key = f"model:{model.name}", kind = 'published',
                            source = f"{model.source} (provisional transfer, see fitted_on)",
                            content_hash = digest)


def build_strategies(cfg):
    """Strategy records and provenance from a configuration.

    Returns (strategies, results, table): the Strategy list for
    `Cohort(strategies)`, the PlanResult of every plan, keyed by (pid, arm),
    and a ProvenanceTable (models published, tau0 assumed, fraction-count
    exceptions assumed).

    XT-NA is the reference arm (`baseline`, no proton occupancy). Every other
    arm is a proton arm with occupancy tau0 per fraction and, for the adapted
    ones, the arm flag set; nothing else is derived here. Each strategy
    carries one planned block on the planning CT (allocator A23, for the whole
    course). The scheme is 'std'.
    """
    check_config(cfg)
    table = ProvenanceTable()
    for name in cfg['endpoints'].values():
        table.add(_model_record(REGISTRY[name]))
    tau0 = float(cfg['tau0_min'])

    strategies, results = [], {}
    for case in cfg['cases']:
        pid, n_fx = case['pid'], int(case['n_fx'])
        for arm in case['arms']:
            res = evaluate_plan(case, arm, cfg, table)
            results[(pid, arm)] = res
            modality, adapted = next(k for k, v in ARM_OF.items() if v == arm)
            baseline = arm == 'XT-NA'
            if modality == 'pt':
                key = f"tau_pt:{pid}/{arm}"
                table.update(ProvenanceRecord(
                    key = key, kind = 'assumed',
                    source = "placeholder occupancy per proton fraction (first calculation, "
                             "reference-study value 480/14 min), not measured",
                    content_hash = hashlib.sha256(repr(tau0).encode()).hexdigest()[:16]))
            strategies.append(Strategy(
                pid = pid, sid = arm, modality = modality, n_fx = n_fx,
                tau_pt = tau0 if modality == 'pt' else 0.0, tau_xt = 0.0,
                ntcp = dict(res.ntcp), scheme = 'std', adapted = adapted, baseline = baseline,
                block_plans = [BlockPlan(block_index = 0, role = 'planned', source_image = 'pCT',
                                         dose_image = 'pCT')]))
    return strategies, results, table
