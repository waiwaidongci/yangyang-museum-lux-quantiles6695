"""Input contract for 展柜光照标尺对齐."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-museum-lux-quantiles'
TITLE = '展柜光照标尺对齐'
METHOD = '秩高斯分位变换'
TEAM = '鹤汀民俗博物馆三个展厅的布展计量组'
WORKFLOW = '换展时三个展厅各用一台表，移动参考表每个灯档同步测点。单比例换算无法处理老表的非线性，舍入造成重复读数，高低端越界容易被外推掩盖。'
DOWNSTREAM = '交接每厅可复用的分位结点、共同照度标尺、留出比对误差和外量程测点。'
RESOURCE = 'gallery-lux-pairs'
SAMPLE_FILE = 'gallery-lux-transfer-n32.csv'
MIN_ROWS = 35


PRIMARY_OUTPUT = 'aligned_reference_lux'


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    gallery: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    local_lux: float = Field(ge=0, le=1500)
    reference_lux: float = Field(ge=0, le=1500)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    tail_floor: float = Field(0.005, ge=0.001, le=0.1)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows
