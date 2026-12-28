-- PostgreSQL 已发布库增量。先备份并暂停流量，仅旧库执行一次，新库直接应用整库结构。
BEGIN;
CREATE TABLE gw_candidate (
    id VARCHAR(36) PRIMARY KEY,
    shop_id VARCHAR(100) NOT NULL,
    version INTEGER NOT NULL,
    secret_ref VARCHAR(64) NOT NULL,
    source VARCHAR(16) NOT NULL,
    models JSON NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    remaining INTEGER NOT NULL,
    status VARCHAR(16) NOT NULL,
    gate_run VARCHAR(96),
    created_at FLOAT NOT NULL,
    expires_at FLOAT NOT NULL
);
COMMENT ON TABLE gw_candidate IS '仅授权评测服务使用的限时模型候选及生产签收凭证';
COMMENT ON COLUMN gw_candidate.id IS '随机候选编号，不能代替服务鉴权';
COMMENT ON COLUMN gw_candidate.shop_id IS '候选归属店铺';
COMMENT ON COLUMN gw_candidate.version IS '创建候选时锁定的网关策略版本';
COMMENT ON COLUMN gw_candidate.secret_ref IS '部署白名单凭据别名，不存明文';
COMMENT ON COLUMN gw_candidate.source IS '冻结的模型通道';
COMMENT ON COLUMN gw_candidate.models IS '轻量和专业两个逻辑档位到物理模型的映射';
COMMENT ON COLUMN gw_candidate.fingerprint IS '部署身份摘要，不包含凭据内容';
COMMENT ON COLUMN gw_candidate.remaining IS '剩余可准入次数，耗尽后只能签收或撤销';
COMMENT ON COLUMN gw_candidate.status IS '活动、撤销或已发布；活动候选另按时限和余量判断可用性';
COMMENT ON COLUMN gw_candidate.gate_run IS '通过签收的评测运行号，未发布为空';
COMMENT ON COLUMN gw_candidate.created_at IS '候选创建时间，Unix 秒';
COMMENT ON COLUMN gw_candidate.expires_at IS '禁止新评测及首次签收的时间，Unix 秒';
-- 控制台按店铺倒序查看最近一百条候选，主键不能服务该查询。
CREATE INDEX gw_candidate_shop_time ON gw_candidate (shop_id, created_at);
COMMIT;
-- 回退前停止网关入口与评测任务，备份策略和候选证据。旧程序无强签收保护，禁止直接恢复对外流量。
-- 保留该增量表及策略 JSON，版本回退无需删除数据。恢复新版后核对节点签收和部署指纹再开流量。
