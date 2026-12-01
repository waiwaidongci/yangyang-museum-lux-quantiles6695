"""Sample observations for the documented workflow."""
import numpy as np


def observation(i, rng):
    site = i % 3
    step = i // 3
    reference = 18 + step * 4.8 + rng.normal(0, 0.65)
    local = 5 + (0.75 + 0.17 * site) * reference + (0.00045 + 0.00008 * site) * reference ** 2
    return {
        "gallery": ("weaving", "ceremony", "tools")[site],
        "local_lux": round(local + rng.normal(0, 0.28), 1),
        "reference_lux": reference,
    }


def sample_rows():
    rng = np.random.default_rng(752)
    rows = []
    for i in range(180):
        fields = observation(i, rng)
        values = {key: value.item() if isinstance(value, np.generic) else value for key, value in fields.items()}
        rows.append({"id": f"museum-lux-{i + 1:03d}", **values})
    return rows
