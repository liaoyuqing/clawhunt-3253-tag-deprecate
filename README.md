# 标签停用与引用检查服务（taxonomy tags deprecation）

FastAPI + SQLAlchemy 2 + Alembic + PostgreSQL 16 实现的标签中心子模块：标签停用、停用前引用统计、引用绑定、停用后新引用/新对象选用拦截、既有引用保留并标记 deprecated、显式一键迁移引用、子标签冲突保护、写接口网关联署。

> **PR 等价形态**：本仓库的上游私有仓库不可用，因此本单的全部变更直接以 `main` 分支内容交付，等同于一个已合并的 PR：`main` 包含建表迁移、领域服务、HTTP 路由、79 条测试（39 条真实 PG16 + 40 条离线）与 evidence 原始输出。评审可按 PR 的方式逐文件 review `git show --stat HEAD`。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/taxonomy/tags` | 新建标签（同一父节点下名称唯一；父标签已停用时 409） |
| GET | `/api/taxonomy/tags` | 列表，支持 `status` / `parent_id` 过滤 |
| GET | `/api/taxonomy/tags/{id}` | 详情，含 `deprecated` 标记与 `replacement_id` |
| GET | `/api/taxonomy/tags/{id}/references` | **停用前引用统计**：`total`、`by_object_type`、`items`（`?limit=1..100`，默认 20；`truncated` 标记截断）、子标签、阻断项、`can_deprecate` |
| POST | `/api/taxonomy/tags/{id}/references` | 在本单标签域绑定对象引用：`{object_type, object_id}`，成功 201。`object_type` 仅 `member_company` / `knowledge_article`；已停用标签 422 `tag_deprecated`，重复 active 引用 409 `reference_exists`，非法类型 422 `invalid_object_type` |
| POST | `/api/taxonomy/tags/{id}/deprecate` | 停用：`{reason, replacement_id?, migrate_references?}`。默认 `migrate_references=false`，只改标签行、引用零变更，返回 `references_retained`、`replacement_id`、`children` 与 `migration.endpoint`；为 `true` 时必须带 `replacement_id`，同事务迁移并返回 `migration.moved/merged`。有未停用子标签返回 409；锁等待超 3s 返回 503 `tag_locked`（`retry_after_ms=1000`） |
| POST | `/api/taxonomy/tags/{id}/migrate-references` | **显式**一键迁移：`{replacement_id}`；标签必须已停用且无 active 子标签；缺替代标签 400，非停用 409 |
| POST | `/api/taxonomy/objects` | 新建对象并选用标签；选用已停用标签返回 422 `tag_deprecated` |
| GET | `/api/taxonomy/objects/{id}` | 对象详情；既有引用保留并带 `deprecated: true` |
| GET | `/healthz` | 存活与数据库探针 |

租户上下文由请求头强制校验：`X-Org-Id` 必填，缺失返回 **400 `org_required`**，不是合法 UUID 返回 **400 `invalid_org`**；`X-Site-Id` / `X-Actor-Id` 可选，格式非法分别返回 400 `invalid_site` / `invalid_actor`。校验在依赖注入阶段完成，任何路由都不会在缺少租户的情况下进入业务逻辑；所有查询都带 `org_id` 条件，跨租户既不可见也不可选用（见 `app/context.py`）。

服务默认 `APP_ENV=production`，此时 `GATEWAY_HMAC_SECRET` 必填，缺失会在 import/启动阶段直接失败（fail-closed）。配置后，`deprecate` / `migrate-references` / `objects` / `references` 四个写接口额外要求 `X-Gateway-Ts`（Unix 秒）与 `X-Gateway-Signature = HMAC-SHA256(secret, f"{org_id}:{actor_id}:{ts}")`，偏差超过 300 秒返回 **401 `gateway_signature_expired`**，缺失或签名不符返回 **401 `gateway_signature_invalid`**；只有显式 `APP_ENV=dev`/`test` 才允许无密钥启动。

## 关键语义

- **停用后拒绝新选用**：本单标签域的主路径是 `POST /api/taxonomy/tags/{id}/references`：`assert_tags_selectable` 先对标签行取 `FOR UPDATE`，任一标签 `status=deprecated` 时 422 `tag_deprecated` 并列出违规标签，引用表零新增。`POST /api/taxonomy/objects` 复用同一护栏（集成示例），同样整单拒绝，不产生半成品对象。
- **既有引用保留**：默认调用（不传 `migrate_references`）只写标签行（`status/deprecated_at/deprecated_by/deprecation_reason/replacement_id`），**不 UPDATE、不软删、不合并任何 `taxonomy_tag_references` 行**；对象的 `tag_id` 与引用统计保持原样，对象详情与引用统计返回 `deprecated: true`。
- **子标签先处理**：存在 `status=active` 且未软删除的子标签时，停用返回 409 `has_active_children`，响应带子标签列表；父标签状态保持 `active`。已 deprecated 的子标签视为已处理，不阻断；软删子标签不在 active 集合。停用响应始终带 `children:[{id,name,status}]`，调用方不靠错误码猜判据。
- **迁移可一键也可补迁**：`deprecate` 默认不迁移；若同请求传 `migrate_references=true` 与 `replacement_id`，停用与迁移在同一事务完成。也可先停用、再调 `POST /tags/{id}/migrate-references {replacement_id}` 补迁或幂等重试，便于前一轮 AC2 的「已有引用保留」与订单的「停用一键迁移」两种调用都成立。缺替代标签返回 **400 `replacement_required`**，标签未停用返回 **409 `tag_not_deprecated`**，仍有 active 子标签返回 **409 `has_active_children`**，替代标签非 active 返回 **422 `replacement_not_active`**。目标标签已引用同一自然键 `(object_type, object_id)` 时合并（源行完全不动，`tag_id` 与 `deleted_at` 均不改，仅计数 `merged`），否则改挂（`moved`）；按 500 行一批 UPDATE，所有批次与标签 `replacement_id` 更新在同一事务提交。
- **可用性**：停用/迁移在取 `FOR UPDATE` 前设置 `SET LOCAL lock_timeout='3000ms'`（仅 PostgreSQL）；PG `55P03` 或 `lock timeout` / `canceling statement` 文本统一转 **503 `tag_locked`**，带 `retry_after_ms=1000`；父行锁对并发插入的阻塞最长 3s，不会无限挂住。其他 `OperationalError` 仍 500。
- **写接口租户签名**：生产默认 fail-closed；缺 `GATEWAY_HMAC_SECRET` 服务起不来，开发/测试需显式 `APP_ENV=dev`。签名串为 `org:actor:ts`，时间窗 300 秒。读接口保持轻量，不要求签名。

## 环境要求

- Python 3.11+
- PostgreSQL **16**（真实实例；AC 验收测试不使用 sqlite / fakeredis）
- 离线测试路径 `pytest -m offline` 不需要任何数据库（SQLite in-memory，覆盖接口行为、引用保留、显式迁移、合并去重、回滚）
- 独立 schema，默认 `taxonomy_3253`；所有对象都建在该 schema 内，不污染 `public`
- 数据库连接使用标准 libpq 环境变量（`PGHOST` / `PGPORT` / `PGUSER` / `PGPASSWORD` / `PGDATABASE`），或整体覆盖 `DATABASE_URL`

## 安装

POSIX（Linux / macOS）为主路径：

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
```

`requirements.txt` 逐项 `==` 锁定；离线/覆盖率工具链（`pytest-cov`、`aiosqlite`）也随它安装，不需要额外依赖。

Windows PowerShell 对照（另开一行执行）：`py -3 -m venv .venv; .\.venv\Scripts\Activate.ps1; pip install -r requirements.txt`。

## 配置

服务只从环境变量读连接信息，仓库内没有任何凭据：

| 变量 | 含义 | 默认 |
| --- | --- | --- |
| `PGHOST` | 数据库主机 | 必填 |
| `PGPORT` | 端口 | 必填 |
| `PGUSER` | 用户 | 必填 |
| `PGPASSWORD` | 口令 | 必填 |
| `PGDATABASE` | 库名 | 必填 |
| `DATABASE_URL` | 完整连接串，设置后覆盖上面五项 | 空 |
| `TAXONOMY_SCHEMA` | schema | `taxonomy_3253` |
| `APP_ENV` | 运行环境；`production` 时强制要求网关密钥 | `production` |
| `GATEWAY_HMAC_SECRET` | 写接口网关联署密钥；生产必填 | 空 |

本地无密钥启动或手工请求时显式 `export APP_ENV=dev`；pytest（conftest）、`scripts/demo_offline.py` 与 `scripts/ac_report.py` 会自动置 `APP_ENV=test`。

`PG16_HOST` / `PG16_PORT` / `PG16_USER` / `PG16_PASSWORD` / `PG16_DB` / `PG16_SCHEMA` 仅作**向后兼容别名**：标准 libpq 变量优先，别名在对应标准变量缺失时才会被读取。

示例（口令换成自己的，勿提交）：

```bash
export PGHOST=db.example.internal PGPORT=5432 PGUSER=postgres \
       PGPASSWORD=*** PGDATABASE=taxonomy_demo TAXONOMY_SCHEMA=taxonomy_3253
```

## 一键复跑

```bash
bash scripts/verify.sh
```

四步输出依次为 `[1/4] offline tests` → `[2/4] docker compose up` → `[3/4] alembic upgrade head` → `[4/4] PostgreSQL tests + coverage`，末尾 `VERIFY_ALL_OK`。脚本用 `docker compose` 起真实 `postgres:16`，退出时 `down -v` 清库；离线 40 条不需要数据库，79 条与 94% 由后两步产出。

### 离线确定性演示

```bash
python scripts/demo_offline.py
```

固定场景不连数据库：建父/子/目标标签与两个对象 → 停用子标签（引用零变更）→ 父标签因 active 子标签 409 → 停用父标签 200 → 未停用标签迁移 409 → 缺替代标签 400 → 迁移 `moved=2` → 目标已有同对象时 `merged=1`。逐步打印 `STEP1..STEP8 OK`，末尾 `DEMO_ALL_OK`，退出码 0。原始输出见 `evidence/10-demo-offline.log`。

## 分步复跑

```bash
git clone https://github.com/liaoyuqing/clawhunt-3253-tag-deprecate.git
cd clawhunt-3253-tag-deprecate
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

export PGHOST=<db-host> PGPORT=5432 PGUSER=postgres PGDATABASE=taxonomy_demo
export PGPASSWORD='***'          # 运行时注入，勿提交；TAXONOMY_SCHEMA 默认 taxonomy_3253

# A. 零数据库路径（SQLite in-memory，可在任何机器上先跑）
python -m pytest -q -m offline        # 40 passed：AC1/AC2/AC3 接口行为 + 引用绑定 + 引用保留 + 一键/补迁 + 合并/唯一性/回滚 + org 头校验 + 锁超时 503 + 网关 fail-closed/签名
python scripts/selfcheck_offline.py   # 不连库：SELFCHECK 16/16 PASS，DDL 4/4 PASS
python scripts/demo_offline.py        # 8 步固定演示，输出 DEMO_ALL_OK（不连库）

# B. 真实 PostgreSQL 16 路径（覆盖事务、行锁、真实部分唯一索引）
python scripts/db_version.py          # 库/schema/服务端版本/表清单
python scripts/reset_test_schema.py   # 仅首次或确需清库：TAXONOMY_ALLOW_RESET=1 python scripts/reset_test_schema.py
python -m alembic upgrade head        # 建表，输出 Running upgrade -> 0001
python -m pytest -q -m pg             # 39 passed（真实 PG16）
python -m pytest -q                   # 79 passed（39 PG + 40 offline）
python -m pytest -q --cov=app --cov-report=term-missing   # TOTAL 94%
python scripts/ac_report.py           # 7/7 checks passed，写 docs/checks/ac-states.log
```

### Docker Compose（真实 PG16）

```bash
docker compose up -d --wait
export PGHOST=127.0.0.1 PGPORT=5432 PGUSER=postgres PGPASSWORD=postgres PGDATABASE=postgres
python -m alembic upgrade head
python -m pytest -q -m pg
```

CI 见 `.github/workflows/ci.yml`：`offline` job 与带 `postgres:16` service 的 `pg` job 各跑一遍。锁顺序、唯一部分索引作为最终防线、`lock_timeout=3s`/503 与回滚路径见 `docs/CONCURRENCY.md`。

计数口径：`-m offline` 为 40 selected / 39 deselected，`-m pg` 为 39 selected / 40 deselected，全量为 79 passed（40+39）；deselected 是未选中，不是失败。

Windows 对照：把 `. .venv/bin/activate` 换成 `.\.venv\Scripts\Activate.ps1`，环境变量换成 `$env:PGHOST='<db-host>'; $env:PGPORT='5432'; $env:PGUSER='postgres'; $env:PGPASSWORD='***'; $env:PGDATABASE='taxonomy_demo'`，其余命令相同。

PowerShell 一键复跑全部证据（输出写入 `evidence/`，每份末尾带 `EXIT_CODE=`）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/run_evidence.ps1
```

重建测试 schema（仅在确需清库时）：`TAXONOMY_ALLOW_RESET=1 python scripts/reset_test_schema.py`。

证据日志脱敏与自查：`scripts/sanitize_evidence.py` 会把绝对路径归一为 `<repo>` / `<venv>`，并剥离数据库主机、端口、`PG*` 环境变量、口令、`postgresql+psycopg://` 连接串以及 traceback 中打印的环境变量；输出见 `evidence/06-sanitize-paths.log`。证据目录另跑一次敏感信息自查（无命中时 `git grep` 退出码为 1，实测输出见 `evidence/08-secret-scan.log`）：

```bash
git grep -n -i -E 'password|PGPASSWORD|postgresql\+psycopg|traceback' -- evidence ':!evidence/08-secret-scan.log'
```

## 目录

```text
app/                 FastAPI 应用：config / db / models / schemas / context / service / api / main
alembic/             迁移环境与 0001 版本（三张表 + 约束 + 部分唯一索引）
tests/               79 条测试：AC1 引用绑定/对象选用拦截、AC2 引用保留、AC3 子标签 409、一键/补迁、校验、租户隔离、网关 fail-closed 与签名；test_offline_api.py + test_offline_migrate.py 为 40 条零数据库用例
scripts/             版本探针、schema 重建、AC 检查表、证据生成、日志路径归一、demo_offline.py、verify.sh
evidence/            真实运行原始输出（命令 + 输出 + EXIT_CODE），绝对路径已归一为 <repo> / <venv>，主机/端口/口令已脱敏；08 为敏感信息自查，10 为离线 8 步演示
docs/checks/         AC 状态检查表
docs/CONCURRENCY.md  锁顺序、唯一部分索引最终防线、3s 超时/503 与回滚路径
docker-compose.yml   postgres:16 + pg_isready healthcheck，一条命令起真实库
.github/workflows/  CI：offline job 与带 postgres:16 service 的 pg job
```

## 与验收项的对应

| AC | 实现位置 | 测试 |
| --- | --- | --- |
| AC1 停用后新建对象选用被拒 | `app/service.py: create_tagged_object` | `tests/test_ac1_selection_guard.py`（7 条） |
| AC2 既有引用保留且返回 deprecated | `app/service.py: deprecate_tag / tag_view / get_tagged_object / reference_stats` | `tests/test_ac2_references_preserved.py`（5 条） |
| AC3 有未处理子标签返回 409 | `app/service.py: deprecate_tag` | `tests/test_ac3_children_guard.py`（7 条） |
| 引用一键迁移 | `app/service.py: _move_references / migrate_references` | `tests/test_migration.py`（5 条）+ `tests/test_offline_migrate.py`（7 条离线） |

`evidence/03-pytest.log` 为真实 PG16 的 39 passed 原始输出，`evidence/04-coverage.log` 为全量 79 passed 与覆盖率，`evidence/09-offline-api.log` 为清空全部数据库变量后的 40 passed（零数据库路径），`evidence/10-demo-offline.log` 为确定性 8 步演示（`DEMO_ALL_OK`），`evidence/05-ac-states.log` 为逐条 AC 的 PASS 表，`evidence/02-alembic-upgrade.log` 为 `Running upgrade -> 0001` 的真实迁移输出，`evidence/07-offline-selfcheck.log` 为离线自检 16/16 PASS + DDL 4/4 PASS，`evidence/08-secret-scan.log` 为证据目录敏感信息 grep 的实测输出（无命中，`EXIT_CODE=1`）。

## 说明

- `taxonomy_tags` 上 `(org_id, parent_id, name)` 唯一索引使用 `NULLS NOT DISTINCT` + `WHERE deleted_at IS NULL`，根标签同名也会被拦。
- 停用状态有 CHECK 约束：`status='deprecated'` 必须与 `deprecated_at IS NOT NULL` 一致，避免半停用状态。
- 引用表 `(tag_id, object_type, object_id) WHERE deleted_at IS NULL` 部分唯一索引保证同一标签下同一对象只有一条 active 引用；迁移合并按 `(object_type, object_id)` 自然键判重，命中时源行原样保留，引用行 id 只用于批量 `UPDATE ... WHERE id IN`，不参与判重。
- **边界分层**：`NULLS NOT DISTINCT` 是 PostgreSQL 专有语义，SQLite 不支持。离线用例把引用表唯一索引显式重建为 SQLite 部分唯一索引（`WHERE deleted_at IS NULL`），验证去重与历史行放行；PG 专有 DDL 由 `scripts/selfcheck_offline.py` 用 PostgreSQL 方言编译断言（`DDL 4/4 PASS`），并在 `tests/test_migration.py` 的真实 PG16 用例中覆盖。因此离线测试是快速回归，不替代 AC 的 PG 证据。
