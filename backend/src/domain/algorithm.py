"""Transfer one meter through a rank-normal coordinate into reference lux."""
from collections import defaultdict

import numpy as np
from scipy.special import ndtri

from src.domain.numeric import number


def normal_grid(samples, tail_floor):
    ordered = np.sort(samples)
    values, counts = np.unique(ordered, return_counts=True)
    if len(values) < 8:
        raise ValueError("Each meter must have at least eight distinct training settings.")
    mass_mid = (np.cumsum(counts) - counts / 2) / len(ordered)
    scores = ndtri(np.clip(mass_mid, tail_floor, 1 - tail_floor))
    # Tails clipped to the same normal score share one median calibration knot.
    distinct, reverse = np.unique(scores, return_inverse=True)
    knots = np.array([np.median(values[reverse == i]) for i in range(len(distinct))])
    return knots, distinct


def evaluate(rows, params):
    sites = defaultdict(list)
    for row in rows:
        sites[row["gallery"]].append(row)
    records = []
    transfers = {}
    errors = []
    outside = 0
    for site, readings in sorted(sites.items()):
        # Interleave the calibration sweep by meter reading and remove one in five.
        ordered = sorted(readings, key=lambda row: (row["local_lux"], row["id"]))
        if len(ordered) < 20:
            raise ValueError(f"Gallery {site} requires 20 paired meter and reference readings.")
        fit = [row for i, row in enumerate(ordered) if i % 5 != 2]
        test = [row for i, row in enumerate(ordered) if i % 5 == 2]
        meter_x, meter_z = normal_grid([row["local_lux"] for row in fit], params.tail_floor)
        ref_x, ref_z = normal_grid([row["reference_lux"] for row in fit], params.tail_floor)
        transfers[site] = {
            "local_lux_knots": list(map(number, meter_x)),
            "local_gaussian_knots": list(map(number, meter_z)),
            "reference_lux_knots": list(map(number, ref_x)),
            "reference_gaussian_knots": list(map(number, ref_z)),
            "calibration_rows": len(fit),
            "holdout_rows": len(test),
        }
        for row in test:
            local = row["local_lux"]
            score = np.interp(local, meter_x, meter_z)
            aligned = np.interp(score, ref_z, ref_x)
            residual = aligned - row["reference_lux"]
            out = bool(local < meter_x[0] or local > meter_x[-1])
            outside += out
            errors.append(abs(residual))
            records.append({
                "id": row["id"], "gallery": site,
                "aligned_reference_lux": number(aligned), "gaussian_rank": number(score),
                "reference_lux": row["reference_lux"], "error_lux": number(residual),
                "outside_calibration": out, "review": bool(out or abs(residual) > 10),
            })
    return {
        "metrics": {
            "holdout_reference_mae_lux": number(np.mean(errors)),
            "holdout_outside_count": outside,
            "calibrated_galleries": len(transfers),
        },
        "diagnostics": {"galleries": transfers, "quantile_tail_floor": params.tail_floor},
        "records": records,
    }
