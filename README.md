# 展柜光照标尺对齐

鹤汀民俗博物馆三个展厅的布展计量组的纯后端工作流。换展时三个展厅各用一台表，移动参考表每个灯档同步测点。单比例换算无法处理老表的非线性，舍入造成重复读数，高低端越界容易被外推掩盖。交接每厅可复用的分位结点、共同照度标尺、留出比对误差和外量程测点。

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18271/healthz
curl --fail http://127.0.0.1:18271/api/workflow
```

直接访问 API 使用端口 19271，通过网关使用 18271，PostgreSQL 映射至 17771。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `gallery-lux-transfer-n32.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-museum-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/gallery-lux-pairs` 定位 `gallery-lux-transfer-n32.csv`。自有批次通过 `POST /api/gallery-lux-pairs` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 秩高斯分位变换 指标 `holdout_reference_mae_lux`。门槛为 ≤ 10，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18271/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-museum-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 业务发布接口

审批通过后，`GET /api/runs/{id}/release/lighting-scale` 发布展柜光照标尺对齐的交接结果，主字段为 `aligned_reference_lux`。
参数 `mode=all|routine|review` 用于筛选，`limit` 和 `offset` 用于分页。可通过 `fields=id,aligned_reference_lux` 选择交付字段。
按 `gallery` 返回分组数量和复核数，可把 `group_totals` 中的键传给 `group` 取得组内分页。
响应包含原始观测批次 SHA-256，便于下游追踪。

## 巡展借表接入

巡展借入的表要把读数换算成本馆照度。`POST /api/meter-transfers` 提交同点配对的分段标尺，逐段沿已接入的标尺换算到本馆参考表：

- 每次换算消耗一段标尺，只用获批交接的分位结点，两端可双向换算。
- 同一物理表在一条路上只能经过一次，绕回同一块表的路整条舍弃。
- 任一段读数超出该段标定范围，整条路舍弃；若所有路都被舍弃则不接入，状态为 `out_of_range` 或 `unreachable`。
- 获批标尺照常经 `GET /api/runs/{id}/release/lighting-scale` 单独交接，接入与否不影响原交接。
- 同一读数若可走两条路，一条低于 `warning_lux`、另一条在警戒线上或以上，就暂缓接入（`deferred`），借表沿用原路；`decisions[].blocking.routes` 给出拦住接入的两条路。
- 支持 `supersede=true` 覆盖同一配对的旧标尺；`Idempotency-Key` 重试返回原结果，不重复接入。
- 多份标尺并发接入按提交顺序串行评估，后到的一批计入此前已接入（含已获批运行交接）的标尺。

`GET /api/meter-transfers/{id}` 回读每个候选的 `status`、`usable_intervals`（可用读数区间）和 `blocking`（拦住接入的两条路）。
请求结构见 `/api/workflow` 的 `meter_transfer` 字段。配对至少 8 个同点读数，字段范围见该处的 JSON Schema。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `gallery` | 类别字符串 |
| `local_lux` | 0–1500 |
| `reference_lux` | 0–1500 |

调优字段为 `tail_floor`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛、借表换算和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

`backend/tests/` 覆盖借表换算的纯逻辑与接入流程。在 `backend/` 执行 `python -m pytest tests` 运行。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
