"""NTCP model registry.

Models are declarative records rather than classes: what varies between sites
is which structures matter, which endpoints are modelled and which parameters
those models use, and none of that is code. Three functional forms cover
nearly everything in use; `kind` selects one.

    lkb          probit on gEUD, voxel-wise input at the model's reference
                 fractionation (EQD2 unless the record says otherwise)
    logistic     sigmoid on a linear predictor over dose metrics and clinical
                 covariates, as used by the Dutch protocol models
    rseriality   relative seriality (Kallman), voxel-wise input, as lkb

The engine contract: given a cohort and a model list, collect the union of
required ROIs, covariates and alpha/beta values, validate the cohort against
that union before any dose work, then evaluate. A missing covariate surfaces
at cohort assembly, not after hours of accumulation.

Fractionation-correctability is a property of the form, not of the fit. LKB
and relative seriality act on a voxel-wise EQD2 field with a declared
alpha/beta, so they admit a dose-per-fraction correction. The multivariable
logistic fits contain no alpha/beta and no fractionation term of any kind, so
they do not; a study arm that changes the fractionation scheme cannot reuse
them. This is the endpoint-selection constraint of the road document, made
queryable.
"""

from dataclasses import dataclass, field
import numpy as np
from scipy.special import expit

from tps5d.evaluator.ntcp import bed, eqd_from_bed, geud, lkb_from_geud

KINDS = ('lkb', 'logistic', 'rseriality')

@dataclass
class Model:
    """One endpoint model.

    name        short identifier
    site        anatomical site the registry entry belongs to
    kind        'lkb' | 'logistic' | 'rseriality'
    roi         TG-263 canonical structure name the model reads
    alpha_beta  Gy, used by the evaluator to build the dose field this model
                consumes. None for forms that take metrics, not voxels
    params      form-specific parameters, see evaluate()
    covariates  clinical covariate names the model requires from the cohort
    source      literature reference
    fitted_on   delineation, modality and fractionation the fit assumes
    d_ref       reference dose per fraction (Gy) of the dose the fit was made
                on: the field the model consumes is the equivalent dose at
                d_ref per fraction. None with n_ref None means 2 Gy, EQD2
    n_ref       reference number of fractions, for a fit made on a dose in a
                fixed fraction count (n_ref = 1 is a single-fraction dose).
                At most one of d_ref and n_ref is set; both only for the
                voxel-based forms
    """
    name: str
    site: str
    kind: str
    roi: str
    alpha_beta: float = None
    params: dict = field(default_factory = dict)
    covariates: list = field(default_factory = list)
    source: str = ""
    fitted_on: str = ""
    d_ref: float = None
    n_ref: float = None

    def __post_init__(self):
        if self.kind not in KINDS:
            raise ValueError(f"{self.name}: unknown kind '{self.kind}'")
        need = {'lkb': {'n', 'm', 'td50'},
                'logistic': {'b0', 'terms'},
                'rseriality': {'d50', 'gamma', 's'}}[self.kind]
        missing = need - set(self.params)
        if missing:
            raise ValueError(f"{self.name}: missing params {sorted(missing)}")
        if self.kind in ('lkb', 'rseriality'):
            if self.alpha_beta is None:
                raise ValueError(f"{self.name}: voxel-based form requires alpha_beta")
            if not self.alpha_beta > 0:
                raise ValueError(f"{self.name}: alpha_beta must be positive, got {self.alpha_beta!r}")
        if self.d_ref is not None and self.n_ref is not None:
            raise ValueError(f"{self.name}: give d_ref or n_ref, not both")
        if self.kind == 'logistic' and (self.d_ref is not None or self.n_ref is not None):
            raise ValueError(f"{self.name}: a metric-based form has no reference fractionation")
        for key in ('d_ref', 'n_ref'):
            v = getattr(self, key)
            if v is not None and not v > 0:
                raise ValueError(f"{self.name}: {key} must be positive, got {v!r}")
        positive = {'lkb': ('n', 'm', 'td50'),
                    'logistic': (),
                    'rseriality': ('d50', 'gamma', 's')}[self.kind]
        for key in positive:
            if not self.params[key] > 0:
                raise ValueError(f"{self.name}: parameter '{key}' must be positive, "
                                 f"got {self.params[key]!r}")

    @property
    def fractionation_correctable(self):
        """Whether the form admits an explicit dose-per-fraction correction."""
        return self.kind in ('lkb', 'rseriality')

def to_model_dose(model, bed_total):
    """Dose field a voxel-based model consumes, from an accumulated BED.

    The equivalent dose at the model's reference fractionation: EQD2 by
    default, the dose at d_ref per fraction, or the dose in n_ref fractions.
    """
    if model.alpha_beta is None:
        raise ValueError(f"{model.name}: metric-based form takes no dose field")
    return eqd_from_bed(bed_total, model.alpha_beta, d_ref = model.d_ref, n_ref = model.n_ref)

# Registry, populated only for the site in use in task 0 for now. The mechanism is general.
REGISTRY = {
    'rectum_bleeding_g2': Model(
        name = 'rectum_bleeding_g2',
        site ='pelvis',
        kind = 'lkb',
        roi = 'Rectum',
        alpha_beta = 3.0,
        params = {'n': 0.09, 'm': 0.13, 'td50': 76.9},
        source = 'Michalski et al., QUANTEC, IJROBP 2010',
        fitted_on = 'solid rectum, photon, 1.8-2.0 Gy/fx',
    ),

    # Provisional abdominal records for the first end-to-end calculation on the
    # Saint-Luc adrenal cases. Each is a transfer from another site, cohort,
    # endpoint and fractionation, chosen because a published adrenal SBRT study
    # applied the same set; none is a decision of the project. The prefix
    # 'prov_' is there so that no result quotes one without it. Parameters as
    # reported in the sources named in each record, not from memory.
    'prov_stomach_bleed_pan': Model(
        name = 'prov_stomach_bleed_pan',
        site = 'adrenal',
        kind = 'lkb',
        roi = 'Stomach',
        alpha_beta = 2.5,
        d_ref = 2.0,
        params = {'n': 0.12, 'm': 0.49, 'td50': 180.0},
        source = 'Pan et al. 2003 (conference abstract, not read), as reported by '
                 'Holyoake et al., Radiother Oncol 2017, doi:10.1016/j.radonc.2017.04.024, and by '
                 'Hoegen-Sassmannshausen et al., Cancers 2025, doi:10.3390/cancers17091533',
        fitted_on = 'PROVISIONAL. GI bleeding after liver irradiation with hepatic '
                    'arterial chemotherapy, photon, conventional or accelerated fractions, '
                    'EQD2; the secondary sources disagree on the organ (duodenum in '
                    'Holyoake, stomach in Hoegen-Sassmannshausen); alpha/beta 2.5 Gy as used '
                    'by the latter',
    ),
    'prov_duodenum_g2_murphy': Model(
        name = 'prov_duodenum_g2_murphy',
        site = 'adrenal',
        kind = 'lkb',
        roi = 'Duodenum',
        alpha_beta = 4.0,
        n_ref = 1,
        params = {'n': 0.12, 'm': 0.23, 'td50': 24.6},
        source = 'Murphy et al., Int J Radiat Oncol Biol Phys 2010, doi:10.1016/j.ijrobp.2009.09.075; '
                 'alpha/beta 4 Gy as used by Hoegen-Sassmannshausen et al., Cancers 2025',
        fitted_on = 'PROVISIONAL. Grade 2 to 4 duodenal toxicity after a single fraction of '
                    '25 Gy for pancreatic cancer, 73 patients, photon; the dose quantity is the '
                    'physical dose of one fraction, so the model consumes the single-fraction '
                    'equivalent dose (n_ref = 1); TD50 lies at the prescription, so the fit is '
                    'supported only in a narrow band of single-fraction dose. Alternative to '
                    'prov_duodenum_g3_holyoake: not active together (the same organ)',
    ),
    'prov_duodenum_g3_holyoake': Model(
        name = 'prov_duodenum_g3_holyoake',
        site = 'adrenal',
        kind = 'lkb',
        roi = 'Duodenum',
        alpha_beta = 4.0,
        n_ref = 25,
        params = {'n': 0.193, 'm': 0.51, 'td50': 299.1},
        source = 'Holyoake et al., Radiother Oncol 2017, doi:10.1016/j.radonc.2017.04.024, '
                 'Table 3 and Methods (DuoLKB4)',
        fitted_on = 'PROVISIONAL. Grade 3 or higher GI toxicity of the duodenum after '
                    'conventionally fractionated chemoradiotherapy of the pancreas, 531 '
                    'patients, photon; doses converted to the equivalent dose in 25 fractions '
                    '(n_ref = 25), alpha/beta 4 Gy; the extrapolation to 8 Gy per fraction is '
                    'the largest of the three. Alternative to prov_duodenum_g2_murphy: not '
                    'active together (the same organ)',
    ),
}

# Engine
def required_rois(models):
    return sorted({m.roi for m in models})

def required_covariates(models):
    out = set()
    for m in models:
        out |= set(m.covariates)
    return sorted(out)

def alpha_beta_union(models):
    """Distinct alpha/beta values, which sizes the composition workload: one
    warped BED field per (block, scheme, alpha/beta)."""
    return sorted({m.alpha_beta for m in models if m.alpha_beta is not None})

def validate_cohort(models, patients):
    """Check every patient carries what the active models need.

    patients : iterable of objects with .pid, .rois (set of canonical names)
               and .covariates (dict)
    Raises with the patient and the missing item. Runs before any dose work.
    """
    rois = required_rois(models)
    covs = required_covariates(models)
    for p in patients:
        for r in rois:
            if r not in p.rois:
                raise ValueError(f"{p.pid}: missing ROI '{r}'")
        for c in covs:
            if c not in p.covariates:
                raise ValueError(f"{p.pid}: missing covariate '{c}'")

def evaluate(model, eqd2_dose=None, metrics=None, covariates=None):
    """NTCP of one model.

    eqd2_dose  voxel dose inside model.roi at the model's reference
               fractionation (EQD2 unless d_ref or n_ref is set), for 'lkb'
               and 'rseriality'. The evaluator builds this field at
               model.alpha_beta with to_model_dose
    metrics    dict of dose metrics, for 'logistic'
    covariates dict of clinical covariates, for 'logistic'

    Logistic params: {'b0': intercept,
                      'terms': {name: coefficient}}
    where each name is looked up in metrics first, then covariates.
    """
    if model.kind == 'lkb':
        g = geud(np.asarray(eqd2_dose), model.params['n'])
        return float(lkb_from_geud(g, model.params['td50'], model.params['m']))

    if model.kind == 'logistic':
        s = model.params['b0']
        pool = {**(metrics or {}), **(covariates or {})}
        for term, coef in model.params['terms'].items():
            if term not in pool:
                raise ValueError(f"{model.name}: missing term '{term}'")
            s += coef * pool[term]
        return float(expit(s))

    # Relative seriality (Kallman). Equal-volume voxels. The product over
    # voxels is taken in log space, and 1 - prod as -expm1, which keeps the
    # precision at NTCP near zero.
    d = np.clip(np.asarray(eqd2_dose, dtype = float), 0.0, None)
    if d.size == 0:
        raise ValueError(f"{model.name}: empty dose array")
    d50, gamma, srs = model.params['d50'], model.params['gamma'], model.params['s']
    p_vox = 2.0 ** (-np.exp(np.e * gamma * (1.0 - d / d50)))
    log_prod = np.mean(np.log1p(-p_vox ** srs))
    return float((-np.expm1(log_prod)) ** (1.0 / srs))

def evaluate_dose(model, dose, n_fx):
    """NTCP of one model from a single plan's physical dose.

    Convenience for the one-segment case: converts to the equivalent dose at
    the model's alpha/beta and reference fractionation, then evaluates. A multi-block course goes through the
    evaluator's accumulation path instead (BED per block, deform, sum over
    blocks, one final conversion) and calls evaluate() on the resulting field.
    """
    if model.alpha_beta is None:
        raise ValueError(f"{model.name}: metric-based form, use evaluate()")
    return evaluate(model, eqd2_dose = to_model_dose(model, bed(dose, n_fx, model.alpha_beta)))