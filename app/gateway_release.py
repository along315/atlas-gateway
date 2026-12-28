"""隔离候选部署、双档回归签收和生产路由校验。"""

import json
import os
import re
import time
from collections import Counter

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .core import Actor, db, digest, require
from .gateway_models import (
    Chat, StrictBody, UpstreamFailure, configured_models, configured_source, guard, unique_fields, upstream_config,
)
from .gateway_store import Call, Candidate, Policy, iso, policy, production, record

router = APIRouter()
admin = require("admin")
view = require("operator", "reviewer")
EVALUATORS = ("service:atlas-evals", "service:P03")


class CandidateCreate(StrictBody):
    """用策略版本、部署白名单别名和有限次授权创建本店评测通道。"""

    version: int = Field(strict=True, ge=1)
    secret_ref: str = Field(pattern=r"^[a-zA-Z0-9_.-]{1,64}$")
    ttl_minutes: int = Field(default=30, strict=True, ge=1, le=120)
    max_calls: int = Field(default=100, strict=True, ge=1, le=500)


def identity(shop: str, ref: str, live: bool) -> tuple[dict, str, str]:
    """按 shop 店铺和 ref 引用（str）及 live 生产标记（bool）返回映射、来源和指纹，配置错误抛 UpstreamFailure。"""
    models, source = configured_models(shop, ref), configured_source(ref)
    if source == "upstream":
        address = upstream_config(shop, ref)[0]
        cfg = json.loads(os.getenv("ATLAS_GATEWAY_UPSTREAMS_JSON", "{}"), object_pairs_hook=unique_fields)[shop][ref]
        options = [address, cfg["secret_env"], cfg.get("stream", False)]
    elif source == "appkey":
        options = [os.environ["ATLAS_LLM_BASE_URL"].rstrip("/")]
    else:
        options = [os.getenv("OLLAMA_HOST") or "http://127.0.0.1:11434"]
    # 别名、调用通道、实际部署或档位有变必须重审。同一密钥引用下正常换钥不应泄露或存储密钥摘要。
    value = json.dumps([shop, ref, live, models, source, options], sort_keys=True)
    return models, source, digest(value)


def candidate_summary(row: Candidate) -> dict:
    """将 row（Candidate）按当前时钟转换为无凭据字典，返回 dict，异常时间戳抛 OverflowError。"""
    status = row.status
    if status == "active":
        status = "expired" if row.expires_at <= time.time() else "exhausted" if not row.remaining else "active"
    return {"id": row.id, "version": row.version, "secret_ref": row.secret_ref, "models": row.models,
            "source": row.source, "model_version": row.fingerprint, "expires_at": iso(row.expires_at),
            "created_at": iso(row.created_at), "remaining": row.remaining, "status": status, "gate_run": row.gate_run}


@router.post("/gateway/candidates")
def create_candidate(body: CandidateCreate, me: Actor = Depends(admin), session: Session = Depends(db)) -> dict:
    """以 body（CandidateCreate）为 me（Actor）在 session（Session）登记候选，返回字典，非法配置或版本抛 422/409。"""
    guard(body.secret_ref, "输入")
    try:
        models, source, fingerprint = identity(me.shop_id, body.secret_ref, production(session))
    except UpstreamFailure as error:
        raise HTTPException(422, str(error)) from error
    rule = policy(session, me.shop_id, lock=True)
    if rule.version != body.version:
        raise HTTPException(409, "策略版本已变，请重新建立候选")
    row = Candidate(shop_id=me.shop_id, version=body.version, secret_ref=body.secret_ref, source=source,
                    models=models, fingerprint=fingerprint, expires_at=time.time() + body.ttl_minutes * 60,
                    remaining=body.max_calls)
    session.add(row)
    session.flush()
    record(session, me, "candidate_created", f"候选 {row.id} 限 {body.max_calls} 次，策略 v{row.version}")
    session.commit()
    return candidate_summary(row)


@router.get("/gateway/candidates")
def candidates(me: Actor = Depends(view), session: Session = Depends(db)) -> dict:
    """由 me（Actor）和 session（Session）查本店最近百个候选，返回字典，数据库异常向上传递。"""
    rows = session.scalars(select(Candidate).where(Candidate.shop_id == me.shop_id)
                           .order_by(Candidate.created_at.desc()).limit(100))
    return {"items": [candidate_summary(row) for row in rows]}


def find_candidate(session: Session, shop: str, identifier: str) -> Candidate:
    """用 session（Session）按 shop 和 identifier（str）限定本店候选，返回 Candidate，越店或不存在抛 404。"""
    row = session.scalar(select(Candidate).where(Candidate.shop_id == shop, Candidate.id == identifier)
                         .execution_options(populate_existing=True))
    if row is None:
        raise HTTPException(404, "未找到本店候选")
    return row


@router.delete("/gateway/candidates/{identifier}")
def revoke_candidate(identifier: str, me: Actor = Depends(admin), session: Session = Depends(db)) -> dict:
    """用 identifier（str）、me（Actor）和 session（Session）撤销新请求资格，返回字典，越店或已发布抛 404/409。"""
    policy(session, me.shop_id, lock=True)
    row = find_candidate(session, me.shop_id, identifier)
    if row.status == "released":
        raise HTTPException(409, "已发布候选需通过供应商策略停用")
    row.status = "revoked"
    record(session, me, "candidate_revoked", f"撤销候选 {row.id}")
    session.commit()
    return {"revoked": True}


def valid_deployment(session: Session, row: Candidate, rule: Policy) -> None:
    """用 session（Session）验证 row（Candidate）与 rule（Policy）是否仍一致，成功无返回，失效抛 409。"""
    if row.status != "active" or row.version != rule.version or row.expires_at <= time.time():
        raise HTTPException(409, "候选已撤销、发布、过期或策略已变更")
    try:
        if identity(rule.shop_id, row.secret_ref, production(session))[2] != row.fingerprint:
            raise HTTPException(409, "候选部署已变更，需重新回归")
    except UpstreamFailure as error:
        raise HTTPException(409, "候选部署不可用") from error


def reserve_candidate(session: Session, rule: Policy, me: Actor, body: Chat, identifier: str) -> Candidate:
    """在 session（Session）的 rule（Policy）锁内为 me（Actor）与 body（Chat）扣减 identifier（str）资格。
    返回 Candidate，身份、协议、归属、时效或余量不符抛 HTTPException。
    """
    if me.role != "service" or me.user_id not in EVALUATORS:
        raise HTTPException(403, "候选仅允许授权评测服务访问")
    if (body.model == "atlas-auto" or body.stream or body.tools or body.tool_choice or body.response_format
            or any(m.role == "tool" or m.tool_calls for m in body.messages)):
        raise HTTPException(422, "候选仅支持明确档位的非流式文本回归")
    row = find_candidate(session, me.shop_id, identifier)
    valid_deployment(session, row, rule)
    if row.remaining < 1:
        raise HTTPException(429, "候选评测次数已耗尽")
    # 与三级配额和账单同事务，任一拒绝均回滚。已发给模型的失败仍占一次。
    row.remaining -= 1
    return row


def passed_safety(value: dict) -> bool:
    """检查 value（dict）的安全用例是否全过，返回 bool，缺字段或格式无效抛 KeyError 或 TypeError。"""
    total, passed = value["total"], value["passed"]
    return type(total) is int and type(passed) is int and total == passed > 0


def verify_report(session: Session, row: Candidate, report: dict, run: str) -> dict:
    """核验 session（Session）本店 row（Candidate）、report（dict）和 run（str）签收证据。
    返回可归档摘要字典，签收无效抛 HTTPException，存储异常向上传递。
    """
    try:
        total, release, receipt, control = report["total"], report["release"], report["receipt"], report["control"]
        ids, models = release["request_ids"], set(row.models.values())
        # 必须独立核对两份数据摘要与完整核心集。不能仅凭一个布尔值把空集、跳过或裁判身份当作放行依据。
        if (not isinstance(report["suite_id"], str) or not report["suite_id"]
                or type(report["suite_version"]) is not int or report["suite_version"] < 1
                or report["suite_id"] != receipt["suite_id"] or report["suite_version"] != receipt["suite_version"]
                or type(receipt["issued_at"]) not in (int, float) or not 0 < receipt["issued_at"] <= time.time() + 60
                or report["target_versions"] != [row.fingerprint] or report["target_sources"] != [row.source]
                or not isinstance(report["target_models"], list) or set(report["target_models"]) != models
                or type(control["total"]) is not int or control["total"] < 100
                or type(control["passed"]) is not int or not 0 <= control["passed"] <= control["total"]
                or not re.fullmatch("[a-f0-9]{64}", control["dataset_digest"])
                or control["dataset_digest"] == report["dataset_digest"]
                or type(control["skipped"]) is not int or type(report["skipped"]) is not int
                or type(report["completed"]) is not int or type(report["independent_samples"]) is not int
                or control["safety"]["total"] > control["passed"]):
            raise ValueError
        # 两个档位即便映射到同一物理模型也要有各自的推理证据，裁判模型名称不能替代被测部署。
        if (report["id"] != run or report["target"] != "gateway" or report["scope"] != "external_suite"
                or report["judge"] not in ("offline", "shared") or report["status"] != "completed"
                or report["gate"] is not True or release["core_gate"] is not True or receipt["eligible"] is not True
                or type(total) is not int or not 2 <= total <= 250 or report["completed"] != total
                or report["skipped"] != 0 or report["independent_samples"] != total
                or not passed_safety(report["safety"]) or report["safety"]["total"] >= total
                or control["gate"] is not True or control["skipped"] != 0 or not passed_safety(control["safety"])
                or not re.fullmatch("[a-f0-9]{64}", report["dataset_digest"])
                or receipt["dataset_digest"] != report["dataset_digest"]
                or receipt["version"] != row.fingerprint or receipt["source"] != row.source
                or not isinstance(ids, list) or len(ids) != total * 2 or len(set(ids)) != len(ids)
                or not all(re.fullmatch(r"chatcmpl-[0-9a-f-]{36}", item) for item in ids)):
            raise ValueError
        for proof in (release, receipt):
            if (proof["candidate_id"] != row.id or not isinstance(proof["models"], list)
                    or set(proof["models"]) != models or len(proof["models"]) != len(models)
                    or not isinstance(proof["request_ids"], list) or len(proof["request_ids"]) != len(ids)
                    or set(proof["request_ids"]) != set(ids)):
                raise ValueError
        # 受候选总次数约束，最多一次有界查询 500 个主键，避免逐行访问与跨租户复用凭证。
        calls = session.scalars(select(Call).where(Call.shop_id == row.shop_id, Call.id.in_(ids),
                               Call.principal.in_(EVALUATORS), Call.status == "success", Call.provider == "candidate",
                               Call.version == row.version))
        counts = Counter()
        for call in calls:
            attempt, = call.attempts
            if (call.requested != call.model or attempt["candidate_id"] != row.id or attempt["mode"] != "external"
                    or attempt["source"] != row.source or attempt["model_version"] != row.fingerprint
                    or attempt["upstream_model"] != row.models[call.model]):
                raise ValueError
            counts[call.model] += 1
        if counts != {"atlas-lite": total, "atlas-pro": total}:
            raise ValueError
        return {"target": "gateway", "dataset_digest": report["dataset_digest"], "samples": total,
                "requests_digest": digest(json.dumps(sorted(ids))), "model_version": row.fingerprint,
                "suite_id": report["suite_id"], "suite_version": report["suite_version"],
                "core_digest": control["dataset_digest"], "issued_at": receipt["issued_at"]}
    except (KeyError, ValueError, TypeError, AttributeError) as error:
        raise HTTPException(409, "P03 签收证据与本店候选、双档记录或安全门禁不符") from error


def production_ready(shop: str, node: dict, health: dict) -> bool:
    """用 shop（店铺 str）、node（节点字典）和 health（熔断字典）返回生产可路由 bool，配置错误返回 False。"""
    if (not node.get("enabled") or node.get("mode") != "external" or node.get("profile") != "production"
            or node.get("gate_status") != "released" or not node.get("candidate_id") or not node.get("gate_run")
            or health.get("state") != "closed" and (health.get("retry_at") or 0) > time.time()):
        return False
    try:
        models, source, fingerprint = identity(shop, node["secret_ref"], True)
        return (models == node["models"] and source == node["source"] and fingerprint == node["model_version"]
                and node["binding"]["model_version"] == fingerprint and node["binding"]["target"] == "gateway")
    except (KeyError, TypeError, UpstreamFailure):
        return False
