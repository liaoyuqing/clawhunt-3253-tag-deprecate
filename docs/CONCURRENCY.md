# 并发与锁边界（3253）

## 锁顺序

- `deprecate_tag`：先对父标签行 `SELECT ... FOR UPDATE`，再对直接子标签行 `FOR UPDATE`；两者都在同一事务内。若同请求 `migrate_references=true`，迁移也在该事务内完成。
- 子标签查询按 `ORDER BY sort_order, name` 固定顺序（`app/service.py` 的 `_children`）。不是按 id，但同一父标签的所有停用请求都先争同一父行，因此子行拿到锁的顺序不会造成交叉等待。
- `migrate_references`（补迁/重试）：先锁源标签行，再读替代标签；同一标签的停用/迁移入口都走 `_lock_timeout_guard`。
- 新建对象选标签（`create_tagged_object`）与引用绑定（`create_tag_reference`）都走 `assert_tags_selectable`：`tag_ids` 按 `id` 排序后一次性 `FOR UPDATE`，与停用路径的父行锁不构成反向顺序。

## 唯一部分索引：最终防线

- `uq_tag_references_active`：`(tag_id, object_type, object_id) WHERE deleted_at IS NULL`，PostgreSQL 部分唯一索引。
- 任何并发路径只要产生同一标签下同一对象的第二条 active 引用，数据库就报 `IntegrityError`，事务回滚；正确性不依赖应用层“先查后写”的时序。
- 历史行 `deleted_at IS NOT NULL` 不受该索引约束；迁移合并时源行原样保留（仍 active，仍挂在旧标签），因此不会与目标标签的同对象引用冲突。
- 标签自身还有 `(org_id, parent_id, name) WHERE deleted_at IS NULL` 且 `NULLS NOT DISTINCT` 的唯一索引，防止并发建同名标签。

## 锁等待与 503

- `_set_lock_timeout` 只在 PostgreSQL 方言执行 `SET LOCAL lock_timeout = '3000ms'`；SQLite 离线路径跳过。
- 等待超过 3s 时 PostgreSQL 报 `55P03`（或驱动文本 `lock timeout` / `canceling statement`），`_lock_timeout_guard` 转 **503 `tag_locked`**，带 `retry_after_ms=1000` 与「标签正被其他操作占用，请稍后重试」。
- 超时发生在 `FOR UPDATE` 阶段，停用字段尚未写入、批量 UPDATE 尚未执行，事务未提交；`get_session` 关闭会话时回滚，无副作用。
- 其他 `OperationalError` 不吞，按 500 处理；`SET LOCAL` 只影响当前事务/连接。

## 批量迁移

- `_move_references` 先读源标签 active 引用和目标标签自然键集合；命中目标自然键的源行完全不动、只计入 merged，其余改挂 `tag_id`（moved）。
- 每 500 条一批 `UPDATE ... WHERE id IN (...)`，避免单条 SQL 参数过多；所有批次与标签 `replacement_id` 更新在同一事务，任一步异常整体回滚。迁移可随停用同请求执行（`migrate_references=true`），也可停用后调用 `migrate-references` 补迁；默认停用本身不触碰引用行。
- 两处 `UPDATE` 都带 `.execution_options(synchronize_session=False)`：不同步 ORM identity map，避免大批量对象失效与额外 SELECT；调用方 commit 后再 `refresh` 标签。
- 判重键固定为 `(object_type, object_id)` 自然键；引用行 id 只用于 UPDATE 定位，不参与判重，merged 不产生任何写操作。

## 失败路径

1. 校验失败（已停用/有 active 子标签/替代标签非法）→ 4xx，不写任何行。
2. 取锁超时 → 503，事务回滚，标签仍 active，引用不变。
3. 批量 UPDATE 或 commit 抛错 → 事务回滚；不会出现“标签已停用但引用只迁移一半”。
4. 并发重复 active 引用 → 唯一索引 `IntegrityError` 回滚，由调用方得到错误；不会静默写偏。

## 复跑

```bash
docker compose up -d --wait
PGHOST=127.0.0.1 PGPORT=5432 PGUSER=postgres PGPASSWORD=postgres PGDATABASE=postgres \
  python -m alembic upgrade head
PGHOST=127.0.0.1 PGPORT=5432 PGUSER=postgres PGPASSWORD=postgres PGDATABASE=postgres \
  python -m pytest -q -m pg
```
