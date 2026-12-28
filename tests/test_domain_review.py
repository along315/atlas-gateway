"""自动初审和生产配置的失败关闭检查，和业务用例共同进入仓库 CI。"""

import ast
import json
import re
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.types import Message

from app import domain, gateway_runtime
from app.core import Actor
from app.gateway_store import Event, Product

CHAT = "/api/v1/chat/completions"
ROOT = "/api/gateway"
BODY = {"model": "atlas-auto", "messages": [{"role": "user", "content": "请讲解商品资料"}]}


def test_automated_review() -> None:
    """无参对本次网关业务变更做 AST 初审，返回空值，跨仓依赖、漏注释或调试输出抛 AssertionError。"""
    folder = Path(__file__).resolve().parents[1] / "app"
    files = [folder / "domain.py", *folder.glob("gateway_*.py")]
    assert len(files) >= 2
    for path in files:
        source = path.read_text(encoding="utf-8")
        assert not any(line != line.rstrip() for line in source.splitlines())
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                assert re.search("[一-龥]", ast.get_docstring(node) or ""), (path.name, node.name)
            if isinstance(node, ast.ImportFrom):
                assert node.level < 2 and not (node.module or "").startswith("projects")
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"print", "eval", "exec"}


def test_production_boot_and_release(client: TestClient, session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """用 client、session 和 monkeypatch 验证正式空库、服务授权、冻结快照及模型绑定，无返回，失败抛断言异常。"""
    monkeypatch.setenv("ATLAS_GATEWAY_PROFILE", "production")
    state = client.get(ROOT).json()
    assert not state["ready"] and not session.scalar(select(Product))
    assert client.post(CHAT, json=BODY).status_code == 503
    service_token = "synthetic-service-token-for-isolated-test-only"
    monkeypatch.setenv("ATLAS_SERVICES_JSON", json.dumps([
        {"name": "atlas-advisor", "shop_id": "shop-a", "token": service_token}]))
    headers = {"Authorization": "Bearer " + service_token}
    assert client.post(CHAT, headers=headers, json=BODY).status_code == 403
    monkeypatch.setenv("ATLAS_GATEWAY_CLIENTS_JSON", json.dumps({"shop-a": ["atlas-advisor"]}))
    assert client.post(CHAT, headers=headers, json=BODY).status_code == 503
    product = {"product_id": "DEMO-02", "title": "行前服务", "service": "业务队列"}
    assert client.post(ROOT + "/products", json=product).status_code == 200
    assert client.post(ROOT + "/products", json=product).status_code == 409
    assert session.get(Product, ("shop-a", "DEMO-02")).title == "行前服务"
    path = ROOT + "/providers/primary"
    offline = {"version": 1, "enabled": True, "mode": "offline"}
    assert client.put(path, json=offline).status_code == 409
    change = {**offline, "mode": "external", "secret_ref": "shared"}
    monkeypatch.setenv("ATLAS_LLM_MODE", "cli")
    monkeypatch.setenv("ATLAS_LLM_MODEL", "candidate-v2")
    monkeypatch.setenv("ATLAS_GATEWAY_GATES_JSON", "{}")
    assert client.put(path, json=change).status_code == 409
    binding = {"run_id": "release-one", "dataset_digest": "a" * 64, "target": "advisor"}
    monkeypatch.setenv("ATLAS_GATEWAY_GATES_JSON", json.dumps({"shop-a": {"shared": binding}}))
    proof = {"id": "release-one", "target": "advisor", "judge": "gateway", "status": "completed", "gate": True,
             "safety": {"total": 2, "passed": 2}, "total": 5, "completed": 5, "skipped": 0,
             "dataset_digest": "a" * 64, "stats": {"judge_modes": ["external"], "model_calls": 1,
                                                   "judge_models": ["candidate-v1"]}}

    def evaluation(service: str, me: Actor, method: str, url: str, **kwargs: object) -> httpx.Response:
        """按 service、me、method、url、kwargs 核对门禁调用并返回合成证明，失败抛断言异常。"""
        assert service == "atlas-evals" and me.shop_id == "shop-a" and method == "GET"
        assert url == "/api/runs/release-one" and kwargs["timeout"] == 5
        return httpx.Response(200, json=proof)

    monkeypatch.setattr(domain, "peer", evaluation)
    assert client.put(path, json=change).status_code == 409
    proof["stats"]["judge_models"] = ["candidate-v2"]
    proof["dataset_digest"] = "b" * 64
    assert client.put(path, json=change).status_code == 409
    proof["dataset_digest"] = "a" * 64
    assert client.put(path, json=change).json() == {"version": 2}
    monkeypatch.setenv("ATLAS_LLM_MODEL", "unreviewed")
    assert client.post(CHAT, json=BODY).status_code == 503
    assert "映射已变更" in client.get(ROOT).json()["calls"][0]["reason"]


def test_restore_keeps_quota_and_memory_barrier(client: TestClient) -> None:
    """用 client 检查策略回退和记忆删除后的迟到写入，返回空值，失败抛断言异常。"""
    assert client.post(CHAT, json=BODY).status_code == 200
    assert client.put(ROOT + "/quotas", json={"scope": "shop", "rpm": 1, "monthly": 10, "version": 1}).status_code == 200
    assert client.post(CHAT, json=BODY).status_code == 429
    assert client.post(ROOT + "/versions/1/restore", json={"version": 2}).json()["version"] == 3
    assert client.get(ROOT).json()["quotas"][0]["monthly_used"] == 1
    assert client.post(ROOT + "/versions/1/restore", json={"version": 2}).status_code == 409
    path = ROOT + "/memory"
    before = {"slots": {"language": "中文"}, "history": []}
    saved = client.put(path, json=before).json()
    assert client.delete(path).status_code == 200
    assert client.put(path, json=saved).status_code == 409
    assert client.put(path, json=before).status_code == 409
    empty = client.get(path).json()
    assert empty["slots"] == {} and empty["revision"] > saved["revision"]
    assert client.put(path, json={**empty, "slots": {"product": "NOWHERE"}}).status_code == 404
    assert client.put(path, json={**before, "revision": empty["revision"]}).status_code == 200


def test_safety_peer_fail_closed(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """给 client 以 monkeypatch 安装 P01 合成端，验证拒绝、可用性和同追踪标识，无返回，失败抛断言异常。"""
    traces = []

    def check(service: str, me: Actor, method: str, path: str, **kwargs: object) -> httpx.Response:
        """校验 service、me、method、path 和 kwargs 并拒绝出站，返回合成响应，映射错误抛断言异常。"""
        assert service == "atlas-agentsafety" and path == "/api/check" and method == "POST" and me.shop_id == "shop-a"
        message = kwargs["json"]
        traces.append(message["trace_id"])
        return httpx.Response(200, json={"allowed": message["stage"] == "input"})

    monkeypatch.setenv("ATLAS_GATEWAY_SAFETY", "peer")
    assert client.post(CHAT, json=BODY).status_code == 503
    monkeypatch.setattr(gateway_runtime, "peer", check)
    assert client.post(CHAT, json=BODY).status_code == 422
    assert len(traces) == 2 and traces[0] == traces[1]
    call = client.get(ROOT).json()["calls"][0]
    assert call["id"] == traces[0] and not call["fallback"] and call["status"] == "failed"


@pytest.mark.asyncio
async def test_delivery_interruption(session: Session) -> None:
    """以 session 检查 ASGI 首片之后断开时只留证不重放，返回空值，断言不符抛 AssertionError。"""
    me = Actor("admin-a", "admin", "shop-a", "合成管理员")
    data = {"id": "chatcmpl-test", "created": 1, "model": "atlas-lite",
            "choices": [{"finish_reason": "stop", "message": {"content": "已有回复"}}]}
    response = gateway_runtime.TrackedStream(data, False, me)
    sent = []

    async def send(message: Message) -> None:
        """接收 ASGI message，在首个正文之后模拟断连，返回空值，断连抛 OSError。"""
        if message["type"] == "http.response.body":
            if sent:
                raise OSError("合成断开")
            sent.append(message["body"])

    with pytest.raises(OSError):
        await response.stream_response(send)
    assert len(sent) == 1 and b"chatcmpl-test" in sent[0]
    events = session.scalars(select(Event).where(Event.call_id == data["id"])).all()
    assert len(events) == 1 and events[0].kind == "stream_interrupted"
