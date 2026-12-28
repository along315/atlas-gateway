"""按店铺隔离的网关策略、配额及可核查的生命周期记录。"""

import os
import time
from datetime import UTC, datetime
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import JSON, Float, Index, Insert, String, UniqueConstraint, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from .core import Actor, Base, audit

MODELS = ("atlas-auto", "atlas-lite", "atlas-pro")
TOOLS = {"product_lookup": "R1", "request_handoff": "R2", "approve_handoff": "R3"}
PRICE_VERSION = "synthetic-usd-v1"
UNPRICED = "unconfirmed"


def uid() -> str:
    """无参生成不含业务信息的 UUID 字符串，返回 str，无业务异常。"""
    return str(uuid4())


def iso(epoch: float | None) -> str | None:
    """将可空秒时间戳 epoch 转为 UTC 字符串或空值，越界抛 OverflowError。"""
    return datetime.fromtimestamp(epoch, UTC).isoformat() if epoch is not None else None


class Policy(Base):
    """店铺路由及配额策略，兼作短事务互斥行，不在网络调用期间持锁。"""

    __tablename__ = "gw_policy"
    shop_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    version: Mapped[int]
    config: Mapped[dict] = mapped_column(JSON)
    health: Mapped[dict] = mapped_column(JSON)


class Snapshot(Base):
    """策略的只追加快照，不含上游凭据或注入故障。"""

    __tablename__ = "gw_snapshot"
    shop_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    reason: Mapped[str]
    policy: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[float] = mapped_column(default=time.time)


class Credential(Base):
    """虚拟密钥只保存高熵令牌摘要，限制到单店及指定逻辑模型。"""

    __tablename__ = "gw_key"
    __table_args__ = (Index("gw_key_shop", "shop_id", "active"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    shop_id: Mapped[str]
    name: Mapped[str]
    digest: Mapped[str] = mapped_column(String(64), unique=True)
    model: Mapped[str]
    active: Mapped[bool] = mapped_column(default=True)


class Counter(Base):
    """每个配额对象只保留当前自然分钟和自然月的计数，过窗按需归零。"""

    __tablename__ = "gw_counter"
    shop_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    subject: Mapped[str] = mapped_column(String(180), primary_key=True)
    minute: Mapped[int]
    month: Mapped[int]
    rpm_used: Mapped[int]
    monthly_used: Mapped[int]


class Call(Base):
    """一笔准入对应一条账单，区分路由重试、失败、模型用量和策略版本。"""

    __tablename__ = "gw_call"
    __table_args__ = (
        UniqueConstraint("shop_id", "principal", "request_key"),
        Index("gw_shop_calls", "shop_id", "created_at"),
        Index("gw_pending_calls", "shop_id", "status", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    shop_id: Mapped[str]
    principal: Mapped[str]
    request_key: Mapped[str | None]
    version: Mapped[int]
    scene: Mapped[str]
    requested: Mapped[str]
    model: Mapped[str]
    provider: Mapped[str] = mapped_column(default="")
    status: Mapped[str] = mapped_column(default="pending")
    reason: Mapped[str] = mapped_column(default="")
    cost_cents: Mapped[int] = mapped_column(default=0)
    price_version: Mapped[str] = mapped_column(default=PRICE_VERSION)
    tokens: Mapped[int] = mapped_column(default=0)
    fallback: Mapped[bool] = mapped_column(default=False)
    attempts: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[float] = mapped_column(Float, default=time.time)


class Event(Base):
    """脱敏的故障、探测、拦截与策略事件，可按请求号定位。"""

    __tablename__ = "gw_event"
    __table_args__ = (Index("gw_shop_events", "shop_id", "created_at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    shop_id: Mapped[str]
    kind: Mapped[str]
    provider: Mapped[str]
    detail: Mapped[str]
    call_id: Mapped[str | None]
    created_at: Mapped[float] = mapped_column(default=time.time)


class Memory(Base):
    """结构化槽位和经压缩的短期上下文，主键与身份同时绑定。"""

    __tablename__ = "gw_memory"
    shop_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    slots: Mapped[dict] = mapped_column(JSON)
    history: Mapped[list] = mapped_column(JSON)
    revision: Mapped[int]


class MemoryClock(Base):
    """只保留用户写入代次，删除后不让旧编辑器恢复已经清除的内容。"""

    __tablename__ = "gw_memory_clock"
    shop_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    revision: Mapped[int]


class Projection(Base):
    """可整体清除的检索缓存，和记忆主记录在同一事务中维护。"""

    __tablename__ = "gw_projection"
    shop_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    values_json: Mapped[list] = mapped_column(JSON)


class Erasure(Base):
    """不保留被删除内容的删除凭证，只列出清除数量和审计例外。"""

    __tablename__ = "gw_erasure"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    shop_id: Mapped[str]
    user_id: Mapped[str]
    deleted: Mapped[int]
    cached: Mapped[int]
    retained: Mapped[list] = mapped_column(JSON)
    created_at: Mapped[float] = mapped_column(default=time.time)


class Product(Base):
    """每店独立的协议演示商品目录，仅暴露可公开的商品信息。"""

    __tablename__ = "gw_product"
    shop_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    product_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str]
    service: Mapped[str]


class Comparison(Base):
    """保留同批输入在不同模型下的独立评测和外部放行依据。"""

    __tablename__ = "gw_comparison"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    shop_id: Mapped[str]
    result: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[float] = mapped_column(default=time.time)


def insert_for(session: Session, model: type[Base]) -> Insert:
    """按 session 的方言构造 model 表的 Insert 对象，不支持的方言抛 RuntimeError。"""
    dialect = session.get_bind().dialect.name
    if dialect not in {"postgresql", "sqlite"}:
        raise RuntimeError("网关仅支持 PostgreSQL 和 SQLite")
    return (pg_insert if dialect == "postgresql" else sqlite_insert)(model)


def clean_health() -> dict:
    """无参返回可独立修改的健康状态字典，无业务异常。"""
    return {"state": "closed", "failures": 0, "retry_at": None, "fault": 0, "epoch": uid()}


def production(session: Session) -> bool:
    """由 session 方言及显式部署档位判断生产模式，返回布尔值，未知档位抛 503。"""
    default = "demo" if session.get_bind().dialect.name == "sqlite" else "production"
    profile = os.getenv("ATLAS_GATEWAY_PROFILE", default)
    if profile not in {"production", "demo"}:
        raise HTTPException(503, "网关运行档位未正确配置")
    return os.getenv("ATLAS_ENV") == "production" or profile == "production"


def initialize(session: Session, shop_id: str) -> None:
    """只为 shop_id 在 session 初始化配置，无返回，存储异常向上传递。"""
    live = production(session)
    providers = {
        key: {"name": name, "mode": "external" if live else "offline", "enabled": not live, "secret_ref": ""}
        for key, name in (("primary", "主供应商"), ("backup", "备用供应商"))
    }
    config = {
        "providers": providers,
        "quotas": {
            "shop": {"rpm": 600, "monthly": 100000},
            "model": {"rpm": 300, "monthly": 50000},
            "key": {"rpm": 60, "monthly": 10000},
        },
    }
    # 并发首访也不会重置既有策略或覆盖人工修改过的商品。
    session.execute(insert_for(session, Policy).values(
        shop_id=shop_id, version=1, config=config, health={p: clean_health() for p in providers}
    ).on_conflict_do_nothing())
    session.execute(insert_for(session, Snapshot).values(
        shop_id=shop_id, version=1, reason="初始化治理策略", policy=config
    ).on_conflict_do_nothing())


def seed(session: Session, shop_id: str) -> None:
    """显式向 session 加载 shop_id 的离线演示样本，返回空值，数据库错误向上传递。"""
    if production(session):
        raise HTTPException(409, "生产档位禁止加载演示商品")
    initialize(session, shop_id)
    session.execute(insert_for(session, Product).values(
        shop_id=shop_id, product_id="TRAVEL-01", title="远行服务包", service="专属出行服务"
    ).on_conflict_do_nothing())


def policy(session: Session, shop_id: str, lock: bool = False) -> Policy:
    """读取 shop_id 对应 Policy，lock 为真时用 session 串行化写入，数据库错误向上传递。"""
    stmt = select(Policy).where(Policy.shop_id == shop_id)
    if lock:
        # SQLite 忽略 FOR UPDATE，原子更新同值可同时取得 SQLite 写锁或 PostgreSQL 行锁。
        stmt = update(Policy).where(Policy.shop_id == shop_id).values(version=Policy.version).returning(Policy)
    stmt = stmt.execution_options(populate_existing=True, synchronize_session=False)
    row = session.scalar(stmt)
    if row is None:
        # 首次读取只创建必要策略。样本商品必须通过显式初始化加入，防止影响真实目录。
        initialize(session, shop_id)
        row = session.scalars(stmt).one()
    return row


def record(session: Session, me: Actor, kind: str, detail: str, provider: str = "", call_id: str | None = None) -> None:
    """给 me 的店铺写入脱敏 kind、detail、provider 及可选 call_id，返回空值，存储异常向上传递。"""
    session.add(Event(shop_id=me.shop_id, kind=kind, detail=detail, provider=provider, call_id=call_id))
    audit(session, me, "gateway." + kind, call_id or provider or me.shop_id, {"reason": detail})


def usage(session: Session, rule: Policy, principal: str, model: str, reserve: bool = False) -> list[dict]:
    """按 rule、principal 和 model 查三级使用量，reserve 真时在已锁事务预占，返回列表，超额抛 429。"""
    now = datetime.now(UTC)
    minute, month = int(now.timestamp() // 60), now.year * 100 + now.month
    subjects = {"shop": "*", "model": "m:" + model, "key": "k:" + principal}
    existing = {r.subject: r for r in session.scalars(select(Counter).where(
        Counter.shop_id == rule.shop_id, Counter.subject.in_(subjects.values())
    ))}
    rows, values = [], []
    for scope, subject in subjects.items():
        limits = rule.config["quotas"][scope]
        row = existing.get(subject)
        rpm = row.rpm_used if row and minute == row.minute else 0
        monthly = row.monthly_used if row and month == row.month else 0
        if reserve and (rpm >= limits["rpm"] or monthly >= limits["monthly"]):
            unit = "分钟" if rpm >= limits["rpm"] else "月度"
            raise HTTPException(429, f"{scope} 层{unit}请求配额已耗尽")
        rows.append({"scope": scope, **limits, "rpm_used": rpm, "monthly_used": monthly})
        values.append(dict(shop_id=rule.shop_id, subject=subject, minute=minute, month=month,
                           rpm_used=rpm + 1, monthly_used=monthly + 1))
    if reserve:
        # 所有层均获准后才一次写入，任一层拒绝都不会虚增其他配额。
        stmt = insert_for(session, Counter).values(values)
        session.execute(stmt.on_conflict_do_update(
            index_elements=["shop_id", "subject"],
            set_={k: stmt.excluded[k] for k in ("minute", "month", "rpm_used", "monthly_used")}
        ))
    return rows


class Candidate(Base):
    """将限时评测资格、模型部署指纹与签收运行编号绑定在同店、同一策略版本下。"""

    __tablename__ = "gw_candidate"
    __table_args__ = (Index("gw_candidate_shop_time", "shop_id", "created_at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    shop_id: Mapped[str] = mapped_column(String(100))
    version: Mapped[int]
    secret_ref: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(16))
    models: Mapped[dict] = mapped_column(JSON)
    fingerprint: Mapped[str] = mapped_column(String(64))
    remaining: Mapped[int]
    status: Mapped[str] = mapped_column(String(16), default="active")
    gate_run: Mapped[str | None] = mapped_column(String(96))
    created_at: Mapped[float] = mapped_column(Float, default=time.time)
    expires_at: Mapped[float] = mapped_column(Float)
