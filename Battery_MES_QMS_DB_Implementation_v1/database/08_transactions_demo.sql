-- Battery MES+QMS | 08_transactions_demo.sql
-- 演示事务原子性。请在测试库执行，示例最后 ROLLBACK，不保留修改。

BEGIN;
UPDATE mes_production_order
SET order_status='RELEASED'
WHERE order_id='ORDER-DEMO-001' AND order_status='CREATED';

-- 检查更新行数/当前状态
SELECT order_id,order_status FROM mes_production_order
WHERE order_id='ORDER-DEMO-001';

ROLLBACK;

-- 第二段：正式提交演示（确认使用测试库后，取消注释执行）
-- BEGIN;
-- UPDATE mes_production_order SET order_status='RELEASED'
-- WHERE order_id='ORDER-DEMO-001' AND order_status='CREATED';
-- COMMIT;

-- 并发测试必须使用两个独立客户端/会话：
-- Session A:
-- BEGIN;
-- UPDATE mes_production_order SET order_status='RELEASED'
-- WHERE order_id='ORDER-DEMO-001';
-- SELECT pg_sleep(10);
-- COMMIT;
--
-- Session B（A 尚未提交时执行）:
-- BEGIN;
-- UPDATE mes_production_order SET order_status='PROD'
-- WHERE order_id='ORDER-DEMO-001';
-- COMMIT;
--
-- 记录 Session B 的等待时间、最终状态及是否出现状态机异常。
-- 隔离级别演示：
-- SHOW transaction_isolation;
-- SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
-- SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;
