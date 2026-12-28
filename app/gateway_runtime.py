"""模型请求的准入、故障隔离、计费和出站流式协议。"""

import json
import os
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass

from anyio import CancelScope, to_thread
from starlette.types import Send
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .core import Actor, SessionLocal, audit, db, digest, peer, resolve_actor
from .gateway_models import (
    Chat, NotSent, UpstreamFailure, configured_models, configured_source, cost, external_call, inspect_chat, last_user,
    local_call, reported_usage, route, unique_fields, verified_result,
)
from .gateway_billing import estimate, tariff
from .gateway_release import identity, reserve_candidate
from .gateway_store import PRICE_VERSION, UNPRICED, Call, Credential, Policy, policy, production, record, uid, usage

router = APIRouter()
COOLDOWN = 30
LEASE = 60
PENDING_TTL = 180


@dataclass(frozen=True)
class Attempt:
    """单次调用取得的地址引用和熔断代次，防止迟到结果污染新探测。"""

    name: str
    mode: str
    ref: str
    epoch: str
    fault: bool
    mapping: dict
    source: str
    fingerprint: str = ""
    candidate_id: str = ""
    price: dict | None = None


def safety(me: Actor, stage: str, text: str, trace_id: str) -> None:
    """按 me、stage、text 和 trace_id 执行可选 P01 复核，成功无返回，拒绝或不可用抛 422/503。"""
    mode = os.getenv("ATLAS_GATEWAY_SAFETY", "local")
    if mode == "local":
        return
    if mode != "peer":
        raise HTTPException(503, "风控模式未正确配置")
    if len(text) > 16000:
        raise HTTPException(422, "消息超出风控检查长度")
    try:
        response = peer("atlas-agentsafety", me, "POST", "/api/check", timeout=5,
                        json={"stage": stage, "text": text, "trace_id": trace_id})
        if response.status_code != 200:
            raise ValueError
        allowed = response.json()["allowed"]
        if type(allowed) is not bool:
            raise ValueError
    except (HTTPException, KeyError, TypeError, ValueError) as error:
        raise HTTPException(503, "关联风控不可用，已停止调用") from error
    if not allowed:
        raise HTTPException(422, "关联风控拒绝本次请求")


class TrackedStream(StreamingResponse):
    """下游流发送器，出现断连时单独留证，绝不再次调用模型。"""

    def __init__(self, data: dict, include_usage: bool, me: Actor) -> None:
        """用 data 对话、include_usage 用量开关和 me 身份构造流，无返回，编码异常向上传递。"""
        self.me = me
        self.call_id = data["id"]
        super().__init__(chunks(data, include_usage), media_type="text/event-stream",
                         headers={"X-Accel-Buffering": "no"})

    def interrupted(self) -> None:
        """无参登记交付中断，保留已产生的费用，返回空值，存储异常向上传递。"""
        with SessionLocal.begin() as session:
            record(session, self.me, "stream_interrupted", "下游交付中断，未重新调用模型", call_id=self.call_id)

    async def stream_response(self, send: Send) -> None:
        """用 ASGI send 回调发送已核验帧，成功无返回，断开时记录事件并抛出原异常。"""
        try:
            await super().stream_response(send)
        except BaseException:
            # 客户端离开会取消外层任务，短暂保护独立记账事务，避免丢掉中断证据。
            with CancelScope(shield=True):
                await to_thread.run_sync(self.interrupted)
            raise


def deployment(raw: object) -> dict:
    """从 raw 兼容响应裁剪可核查的模型版本与通道，返回字典，缺失时返回空映射。"""
    if not isinstance(raw, dict) or not isinstance(raw.get("model"), str):
        return {}
    if not re.fullmatch(r"[a-zA-Z0-9_./:-]{1,192}", raw["model"]) or raw["model"].startswith(("sk-", "gw_live_")):
        return {}
    result = {"upstream_model": raw["model"]}
    if type(raw.get("revision")) is int and raw["revision"] >= 0 and raw.get("channel") in ("text", "voice"):
        result.update(revision=raw["revision"], channel=raw["channel"])
    return result


def identify(request: Request, session: Session, model: str) -> Actor:
    """从 request 和 session 校验模型 model 访问权，返回 Actor，凭据失效或越权抛 401/403。"""
    if len(request.headers.getlist("authorization")) > 1:
        raise HTTPException(401, "重复的认证头")
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer" and token.startswith("gw_live_"):
        key = session.scalar(select(Credential).where(Credential.digest == digest(token), Credential.active.is_(True)))
        if not key:
            raise HTTPException(401, "虚拟密钥已撤销或无效")
        if key.model != model:
            raise HTTPException(403, "虚拟密钥无权访问此逻辑模型")
        return Actor("key:" + key.id, "service", key.shop_id, key.name)
    me = resolve_actor(request, session)
    if me.role == "service" and production(session):
        try:
            allowed = json.loads(os.getenv("ATLAS_GATEWAY_CLIENTS_JSON", "{}"), object_pairs_hook=unique_fields)[me.shop_id]
            if not isinstance(allowed, list) or not all(isinstance(item, str) for item in allowed) or me.name not in allowed:
                raise ValueError
        except (KeyError, TypeError, ValueError) as error:
            raise HTTPException(403, "本店未授权该服务调用模型") from error
    if me.role == "visitor":
        raise HTTPException(403, "访客请通过咨询入口调用模型")
    return me


def eligible(session: Session, rule: Policy, config: dict) -> bool:
    """按会话 session、店铺策略 rule 和节点字典 config 判断能否参与路由，返回 bool，档位非法抛 503。"""
    if not config["enabled"]:
        return False
    if config["mode"] == "external":
        # 旧策略和演示策略即使已启用，也没有在当前生产档位签收。
        return not production(session) or (config.get("gate_status") == "released"
                                           and config.get("profile") == "production"
                                           and bool(config.get("model_version")) and bool(config.get("candidate_id"))
                                           and bool(config.get("gate_run")) and isinstance(config.get("binding"), dict)
                                           and config["binding"].get("target") == "gateway"
                                           and config["binding"].get("model_version") == config["model_version"])
    live_nodes = any(p["enabled"] and p["mode"] == "external" for p in rule.config["providers"].values())
    return not production(session) and (not live_nodes or os.getenv("ATLAS_GATEWAY_ALLOW_OFFLINE_FALLBACK") == "1")


def choose(session: Session, me: Actor, rule: Policy, call: Call, candidates: tuple[str, ...]) -> Attempt | None:
    """按 candidates 从锁定的 rule 中为 me 的 call 分配尝试，返回 Attempt 或空值，存储异常向上传递。"""
    now = time.time()
    for name in candidates:
        config = rule.config["providers"][name]
        health = rule.health[name].copy()
        if not eligible(session, rule, config):
            continue
        if health["state"] != "closed":
            if health["retry_at"] > now:
                continue
            # 用可过期的独占探测代次防止多实例同时冲击刚恢复的上游。
            health.update(state="half_open", retry_at=now + LEASE, epoch=uid())
            record(session, me, "probe", "冷却结束，租用单次恢复探测", name, call.id)
        fault = config["mode"] == "offline" and health["fault"] > 0
        if fault:
            health["fault"] -= 1
        rule.health = {**rule.health, name: health}
        call.provider = name
        call.fallback = name == "backup"
        if call.fallback:
            record(session, me, "fallback", "主供应商不可用，改由备用供应商处理", name, call.id)
        # 旧的共享策略没有冻结调用通道，不能猜测其已获准向 AppKey 发送数据。
        source = "offline" if config["mode"] == "offline" else config.get("source", "upstream")
        mapping, ref = config.get("models", {}), config["secret_ref"]
        price = None
        if config["mode"] == "external":
            call.price_version = UNPRICED
            price = tariff(me.shop_id, ref, mapping.get(call.model, ""))
        return Attempt(name, config["mode"], ref, health["epoch"], fault, mapping, source,
                       config.get("model_version", ""), price=price)
    call.status = "failed"
    if not call.reason and rule.config.get("pending_providers"):
        call.reason = "旧版评测缺少候选签收，暂不接收业务流量"
        for pending in rule.config["pending_providers"].values():
            try:
                if configured_models(me.shop_id, pending["secret_ref"]) != pending["models"]:
                    call.reason = "上游模型映射已变更，需重新评测发布"
            except UpstreamFailure:
                call.reason = "待签收节点部署配置不可用"
    call.reason = call.reason or "暂无可用供应商"
    record(session, me, "unavailable", call.reason, call.provider or "", call.id)
    return None


def settle_health(session: Session, me: Actor, rule: Policy, call: Call, attempt: Attempt, failure: str) -> None:
    """按 attempt 和 failure 更新 rule 健康状态，用 session 为 me 的 call 留证，无返回，存储异常向上传递。"""
    name = attempt.name
    if attempt.candidate_id:
        # 评测失败不能给在线供应商计入熔断，更不能借用备用节点冒充被评测模型。
        if failure:
            record(session, me, "candidate_failed", failure, name, call.id)
        return
    health = rule.health[name].copy()
    if health["epoch"] != attempt.epoch:
        record(session, me, "late", "迟到结果不参与当前熔断计数", name, call.id)
        return
    if failure:
        health["failures"] += 1
        record(session, me, "failure", f"连续失败 {health['failures']} 次，{failure}", name, call.id)
        if health["failures"] >= 3 or health["state"] == "half_open":
            health.update(state="open", retry_at=time.time() + COOLDOWN, epoch=uid())
            record(session, me, "open", "已熔断，冷却 30 秒", name, call.id)
    else:
        if health["state"] == "half_open":
            record(session, me, "recovered", "探测成功，恢复正常路由", name, call.id)
        health.update(state="closed", failures=0, retry_at=None)
    rule.health = {**rule.health, name: health}


def admit(session: Session, me: Actor, request: Request, body: Chat) -> tuple[Call, Attempt | None]:
    """校验 me 的 request 和 body 并在 session 预占额度，返回账单及尝试，拒绝抛 HTTPException。"""
    inspect_chat(body)
    identifiers = request.headers.getlist("X-Atlas-Candidate")
    if len(identifiers) > 1:
        raise HTTPException(422, "禁止传递多个候选编号")
    raw_key = request.headers.get("Idempotency-Key")
    if raw_key is not None and not 1 <= len(raw_key) <= 128:
        raise HTTPException(422, "请求去重标识长度无效")
    request_key = digest(raw_key) if raw_key else None
    call_id = "chatcmpl-" + uid()
    if os.getenv("ATLAS_GATEWAY_SAFETY", "local") != "local":
        # 先释放身份查询连接，远端风控期间不占用店铺互斥行。
        session.rollback()
        safety(me, "input", last_user(body), call_id)
    rule = policy(session, me.shop_id, lock=True)
    scene, model = route(body, request.headers.get("X-Atlas-Scene"), rule.config.get("routes"))
    candidate = reserve_candidate(session, rule, me, body, identifiers[0]) if identifiers else None
    if me.user_id.startswith("key:"):
        # 在发放额度的最终写入边界再次核验，和撤销操作共用同一把店铺锁。
        valid = session.scalar(select(Credential.id).where(
            Credential.id == me.user_id[4:], Credential.shop_id == me.shop_id,
            Credential.model == body.model, Credential.active.is_(True)))
        if not valid:
            raise HTTPException(401, "虚拟密钥已撤销")
    if request_key and session.scalar(select(Call.id).where(
        Call.shop_id == me.shop_id, Call.principal == me.user_id, Call.request_key == request_key
    )):
        raise HTTPException(409, "相同请求已受理，禁止重复调用")
    usage(session, rule, me.user_id, body.model, reserve=True)
    # 中断的外部请求是否已计费不可判定，过期后只做标记，不重放也不自动释放额度。
    expired = session.execute(update(Call).where(
        Call.shop_id == me.shop_id, Call.status == "pending", Call.created_at < time.time() - PENDING_TTL
    ).values(status="failed", reason="处理超时，需人工核账"))
    if expired.rowcount:
        record(session, me, "expired", f"发现 {expired.rowcount} 条超时请求，未重放")
    call = Call(id=call_id, shop_id=me.shop_id, principal=me.user_id,
                request_key=request_key, requested=body.model, scene=scene, model=model, version=rule.version)
    session.add(call)
    if candidate:
        call.provider, call.price_version = "candidate", UNPRICED
        attempt = Attempt("candidate", "external", candidate.secret_ref, candidate.id, False, candidate.models,
                          candidate.source, candidate.fingerprint, candidate.id,
                          tariff(me.shop_id, candidate.secret_ref, candidate.models[model]))
    else:
        attempt = choose(session, me, rule, call, ("primary", "backup"))
    session.commit()
    return call, attempt


def chunks(data: dict, include_usage: bool) -> Iterator[str]:
    """将已验收的 data 拆成 SSE 字符串迭代器，include_usage 控制用量帧，编码异常向上传递。"""
    choice = data["choices"][0]
    msg = choice["message"]
    base = {k: data[k] for k in ("id", "created", "model")}
    base["object"] = "chat.completion.chunk"
    frames = [{"role": "assistant"}]
    content = msg["content"] or ""
    frames.extend({"content": content[i:i + 16]} for i in range(0, len(content), 16))
    for index, tool in enumerate(msg.get("tool_calls", [])):
        frames.append({"tool_calls": [{"index": index, **tool}]})
    for delta in [*frames, {}]:
        frame = {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None if delta else choice["finish_reason"]}]}
        if include_usage:
            frame["usage"] = None
        yield "data: " + json.dumps(frame, ensure_ascii=False) + "\n\n"
    if include_usage and data.get("usage"):
        yield "data: " + json.dumps({**base, "choices": [], "usage": data["usage"]}) + "\n\n"
    yield "data: [DONE]\n\n"


@router.post("/v1/chat/completions", response_model=None)
def complete(request: Request, body: Chat, session: Session = Depends(db)) -> dict | StreamingResponse:
    """接收 request、body 和请求级 session，返回标准对话对象或 SSE，鉴权、配额、防护、不可用时抛 HTTPException。"""
    me = identify(request, session, body.model)
    try:
        call, attempt = admit(session, me, request, body)
    except HTTPException as error:
        session.rollback()
        record(session, me, "denied", error.detail, call_id=request.state.request_id)
        session.commit()
        raise
    while attempt:
        failure, blocked, raw = "", None, None
        dispatched = False
        started = time.monotonic()
        try:
            if attempt.fault:
                raise UpstreamFailure("离线演练故障")
            if attempt.mode == "external":
                # 别名背后的模型变更必须重新发布，轮换同一引用下的凭据无需调用方改动。
                if configured_models(me.shop_id, attempt.ref) != attempt.mapping:
                    raise UpstreamFailure("上游模型映射已变更，需重新评测发布")
                if configured_source(attempt.ref) != attempt.source:
                    raise UpstreamFailure("上游调用通道已变更，需重新评测发布")
                if attempt.fingerprint and identity(me.shop_id, attempt.ref, production(session))[2] != attempt.fingerprint:
                    raise UpstreamFailure("上游部署已变更，需重新评测发布")
                # 从这里开始，上游即使超时或回包无效也可能已经计费。不能再次发送同一请求。
                dispatched = True
                raw = external_call(body, call.model, me.shop_id, attempt.ref)
                if attempt.fingerprint and (deployment(raw).get("upstream_model") != attempt.mapping[call.model]
                                            or raw.get("model_origin") == "configured"):
                    raise UpstreamFailure("上游返回的物理模型与签收目标不一致")
                if attempt.ref == "shared" and (not isinstance(raw, dict) or raw.get("source") != attempt.source):
                    raise UpstreamFailure("共享模型返回的通道与授权不一致")
            else:
                raw = local_call(body, call.model, call.scene)
            choice, tokens = verified_result(body, raw)
            output = choice["message"]["content"] or json.dumps(choice["message"]["tool_calls"], ensure_ascii=False)
            safety(me, "output", output, call.id)
        except NotSent as error:
            dispatched, failure = False, str(error)
        except UpstreamFailure as error:
            failure = str(error)
        except HTTPException as error:
            # 安全拒绝不能通过切换模型规避，已实际产生的可核实用量仍归集到原请求。
            blocked = error
        elapsed = int((time.monotonic() - started) * 1000)
        rule = policy(session, me.shop_id, lock=True)
        call = session.scalars(select(Call).where(
            Call.shop_id == me.shop_id, Call.id == call.id, Call.principal == me.user_id
        ).execution_options(populate_existing=True)).one()
        if call.status != "pending":
            raise HTTPException(409, "原请求已失效，请人工复核")
        measured = reported_usage(raw)
        count = measured.get("total_tokens")
        metadata = {**deployment(raw), "source": attempt.source}
        if attempt.mode == "external":
            metadata.setdefault("upstream_model", attempt.mapping.get(call.model))
        if attempt.fingerprint:
            metadata["model_version"] = attempt.fingerprint
        if attempt.candidate_id:
            metadata["candidate_id"] = attempt.candidate_id
        if dispatched:
            # 只累计可核实的值。旧表的整数列保存已知部分，明细和价目版本保留未知状态。
            charge = (estimate(attempt.price, measured)
                      if deployment(raw).get("upstream_model") == attempt.mapping[call.model] and count else None)
            billing = "estimated" if charge is not None else "unconfirmed"
            call.price_version = "rate:" + attempt.price["version"] if charge is not None else UNPRICED
            call.cost_cents += charge or 0
        else:
            count = count or 0
            call.price_version = PRICE_VERSION
            charge = cost(call.model, count)
            billing = "estimated" if attempt.mode == "offline" else "not_sent"
            call.cost_cents += charge
        if count is not None:
            call.tokens += count
        call.attempts = [*call.attempts, {
            **metadata, "usage": measured or None, "tariff": attempt.price,
            "provider": attempt.name, "mode": attempt.mode, "latency_ms": elapsed, "tokens": count,
            "cost_cents": charge, "reason": blocked.detail if blocked else failure,
            "billing": billing,
        }]
        settle_health(session, me, rule, call, attempt, failure)
        if blocked:
            call.status, call.reason = "failed", blocked.detail
            record(session, me, "blocked", blocked.detail, attempt.name, call.id)
            session.commit()
            raise blocked
        if failure:
            call.reason = failure
            # 仅离线演练、发送前的配置或连接失败允许换路，对端接收状态不明时禁止重放。
            retry = not dispatched and attempt.name == "primary" and rule.version == call.version
            candidates = ("backup",) if retry else ()
            attempt = choose(session, me, rule, call, candidates)
            session.commit()
            continue
        call.status = "success"
        audit(session, me, "gateway.completed", call.id,
              {"model": call.model, "provider": attempt.name, "tokens": count, "source": attempt.source,
               "billing": billing, "version": call.version})
        session.commit()
        data = {
            "id": call.id, "object": "chat.completion", "created": int(call.created_at), "model": metadata.get("upstream_model") or call.model,
            "choices": [choice], **({"usage": tokens} if tokens else {}),
            "gateway": {"provider": call.provider, "scene": call.scene, "fallback": call.fallback,
                        "cost_cents": charge, "mode": attempt.mode, "policy_version": call.version,
                        "billing": call.attempts[-1]["billing"], "logical_model": call.requested,
                        "price_version": None if charge is None else call.price_version,
                        "currency": None if charge is None else "USD", **metadata},
        }
        if body.stream:
            return TrackedStream(data, (body.stream_options or {}).get("include_usage") is True, me)
        return data
    raise HTTPException(503, f"模型供应商不可用，请求号 {call.id}")
