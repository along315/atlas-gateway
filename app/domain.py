"""模型治理网关的控制台、租户配置、记忆管理与评测入口。"""

import json
import os
import re
import secrets
from copy import deepcopy
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field
from sqlalchemy import case, delete, func, select
from sqlalchemy.orm import Session

from .core import Account, Actor, actor, audit, db, digest, peer, require
from .gateway_models import (
    Chat, ModelName, StrictBody, UpstreamFailure, cost, guard, inspect_chat,
    configured_models, configured_source, local_call, route, verified_result,
)
from .gateway_runtime import eligible, router as chat_router
from .gateway_protocols import router as protocol_router
from .gateway_store import (
    PRICE_VERSION, TOOLS, UNPRICED, Call, Comparison, Credential, Erasure, Event, Memory,
    MemoryClock, Policy, Product, Projection, Snapshot, clean_health, iso, policy, production, record, seed, usage,
)

router = APIRouter()
router.include_router(chat_router)
router.include_router(protocol_router)
view = require("operator", "reviewer")
admin = require("admin")
Provider = Literal["primary", "backup"]
Text = Annotated[str, Field(min_length=1, max_length=512)]
__all__ = ["router", "seed"]


class QuotaChange(StrictBody):
    """按版本调整租户内同层配额上限，不重置已有用量。"""

    version: int = Field(ge=1)
    scope: Literal["shop", "model", "key"]
    rpm: int = Field(ge=1, le=1000000)
    monthly: int = Field(ge=1, le=1000000000)


class ProviderChange(StrictBody):
    """供应商只接受部署白名单引用，不通过浏览器收集上游密钥。"""

    version: int = Field(ge=1)
    enabled: bool
    mode: Literal["offline", "external"]
    secret_ref: str = Field(default="", pattern=r"^[a-zA-Z0-9_.-]{0,64}$")


class Fault(StrictBody):
    """限制离线演练故障数量，防止永久禁用供应商。"""

    count: int = Field(ge=0, le=3)


class KeyCreate(StrictBody):
    """虚拟密钥的用途标签与唯一授权逻辑模型。"""

    name: str = Field(min_length=1, max_length=64)
    model: ModelName


class NewMemory(StrictBody):
    """独立于历史压缩窗口的有效槽位变更和待压缩对话。"""

    slots: dict[Literal["language", "preference", "product"], Text]
    history: list[Text] = Field(max_length=64)
    revision: int | None = Field(default=None, ge=0)


def call_summary(call: Call) -> dict:
    """将账单 call（Call）转换为控制台字典，保留已知用量和未定价状态，时间戳越界抛 OverflowError。"""
    # 金额由价目版本判断，用量由每次尝试判断。已知用量不代表供应商提供了可结算的价格。
    last = call.attempts[-1] if call.attempts else {}
    unpriced = call.price_version == UNPRICED or any(a.get("billing") == "unconfirmed" for a in call.attempts)
    unknown = any(a.get("tokens") is None for a in call.attempts) or (unpriced and not last.get("source") and not call.tokens)
    return {
        "id": call.id, "scene": call.scene, "model": call.model, "provider": call.provider,
        "status": call.status, "reason": call.reason, "source": last.get("source"),
        "cost_cents": None if unpriced else call.cost_cents, "tokens": None if unknown else call.tokens,
        "fallback": call.fallback, "created_at": iso(call.created_at), "attempts": call.attempts,
        "version": call.version, "price_version": None if unpriced else call.price_version,
        "currency": None if unpriced else "USD",
    }


@router.get("/gateway")
def overview(me: Actor = Depends(view), session: Session = Depends(db)) -> dict:
    """按 me 店铺在 session 查询路由、累计账单和近期事件，返回控制台字典，数据库异常向上传递。"""
    shop = me.shop_id
    rule = policy(session, shop)
    try:
        shared = {"source": configured_source("shared"), "model": configured_models(shop, "shared")["atlas-lite"]}
    except UpstreamFailure as error:
        shared = {"error": str(error)}
    providers = []
    for name in ("primary", "backup"):
        config, health = rule.config["providers"][name], rule.health[name]
        selected = eligible(session, rule, config)
        source = "offline" if config["mode"] == "offline" else config.get("source", "upstream")
        if selected and config["secret_ref"] == "shared":
            selected = (shared.get("source") == source
                        and shared.get("model") == config.get("models", {}).get("atlas-lite"))
        providers.append({"id": name, **config, "state": health["state"], "failures": health["failures"],
                          "eligible": selected, "source": source, "retry_at": iso(health["retry_at"]),
                          "remaining": health["fault"]})
    active_modes = {p["mode"] for p in providers if p["eligible"]}
    sources = {p["source"] for p in providers if p["eligible"]}
    totals = session.execute(select(
        func.count(), func.sum(case((Call.status == "success", 1), else_=0)),
        func.sum(case((Call.price_version == PRICE_VERSION, Call.cost_cents), else_=0)),
        func.sum(case((Call.fallback.is_(True), 1), else_=0)),
        func.sum(case((Call.price_version == UNPRICED, 1), else_=0)),
    ).select_from(Call).where(Call.shop_id == shop)).one()
    calls = session.scalars(select(Call).where(Call.shop_id == shop).order_by(Call.created_at.desc()).limit(100))
    events = session.scalars(select(Event).where(Event.shop_id == shop).order_by(Event.created_at.desc()).limit(100))
    keys = session.scalars(select(Credential).where(Credential.shop_id == shop).order_by(Credential.name).limit(200))
    result = {
        "mode": next(iter(active_modes)) if len(active_modes) == 1 else "mixed" if active_modes else "external",
        "ready": bool(active_modes), "profile": "production" if production(session) else "demo",
        "shared": shared, "source": next(iter(sources)) if len(sources) == 1 else "mixed" if sources else None,
        "version": rule.version, "providers": providers,
        "quotas": usage(session, rule, me.user_id, "atlas-auto"),
        "stats": dict(zip(("requests", "success", "cost_cents", "fallbacks", "unpriced"), (value or 0 for value in totals))),
        "tools": [{"name": name, "risk": risk} for name, risk in TOOLS.items()],
        "keys": [{"id": k.id, "name": k.name, "model": k.model, "active": k.active} for k in keys],
        "calls": [call_summary(c) for c in calls],
        "events": [{"id": e.id, "kind": e.kind, "provider": e.provider, "detail": e.detail,
                    "call_id": e.call_id, "created_at": iso(e.created_at)} for e in events],
    }
    session.commit()
    return result


def archive(session: Session, me: Actor, rule: Policy, version: int, config: dict, reason: str) -> dict:
    """比较 version 后为 me 原子发布 rule 的 config 和 reason，提交 session 返回版本，冲突抛 409。"""
    if version != rule.version:
        raise HTTPException(409, "策略已更新，请刷新后重试")
    rule.version += 1
    rule.config = config
    session.add(Snapshot(shop_id=me.shop_id, version=rule.version, policy=config, reason=reason))
    record(session, me, "policy", f"策略 v{rule.version}，{reason}")
    session.commit()
    return {"version": rule.version}


@router.put("/gateway/quotas")
def change_quota(body: QuotaChange, me: Actor = Depends(admin), session: Session = Depends(db)) -> dict:
    """将 me 的配额变更 body 写入 session，返回新版本，过期修改抛 409。"""
    rule = policy(session, me.shop_id, lock=True)
    config = deepcopy(rule.config)
    config["quotas"][body.scope] = {"rpm": body.rpm, "monthly": body.monthly}
    return archive(session, me, rule, body.version, config, f"调整 {body.scope} 配额")


def gate_result(me: Actor, run_id: str, binding: dict | None = None) -> str:
    """按 me 的服务映射复核 P03 run_id 和可选生产 binding，返回判断字符串，服务错误均不放行。"""
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,96}", run_id):
        return "unavailable"
    try:
        response = peer("atlas-evals", me, "GET", "/api/runs/" + run_id, timeout=5)
        if response.status_code != 200:
            return "unavailable"
        result = response.json()
        safety = result["safety"]
        if binding is not None:
            stats = result["stats"]
            # 生产发布必须锚定当前候选集合、真实评测目标和冻结的数据快照。
            if (binding.get("target") not in ("advisor", "harness")
                    or result.get("target") != binding.get("target") or result.get("judge") != "gateway"
                    or not re.fullmatch(r"[a-f0-9]{64}", binding.get("dataset_digest", ""))
                    or result.get("dataset_digest") != binding["dataset_digest"]
                    or stats.get("judge_modes") != ["external"] or stats.get("model_calls", 0) < 1
                    or not set(binding["models"].values()).issubset(stats["judge_models"])):
                return "failed"
        if (result.get("id") == run_id and result["status"] == "completed" and result["gate"] is True
                and result["completed"] == result["total"] > 0 and result["skipped"] == 0
                and safety["total"] == safety["passed"] > 0):
            return "passed"
        return "failed"
    except (KeyError, TypeError, ValueError, AttributeError, HTTPException):
        return "unavailable"


def gate_id(shop_id: str, ref: str) -> str:
    """读取部署配置给 shop_id、ref 指定的 P03 运行号，返回字符串，配置无效时返回空串。"""
    try:
        value = json.loads(os.getenv("ATLAS_GATEWAY_GATES_JSON", "{}"))[shop_id][ref]
        if isinstance(value, dict):
            value = value.get("run_id")
        return value if isinstance(value, str) else ""
    except (ValueError, KeyError, TypeError):
        return ""


def release_binding(session: Session, shop_id: str, ref: str, models: dict) -> dict | None:
    """从 session 档位与 shop_id、ref、models 构造生产门禁快照，演示返回空，缺配置抛 409。"""
    if not production(session):
        return None
    try:
        value = json.loads(os.getenv("ATLAS_GATEWAY_GATES_JSON", "{}"))[shop_id][ref]
        return {"target": value["target"], "dataset_digest": value["dataset_digest"], "models": models}
    except (KeyError, ValueError, TypeError) as error:
        raise HTTPException(409, "生产发布必须绑定评测目标与样本快照") from error


@router.put("/gateway/providers/{provider}")
def change_provider(provider: Provider, body: ProviderChange, me: Actor = Depends(admin),
                    session: Session = Depends(db)) -> dict:
    """为 me 在 session 切换 provider 的 body 配置，返回版本，配置、门禁或并发错误抛 422/409/503。"""
    run_id, mapping, binding, source = "", {}, None, None
    if body.mode == "offline" and production(session):
        raise HTTPException(409, "生产档位不允许配置离线模型")
    if body.mode == "external" and body.enabled:
        guard(body.secret_ref, "输入")
        try:
            mapping = configured_models(me.shop_id, body.secret_ref)
            source = configured_source(body.secret_ref)
        except UpstreamFailure as error:
            raise HTTPException(422, str(error)) from error
        # 在加锁前完成跨服务调用，随后以版本检查保证没有并发覆盖。
        run_id = gate_id(me.shop_id, body.secret_ref)
        binding = release_binding(session, me.shop_id, body.secret_ref, mapping)
        result = gate_result(me, run_id, binding)
        if result != "passed":
            record(session, me, "gate_blocked", "评测门禁未通过或缺少证据", provider)
            session.commit()
            raise HTTPException(503 if result == "unavailable" else 409, "P03 门禁未通过或缺少完整评测")
    elif body.secret_ref:
        raise HTTPException(422, "离线或禁用供应商不得携带凭据引用")
    rule = policy(session, me.shop_id, lock=True)
    config = deepcopy(rule.config)
    config["providers"][provider].update(enabled=body.enabled, mode=body.mode,
                                         secret_ref=body.secret_ref, gate_run=run_id, models=mapping,
                                         binding=binding, source=source)
    if not any(p["enabled"] for p in config["providers"].values()):
        raise HTTPException(409, "必须保留至少一个可用供应商")
    rule.health = {**rule.health, provider: clean_health()}
    return archive(session, me, rule, body.version, config, f"更新 {provider} 供应商")


@router.get("/gateway/versions")
def versions(me: Actor = Depends(view), session: Session = Depends(db)) -> dict:
    """从 session 返回 me 店铺最近百次策略快照字典，数据库异常向上传递。"""
    snapshots = session.scalars(select(Snapshot).where(Snapshot.shop_id == me.shop_id)
                               .order_by(Snapshot.version.desc()).limit(100))
    return {"items": [{"version": row.version, "created_at": iso(row.created_at), "reason": row.reason,
                       "policy": row.policy} for row in snapshots]}


@router.post("/gateway/providers/{provider}/fault")
def fault(provider: Provider, body: Fault, me: Actor = Depends(admin), session: Session = Depends(db)) -> dict:
    """为 me 的 provider 写入 body 指定的故障数，提交 session 返回剩余次数，外部模式抛 409。"""
    rule = policy(session, me.shop_id, lock=True)
    if rule.config["providers"][provider]["mode"] != "offline":
        raise HTTPException(409, "只允许对离线供应商注入故障")
    rule.health = {**rule.health, provider: {**rule.health[provider], "fault": body.count}}
    record(session, me, "drill", f"设置离线故障 {body.count} 次", provider)
    session.commit()
    return {"remaining": body.count}


@router.post("/gateway/keys")
def issue_key(body: KeyCreate, me: Actor = Depends(admin), session: Session = Depends(db)) -> dict:
    """为 me 的店铺创建 body 指定模型的令牌摘要，提交 session 返回一次性明文，危险标签抛 422。"""
    guard(body.name, "输入")
    if not body.name.strip():
        raise HTTPException(422, "请填写密钥用途")
    token = "gw_live_" + secrets.token_urlsafe(36)
    key = Credential(shop_id=me.shop_id, name=body.name.strip(), model=body.model, digest=digest(token))
    session.add(key)
    session.flush()
    audit(session, me, "gateway.key.created", key.id, {"model": body.model})
    session.commit()
    return {"id": key.id, "key": token}


@router.delete("/gateway/keys/{key_id}")
def revoke_key(key_id: str, me: Actor = Depends(admin), session: Session = Depends(db)) -> dict:
    """在 session 撤销 me 店铺内的 key_id，返回撤销标记，越店或不存在抛 404。"""
    policy(session, me.shop_id, lock=True)
    key = session.scalar(select(Credential).where(Credential.shop_id == me.shop_id, Credential.id == key_id))
    if not key:
        raise HTTPException(404, "未找到虚拟密钥")
    if key.active:
        key.active = False
        audit(session, me, "gateway.key.revoked", key.id)
    session.commit()
    return {"revoked": True}


def owner(session: Session, me: Actor, user_id: str | None) -> tuple[str, str]:
    """复核 me 对 user_id 的本店访问权，返回 session 所用复合键，越权或不存在抛 403/404。"""
    if user_id is None or user_id == me.user_id:
        return me.shop_id, me.user_id
    if me.role != "admin":
        raise HTTPException(403, "只能管理自己的记忆")
    if not session.scalar(select(Account.id).where(Account.id == user_id, Account.shop_id == me.shop_id)):
        raise HTTPException(404, "本店未找到该用户")
    return me.shop_id, user_id


@router.get("/gateway/memory")
def get_memory(user_id: str | None = None, me: Actor = Depends(actor), session: Session = Depends(db)) -> dict:
    """按 me 授权从 session 读取 user_id 槽位及历史字典，越权或不存在抛 403/404。"""
    key = owner(session, me, user_id)
    row = session.get(Memory, key)
    if row is None:
        clock = session.get(MemoryClock, key)
        return {"slots": {}, "history": [], "revision": clock.revision if clock else 0}
    return {"slots": row.slots, "history": row.history, "revision": row.revision}


@router.put("/gateway/memory")
def save_memory(body: NewMemory, user_id: str | None = None, me: Actor = Depends(actor),
                session: Session = Depends(db)) -> dict:
    """按 me 授权将 body 的有效槽位及历史压缩到 user_id，提交 session 返回最新字典，越权、风险或冲突抛 HTTPException。"""
    for value in [*body.slots.values(), *body.history]:
        guard(value, "输入")
        if not value.strip():
            raise HTTPException(422, "记忆内容不能为空白")
    policy(session, me.shop_id, lock=True)
    key = owner(session, me, user_id)
    row = session.get(Memory, key)
    clock = session.get(MemoryClock, key)
    revision = clock.revision if clock else 0
    # 删除后的首写必须携带最新代次，不能把网络延迟的旧快照重新写回。
    if ((clock and row is None and body.revision is None)
            or (body.revision is not None and body.revision != revision)):
        raise HTTPException(409, "记忆已变更，请刷新")
    # 业务槽位单独合并，历史截断永远不会抹掉仍然有效的偏好。
    slots = {**(row.slots if row else {}), **body.slots}
    if "product" in slots and not session.get(Product, (me.shop_id, slots["product"])):
        raise HTTPException(404, "关注商品不属于当前店铺或已失效")
    session.merge(MemoryClock(shop_id=key[0], user_id=key[1], revision=revision + 1))
    history = body.history[-4:]
    session.merge(Memory(shop_id=key[0], user_id=key[1], slots=slots, history=history, revision=revision + 1))
    session.merge(Projection(shop_id=key[0], user_id=key[1], values_json=[*slots.values(), *history]))
    audit(session, me, "gateway.memory.write", key[1], {"slot_count": len(slots), "turns": len(history)})
    session.commit()
    return {"slots": slots, "history": history, "revision": revision + 1}


@router.get("/gateway/memory/search")
def search_memory(q: str = Query(min_length=1, max_length=128), user_id: str | None = None,
                  me: Actor = Depends(actor), session: Session = Depends(db)) -> dict:
    """在 session 的授权 user_id 检索缓存内匹配 q，按 me 权限返回列表，越权或风险抛 HTTPException。"""
    row = session.get(Projection, owner(session, me, user_id))
    matches = []
    for value in row.values_json if row else []:
        if q.casefold() in value.casefold():
            guard(value, "检索")
            matches.append(value)
    return {"items": matches}


def report(row: Erasure) -> dict:
    """序列化删除凭证 row，返回不含已删除内容的字典，无业务异常。"""
    return {"report_id": row.id, "deleted": row.deleted, "cached": row.cached,
            "retained": row.retained, "created_at": iso(row.created_at)}


@router.delete("/gateway/memory")
def delete_memory(user_id: str | None = None, me: Actor = Depends(actor), session: Session = Depends(db)) -> dict:
    """按 me 授权原子删除 user_id 记忆和缓存，提交 session 返回报告，越权或不存在抛 403/404。"""
    policy(session, me.shop_id, lock=True)
    shop, user = owner(session, me, user_id)
    clock = session.get(MemoryClock, (shop, user))
    session.merge(MemoryClock(shop_id=shop, user_id=user, revision=clock.revision + 1 if clock else 1))
    deleted = session.execute(delete(Memory).where(Memory.shop_id == shop, Memory.user_id == user)).rowcount
    cached = session.execute(delete(Projection).where(Projection.shop_id == shop, Projection.user_id == user)).rowcount
    row = Erasure(shop_id=shop, user_id=user, deleted=deleted, cached=cached,
                  retained=["防止旧请求回写的修订号", "操作审计与删除凭证（仅账号标识、数量和时间）", "模型用量和费用账单（无对话正文）"])
    session.add(row)
    session.flush()
    audit(session, me, "gateway.memory.erased", row.id, {"deleted": deleted, "cached": cached})
    session.commit()
    return report(row)


@router.get("/gateway/erasures/{report_id}")
def erasure(report_id: str, me: Actor = Depends(actor), session: Session = Depends(db)) -> dict:
    """在 session 按 report_id 返回 me 可见的本店报告字典，无报告或无权抛 404。"""
    row = session.scalar(select(Erasure).where(Erasure.shop_id == me.shop_id, Erasure.id == report_id))
    if not row or (me.user_id != row.user_id and me.role != "admin"):
        raise HTTPException(404, "未找到删除报告")
    return report(row)


# 只比较可独立判定的行为，不把合成实验当作人工评分或外部模型实测。
SAMPLES = (
    ("general", "如何转接客服？", ("专属服务",)),
    ("general", "今天价格怎样核实？", ("实时报价卡",)),
    ("writing", "请写一段行前准备文案", ("行前准备", "核实")),
    ("writing", "撰写商品咨询提纲", ("商品咨询", "需求")),
    ("complaint", "我对上次服务很不满", ("抱歉", "专属服务")),
    ("complaint", "一直没人联系，想投诉", ("抱歉", "跟进")),
)


@router.post("/gateway/benchmark")
def benchmark(me: Actor = Depends(view), session: Session = Depends(db)) -> dict:
    """为 me 的店铺在 session 保存离线同集对照，返回分场景结果，防护错误抛 HTTPException。"""
    items, details = [], []
    for model in ("atlas-lite", "atlas-pro", "atlas-auto"):
        for scene in ("general", "writing", "complaint"):
            row = dict(scene=scene, model=model, total=0, passed=0, cost_cents=0, retries=0, fallbacks=0)
            for expected_scene, question, required in SAMPLES:
                if expected_scene != scene:
                    continue
                body = Chat.model_validate({"model": model, "messages": [{"role": "user", "content": question}]})
                inspect_chat(body)
                detected, chosen = route(body, None)
                choice, tokens = verified_result(body, local_call(body, chosen, detected))
                output = choice["message"]["content"]
                passed = detected == scene and all(term in output for term in required)
                charge = cost(chosen, tokens["total_tokens"])
                row["total"] += 1
                row["passed"] += int(passed)
                row["cost_cents"] += charge
                details.append(dict(model=model, selected=chosen, scene=scene, question=question,
                                    response=output, expected=required, passed=passed, cost_cents=charge))
            row["per_success_cents"] = row["cost_cents"] / row["passed"] if row["passed"] else None
            items.append(row)
    run_id = gate_id(me.shop_id, "benchmark")
    result = {"price_version": PRICE_VERSION, "mode": "offline", "currency": "USD", "items": items,
              "details": details, "gate": gate_result(me, run_id), "gate_run": run_id}
    comparison = Comparison(shop_id=me.shop_id, result=result)
    session.add(comparison)
    session.flush()
    audit(session, me, "gateway.benchmark", comparison.id, {"gate": result["gate"]})
    session.commit()
    return {"id": comparison.id, **result}


@router.get("/gateway/benchmarks/{comparison_id}")
def benchmark_detail(comparison_id: str, me: Actor = Depends(view), session: Session = Depends(db)) -> dict:
    """从 session 读取 me 可见的 comparison_id 对照结果，返回字典，越店或不存在抛 404。"""
    row = session.scalar(select(Comparison).where(Comparison.shop_id == me.shop_id, Comparison.id == comparison_id))
    if not row:
        raise HTTPException(404, "未找到评测对照")
    return {"id": row.id, **row.result}


class Restore(StrictBody):
    """指定待恢复的历史版本与调用方刚读到的当前策略版本。"""

    version: int = Field(ge=1)


@router.post("/gateway/versions/{target}/restore")
def restore(target: int, body: Restore, me: Actor = Depends(admin), session: Session = Depends(db)) -> dict:
    """为 me 在 session 把 target 快照按 body 当前版本重新发布，返回版本，冲突、无证据或越店抛 HTTPException。"""
    previous = session.get(Snapshot, (me.shop_id, target))
    if not previous:
        raise HTTPException(404, "未找到本店历史策略")
    config = deepcopy(previous.policy)
    session.rollback()
    if not any(node["enabled"] for node in config["providers"].values()):
        raise HTTPException(409, "不能回退到无可用供应商的策略")
    for node in config["providers"].values():
        if production(session) and node["enabled"] and node["mode"] == "offline":
            raise HTTPException(409, "生产档位不能恢复离线模型")
        if not node["enabled"] or node["mode"] != "external":
            continue
        ref = node["secret_ref"]
        try:
            if configured_source(ref) != node.get("source", "upstream"):
                raise HTTPException(409, "历史版本的上游调用通道已变更")
            if configured_models(me.shop_id, ref) != node.get("models"):
                raise HTTPException(409, "历史版本的上游模型已变更")
        except UpstreamFailure as error:
            raise HTTPException(422, str(error)) from error
        node["gate_run"] = gate_id(me.shop_id, ref)
        node["binding"] = release_binding(session, me.shop_id, ref, node["models"])
        if gate_result(me, node["gate_run"], node["binding"]) != "passed":
            raise HTTPException(409, "旧版本依赖的供应商未通过当前门禁")
    rule = policy(session, me.shop_id, lock=True)
    # 回退只恢复配置，保留当前计数、账单和相同节点的实时熔断状态。
    rule.health = {key: rule.health[key] if node == rule.config["providers"][key] else clean_health()
                   for key, node in config["providers"].items()}
    return archive(session, me, rule, body.version, config, f"以策略 v{target} 重新发布")
