"""覆盖准入、归属、配额、恢复和记忆删除的数据库到 HTTP 验证。"""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from app import gateway_store
from app.core import AuditEvent, engine
from app.gateway_store import Call, Counter, Credential, Policy, Projection, Snapshot, seed

CHAT = "/api/v1/chat/completions"
ROOT = "/api/gateway"
BODY = {"model": "atlas-auto", "messages": [{"role": "user", "content": "咨询商品指南"}]}


def test_seed_version_guard_and_tenants(client: TestClient, other_client: TestClient, session: Session) -> None:
    """以两店客户端和 session 验证初始化可重入及乐观锁，不返回数据，失败抛断言异常。"""
    seed(session, "shop-a")
    seed(session, "shop-a")
    session.commit()
    assert session.scalar(select(func.count()).select_from(Snapshot)) == 1
    body = {"version": 1, "scope": "model", "rpm": 3, "monthly": 8}
    assert client.put(ROOT + "/quotas", json=body).json() == {"version": 2}
    assert client.put(ROOT + "/quotas", json=body).status_code == 409
    versions = client.get(ROOT + "/versions").json()["items"]
    assert [v["version"] for v in versions] == [2, 1]
    assert versions[0]["policy"]["quotas"]["model"]["rpm"] == 3
    assert versions[1]["policy"]["quotas"]["model"]["rpm"] > 3
    assert other_client.get(ROOT).json()["version"] == 1


@pytest.mark.parametrize("scope", ["shop", "model", "key"])
@pytest.mark.parametrize("unit", ["rpm", "monthly"])
def test_atomic_quota(client: TestClient, scope: str, unit: str, session: Session,
                      monkeypatch: pytest.MonkeyPatch) -> None:
    """用 client、session 和 monkeypatch 固定时钟对 scope 层 unit 窗口并发压测，返回空值，超发抛断言异常。"""
    # 避免并发批次实际跨过自然分钟导致用例偶然覆盖了两个窗口。
    clock = Mock(wraps=datetime)
    clock.now.return_value = datetime(2026, 5, 1, 0, 0, 30, tzinfo=UTC)
    monkeypatch.setattr(gateway_store, "datetime", clock)
    body = {"version": 1, "scope": scope, "rpm": 30, "monthly": 30, unit: 3}
    assert client.put(ROOT + "/quotas", json=body).status_code == 200
    with ThreadPoolExecutor(max_workers=8) as pool:
        tasks = [pool.submit(client.post, CHAT, json=BODY) for _ in range(9)]
        codes = [task.result().status_code for task in tasks]
    assert codes.count(200) == 3 and codes.count(429) == 6
    assert session.scalar(select(func.count()).select_from(Call)) == 3
    counters = session.scalars(select(Counter)).all()
    assert len(counters) == 3 and all(c.monthly_used == c.rpm_used == 3 for c in counters)


def test_hot_path_and_duplicate(client: TestClient, session: Session) -> None:
    """借助 client 和 session 度量热路径数据库往返并验证重放拒绝，无返回，回归抛断言异常。"""
    assert client.get(ROOT).status_code == 200
    statements = []

    def collect(conn: object, cursor: object, statement: str, parameters: object,
                context: object, executemany: bool) -> None:
        """接收连接、游标、SQL 文本、绑定参数、执行上下文及批处理标记，仅计语句种类，返回空值，无业务异常。"""
        statements.append(statement.strip().split()[0].upper())

    event.listen(engine, "before_cursor_execute", collect)
    try:
        data = client.post(CHAT, json=BODY)
        assert data.status_code == 200, data.text
    finally:
        event.remove(engine, "before_cursor_execute", collect)
    print("热路径语句", statements)
    assert statements.count("SELECT") <= 3 and len(statements) <= 11
    headers = {"Idempotency-Key": "same-request"}
    assert client.post(CHAT, json=BODY, headers=headers).status_code == 200
    assert client.post(CHAT, json=BODY, headers=headers).status_code == 409
    assert session.scalar(select(func.count()).select_from(Call)) == 2


def test_circuit_recovery_and_bills(client: TestClient, session: Session) -> None:
    """通过 client 连续三次故障并在 session 推进冷却，核对账单及恢复，无返回，失败抛断言异常。"""
    assert client.post(ROOT + "/providers/primary/fault", json={"count": 3}).status_code == 200
    for failures in (1, 2, 3, 3):
        result = client.post(CHAT, json=BODY).json()
        assert result["gateway"]["fallback"]
        state = client.get(ROOT).json()
        assert state["providers"][0]["failures"] == failures
    assert state["providers"][0]["state"] == "open"
    assert [len(c["attempts"]) for c in state["calls"]] == [1, 2, 2, 2]
    rule = session.get(Policy, "shop-a")
    rule.health = {**rule.health, "primary": {**rule.health["primary"], "retry_at": time.time() - 1}}
    session.commit()
    assert client.post(CHAT, json=BODY).json()["gateway"]["provider"] == "primary"
    state = client.get(ROOT).json()
    assert {"probe", "recovered", "open"} <= {e["kind"] for e in state["events"]}
    assert state["providers"][0]["failures"] == 0 and state["providers"][0]["state"] == "closed"
    assert state["stats"]["cost_cents"] == sum(c["cost_cents"] for c in state["calls"]) > 0


def test_key_scope_and_privilege(client: TestClient, visitor_client: TestClient,
                                 other_client: TestClient, session: Session) -> None:
    """使用本店、访客、跨店客户端和 session 验证权限及凭据摘要，无返回，失败抛断言异常。"""
    assert visitor_client.post(CHAT, json=BODY).status_code == 403
    assert visitor_client.get(ROOT).status_code == 403
    assert client.post(CHAT, json={**BODY, "shop_id": "shop-b"}).status_code == 422
    data = client.post(ROOT + "/keys", json={"name": "合成验证", "model": "atlas-lite"}).json()
    key = session.get(Credential, data["id"])
    assert data["key"] != key.digest
    headers = {"Authorization": "Bearer " + data["key"]}
    assert client.post(CHAT, headers=headers, json=BODY).status_code == 403
    assert other_client.post(CHAT, headers=headers, json={**BODY, "model": "atlas-lite"}).status_code == 200
    assert other_client.get(ROOT).json()["stats"]["requests"] == 0
    assert other_client.delete(ROOT + "/keys/" + key.id).status_code == 404
    assert client.delete(ROOT + "/keys/" + key.id).status_code == 200
    assert client.post(CHAT, headers=headers, json={**BODY, "model": "atlas-lite"}).status_code == 401
    assert data["key"] not in client.get(ROOT).text


def test_memory_erasure(client: TestClient, operator_client: TestClient, other_client: TestClient,
                         session: Session) -> None:
    """用两店三账号客户端和 session 检查历史压缩、检索及清除凭证，无返回，失败抛断言异常。"""
    seed(session, "shop-a")
    session.commit()
    path = ROOT + "/memory"
    payload = {"slots": {"language": "中文", "preference": "慢速讲解"}, "history": ["开场"]}
    for browser in [client, operator_client, other_client]:
        assert browser.put(path, json=payload).status_code == 200
    latest = {"slots": {"product": "TRAVEL-01"}, "history": [f"消息{i}" for i in range(10)], "revision": 1}
    result = operator_client.put(path, json=latest).json()
    assert result["history"] == latest["history"][-4:]
    assert result["slots"]["preference"] == "慢速讲解"
    assert operator_client.put(path, json=latest).status_code == 409
    assert operator_client.get(path + "/search?q=讲解").json()["items"] == ["慢速讲解"]
    assert operator_client.delete(path + "?user_id=admin-a").status_code == 403
    assert other_client.delete(path + "?user_id=operator-a").status_code == 404
    report = client.delete(path + "?user_id=operator-a").json()
    assert report["deleted"] == report["cached"] == 1 and report["retained"]
    assert client.get(ROOT + "/erasures/" + report["report_id"]).json() == report
    assert other_client.get(ROOT + "/erasures/" + report["report_id"]).status_code == 404
    assert operator_client.get(path + "/search?q=讲解").json()["items"] == []
    assert session.get(Projection, ("shop-a", "operator-a")) is None
    assert client.get(path).json()["slots"] == other_client.get(path).json()["slots"] == payload["slots"]
    assert "慢速讲解" not in json.dumps([r.detail for r in session.scalars(select(AuditEvent))], ensure_ascii=False)


def test_utc_window_rollover(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """用 client 和 monkeypatch 控制 UTC 跨分钟及跨月边界，无返回，窗口异常抛断言异常。"""
    clock = Mock(wraps=datetime)
    monkeypatch.setattr(gateway_store, "datetime", clock)
    clock.now.return_value = datetime(2026, 1, 31, 23, 58, 59, tzinfo=UTC)
    assert client.put(ROOT + "/quotas", json={"version": 1, "scope": "shop", "rpm": 1, "monthly": 2}).status_code == 200
    assert client.post(CHAT, json=BODY).status_code == 200
    assert client.post(CHAT, json=BODY).status_code == 429
    clock.now.return_value = datetime(2026, 1, 31, 23, 59, tzinfo=UTC)
    assert client.post(CHAT, json=BODY).status_code == 200
    assert client.get(ROOT).json()["quotas"][0]["monthly_used"] == 2
    clock.now.return_value = datetime(2026, 2, 1, tzinfo=UTC)
    assert client.post(CHAT, json=BODY).status_code == 200
    counts = client.get(ROOT).json()["quotas"][0]
    assert counts["rpm_used"] == counts["monthly_used"] == 1
