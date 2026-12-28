"""独立验收 P05。核对主备切换、计量、密钥失效及审批事件。"""

from fastapi.testclient import TestClient

CHAT = "/api/v1/chat/completions"
MESSAGE = {"model": "atlas-auto", "messages": [{"role": "user", "content": "咨询远行服务包"}]}


def test_circuit_open_and_quota_are_shop_scoped(client: TestClient, other_client: TestClient) -> None:
    """验证故障转移及商户限额。参数为甲乙店管理员客户端。无返回值，断言失败抛 AssertionError。"""
    policy = client.get("/api/gateway").raise_for_status().json()
    quota = {"version": policy["version"], "scope": "shop", "rpm": 4, "monthly": 4}
    client.put("/api/gateway/quotas", json=quota).raise_for_status()
    assert client.put("/api/gateway/quotas", json=quota).status_code == 409
    client.post("/api/gateway/providers/primary/fault", json={"count": 3}).raise_for_status()
    # 第四次没有注入故障，仍走备路才可证明熔断生效。
    for _ in range(4):
        result = client.post(CHAT, json=MESSAGE).raise_for_status().json()
        assert result["gateway"]["provider"] == "backup" and result["choices"]
    assert client.post(CHAT, json=MESSAGE).status_code == 429
    state = client.get("/api/gateway").json()
    circuit = next(item for item in state["providers"] if item["id"] == "primary")
    assert circuit["state"] == "open" and circuit["retry_at"]
    assert next(row["monthly_used"] for row in state["quotas"] if row["scope"] == "shop") == 4
    calls = [row for row in state["calls"] if row["status"] == "success"]
    assert len(calls) == 4 and sum(row["cost_cents"] for row in calls) == state["stats"]["cost_cents"]
    assert other_client.post(CHAT, json=MESSAGE).json()["gateway"]["provider"] == "primary"


def test_revoked_bearer_cannot_fall_back_to_cookie(client: TestClient, other_client: TestClient) -> None:
    """验证显式撤销的虚拟密钥不能借管理员会话通过。参数为甲乙店客户端。无返回值，断言失败抛 AssertionError。"""
    key = client.post("/api/gateway/keys", json={"name": "验收密钥", "model": "atlas-auto"}).raise_for_status().json()
    headers = {"Authorization": "Bearer " + key["key"]}
    client.post(CHAT, json=MESSAGE, headers=headers).raise_for_status()
    path = "/api/gateway/keys/" + key["id"]
    assert other_client.delete(path).status_code == 404
    assert key["key"] not in client.get("/api/gateway").text
    assert client.delete(path).json()["revoked"]
    assert client.post(CHAT, json=MESSAGE, headers=headers).status_code == 401
    assert client.post(CHAT, json=MESSAGE).status_code == 200


def test_declined_handoff_replay_and_cursor(
    client: TestClient, operator_client: TestClient, reviewer_client: TestClient, other_client: TestClient
) -> None:
    """以两店管理员及甲店运营、主管客户端核对商品、拒绝、去重和续读，无返回，断言失败抛 AssertionError。"""
    product = {"product_id": "TRAVEL-01", "title": "远行服务包", "service": "专属出行服务"}
    client.post("/api/gateway/products", json=product).raise_for_status()
    payload = {"product_id": "TRAVEL-01", "event_id": "qa-submit-handoff"}
    root = "/api/gateway/handoffs"
    handoff = operator_client.post(root, json=payload).raise_for_status().json()
    assert operator_client.post(root, json=payload).json()["id"] == handoff["id"]
    path = root + "/" + handoff["id"]
    decision = {"approved": False, "event_id": "qa-decline-handoff"}
    assert other_client.get(path + "/events").status_code == 404
    assert operator_client.post(path + "/decision", json=decision).status_code == 403
    cursor = reviewer_client.get(path + "/events").json()["items"][-1]["seq"]
    for _ in range(2):
        assert reviewer_client.post(path + "/decision", json=decision).json()["status"] == "rejected"
    tail = reviewer_client.get(path + "/events", params={"after": cursor}).json()["items"]
    assert len(tail) == 1 and tail[0]["seq"] == cursor + 1
    assert reviewer_client.get(path + "/events", params={"after": tail[0]["seq"]}).json()["items"] == []
