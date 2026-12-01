"""Handoff criterion for 展柜光照标尺对齐."""


RULE = {"metric": 'holdout_reference_mae_lux', "operator": '<=', "threshold": 10,
        "success_action": 'publish_gallery_meter_transfer', "fallback_action": 'repeat_lux_meter_sweep'}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value <= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
