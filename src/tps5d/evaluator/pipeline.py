"""One-block patient evaluation from DICOM through the extractor (Route B).

From a per-patient manifest to the `Strategy` records of the allocator, for a
course delivered on the planning anatomy: every row is block 0. The steps are
the design path of evaluator 4 and 11 restricted to one block, so there is no
registration, no `warp_bed` and no `sum_bed`:

    manifest row -> discover_and_load (dose, plan, structure set)
    -> consistency checks (UIDs, frame of reference)
    -> ROI masks through the mapping file, on the dose grid
    -> BED per fraction count (compute_bed, n_b = n_fx)
    -> equivalent dose at each model's reference fractionation, once
    -> registry.evaluate on the voxels of the ROI

A multi-block course (several rows with block_index > 0) is refused: its
accumulation is the composition driver of review item G-5, which this module
is the first step of and does not replace.

**Working grid (X5, open).** The masks are rasterised on the grid of the dose
and the dose is not resampled, so no interpolation sits upstream of the
result. The grid is recorded in the provenance table as an assumption. A
contour that extends beyond the dose grid is refused by
`adapters.extract_roi_mask`; padding the dose with zeros is not done here,
because dose outside a calculation grid is unknown and not zero.

Gy and the dose convention: `ingest_dose` returns dose per fraction (a plan
dose is divided by `n_fx`), `compute_bed` takes dose per fraction and the
fraction count of the segment.

The result is the voxel-wise gEUD route. Route A (`dvh_route.py`, RayStation's
own DVH) computes the same nominal NTCP by independent means, so a difference
beyond the DVH sampling width localises a rasterisation, unit or axis problem
(extractor 14 X9, X10; evaluator 11.4). Nothing here has been run on a real
export.
"""

import os

import numpy as np

from tps5d.core.schema import ARM_OF, BlockPlan, Strategy
from tps5d.extractor import adapters, ingest
from tps5d.extractor.manifest import (check_dose_scale, check_manifest, discover_and_load,
                                      read_manifest)
from tps5d.extractor.provenance import (ProvenanceRecord, ProvenanceTable, mask_method_record)
from tps5d.extractor.records import WorkingGrid
from tps5d.extractor.roi_mapping import load_roi_mapping, resolve_dicom_name

from .compose import bed_to_eqd, compute_bed
from .registry import evaluate

LKB_LIKE = ('lkb', 'rseriality')


def dose_grid(dose) -> WorkingGrid:
    """The working grid of the run: the grid of the dose, unchanged."""
    return WorkingGrid(origin = tuple(float(v) for v in dose.origin),
                       spacing = tuple(float(v) for v in dose.spacing),
                       grid_size = tuple(int(v) for v in dose.gridSize))


def evaluate_patient(manifest_path, models, mapping, *, pid, tau0_min, scheme = 'std',
                     target = None, table = None, search_dir = None):
    """Strategy records of one patient, one block, from a manifest.

    manifest_path  per-patient export manifest (extractor design 4). One row per
                   arm, all with block_index 0
    models         registry Models of a voxel-based form ('lkb', 'rseriality').
                   Their endpoint key in Strategy.ntcp is the model name
    mapping        roi_mapping.RoiMapping, TG-263 name to the RTSTRUCT name
    pid            patient identifier for the records
    tau0_min       proton occupancy per fraction (min) for every proton arm: a
                   placeholder, recorded as assumed
    target         optional canonical ROI of the target, to run the dose scale
                   check (mean dose per fraction against the row's
                   dose_per_fx_gy, extractor design 5, X9)
    table          ProvenanceTable to add to; one is created if not given

    Returns (strategies, table). XT-NA must be among the rows, as the locked
    reference. Raises on a row with block_index > 0, on two rows for one arm
    (give one manifest per candidate configuration), on a logistic model, and on
    anything the extractor checks refuse.
    """
    rows = read_manifest(manifest_path)
    table = table if table is not None else ProvenanceTable()
    for m in models:
        if m.kind not in LKB_LIKE:
            raise ValueError(f"{m.name}: form '{m.kind}' needs dose metrics, not a voxel field; "
                             f"evaluate_patient supports {LKB_LIKE}")
    multi = sorted({r.block_index for r in rows if r.block_index != 0})
    if multi:
        raise ValueError(f"{manifest_path}: blocks {multi} present. evaluate_patient handles one "
                         f"block only; the multi-block composition driver (G-5) is not built.")
    arms = [r.arm for r in rows]
    dup = sorted({a for a in arms if arms.count(a) > 1})
    if dup:
        raise ValueError(f"{manifest_path}: more than one row for arm(s) {dup}; use one manifest "
                         f"per candidate configuration")
    unsupported = sorted(set(arms) - {'XT-NA', 'PT-NA'})
    if unsupported:
        raise ValueError(f"{manifest_path}: arms {unsupported} are not built by this driver "
                         f"(adapted arms need adaptation time parameters that are not defined)")
    if 'XT-NA' not in arms:
        raise ValueError(f"{manifest_path}: the reference arm XT-NA is required")

    loaded = {(r.plan_uid, r.block_index): discover_and_load(r, search_dir = search_dir) for r in rows}
    check_manifest(rows, loaded)
    # Resolve every ROI name before any dose work, so that an unmapped or absent
    # structure fails here and not midway (evaluator design 8, engine contract).
    for row in rows:
        struct = loaded[(row.plan_uid, row.block_index)][2]
        for roi in sorted({m.roi for m in models} | ({target} if target else set())):
            resolve_dicom_name(struct, roi, mapping)
    table.update(ProvenanceRecord(key = f"mapping:{pid}", kind = 'assumed',
                                  source = "ROI mapping file (extractor design 9), set by hand",
                                  content_hash = mapping.content_hash))

    strategies = []
    for row in rows:
        dose, plan, struct = loaded[(row.plan_uid, row.block_index)]
        n_fx = row.fx_scheme[0]
        grid = dose_grid(dose)
        key = f"{pid}/{row.arm}"
        table.update(ingest.dose_header_record(f"dose:{key}/header",
                                               ingest.read_dose_header(row.path), n_fx_divided = n_fx))
        table.update(mask_method_record(f"mask:{key}", adapters.ROI_BINARIZATION_THRESHOLD,
                                        adapters.ROI_RASTER_PRECISION))
        table.update(ProvenanceRecord(
            key = f"grid:{key}", kind = 'assumed',
            source = "X5: masks rasterised on the dose grid, dose not resampled; one block",
            content_hash = grid.content_hash()))

        if target is not None:
            tmask = adapters.extract_roi_mask_by_canonical_name(struct, target, mapping = mapping, grid = grid)
            sel = np.asarray(tmask.imageArray, dtype = bool)
            check_dose_scale(row, float(np.asarray(dose.imageArray)[sel].mean()))

        ntcp = {}
        beds = {}
        for m in models:
            if m.alpha_beta not in beds:
                beds[m.alpha_beta] = compute_bed(dose, n_b = n_fx, alpha_beta = m.alpha_beta)
            field = bed_to_eqd(beds[m.alpha_beta], m.alpha_beta, d_ref = m.d_ref, n_ref = m.n_ref)
            mask = adapters.extract_roi_mask_by_canonical_name(struct, m.roi, mapping = mapping, grid = grid)
            sel = np.asarray(mask.imageArray, dtype = bool)
            if not sel.any():
                raise ValueError(f"{key}: the mask of {m.roi!r} is empty on the dose grid")
            ntcp[m.name] = evaluate(m, eqd2_dose = np.asarray(field.imageArray, dtype = float)[sel])

        modality, adapted = next(k for k, v in ARM_OF.items() if v == row.arm)
        if modality == 'pt':
            table.update(ProvenanceRecord(key = f"tau_pt:{key}", kind = 'assumed',
                                          source = "placeholder occupancy per proton fraction, not measured",
                                          content_hash = f"{tau0_min:g}"))
        strategies.append(Strategy(
            pid = pid, sid = row.arm, modality = modality, n_fx = n_fx,
            tau_pt = float(tau0_min) if modality == 'pt' else 0.0, ntcp = ntcp, scheme = scheme,
            adapted = adapted, baseline = row.arm == 'XT-NA',
            block_plans = [BlockPlan(block_index = 0, role = 'planned', source_image = 'pCT',
                                     dose_image = 'pCT')]))
    return strategies, table


def load_mapping(path):
    """Convenience: load_roi_mapping, so a caller needs one import."""
    return load_roi_mapping(path)
