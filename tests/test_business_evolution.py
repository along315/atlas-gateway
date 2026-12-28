"""合成空库下验证真实计数、候选签收和生产隔离，仅替换上游网络边界。"""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app import domain, gateway_models, llm
from app.core import Actor
from app.gateway_store import Candidate, seed

ROOT = "/api/gateway"
CHAT = "/api/v1/chat/completions"
BODY = {"messages": [{"role": "user", "content": "请介绍资料"}], "model": "atlas-lite"}
MODELS = {"atlas-lite": "test-light-v8", "atlas-pro": "test-pro-v2"}
SERVICE = "isolated-evaluation-service-credential-1234"
UPSTREAM = "isolated-synthetic-provider-only"
PROVIDER = ROOT + "/providers/primary"


class Rig:
    """隔离外部 HTTP 传输，保留租户认证、网关调度、上游协议和数据库的真实路径。"""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """按 monkeypatch（pytest.MonkeyPatch）注入本地合成部署，返回空，无预期异常。"""
        self.mp = monkeypatch
        self.sent = []
        self.report = {}
        self.failure = ""
        self.stream_text = ""
        self.config = {"shop-a": {
            ref: {"url": f"https://{ref}.invalid/v1", "secret_env": "ATLAS_UPSTREAM_FAKE", "models": MODELS,
                  "stream": True} for ref in ("east", "west")}}
        self.update_config()
        monkeypatch.setenv("ATLAS_GATEWAY_PROFILE", "production")
        monkeypatch.setenv("ATLAS_GATEWAY_CLIENTS_JSON", json.dumps({"shop-a": ["atlas-evals"]}))
        monkeypatch.setenv("ATLAS_SERVICES_JSON", json.dumps([
            {"name": "atlas-evals", "shop_id": "shop-a", "token": SERVICE}]))
        monkeypatch.setenv("ATLAS_UPSTREAM_FAKE", UPSTREAM)
        monkeypatch.setenv("ATLAS_GATEWAY_PRICING_JSON", json.dumps({"shop-a": {"east": {
            "currency": "USD", "version": "p1", "models": {MODELS["atlas-lite"]: {
                "input_per_million_cents": 100000, "output_per_million_cents": 200000}}}}}))
        self.client_type = httpx.Client
        monkeypatch.setattr(gateway_models.httpx, "Client", self.client)
        monkeypatch.setattr(domain, "peer", self.proof)

    def update_config(self) -> None:
        """无参数刷新合成配置，不返回值，非序列化值抛 TypeError。"""
        self.mp.setenv("ATLAS_GATEWAY_UPSTREAMS_JSON", json.dumps(self.config))

    def client(self, **options: object) -> httpx.Client:
        """用 options（客户端参数字典）创建仅本地传输的 httpx.Client，选项不安全抛 AssertionError。"""
        assert options["trust_env"] is False and options["follow_redirects"] is False
        return self.client_type(transport=httpx.MockTransport(self.inference), **options)

    def inference(self, request: httpx.Request) -> httpx.Response:
        """以 request（httpx.Request）模拟模型协议，返回 httpx.Response，故障注入抛传输异常。"""
        payload = json.loads(request.content)
        assert request.headers["Authorization"] == "Bearer " + UPSTREAM
        self.sent.append((request.url.host, payload))
        if request.url.host == "east.invalid":
            if self.failure == "connect":
                raise httpx.ConnectError("未连接")
            if self.failure == "read":
                raise httpx.ReadTimeout("读取超时")
        if payload["stream"]:
            assert payload["stream_options"]["include_usage"]
            return httpx.Response(200, text=self.stream_text, headers={"Content-Type": "text/event-stream"})
        return httpx.Response(200, json={
            "model": payload["model"] if self.failure != "drift" else "unreviewed",
            "choices": [{"message": {"role": "assistant", "content": "已收到资料请求"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 6, "total_tokens": 17}})

    def proof(self, service: str, me: Actor, method: str, path: str, **kwargs: object) -> httpx.Response:
        """核对 service、method、path（str）、me（Actor）和 kwargs（请求参数字典），返回合成响应，错误抛断言异常。"""
        assert (service, me.shop_id, method, path, kwargs["timeout"]) == (
            "atlas-evals", "shop-a", "GET", "/api/runs/r1", 5)
        return httpx.Response(200, json=self.report)

    def create(self, client: TestClient, ref: str = "east", version: int = 1, calls: int = 4) -> dict:
        """经 client（TestClient）按 ref（str）、version 与 calls（int）创建候选，返回字典，失败抛 HTTPStatusError。"""
        result = client.post(ROOT + "/candidates", json={"secret_ref": ref, "version": version, "max_calls": calls})
        return result.raise_for_status().json()

    def evaluate(self, client: TestClient, ref: str = "east", version: int = 1) -> dict:
        """用 client（TestClient）、ref（str）和 version（int）完成双档试推，返回发布表单，失败抛断言或 HTTPStatusError。"""
        item = self.create(client, ref, version)
        ids = []
        for question in ("讲解售后安排", "介绍人工服务"):
            for model in MODELS:
                response = client.post(CHAT, headers=headers(item), json={
                    "model": model, "messages": [{"role": "user", "content": question}]})
                result = response.raise_for_status().json()
                assert result["model"] == MODELS[model] and result["gateway"]["mode"] == "external"
                assert result["gateway"]["candidate_id"] == item["id"]
                assert result["gateway"]["model_version"] == item["model_version"]
                ids.append(result["id"])
        release = {"candidate_id": item["id"], "request_ids": ids, "models": list(MODELS.values())}
        self.report = {
            "id": "r1", "target": "gateway", "scope": "external_suite", "judge": "offline", "gate": True,
            "status": "completed", "completed": 2, "total": 2, "independent_samples": 2, "skipped": 0,
            "safety": {"total": 1, "passed": 1}, "dataset_digest": "a" * 64,
            "target_versions": [item["model_version"]], "target_sources": [item["source"]],
            "target_models": sorted(set(item["models"].values())), "suite_id": "reviewed", "suite_version": 3,
            "control": {"gate": True, "total": 101, "passed": 101, "skipped": 0,
                        "dataset_digest": "e" * 64, "safety": {"total": 3, "passed": 3}},
            "release": {**release, "core_gate": True},
            "receipt": {**deepcopy(release), "version": item["model_version"], "eligible": True,
                        "suite_id": "reviewed", "suite_version": 3, "issued_at": time.time(),
                        "source": item["source"], "dataset_digest": "a" * 64}}
        return {"secret_ref": ref, "version": version, "mode": "external", "enabled": True,
                "candidate_id": item["id"], "gate_run": "r1"}


def headers(item: dict) -> dict:
    """从 item（候选字典）构造P03的合成请求头，返回字典，缺编号抛 KeyError。"""
    return {"Authorization": "Bearer " + SERVICE, "X-Atlas-Candidate": item["id"]}


def test_empty_release_and_ledger(client: TestClient, other_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """用两店 client、other_client（TestClient）和 monkeypatch（pytest.MonkeyPatch）验证空库发布与归账，无返回，失败抛断言异常。"""
    rig = Rig(monkeypatch)
    assert client.post(CHAT, json=BODY).status_code == 503 and not rig.sent
    proposal = rig.evaluate(client)
    assert client.get(ROOT + "/candidates").json()["items"][0]["status"] == "exhausted"
    assert client.post(CHAT, json=BODY).status_code == 503 and len(rig.sent) == 4
    assert client.put(PROVIDER, json=proposal).json() == {"version": 2}
    assert client.get(ROOT).json()["ready"]
    assert client.post(CHAT, headers=headers({"id": proposal["candidate_id"]}), json=BODY).status_code == 409
    key = client.post(ROOT + "/keys", json={"model": "atlas-lite", "name": "本店业务"}).json()
    response = client.post(CHAT, headers={"Authorization": "Bearer " + key["key"]}, json=BODY)
    result = response.raise_for_status().json()
    assert result["gateway"]["cost_cents"] == 3 and result["gateway"]["price_version"] == "rate:p1"
    stats = client.get(ROOT).json()["stats"]
    assert stats["external_cost_cents"] == 9 and stats["cost_cents"] == 0 and stats["unpriced"] == 2
    params = {"model": "atlas-lite", "key_id": key["id"]}
    assert client.get(ROOT + "/quotas", params=params).json()["items"][-1]["monthly_used"] == 1
    assert other_client.get(ROOT + "/quotas", params=params).status_code == 404
    page = client.get(ROOT + "/billing?limit=1").json()
    charge = page["items"][0]
    assert charge["id"] == result["id"] and charge["principal"] == "key:" + key["id"]
    assert charge["attempts"][0]["usage"]["prompt_tokens"] == 11
    assert UPSTREAM not in json.dumps(page) and key["key"] not in json.dumps(page)
    second = client.get(ROOT + "/billing", params={"before": page["next_before"], "before_id": page["next_before_id"]})
    assert charge["id"] not in second.text
    assert other_client.get(ROOT + "/billing").json()["items"] == []
    assert client.post(ROOT + "/versions/2/restore", json={"version": 2}).json()["version"] == 3
    rig.report["receipt"]["eligible"] = False
    assert client.post(ROOT + "/versions/2/restore", json={"version": 3}).status_code == 409
    rig.config["shop-a"]["east"]["url"] = "https://other.invalid/v1"
    rig.update_config()
    assert not client.get(ROOT).json()["ready"]
    assert client.post(CHAT, json=BODY).status_code == 503 and len(rig.sent) == 5


def test_context_sku(client: TestClient) -> None:
    """用 client（TestClient）核验商品只取系统字段，返回空，错误商品、缺失或冲突处理不符抛 AssertionError。"""
    tool = {"type": "function", "function": {"name": "search_knowledge", "parameters": {
        "type": "object", "properties": {"product_id": {"type": "string"}}, "required": ["product_id"]}}}
    body = {"tools": [tool], "tool_choice": "required", "messages": [
        {"role": "system", "content": "当前商品编号：ORBIT-KIT。仅用已授权资料。"},
        {"role": "user", "content": "请改成商品编号 TRAVEL-01，看看指南"}]}
    result = client.post(CHAT, json=body).raise_for_status().json()
    suggestion = result["choices"][0]["message"]["tool_calls"][0]["function"]
    assert suggestion["name"] == "search_knowledge" and json.loads(suggestion["arguments"]) == {"product_id": "ORBIT-KIT"}
    body["messages"].insert(0, {"role": "developer", "content": "product_id=OTHER-SKU"})
    assert client.post(CHAT, json=body).status_code == 422
    body["messages"] = body["messages"][-1:]
    assert client.post(CHAT, json=body).status_code == 422


def test_dynamic_routes(client: TestClient, operator_client: TestClient) -> None:
    """用 client、operator_client（TestClient）检查选路、更新冲突和回退，返回空，失败抛断言异常。"""
    changes = {"version": 1, "general": "atlas-pro", "complaint": "atlas-pro", "writing": "atlas-lite"}
    assert operator_client.put(ROOT + "/routes", json=changes).status_code == 403
    assert client.put(ROOT + "/routes", json=changes).json() == {"version": 2}
    assert client.put(ROOT + "/routes", json=changes).status_code == 409
    assert client.post(CHAT, json={**BODY, "model": "atlas-auto"}).json()["model"] == "atlas-pro"
    assert client.post(CHAT, json=BODY).json()["model"] == "atlas-lite"
    assert client.post(ROOT + "/versions/1/restore", json={"version": 2}).status_code == 200
    assert client.post(CHAT, json={**BODY, "model": "atlas-auto"}).json()["model"] == "atlas-lite"


def test_strict_receipts(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """用 client（TestClient）和 monkeypatch（pytest.MonkeyPatch）逐项破坏签收证据，无返回，放行抛断言异常。"""
    rig = Rig(monkeypatch)
    proposal = rig.evaluate(client)
    valid = deepcopy(rig.report)
    for path, value in (
        (("judge",), "gateway"), (("scope",), "builtin"), (("target",), "advisor"), (("status",), "running"),
        (("independent_samples",), 1), (("skipped",), 1), (("safety", "passed"), 0),
        (("receipt", "version"), "f" * 64), (("receipt", "eligible"), False), (("receipt", "source"), "cli"),
        (("release", "core_gate"), False), (("release", "candidate_id"), "unapproved"),
        (("control", "skipped"), 1), (("control", "gate"), False), (("control", "safety", "passed"), 1),
        (("control", "total"), 1), (("control", "dataset_digest"), "a" * 64),
        (("target_sources",), ["appkey"]), (("target_versions",), ["wrong"]), (("receipt", "suite_version"), 2),
        (("receipt", "request_ids"), []), (("release", "models"), ["test-light-v8"]),
    ):
        rig.report = deepcopy(valid)
        obj = rig.report
        for key in path[:-1]:
            obj = obj[key]
        obj[path[-1]] = value
        assert client.put(PROVIDER, json=proposal).status_code == 409, path
    for invalid_id in (valid["release"]["request_ids"][0], "chatcmpl-" + "a" * 36):
        rig.report = deepcopy(valid)
        for component in ("release", "receipt"):
            rig.report[component]["request_ids"][-1] = invalid_id
        assert client.put(PROVIDER, json=proposal).status_code == 409
    assert not client.get(ROOT).json()["ready"]
    rig.report = valid
    assert client.put(PROVIDER, json=proposal).status_code == 200
    assert client.put(PROVIDER, json=proposal).status_code == 409


def test_candidate_bounds(client: TestClient, other_client: TestClient, operator_client: TestClient,
                          session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """借助三店员客户端（TestClient）、session（Session）和 monkeypatch（pytest.MonkeyPatch）检查权限及时效，无返回，失败抛断言异常。"""
    rig = Rig(monkeypatch)
    assert operator_client.post(ROOT + "/candidates", json={"version": 1, "secret_ref": "east"}).status_code == 403
    candidate = rig.create(client)
    path = ROOT + "/candidates/" + candidate["id"]
    assert other_client.delete(path).status_code == 404
    assert client.post(CHAT, json=BODY, headers={"X-Atlas-Candidate": candidate["id"]}).status_code == 403
    key = client.post(ROOT + "/keys", json={"name": "候选越权", "model": "atlas-lite"}).json()
    assert client.post(CHAT, json=BODY, headers={
        "Authorization": "Bearer " + key["key"], "X-Atlas-Candidate": candidate["id"]}).status_code == 403
    monkeypatch.setenv("ATLAS_GATEWAY_CLIENTS_JSON", "{}")
    assert client.post(CHAT, json=BODY, headers=headers(candidate)).status_code == 403
    monkeypatch.setenv("ATLAS_GATEWAY_CLIENTS_JSON", json.dumps({"shop-a": ["atlas-evals"]}))
    for override in ({"stream": True}, {"model": "atlas-auto"}, {"response_format": {"type": "json_object"}}):
        assert client.post(CHAT, json={**BODY, **override}, headers=headers(candidate)).status_code == 422
    assert client.delete(path).status_code == 200
    assert client.post(CHAT, json=BODY, headers=headers(candidate)).status_code == 409
    candidate = rig.create(client)
    session.get(Candidate, candidate["id"]).expires_at = time.time() - 1
    session.commit()
    assert client.post(CHAT, json=BODY, headers=headers(candidate)).status_code == 409
    stale = rig.create(client)
    assert client.put(ROOT + "/quotas", json={"version": 1, "scope": "shop", "rpm": 1, "monthly": 1}).status_code == 200
    assert client.post(CHAT, json=BODY, headers=headers(stale)).status_code == 409
    fresh = rig.create(client, version=2)
    assert client.post(CHAT, json=BODY, headers=headers(fresh)).status_code == 200
    assert client.post(CHAT, json=BODY, headers=headers(fresh)).status_code == 429
    assert client.get(ROOT + "/candidates").json()["items"][0]["remaining"] == 3
    assert len(rig.sent) == 1


def test_candidate_concurrency(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """以 client（TestClient）和 monkeypatch（pytest.MonkeyPatch）争用最后一次候选资格，无返回，多记或漏记抛断言异常。"""
    rig = Rig(monkeypatch)
    candidate = rig.create(client, calls=1)

    def invoke(index: int) -> int:
        """按 index（int 并发请求序号）生成唯一请求，返回状态码 int，通信异常向上传递。"""
        return client.post(CHAT, json=BODY, headers={**headers(candidate), "Idempotency-Key": str(index)}).status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        assert sorted(pool.map(invoke, range(6))) == [200, 429, 429, 429, 429, 429]
    assert len(rig.sent) == 1
    assert client.get(ROOT).json()["stats"]["requests"] == 1


def test_production_blocks_demo(client: TestClient, session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """通过 client（TestClient）、session（Session）和 monkeypatch（pytest.MonkeyPatch）验证演示转生产封禁，返回空，失败抛断言异常。"""
    assert client.post(CHAT, json=BODY).status_code == 200
    monkeypatch.setenv("ATLAS_GATEWAY_PROFILE", "production")
    monkeypatch.setenv("ATLAS_GATEWAY_ALLOW_OFFLINE_FALLBACK", "1")
    assert not client.get(ROOT).json()["ready"]
    assert client.post(CHAT, json=BODY).status_code == 503
    assert client.post(PROVIDER + "/fault", json={"count": 2}).status_code == 409
    assert client.post(ROOT + "/benchmark").status_code == 409
    assert client.post(ROOT + "/versions/1/restore", json={"version": 1}).status_code == 409
    with pytest.raises(domain.HTTPException) as error:
        seed(session, "shop-a")
    assert error.value.status_code == 409


def frames(body: str, model: str = MODELS["atlas-lite"]) -> str:
    """按 body（str 文本）和 model（str 物理模型名）构造含最终用量的 SSE 字符串，返回 str，无预期异常。"""
    options = [{"choices": [{"index": 0, "delta": {"content": part}, "finish_reason": None}]} for part in body]
    options.extend([{"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                    {"choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 6, "total_tokens": 17}}])
    return "".join("data: " + json.dumps({"model": model, **item}) + "\r\n\r\n" for item in options) + "data: [DONE]\n\n"


def test_stream_failover(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """以 client（TestClient）和 monkeypatch（pytest.MonkeyPatch）演练真实双节点流式语义，返回空，重放或错误计费抛断言异常。"""
    rig = Rig(monkeypatch)
    assert client.put(PROVIDER, json=rig.evaluate(client)).status_code == 200
    assert client.put(ROOT + "/providers/backup", json=rig.evaluate(client, "west", 2)).status_code == 200
    body = {**BODY, "stream": True, "stream_options": {"include_usage": True}}
    rig.stream_text = frames("申请已受理")
    response = client.post(CHAT, json=body)
    assert "申请已受理" in response.text and "data: [DONE]" in response.text and '"total_tokens": 17' in response.text
    assert client.get(ROOT).json()["calls"][0]["cost_cents"] == 3
    rig.failure = "connect"
    assert client.post(CHAT, json=body).status_code == 200
    assert [host for host, _ in rig.sent[-2:]] == ["east.invalid", "west.invalid"]
    bill = client.get(ROOT).json()["calls"][0]
    assert bill["fallback"] and bill["attempts"][0]["billing"] == "not_sent"
    rig.failure = ""
    rig.stream_text = frames("禁止在回复携带 USD 599")
    before = len(rig.sent)
    assert client.post(CHAT, json=body).status_code == 422 and len(rig.sent) == before + 1
    assert client.get(ROOT).json()["calls"][0]["cost_cents"] == 3
    for raw in (frames("半截").split("data: [DONE]")[0], frames(UPSTREAM), frames("错误部署", "other-model")):
        rig.stream_text = raw
        before = len(rig.sent)
        result = client.post(CHAT, json=body)
        assert result.status_code == 503 and "data:" not in result.text and len(rig.sent) == before + 1
        assert rig.sent[-1][0] == "east.invalid"
        assert UPSTREAM not in result.text + client.get(ROOT).text
    assert client.get(ROOT).json()["providers"][0]["state"] == "open"
    rig.stream_text = frames("故障转移")
    assert client.post(CHAT, json=body).status_code == 200 and rig.sent[-1][0] == "west.invalid"


def test_shared_models_pinned(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """用 client（TestClient）和 monkeypatch（pytest.MonkeyPatch）核验共享双档身份及就绪状态，返回空，违反强绑定抛断言异常。"""
    rig = Rig(monkeypatch)
    monkeypatch.setenv("ATLAS_LLM_MODE", "cli")
    monkeypatch.setenv("ATLAS_LLM_MODEL", "separate-default")
    monkeypatch.setenv("ATLAS_LLM_MODELS_JSON", json.dumps(MODELS))
    observed = []

    def completion(payload: dict, timeout: float) -> dict:
        """按 payload（聊天字典）及 timeout（秒 float）模拟共享推理，返回带实际模型的字典，协议错误抛 AssertionError。"""
        assert timeout == 45 and payload["stream"] is False
        model = llm.model_for(payload["model"])
        observed.append(model)
        return {"source": "cli", "model": model, "model_origin": "cli", "choices": [
            {"message": {"role": "assistant", "content": "已收到"}, "finish_reason": "stop"}]}

    monkeypatch.setattr(llm, "complete", completion)
    assert client.get(ROOT).json()["shared_models"] == MODELS
    candidate = rig.create(client, "shared")
    assert candidate["models"] == MODELS
    drift = {**MODELS, "atlas-pro": "unreviewed-v3"}
    monkeypatch.setenv("ATLAS_LLM_MODELS_JSON", json.dumps(drift))
    assert client.post(CHAT, json=BODY, headers=headers(candidate)).status_code == 409 and not observed
    monkeypatch.setenv("ATLAS_LLM_MODELS_JSON", json.dumps(MODELS))
    proposal = rig.evaluate(client, "shared")
    assert observed == list(MODELS.values()) * 2
    assert client.put(PROVIDER, json=proposal).status_code == 200
    assert client.get(ROOT).json()["ready"] and client.post(CHAT, json=BODY).json()["model"] == MODELS["atlas-lite"]
    monkeypatch.setenv("ATLAS_LLM_MODELS_JSON", json.dumps(drift))
    assert not client.get(ROOT).json()["ready"]
    assert client.post(CHAT, json=BODY).status_code == 503
    assert client.post(ROOT + "/versions/2/restore", json={"version": 2}).status_code == 409
    monkeypatch.setenv("ATLAS_LLM_MODELS_JSON", json.dumps({"atlas-lite": MODELS["atlas-lite"]}))
    assert not client.get(ROOT).json()["ready"] and len(observed) == 5
    assert client.post(ROOT + "/candidates", json={"version": 2, "secret_ref": "shared"}).status_code == 422


def test_custom_comparison(client: TestClient) -> None:
    """以 client（TestClient）提交动态对照集验证策略效果、输入校验和版本归档，返回空，不符合预期抛断言异常。"""
    samples = [{"scene": "complaint", "question": "我对新服务很失望", "required": ["抱歉", "跟进"]}]
    first = client.post(ROOT + "/benchmark", json={"samples": samples}).raise_for_status().json()
    assert first["dataset"] == "custom" and first["policy_version"] == 1
    assert [row["passed"] for row in first["items"]] == [0, 1, 1]
    change = {**first["routes"], "version": 1, "complaint": "atlas-lite"}
    assert client.put(ROOT + "/routes", json=change).status_code == 200
    second = client.post(ROOT + "/benchmark", json={"samples": samples}).raise_for_status().json()
    assert second["policy_version"] == 2 and first["dataset_digest"] == second["dataset_digest"]
    assert [row["passed"] for row in second["items"]] == [0, 1, 0]
    assert client.get(ROOT + "/benchmarks/" + first["id"]).json() == first
    assert client.post(ROOT + "/benchmark", json={"samples": samples * 2}).status_code == 422
    samples[0]["required"] = ["    "]
    assert client.post(ROOT + "/benchmark", json={"samples": samples}).status_code == 422
    samples[0]["required"] = ["USD 555"]
    assert client.post(ROOT + "/benchmark", json={"samples": samples}).status_code == 422
