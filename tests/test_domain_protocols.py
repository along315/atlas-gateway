"""以真实 HTTP 编解码验证四种协议的最小交集及最终落库。"""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.gateway_protocols import Assignment, Handoff, ProtocolEvent
from app.gateway_store import Product, seed

TASKS = "/api/gateway/handoffs"


@pytest.fixture(autouse=True)
def sample_catalog(session: Session) -> None:
    """用隔离会话 session（Session）显式创建本模块协议样本，返回 None，数据库异常向上传递。"""
    seed(session, "shop-a")
    session.commit()


def rpc(browser: TestClient, path: str, method: str, **params: object) -> dict:
    """使用 browser 按 path、method 和 params 发 JSON-RPC，返回结果字典，协议错误抛断言异常。"""
    body = {"jsonrpc": "2.0", "id": "test-01", "method": method, "params": params}
    response = browser.post("/api/" + path, json=body).raise_for_status().json()
    assert response["jsonrpc"] == "2.0" and response["id"] == "test-01"
    return response


def request_task(browser: TestClient, event_id: str) -> str:
    """通过 browser 以 event_id 提交 A2A 移交，返回任务号，非待审批状态抛断言异常。"""
    message = {"kind": "message", "role": "user", "messageId": event_id,
               "parts": [{"kind": "data", "data": {"product_id": "TRAVEL-01"}}]}
    result = rpc(browser, "a2a", "message/send", message=message)["result"]
    assert result["status"]["state"] == "input-required"
    return result["id"]


def frames(text: str) -> list[dict]:
    """提取 SSE 文本 text 的 JSON 事件列表，格式非法抛 ValueError。"""
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ")]


def test_mcp_handshake_and_read(client: TestClient, other_client: TestClient, visitor_client: TestClient,
                                session: Session) -> None:
    """用两店及访客客户端和 session 验证 MCP 协商、工具发现和越权，无返回，失败抛断言异常。"""
    assert visitor_client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 403
    init = rpc(client, "mcp", "initialize", protocolVersion="2025-06-18",
               clientInfo={"name": "fixture", "version": "1.0"}, capabilities={})["result"]
    assert init["protocolVersion"] == "2025-06-18" and "tools" in init["capabilities"]
    assert client.post("/api/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
    name = rpc(client, "mcp", "tools/list")["result"]["tools"][0]["name"]
    seed(session, "shop-b")
    session.add(Product(shop_id="shop-b", product_id="B-01", title="仅乙店可见", service="乙店服务"))
    session.commit()
    assert rpc(client, "mcp", "tools/call", name=name, arguments={"product_id": "TRAVEL-01"})[
        "result"]["structuredContent"]["title"] == "远行服务包"
    assert rpc(client, "mcp", "tools/call", name=name, arguments={"product_id": "B-01"})["result"]["isError"]
    assert rpc(other_client, "mcp", "tools/call", name=name, arguments={"product_id": "B-01"})[
        "result"]["structuredContent"]["title"] == "仅乙店可见"
    assert rpc(client, "mcp", "tools/call", name=name, arguments={"shop_id": "shop-b"})["error"]["code"] == -32602
    assert "仅乙店可见" not in client.get("/api/gateway/exchanges").text


def test_a2a_agui_approval(operator_client: TestClient, reviewer_client: TestClient,
                          other_client: TestClient, session: Session) -> None:
    """让运营、审核和异店客户端串联 A2A、AG-UI，以 session 验证唯一分派，无返回，失败抛断言异常。"""
    assert operator_client.get("/api/.well-known/agent-card.json").json()["protocolVersion"] == "0.3.0"
    task = request_task(operator_client, "send-demo")
    assert request_task(operator_client, "send-demo") == task
    assert session.scalar(select(func.count()).select_from(Handoff)) == 1
    assert rpc(other_client, "a2a", "tasks/get", id=task)["error"]["code"] == -32001
    run = {"threadId": task, "runId": "r1", "state": {}, "context": [], "forwardedProps": {},
           "messages": [], "tools": [{"name": "approve_handoff", "description": "移交审批",
                                      "parameters": {"type": "object"}}]}
    first = reviewer_client.post("/api/ag-ui", json=run).raise_for_status()
    events = frames(first.text)
    assert [row["type"] for row in events] == [
        "RUN_STARTED", "TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "RUN_FINISHED"]
    assert json.loads(events[2]["delta"])["product_id"] == "TRAVEL-01"
    resume = reviewer_client.post("/api/ag-ui", headers={"Last-Event-ID": "2"}, json=run)
    assert frames(resume.text) == events[2:]
    assert session.get(Assignment, task) is None
    run.update(runId="r2", messages=[{"id": "review-one", "role": "tool", "toolCallId": task,
                                     "content": json.dumps({"approved": True})}])
    assert operator_client.post("/api/ag-ui", json=run).status_code == 403
    for _ in range(2):
        decision = frames(reviewer_client.post("/api/ag-ui", json=run).raise_for_status().text)
        assert decision[1]["type"] == "TOOL_CALL_RESULT"
    result = rpc(operator_client, "a2a", "tasks/get", id=task)["result"]
    assert result["status"]["state"] == "completed"
    assert result["artifacts"][0]["parts"][0]["data"]["queue"] == "专属出行服务"
    assert session.scalar(select(func.count()).select_from(Assignment)) == 1
    assert session.scalar(select(func.count()).select_from(ProtocolEvent)) == 6
    assert reviewer_client.post(TASKS + f"/{task}/decision", json={"approved": False, "event_id": "late"}).status_code == 409


def test_a2ui_reject_and_injection(operator_client: TestClient, reviewer_client: TestClient,
                                   other_client: TestClient, session: Session) -> None:
    """使用三客户端和 session 验证 A2UI 表单白名单、拒绝及重放，返回空值，失败抛断言异常。"""
    task = request_task(operator_client, "form-demo")
    path = "/api/a2ui/" + task
    assert operator_client.get(path).status_code == 403 and other_client.get(path).status_code == 404
    messages = [json.loads(line) for line in reviewer_client.get(path).text.splitlines()]
    assert messages[1]["beginRendering"]["surfaceId"] == task
    assert reviewer_client.post(path + "/validate", json={"messages": messages}).json()["valid"]
    nodes = messages[0]["surfaceUpdate"]["components"]
    nodes[-1]["component"] = {"WebView": {"url": "https://invalid.example"}}
    assert reviewer_client.post(path + "/validate", json={"messages": messages}).status_code == 422
    action = {"surfaceId": task, "sourceComponentId": "accept", "name": "deny", "context": {},
              "timestamp": "2026-01-01T12:00:00Z"}
    assert reviewer_client.post(path, json={"userAction": action}).status_code == 422
    action.update(sourceComponentId="deny")
    for _ in range(2):
        assert reviewer_client.post(path, json={"userAction": action}).json()["deleteSurface"]["surfaceId"] == task
    assert rpc(operator_client, "a2a", "tasks/get", id=task)["result"]["status"]["state"] == "rejected"
    assert session.get(Assignment, task) is None
    assert reviewer_client.get(TASKS + f"/{task}/events?after=5").json()["items"][0]["seq"] == 6
    assert len(reviewer_client.get("/api/gateway/exchanges").json()["items"]) >= 5


def test_concurrent_votes_and_product_recheck(client: TestClient, reviewer_client: TestClient, session: Session) -> None:
    """用两名有权审批的客户端与 session 验证并发互斥和审批前归属复核，无返回，失败抛断言异常。"""
    task = request_task(client, "race")
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(browser.post, TASKS + f"/{task}/decision", json={
            "approved": approved, "event_id": "race-" + str(approved)})
            for browser, approved in [(client, False), (reviewer_client, True)]]
        assert sorted(f.result().status_code for f in futures) == [200, 409]
    status = session.get(Handoff, task).status
    assert (session.get(Assignment, task) is not None) == (status == "approved")
    next_task = request_task(client, "lost")
    session.delete(session.get(Product, ("shop-a", "TRAVEL-01")))
    session.commit()
    assert client.post(TASKS + f"/{next_task}/decision", json={"event_id": "missing-product", "approved": True}).status_code == 404
    assert session.get(Handoff, next_task).status == "pending"
