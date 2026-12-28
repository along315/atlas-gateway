"""将 MCP 商品读取、A2A 服务任务、AG-UI 审批和 A2UI 表单绑定到同一店铺授权。"""

import json
import re
import time
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import AfterValidator, Field, ValidationError
from sqlalchemy import JSON, Index, String, UniqueConstraint, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .core import Actor, Base, audit, db, require
from .gateway_models import StrictBody, guard
from .gateway_store import Product, iso, policy, uid

router = APIRouter()
operators = require("operator", "agent", "service")
reviewers = require("reviewer")
readers = require("operator", "agent", "reviewer", "service")


def event_identifier(value: str) -> str:
    """校验 value 业务标识并返回原字符串，疑似凭据或联系方式抛 ValueError。"""
    if re.match(r"(?i)^(?:sk-|gw_live_|bearer:|secret:|api[_-]?key:)", value) or re.fullmatch(r"\d{10,19}", value):
        raise ValueError("事件标识不得使用敏感数据")
    return value


EventId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.:-]{1,96}$"), AfterValidator(event_identifier)]
ProductId = Annotated[str, Field(pattern=r"^[A-Z0-9_-]{1,64}$")]


class Handoff(Base):
    """一次移交代表一笔 A2A 任务，保存审批前后的不可变业务标识。"""

    __tablename__ = "gw_handoff"
    __table_args__ = (
        UniqueConstraint("shop_id", "submission"),
        UniqueConstraint("shop_id", "decision"),
        Index("gw_tasks_shop_time", "shop_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    shop_id: Mapped[str]
    initiator: Mapped[str]
    product_id: Mapped[str]
    submission: Mapped[str]
    decision: Mapped[str | None]
    reviewer: Mapped[str | None]
    status: Mapped[str] = mapped_column(default="pending")
    created_at: Mapped[float] = mapped_column(default=time.time)


class Assignment(Base):
    """审批通过后才生成的本地专属服务队列，任务主键阻止重复移交。"""

    __tablename__ = "gw_assignment"
    task_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    shop_id: Mapped[str]
    queue: Mapped[str]
    product_id: Mapped[str]
    created_at: Mapped[float] = mapped_column(default=time.time)


class ProtocolEvent(Base):
    """同任务顺序事件，以持久序号支持浏览器和协议客户端续读。"""

    __tablename__ = "gw_protocol_event"
    shop_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    seq: Mapped[int] = mapped_column(primary_key=True)
    data: Mapped[dict] = mapped_column(JSON)


class Exchange(Base):
    """协议调用的白名单请求字段、结果和权限依据，不保留任意客户端原文。"""

    __tablename__ = "gw_exchange"
    __table_args__ = (Index("gw_exchange_shop_time", "shop_id", "created_at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    shop_id: Mapped[str]
    actor_id: Mapped[str]
    role: Mapped[str]
    protocol: Mapped[str]
    request_json: Mapped[dict] = mapped_column(JSON)
    result: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[float] = mapped_column(default=time.time)


class Start(StrictBody):
    """仅接收幂等标识和商品码，目标服务由服务端确定。"""

    product_id: ProductId
    event_id: EventId


class Decision(StrictBody):
    """审批动作绑定单一事件标识，布尔值不得由非空字符串替代。"""

    approved: bool = Field(strict=True)
    event_id: EventId


class Rpc(StrictBody):
    """支持 JSON-RPC 2.0 单请求和无编号的初始化通知。"""

    jsonrpc: Literal["2.0"]
    method: str = Field(max_length=80)
    id: int | str | None = None
    params: dict = Field(default_factory=dict)


def exchange(session: Session, me: Actor, protocol: str, request: dict, result: dict) -> None:
    """用 session 记录 me 在 protocol 的脱敏 request、result，返回空值，存储异常向上传递。"""
    session.add(Exchange(shop_id=me.shop_id, actor_id=me.user_id, role=me.role, protocol=protocol,
                         request_json=request, result=result))
    audit(session, me, "gateway.protocol", protocol, {"role": me.role, "outcome": result.get("status", "ok")})


def lookup(session: Session, me: Actor, product_id: str) -> Product:
    """按 me 登录店铺从 session 查询 product_id，返回 Product，未找到抛 404。"""
    product = session.get(Product, (me.shop_id, product_id))
    if not product:
        raise HTTPException(404, "本店未找到该商品")
    guard(product.title + product.service, "检索")
    return product


def get_task(session: Session, me: Actor, task_id: str) -> Handoff:
    """在 session 查询 me 有权读取的 task_id，返回移交对象，跨店或未找到抛 404。"""
    row = session.scalar(select(Handoff).where(Handoff.id == task_id, Handoff.shop_id == me.shop_id))
    if not row or (me.role in {"service", "agent"} and me.user_id != row.initiator):
        raise HTTPException(404, "未找到服务移交")
    return row


def form(task_id: str) -> dict:
    """根据 task_id 生成 A2UI 0.8 白名单表单字典，无业务异常。"""
    nodes = [
        {"id": "root", "component": {"Column": {"children": {"explicitList": ["title", "accept", "deny"]}}}},
        {"id": "title", "component": {"Text": {"text": {"literalString": "是否移交专属服务？"}}}},
    ]
    for key, label in (("accept", "批准"), ("deny", "拒绝")):
        nodes.append({"id": key + "_text", "component": {"Text": {"text": {"literalString": label}}}})
        nodes.append({"id": key, "component": {"Button": {
            "child": key + "_text", "action": {"name": key, "context": []}
        }}})
    return {"messages": [{"surfaceUpdate": {"surfaceId": task_id, "components": nodes}},
                         {"beginRendering": {"surfaceId": task_id, "root": "root"}}]}


def summary(row: Handoff) -> dict:
    """将移交 row 转成控制台字段字典，无业务异常。"""
    return {"id": row.id, "status": row.status, "product_id": row.product_id, "created_at": iso(row.created_at)}


def append_event(session: Session, row: Handoff, seq: int, data: dict) -> None:
    """为 session 中的 row 移交追加 seq 序号和 data 事件，返回空值，冲突在提交时抛数据库异常。"""
    session.add(ProtocolEvent(shop_id=row.shop_id, task_id=row.id, seq=seq, data=data))


def submit(session: Session, me: Actor, body: Start, protocol: str) -> Handoff:
    """为 me 在 session 受理来自 protocol 的 body，返回已有或新任务，越权、商品失效或重复冲突抛 HTTPException。"""
    if me.role not in {"admin", "operator", "agent", "service"}:
        raise HTTPException(403, "无权发起移交")
    policy(session, me.shop_id, lock=True)
    row = session.scalar(select(Handoff).where(Handoff.shop_id == me.shop_id, Handoff.submission == body.event_id))
    if row:
        if row.initiator != me.user_id or row.product_id != body.product_id:
            raise HTTPException(409, "移交事件编号已用于其他请求")
        return row
    product = lookup(session, me, body.product_id)
    row = Handoff(shop_id=me.shop_id, initiator=me.user_id, product_id=product.product_id, submission=body.event_id)
    session.add(row)
    session.flush()
    # 首轮仅请求前端工具审批，不能提前生成服务队列项。
    events = [
        {"type": "RUN_STARTED", "threadId": row.id, "runId": row.id},
        {"type": "TOOL_CALL_START", "toolCallId": row.id, "toolCallName": "approve_handoff"},
        {"type": "TOOL_CALL_ARGS", "toolCallId": row.id,
         "delta": json.dumps({"product_id": row.product_id}, ensure_ascii=False)},
        {"type": "TOOL_CALL_END", "toolCallId": row.id},
        {"type": "RUN_FINISHED", "threadId": row.id, "runId": row.id},
    ]
    for seq, data in enumerate(events, 1):
        append_event(session, row, seq, data)
    exchange(session, me, protocol, body.model_dump(), summary(row))
    return row


def decide(session: Session, me: Actor, task_id: str, body: Decision, protocol: str) -> Handoff:
    """用 session 原子处理 me 对 task_id 的 protocol 审批 body，返回任务，权限、状态或事件冲突抛 HTTPException。"""
    if me.role not in {"admin", "reviewer"}:
        raise HTTPException(403, "审批需要审核主管权限")
    policy(session, me.shop_id, lock=True)
    row = get_task(session, me, task_id)
    target = "approved" if body.approved else "rejected"
    if row.status != "pending":
        if row.decision == body.event_id and row.status == target and row.reviewer == me.user_id:
            return row
        raise HTTPException(409, "任务已审批，不能覆盖既有决定")
    if session.scalar(select(Handoff.id).where(Handoff.shop_id == me.shop_id, Handoff.decision == body.event_id)):
        raise HTTPException(409, "事件编号已用于其他审批")
    if body.approved:
        # 重新核实商品归属和当前队列，拒绝使用审批前缓存的路由或客户端指定的队列。
        product = lookup(session, me, row.product_id)
        session.add(Assignment(task_id=row.id, shop_id=me.shop_id, product_id=row.product_id, queue=product.service))
    row.status, row.decision, row.reviewer = target, body.event_id, me.user_id
    append_event(session, row, 6, {"type": "TOOL_CALL_RESULT", "messageId": body.event_id, "toolCallId": row.id,
                                   "role": "tool", "content": json.dumps({"approved": body.approved})})
    exchange(session, me, protocol, {"task_id": task_id, **body.model_dump()}, summary(row))
    return row


def read_events(session: Session, me: Actor, task_id: str, after: int) -> list[dict]:
    """为 me 从 session 读取 task_id 中 seq 大于 after 的事件列表，越权或不存在抛 404。"""
    get_task(session, me, task_id)
    rows = session.scalars(select(ProtocolEvent).where(ProtocolEvent.shop_id == me.shop_id,
                           ProtocolEvent.task_id == task_id, ProtocolEvent.seq > after).order_by(ProtocolEvent.seq))
    return [{"seq": row.seq, "type": row.data["type"], "data": row.data} for row in rows]


@router.get("/gateway/handoffs")
def tasks(me: Actor = Depends(readers), session: Session = Depends(db)) -> dict:
    """按 me 的权限从 session 返回最近百条移交列表，存储异常向上传递。"""
    stmt = select(Handoff).where(Handoff.shop_id == me.shop_id)
    if me.role in {"service", "agent"}:
        stmt = stmt.where(Handoff.initiator == me.user_id)
    return {"items": [summary(row) for row in session.scalars(stmt.order_by(Handoff.created_at.desc()).limit(100))]}


@router.post("/gateway/handoffs")
def start_task(body: Start, me: Actor = Depends(operators), session: Session = Depends(db)) -> dict:
    """给 me 在 session 建立 body 所述任务，返回任务与表单字典，参数或幂等冲突抛 HTTPException。"""
    row = submit(session, me, body, "console.submit")
    session.commit()
    return {**summary(row), "form": form(row.id)}


@router.post("/gateway/handoffs/{task_id}/decision")
def review(task_id: str, body: Decision, me: Actor = Depends(reviewers), session: Session = Depends(db)) -> dict:
    """按 me 对 task_id 的 body 执行审批，提交 session 返回任务表单，冲突或权限不足抛 HTTPException。"""
    row = decide(session, me, task_id, body, "console.decision")
    session.commit()
    return {**summary(row), "form": form(row.id)}


@router.get("/gateway/handoffs/{task_id}/events")
def task_events(task_id: str, after: int = Query(default=0, ge=0), me: Actor = Depends(readers),
                session: Session = Depends(db)) -> dict:
    """按 task_id、after、me 从 session 返回事件字典，任务不可见抛 404。"""
    return {"items": read_events(session, me, task_id, after)}


@router.get("/gateway/exchanges")
def exchanges(me: Actor = Depends(require("reviewer")), session: Session = Depends(db)) -> dict:
    """从 session 读取 me 店铺最近百条脱敏协议交换字典，数据库异常向上传递。"""
    rows = session.scalars(select(Exchange).where(Exchange.shop_id == me.shop_id)
                           .order_by(Exchange.created_at.desc()).limit(100))
    return {"items": [{"id": r.id, "role": r.role, "protocol": r.protocol, "request": r.request_json,
                       "result": r.result, "created_at": iso(r.created_at)} for r in rows]}


def rpc_reply(body: Rpc, result: dict | None = None, code: int = 0, message: str = "") -> dict:
    """按 body 请求编号与 result 或 code、message 构造 JSON-RPC 回复字典，无业务异常。"""
    reply = {"jsonrpc": "2.0", "id": body.id}
    if code:
        reply["error"] = {"code": code, "message": message}
    else:
        reply["result"] = result
    return reply


@router.post("/mcp", response_model=None)
def mcp(body: Rpc, me: Actor = Depends(readers), session: Session = Depends(db)) -> dict | Response:
    """为 me 在 session 处理 MCP body，返回 JSON-RPC 对象或通知确认，越权在入口抛 403。"""
    schema = {"type": "object", "required": ["product_id"], "additionalProperties": False,
              "properties": {"product_id": {"type": "string", "pattern": "^[A-Z0-9_-]{1,64}$"}}}
    if body.method == "initialize":
        return rpc_reply(body, {"protocolVersion": "2025-06-18", "capabilities": {"tools": {"listChanged": False}},
                                "serverInfo": {"name": "atlas-gateway", "version": "1.0.0"}})
    if body.method == "notifications/initialized" and body.id is None:
        return Response(status_code=202)
    if body.method == "ping":
        return rpc_reply(body, {})
    if body.method == "tools/list":
        return rpc_reply(body, {"tools": [{"name": "product_lookup", "description": "读取本店公开商品",
                                           "inputSchema": schema, "annotations": {"readOnlyHint": True}}]})
    if body.method != "tools/call":
        return rpc_reply(body, code=-32601, message="不支持的 MCP 方法")
    arguments = body.params.get("arguments")
    if (body.params.get("name") != "product_lookup" or not isinstance(arguments, dict)
            or set(arguments) != {"product_id"}):
        return rpc_reply(body, code=-32602, message="仅支持本店商品查询")
    try:
        product_id = Start(product_id=arguments["product_id"], event_id="lookup").product_id
    except ValidationError:
        return rpc_reply(body, code=-32602, message="商品编号格式错误")
    policy(session, me.shop_id)
    try:
        product = lookup(session, me, product_id)
        data = {"product_id": product.product_id, "title": product.title, "service": product.service}
        result = {"structuredContent": data, "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                  "isError": False}
    except HTTPException:
        result = {"isError": True, "content": [{"type": "text", "text": "商品不可见或资料未通过防护"}]}
    exchange(session, me, "MCP.tools/call", {"name": "product_lookup", "arguments": arguments}, result)
    session.commit()
    return rpc_reply(body, result)


@router.get("/.well-known/agent-card.json")
def card(request: Request) -> dict:
    """从 request 的应用基址发布服务发现字典，无业务异常。"""
    return {"protocolVersion": "0.3.0", "name": "Atlas 专属服务", "description": "审批后移交本店专属服务队列",
            "url": str(request.base_url).rstrip("/") + "/api/a2a", "version": "1.0.0", "preferredTransport": "JSONRPC",
            "capabilities": {"streaming": False}, "defaultInputModes": ["application/json"],
            "defaultOutputModes": ["application/json"], "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}},
            "security": [{"bearer": []}], "skills": [{"id": "request_handoff", "name": "移交专属服务",
                "description": "使用包含 product_id 的 DataPart 提交移交", "tags": ["service"]}]}


@router.post("/a2a")
def a2a(body: Rpc, me: Actor = Depends(readers), session: Session = Depends(db)) -> dict:
    """按 me、session 处理 body 中的 A2A 发送或轮询，返回任务或 JSON-RPC 错误，权限拒绝抛 403。"""
    try:
        if body.method == "message/send":
            message = body.params["message"]
            parts = message["parts"]
            if (message["role"] != "user" or message["kind"] != "message" or len(parts) != 1
                    or parts[0]["kind"] != "data" or set(parts[0]["data"]) != {"product_id"}):
                raise ValueError
            start = Start(product_id=parts[0]["data"]["product_id"], event_id=message["messageId"])
            row = submit(session, me, start, "A2A.message/send")
        elif body.method == "tasks/get":
            task_id = body.params["id"]
            if not isinstance(task_id, str):
                raise ValueError
            row = get_task(session, me, task_id)
        else:
            return rpc_reply(body, code=-32601, message="不支持的 A2A 方法")
    except (TypeError, KeyError, IndexError, ValueError):
        return rpc_reply(body, code=-32602, message="需要包含商品编号的单个 DataPart 或有效任务编号")
    except HTTPException as error:
        session.rollback()
        exchange(session, me, "A2A.denied", {"method": body.method}, {"status": "rejected", "code": error.status_code})
        session.commit()
        if error.status_code == 403:
            raise
        return rpc_reply(body, code=-32001 if error.status_code == 404 else -32602, message=error.detail)
    state = {"pending": "input-required", "approved": "completed", "rejected": "rejected"}[row.status]
    result = {"kind": "task", "id": row.id, "contextId": row.id, "status": {"state": state}}
    if row.status == "approved":
        assignment = session.scalar(select(Assignment).where(Assignment.task_id == row.id, Assignment.shop_id == me.shop_id))
        result["artifacts"] = [{"artifactId": row.id, "name": "服务分派", "parts": [
            {"kind": "data", "data": {"product_id": row.product_id, "queue": assignment.queue}}]}]
    if body.method == "tasks/get":
        exchange(session, me, "A2A.tasks/get", {"id": row.id}, result)
    session.commit()
    return rpc_reply(body, result)


class RunInput(StrictBody):
    """AG-UI 的运行输入，支持已有任务的审批工具及工具结果续交。"""

    threadId: EventId
    runId: EventId
    messages: list[dict] = Field(max_length=64)
    tools: list[dict]
    context: list[dict]
    state: dict | None = None
    forwardedProps: dict | None = None
    parentRunId: str | None = None


@router.post("/ag-ui")
def ag_ui(body: RunInput, request: Request, me: Actor = Depends(readers),
          session: Session = Depends(db)) -> StreamingResponse:
    """在 session 校验 me、body 和 request 续读游标，返回 AG-UI 事件流，非法历史或越权抛 HTTPException。"""
    try:
        cursor = int(request.headers.get("Last-Event-ID", "0"))
        if cursor < 0:
            raise ValueError
    except ValueError as error:
        raise HTTPException(422, "事件游标无效") from error
    last = body.messages[-1] if body.messages else {}
    if last.get("role") == "tool":
        if last.get("toolCallId") != body.threadId:
            raise HTTPException(422, "工具结果和审批任务不匹配")
        try:
            content = json.loads(last["content"])
            if set(content) != {"approved"}:
                raise ValueError
            decision = Decision(event_id=last["id"], approved=content["approved"])
        except (TypeError, ValueError, KeyError) as error:
            raise HTTPException(422, "审批工具参数无效") from error
        row = decide(session, me, body.threadId, decision, "AG-UI.toolResult")
        result = read_events(session, me, row.id, 5)[0]["data"]
        frames = [{"type": "RUN_STARTED", "threadId": row.id, "runId": body.runId}, result,
                  {"type": "RUN_FINISHED", "threadId": row.id, "runId": body.runId}]
    else:
        if "approve_handoff" not in {t.get("name") for t in body.tools if isinstance(t.get("name"), str)}:
            raise HTTPException(422, "客户端未声明审批工具")
        rows = read_events(session, me, body.threadId, 0)
        frames = [{**r["data"], **({"runId": body.runId} if "runId" in r["data"] else {})} for r in rows[:5]]
        exchange(session, me, "AG-UI.run", {"threadId": body.threadId, "runId": body.runId, "after": cursor},
                 {"events": len(frames)})
    session.commit()
    # 每个 run 从一开始编号，浏览器只需带回该 run 最后收到的序号。
    stream = (f"id: {i}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
              for i, data in enumerate(frames, 1) if i > cursor)
    return StreamingResponse(stream, media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})


class UserAction(StrictBody):
    """限定表单动作只能来自两个已知按钮，并要求可审计的客户端时间。"""

    name: Literal["accept", "deny"]
    sourceComponentId: Literal["accept", "deny"]
    surfaceId: EventId
    timestamp: datetime
    context: dict


class ActionEnvelope(StrictBody):
    """A2UI 0.8 客户端提交的单一用户动作。"""

    userAction: UserAction


@router.get("/a2ui/{task_id}")
def surface(task_id: str, me: Actor = Depends(reviewers), session: Session = Depends(db)) -> Response:
    """为 me 在 session 加载 task_id 表单，返回 JSONL 消息，任务越店或已决抛 404/409。"""
    row = get_task(session, me, task_id)
    if row.status != "pending":
        raise HTTPException(409, "任务已审批")
    result = form(row.id)
    exchange(session, me, "A2UI.surface", {"task_id": task_id}, result)
    session.commit()
    return Response("".join(json.dumps(m, ensure_ascii=False) + "\n" for m in result["messages"]),
                    media_type="application/jsonl")


@router.post("/a2ui/{task_id}/validate")
def validate_form(task_id: str, body: dict, me: Actor = Depends(reviewers), session: Session = Depends(db)) -> dict:
    """在 session 校验 me 所见 task_id 的 body 表单，返回通过标记，非法组件、动作或绑定抛 422。"""
    get_task(session, me, task_id)
    # 允许的实例只有后端签发的图结构，合法类型也不能替换按钮动作或重定向数据源。
    if body != form(task_id):
        exchange(session, me, "A2UI.validate", {"task_id": task_id}, {"status": "rejected"})
        session.commit()
        raise HTTPException(422, "表单含非法组件、引用或动作")
    return {"valid": True}


@router.post("/a2ui/{task_id}")
def action(task_id: str, body: ActionEnvelope, me: Actor = Depends(reviewers), session: Session = Depends(db)) -> dict:
    """按 me、session 校验 task_id 与 body 的动作并返回删除表面指令，伪造、过期或冲突抛 HTTPException。"""
    item = body.userAction
    if (item.surfaceId != task_id or item.name != item.sourceComponentId or item.context
            or item.timestamp.tzinfo is None):
        raise HTTPException(422, "审批表单动作或绑定无效")
    decision = Decision(event_id=f"form:{task_id}:{item.name}", approved=item.name == "accept")
    decide(session, me, task_id, decision, "A2UI.userAction")
    session.commit()
    return {"deleteSurface": {"surfaceId": task_id}}


class RegisterProduct(StrictBody):
    """管理员登记本店公开商品与目标队列，拒绝携带价格、客户资料或操作指令。"""

    product_id: ProductId
    title: str = Field(min_length=1, max_length=96)
    service: str = Field(min_length=1, max_length=96)


@router.post("/gateway/products")
def register_product(body: RegisterProduct, me: Actor = Depends(require("admin")), session: Session = Depends(db)) -> dict:
    """用 session 为 me 登记 body 商品，返回公开编号，重复或材料不合规抛 409/422。"""
    guard(body.title + " " + body.service, "输入")
    if not body.title.strip() or not body.service.strip():
        raise HTTPException(422, "商品与队列名称不能为空")
    policy(session, me.shop_id, lock=True)
    if session.get(Product, (me.shop_id, body.product_id)):
        raise HTTPException(409, "本店商品已存在")
    session.add(Product(shop_id=me.shop_id, **body.model_dump()))
    audit(session, me, "gateway.product.created", body.product_id)
    session.commit()
    return {"product_id": body.product_id}
