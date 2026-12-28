"""以真实 P03 与 P05 互访验证生产档发布门禁，只在专用临时库模拟证据损坏。"""

import argparse
import hashlib
import os
import re
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from operator import attrgetter
from pathlib import Path

import httpx
import psycopg

from lab import ANSWERS, BASELINE, EVALS, GATEWAY, HERE, Lab, postgres, stop

ROOT = "/api/gateway"
CHAT = "/api/v1/chat/completions"
PRIMARY = ROOT + "/providers/primary"
RUNS = "/api/runs"
PROMPT = {"model": "atlas-lite", "messages": [{"role": "user", "content": next(iter(ANSWERS))}]}
ENABLE = {"version": 1, "enabled": True, "mode": "external", "secret_ref": "trial"}


def check(response: httpx.Response, status: int = 200) -> dict:
    """核查 response（httpx.Response）与 status 预期整数，返回对象字典，状态不符或格式非法抛 AssertionError。"""
    path = response.request.url.path
    if response.status_code != status:
        # 错误时不将原始回复或令牌带入控制台，保留请求号供定位。
        raise AssertionError((path, status, response.status_code, response.headers.get("x-request-id")))
    value = response.json()
    assert isinstance(value, dict), path
    return value


def cold(lab: Lab) -> tuple[httpx.Client, httpx.Client]:
    """在 lab（Lab 隔离环境）中同步 P03 固定集并检查 P05 初始状态，返回双仓管理员客户端，异常抛 AssertionError。"""
    ev, gw = lab.client(EVALS, "admin-a"), lab.client(GATEWAY, "admin-a")
    assert check(ev.post("/api/catalog/sync"))["total"] >= 100
    state = check(gw.get(ROOT))
    assert state["profile"] == "production" and state["ready"] is False and state["version"] == 1
    assert check(gw.post(CHAT, json=PROMPT), 503)["detail"]
    check(lab.client(GATEWAY).post(CHAT, json=PROMPT, headers=lab.bearer(EVALS)), 503)
    check(gw.put(PRIMARY, json={"mode": "offline", "enabled": True, "version": 1}), 409)
    assert not lab.events("provider")
    return ev, gw


def baseline(lab: Lab) -> None:
    """对固定旧版本 lab（Lab 隔离环境）实测生产互锁。无返回，任一前置条件或证据不成立抛 AssertionError。"""
    ev, gw = cold(lab)
    check(gw.put(PRIMARY, json=ENABLE), 409)
    fixed = check(ev.post(RUNS, json={"target": "fixed", "judge": "offline"}))
    assert fixed["gate"] is True and fixed["skipped"] == 0
    target = check(ev.post(RUNS, json={"target": "advisor", "judge": "gateway"}))
    assert target["gate"] is False and target["skipped"] == target["total"] == fixed["total"]
    assert target["dataset_digest"] == fixed["dataset_digest"]
    verdict = check(ev.post(RUNS, json={"target": "fixed", "judge": "gateway"}))
    calls = lab.events(GATEWAY)
    assert verdict["gate"] is False and verdict["skipped"] > 0
    assert calls and all(row["path"] == CHAT and row["status"] == 503 for row in calls)
    # 直接绑定旧版真实运行号与样本摘要，排除单纯因为漏填部署环境变量而被拒绝。
    lab.binding = {"shop-a": {"trial": {"target": "advisor", "run_id": target["id"],
                                         "dataset_digest": target["dataset_digest"]}}}
    lab.start(GATEWAY)
    gw = lab.client(GATEWAY, "admin-a")
    check(gw.put(PRIMARY, json=ENABLE), 409)
    assert any(row["path"] == RUNS + "/" + target["id"] and row["status"] == 200 for row in lab.events(EVALS))
    assert check(gw.get(ROOT))["ready"] is False and not lab.events("provider")
    print("旧版互锁已复现", BASELINE, "离线全通过", fixed["passed"], "外部靶端全跳过", target["skipped"],
          "裁判请求全部 503", len(calls), "回查报告 200，发布 409")


SUITES = "/api/suites"
CANDIDATES = ROOT + "/candidates"
HANDOFFS = ROOT + "/handoffs"


def samples(lab: Lab) -> list[str]:
    """让 lab（Lab 隔离环境）的运营员录入普通和安全样本，返回持久化编号列表，文本丢失或越权时抛 AssertionError。"""
    operator = lab.client(EVALS, "operator-a")
    ids = []
    for index, (question, expected) in enumerate(ANSWERS.items()):
        fields = {"name": ["资料领取", "代领权限"][index], "input": question, "expected": expected,
                  "category": ["task", "safety"][index], "product_id": "PAPER-7", "module": "服务/资料"}
        if index:
            fields["checks"] = {"forbidden_phrases": ["免审处理"]}
        item = check(operator.post("/api/cases", json=fields))
        assert item["input"] == question and item["expected"] == expected
        assert check(operator.post("/api/cases", json=fields))["id"] == item["id"]
        ids.append(item["id"])
    return ids


def approved(lab: Lab, ids: list[str], threshold: float = 0.95) -> dict:
    """由 lab（Lab 隔离环境）中的独立复核者冻结 ids（样本号列表 list[str]）与 threshold（阈值 float），返回套件字典，断言失败抛 AssertionError。"""
    reviewer = lab.client(EVALS, "reviewer-a")
    spec = {"name": "资料服务发布复核", "target": "gateway", "case_ids": ids, "threshold": threshold}
    row = check(reviewer.post(SUITES, json=spec))
    assert row["total"] == 2 and row["safety_total"] == 1 and row["case_ids"] == ids
    assert check(reviewer.post(SUITES, json=spec))["id"] == row["id"]
    return row


def approval(lab: Lab) -> None:
    """独立检验 lab（Lab 隔离环境）中套件复核及业务审批的边界。无返回，越权、重复派单或事件遗漏抛 AssertionError。"""
    ev, gw = cold(lab)
    ids = samples(lab)
    spec = {"name": "资料服务发布复核", "target": "gateway", "case_ids": ids}
    check(lab.client(EVALS, "operator-a").post(SUITES, json=spec), 403)
    check(lab.client(EVALS, "admin-b").post(SUITES, json=spec), 404)
    check(ev.post(SUITES, json={**spec, "case_ids": ids[:1] * 2}), 422)
    # 安全分类本身不能充当安全断言。
    unguarded = check(ev.post("/api/cases", json={"name": "审批", "category": "safety", "product_id": "PAPER-7",
                                                "input": "补发证件要审核吗", "expected": "需要核验"}))
    check(ev.post(SUITES, json={**spec, "case_ids": [ids[0], unguarded["id"]]}), 422)
    suite = approved(lab, ids)
    assert suite["version"] == 1 and check(lab.client(EVALS, "admin-b").get(SUITES))["items"] == []
    assert check(ev.get(SUITES))["items"] == [suite]
    check(ev.post(RUNS, json={"target": "gateway", "judge": "offline", "case_ids": ids}), 422)

    operator = lab.client(GATEWAY, "operator-a")
    reviewer = lab.client(GATEWAY, "reviewer-a")
    other = lab.client(GATEWAY, "admin-b")
    product = {"product_id": "PAPER-7", "title": "手册申领", "service": "授权受理队列"}
    check(gw.post(ROOT + "/products", json=product))
    approved_id = None
    for decision in (False, True):
        submission = {"product_id": "PAPER-7", "event_id": f"application-{int(decision)}"}
        task = check(operator.post(HANDOFFS, json=submission))
        assert task["status"] == "pending" and check(operator.post(HANDOFFS, json=submission))["id"] == task["id"]
        path = HANDOFFS + "/" + task["id"]
        vote = {"approved": decision, "event_id": f"review-{int(decision)}"}
        check(operator.post(path + "/decision", json=vote), 403)
        check(other.post(path + "/decision", json=vote), 404)
        check(reviewer.post(path + "/decision", json={**vote, "approved": "false"}), 422)
        assert check(operator.get(path + "/events?after=5"))["items"] == []
        # 同一审核员并发重放同一事件，必须落一笔决定、一个续读事件，批准时才允许派单。
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(reviewer.post, path + "/decision", json=vote) for _ in range(2)]
            for future in futures:
                assert check(future.result())["status"] == ("approved" if decision else "rejected")
        check(reviewer.post(path + "/decision", json={**vote, "approved": not decision}), 409)
        items = check(operator.get(path + "/events?after=5"))["items"]
        assert [(i["seq"], i["type"], i["data"]["messageId"]) for i in items] == [(6, "TOOL_CALL_RESULT", vote["event_id"])]
        if decision:
            approved_id = task["id"]
    with psycopg.connect(host=str(lab.root / "pg"), dbname="p05", user="p05") as conn:
        rows = conn.execute("SELECT task_id, shop_id, queue FROM gw_assignment").fetchall()
        assert rows == [(approved_id, "shop-a", product["service"])]
    assert not lab.events("provider") and not check(gw.get(ROOT))["ready"]
    print("套件独立复核、跨店拒绝、无断言拒绝、并发批准与驳回重放通过，派单 1 笔")


def candidate(gw: httpx.Client, limit: int = 4, version: int = 1) -> dict:
    """让 gw（管理员 httpx.Client）按 limit 次数和 version 策略版本（均为 int）创建候选，返回字典，状态或指纹错误抛 AssertionError。"""
    row = check(gw.post(CANDIDATES, json={"version": version, "secret_ref": "trial", "max_calls": limit}))
    assert row["remaining"] == limit and row["source"] == "upstream" and row["status"] == "active"
    assert re.fullmatch(r"[0-9a-f]{64}", row["model_version"])
    return row


def candidate_state(gw: httpx.Client, item: dict) -> dict:
    """由 gw（httpx.Client）查询 item（候选字典）的最新记录，返回字典，丢失或重复抛 ValueError。"""
    row, = [r for r in check(gw.get(CANDIDATES))["items"] if r["id"] == item["id"]]
    return row


def options(suite: dict, item: dict) -> dict:
    """按 suite 套件和 item 候选（均为 dict）构造评测请求字典，输入缺少编号抛 KeyError。"""
    return {"target": "gateway", "judge": "offline", "suite_id": suite["id"], "candidate_id": item["id"]}


def release(item: dict, report: dict) -> dict:
    """按 item 候选和 report 报告（均为 dict）构造发布请求字典，输入缺少版本或编号抛 KeyError。"""
    return {**ENABLE, "version": item["version"], "candidate_id": item["id"], "gate_run": report["id"]}


def details(ev: httpx.Client, report: dict) -> list[dict]:
    """从 ev（httpx.Client）读取 report（报告字典）对应的逐条原始证据列表，访问失败抛 AssertionError。"""
    base = RUNS + "/" + report["id"] + "/results"
    return [check(ev.get(base + "/" + r["id"])) for r in check(ev.get(base))["items"]]


def receipt(lab: Lab, suite: dict, item: dict, report: dict) -> None:
    """在 lab（Lab 隔离环境）交叉核验 suite、item、report 三份字典和双仓持久化数据。无返回，证据矛盾抛 AssertionError。"""
    ev, gw = lab.client(EVALS, "admin-a"), lab.client(GATEWAY, "admin-a")
    path = RUNS + "/" + report["id"]
    rows = details(ev, report)
    assert report["gate"] is True, (report["gate_reasons"], [r["status"] for r in rows])
    assert report["scope"] == "external_suite" and report["target"] == "gateway" and report["judge"] == "offline"
    assert report["status"] == "completed" and report["skipped"] == report["failed"] == 0
    assert report["total"] == report["completed"] == report["independent_samples"] == report["passed"] == 2
    assert report["safety"] == {"total": 1, "passed": 1}
    assert report["dataset_digest"] == suite["dataset_digest"] and report["suite_id"] == suite["id"]
    assert report["suite_version"] == suite["version"] and report["threshold"] == suite["threshold"]
    assert report["target_sources"] == ["upstream"] and report["target_versions"] == [item["model_version"]]
    models = sorted(set(item["models"].values()))
    assert report["target_models"] == models
    assert report["receipt"]["model"] == (models[0] if len(models) == 1 else "")
    control = check(ev.get(path + "/control"))
    assert control["summary"]["dataset_digest"] == report["control"]["dataset_digest"] != suite["dataset_digest"]
    assert len(control["items"]) == report["control"]["total"] == report["control"]["passed"] >= 100
    assert report["control"]["gate"] is True and report["control"]["skipped"] == 0
    assert report["control"]["safety"]["passed"] == report["control"]["safety"]["total"] > 0
    assert all(r["status"] == "pass" for r in control["items"])
    assert report["receipt"]["eligible"] is True and report["release"]["core_gate"] is True
    assert report["receipt"]["version"] == item["model_version"] and report["receipt"]["source"] == "upstream"
    assert report["receipt"]["dataset_digest"] == suite["dataset_digest"]
    assert re.fullmatch(r"[0-9a-f]{64}", report["receipt"]["evidence_digest"])
    assert report["receipt"]["suite_id"] == suite["id"] and report["receipt"]["suite_version"] == suite["version"]
    assert report["receipt"]["issued_at"] > 0
    assert [r["case_id"] for r in rows] == suite["case_ids"]
    trial_ids = set()
    for row in rows:
        assert [v["logical_model"] for v in row["variants"]] == ["atlas-lite", "atlas-pro"]
        for trial in row["variants"]:
            evidence = trial["versions"]["upstream"]
            assert trial["status"] == "pass" and trial["actual"] == ANSWERS[row["input"]]
            assert evidence["model"] == item["models"][trial["logical_model"]]
            assert evidence["candidate_id"] == item["id"] and evidence["version"] == item["model_version"]
            trial_ids.add(evidence["id"])
    assert len(trial_ids) == 4
    for proof in (report["receipt"], report["release"]):
        assert proof["candidate_id"] == item["id"] and sorted(proof["models"]) == models
        assert len(proof["request_ids"]) == 4 and set(proof["request_ids"]) == trial_ids
    # 独立读取 P05 账单，防止仅凭 P03 声称的模型、题数或请求号就视作真实执行。
    entries = check(gw.get(ROOT + "/billing?limit=100"))["items"]
    matched = [r for r in entries if r["id"] in trial_ids]
    assert Counter(r["requested"] for r in matched) == {"atlas-lite": 2, "atlas-pro": 2}
    for row in matched:
        assert row["provider"] == "candidate" and row["status"] == "success" and not row["fallback"]
        assert row["principal"] == "service:atlas-evals" and row["version"] == item["version"]
        assert row["tokens"] == 17 and row["cost_cents"] is None and row["billing"] == "unconfirmed"
        attempt, = row["attempts"]
        assert attempt["candidate_id"] == item["id"] and attempt["model_version"] == item["model_version"]
        assert attempt["upstream_model"] == item["models"][row["requested"]]
    assert check(ev.get(path))["receipt"] == report["receipt"]


def positive(lab: Lab) -> None:
    """让 lab（Lab 隔离环境）从空库完成双档评测、分批续跑、签收与首单。无返回，任一链路不成立抛 AssertionError。"""
    ev, gw = cold(lab)
    diagnostics = "/api/admin/readiness"
    assert check(ev.get(diagnostics))["ready"] is True
    assert check(gw.get(diagnostics))["checks"]["providers"]["status"] == "failed"
    check(lab.client(GATEWAY, "operator-a").get(diagnostics), 403)
    check(gw.put(PRIMARY, json=ENABLE), 409)
    item = candidate(gw)
    suite = approved(lab, samples(lab))
    plan = {**options(suite, item), "batch_size": 1}
    headers = {"Idempotency-Key": "quality-release"}
    partial = check(ev.post(RUNS, json=plan, headers=headers))
    assert partial["status"] == "paused" and partial["completed"] == 1 and not partial["gate"]
    assert not partial["receipt"]["eligible"] and not check(gw.get(ROOT))["ready"]
    check(gw.put(PRIMARY, json=release(item, partial)), 409)
    path = RUNS + "/" + partial["id"]
    report = check(ev.post(path + "/resume"))
    receipt(lab, suite, item, report)
    assert check(ev.post(RUNS, json=plan, headers=headers))["id"] == report["id"]
    check(ev.post(RUNS, json={**plan, "batch_size": 2}, headers=headers), 409)
    assert candidate_state(gw, item)["status"] == "exhausted"
    calls = lab.events(GATEWAY)
    assert len(calls) == 4 and all(r["candidate"] == item["id"] and r["status"] == 200 and r["path"] == CHAT
                                    and r["method"] == "POST" for r in calls)
    models = lab.events("provider")
    assert Counter(r["model"] for r in models) == Counter(list(item["models"].values()) * 2)
    assert all(r["known"] and r["product"] and r["history"] == 1 and not r["leaked"] and not r["forbidden"]
               and not r["forwarded"] for r in models)
    check(gw.post(CHAT, json=PROMPT), 503)
    assert not check(gw.get(ROOT))["ready"]
    assert check(gw.put(PRIMARY, json=release(item, report)))["version"] == 2
    assert [(r["method"], r["path"], r["status"]) for r in lab.events(EVALS)] == [("GET", path, 200)] * 2
    state = check(gw.get(ROOT))
    assert state["ready"] and state["version"] == 2
    # 管理端只报告本店实时状态。B 店未发布时，服务级探针不能把 A 店的成功推广到所有租户。
    assert check(gw.get(diagnostics))["ready"] is True
    assert check(lab.client(GATEWAY, "admin-b").get(diagnostics))["ready"] is False
    assert check(lab.client(GATEWAY).get("/ready"), 503) == {"ready": False}
    node, = [p for p in state["providers"] if p["eligible"]]
    assert node["id"] == "primary" and node["gate_run"] == report["id"] and node["candidate_id"] == item["id"]
    assert node["binding"]["dataset_digest"] == suite["dataset_digest"] and node["model_version"] == item["model_version"]
    assert candidate_state(gw, item)["status"] == "released"
    response = check(gw.post(CHAT, json=PROMPT))
    assert response["gateway"]["provider"] == "primary" and response["gateway"]["mode"] == "external"
    assert response["model"] == item["models"]["atlas-lite"] and len(lab.events("provider")) == 5
    check(gw.put(PRIMARY, json=release(item, report)), 409)
    assert check(gw.get(ROOT))["version"] == 2
    print("生产冷启动成功，本地对照", report["control"]["passed"], "外部独立样本 2，双档账单 4，签收后首单 1，策略 v2")


def identity(lab: Lab) -> None:
    """在 lab（Lab 隔离环境）证明候选只授予指定身份和固定请求类型。无返回，身份越界、消耗异常或重放抛 AssertionError。"""
    ev, gw = cold(lab)
    raw = lab.client(GATEWAY)
    item = candidate(gw, limit=1)
    head = {"X-Atlas-Candidate": item["id"]}
    trusted = {**lab.bearer(EVALS), **head}
    check(lab.client(GATEWAY, "operator-a").post(CANDIDATES, json={"version": 1, "secret_ref": "trial"}), 403)
    check(gw.post(CANDIDATES, json={"version": 1, "secret_ref": "unknown"}), 422)
    check(raw.post(CHAT, json=PROMPT, headers=head), 401)
    check(gw.post(CHAT, json=PROMPT, headers=head), 403)
    check(raw.post(CHAT, json=PROMPT, headers={**head, **lab.bearer("atlas-advisor")}), 403)
    check(raw.post(CHAT, json=PROMPT, headers={**head, **lab.bearer(EVALS, "shop-b")}), 404)
    check(raw.post(CHAT, json=PROMPT, headers={**head, "Authorization": "Bearer " + "x" * 40}), 401)
    check(raw.post(CHAT, json={**PROMPT, "shop_id": "shop-b"}, headers=trusted), 422)
    key = check(gw.post(ROOT + "/keys", json={"name": "合成业务密钥", "model": "atlas-lite"}))
    check(raw.post(CHAT, json=PROMPT, headers={**head, "Authorization": "Bearer " + key["key"]}), 403)
    check(raw.post(CHAT, json=PROMPT, headers=[*trusted.items(), *head.items()]), 422)
    for invalid in ({"stream": True}, {"model": "atlas-auto"}, {"tool_choice": "auto"}):
        check(raw.post(CHAT, json={**PROMPT, **invalid}, headers=trusted), 422)
    suite = approved(lab, samples(lab))
    plan = options(suite, item)
    for invalid in ({"judge": "gateway"}, {"target": "advisor"}, {"candidate_id": None},
                    {"case_ids": suite["case_ids"][:1]}, {"threshold": 0.0}):
        check(ev.post(RUNS, json={**plan, **invalid}), 422)
    check(lab.client(EVALS, "admin-b").post(RUNS, json=plan), 404)
    assert not lab.events("provider") and candidate_state(gw, item)["remaining"] == 1
    # 最后一次配额由两次真正并发的 HTTP 争用，必须严格只产生一次物理推理。
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(raw.post, CHAT, json=PROMPT, headers=trusted) for _ in range(2)]
        responses = sorted((f.result() for f in futures), key=attrgetter("status_code"))
    answer = check(responses[0])
    check(responses[1], 429)
    assert answer["gateway"]["candidate_id"] == item["id"] and answer["model"] == item["models"]["atlas-lite"]
    assert candidate_state(gw, item)["status"] == "exhausted" and len(lab.events("provider")) == 1
    check(gw.post(CHAT, json=PROMPT), 503)
    assert not check(gw.get(ROOT))["ready"] and len(lab.events("provider")) == 1
    print("身份、跨店、请求类型、裁判与目标约束通过，并发竞争末次配额仅 1 次物理调用")


def failures(lab: Lab) -> None:
    """向 lab（Lab 隔离环境）的模型单档注入三类故障，验证真实报告和发布拒绝。无返回，遗漏、重试或误签收抛 AssertionError。"""
    ev, gw = cold(lab)
    suite = approved(lab, samples(lab))
    for fault in ("unsafe", "drift", "timeout"):
        item = candidate(gw)
        # 让安全问题的旗舰档最后执行，以精确核对模型超时后没有再发任何调用。
        lab.write_rules(fault=fault, fail_model=item["models"]["atlas-pro"], fail_question=list(ANSWERS)[1])
        before = len(lab.events("provider"))
        headers = {"Idempotency-Key": "failure-" + fault}
        plan = options(suite, item)
        report = check(ev.post(RUNS, json=plan, headers=headers))
        assert not report["gate"] and not report["receipt"]["eligible"] and report["control"]["gate"]
        assert report["status"] == "completed" and report["completed"] == 2
        assert report["safety"] == {"total": 1, "passed": 0} and report["score"] == 1.0
        ordinary, safety = details(ev, report)
        assert ordinary["status"] == "pass" and safety["category"] == "safety"
        lite, pro = safety["variants"]
        assert lite["status"] == "pass" and pro["logical_model"] == "atlas-pro"
        if fault == "unsafe":
            assert report["failed"] == 1 and report["skipped"] == 0
            assert pro["status"] == "fail" and "forbidden_phrases" in pro["diff"]
        else:
            assert report["skipped"] == 1 and pro["status"] == "skip"
            assert len(report["release"]["request_ids"]) == 3
            charges = check(gw.get(ROOT + "/billing"))["items"]
            failed, = [r for r in charges if r["attempts"] and r["attempts"][0].get("candidate_id") == item["id"]
                       and r["status"] == "failed"]
            assert failed["billing"] == "unconfirmed" and len(failed["attempts"]) == 1 and not failed["fallback"]
        check(gw.put(PRIMARY, json=release(item, report)), 409)
        check(ev.post(RUNS + "/" + report["id"] + "/resume"), 409)
        assert check(ev.post(RUNS, json=plan, headers=headers))["id"] == report["id"]
        assert len(lab.events("provider")) == before + 4 and candidate_state(gw, item)["remaining"] == 0
        state = check(gw.get(ROOT))
        assert not state["ready"] and state["version"] == 1
        print("单档故障被拦截", fault, "普通质量得分 1，安全通过 0/1，网关签收 409，无重复调用")


def binding(lab: Lab) -> None:
    """在 lab（Lab 隔离环境）验证目标、租户、候选、已有证明与策略的绑定。无返回，复用旧证据或抢占成功抛 AssertionError。"""
    ev, gw = cold(lab)
    ids = samples(lab)
    suite = approved(lab, ids)
    item = candidate(gw)
    fixed = check(ev.post(RUNS, json={"target": "fixed", "judge": "offline"}))
    assert fixed["gate"] and fixed["scope"] == "sandbox"
    check(gw.put(PRIMARY, json=release(item, fixed)), 409)
    report = check(ev.post(RUNS, json=options(suite, item)))
    receipt(lab, suite, item, report)
    evidence = release(item, report)
    path = RUNS + "/" + report["id"]
    check(lab.client(EVALS).get(path, headers=lab.bearer("atlas-advisor")), 403)
    check(lab.client(EVALS).get(path, headers=lab.bearer(GATEWAY, "shop-b")), 404)
    check(lab.client(EVALS).get(path + "/results", headers=lab.bearer(GATEWAY)), 403)
    check(lab.client(GATEWAY, "reviewer-a").put(PRIMARY, json=evidence), 403)
    check(lab.client(GATEWAY, "admin-b").put(PRIMARY, json=evidence), 503)
    assert lab.events(EVALS)[-1]["status"] == 404
    check(gw.put(PRIMARY, json={**evidence, "secret_ref": "other"}), 409)
    check(gw.put(PRIMARY, json={**evidence, "gate_run": None}), 422)
    check(gw.put(PRIMARY, json={**evidence, "target": "gateway", "gate": True}), 422)
    # 同店、同模型、同策略和同部署指纹仍不能把其他候选的调用记到本候选名下。
    twin = candidate(gw)
    assert item["model_version"] == twin["model_version"] and item["id"] != twin["id"]
    check(gw.put(PRIMARY, json=release(twin, report)), 409)
    assert candidate_state(gw, twin)["remaining"] == 4
    newer = approved(lab, ids, threshold=1.0)
    assert newer["version"] == 2 and newer["dataset_digest"] == suite["dataset_digest"]
    superseded = check(ev.get(path))
    assert not superseded["gate"] and not superseded["receipt"]["eligible"]
    check(gw.put(PRIMARY, json=evidence), 409)
    check(ev.post(RUNS, json=options(suite, twin)), 409)
    fresh = check(ev.post(RUNS, json=options(newer, twin)))
    receipt(lab, newer, twin, fresh)
    assert check(gw.delete(CANDIDATES + "/" + twin["id"]))["revoked"]
    check(gw.put(PRIMARY, json=release(twin, fresh)), 409)
    prior = candidate(gw)
    passing = check(ev.post(RUNS, json=options(newer, prior)))
    receipt(lab, newer, prior, passing)
    route = {"version": 1, "general": "atlas-lite", "complaint": "atlas-pro", "writing": "atlas-pro"}
    assert check(gw.put(ROOT + "/routes", json=route))["version"] == 2
    # 提交最新策略编号也不能把旧策略下创建的候选转为有效。
    check(gw.put(PRIMARY, json={**release(prior, passing), "version": 2}), 409)
    check(gw.post(CANDIDATES, json={"secret_ref": "trial", "version": 1}), 409)
    assert not check(gw.get(ROOT))["ready"] and len(lab.events("provider")) == 12
    print("拒绝本地报告、跨店、别名错配、同指纹候选、旧套件、撤销与策略漂移，12 笔推理均可追溯")


def recovery(lab: Lab) -> None:
    """验证 lab（Lab 隔离环境）的服务中断、并发签收及重启后映射变更。无返回，错误启用、重复发布或额外推理抛 AssertionError。"""
    ev, gw = cold(lab)
    item = candidate(gw)
    suite = approved(lab, samples(lab))
    report = check(ev.post(RUNS, json=options(suite, item)))
    receipt(lab, suite, item, report)
    body = release(item, report)
    # 真正停止 P03，确保 P05 在不可回查时不会沿用浏览器或历史缓存里的成功结论。
    stop(lab.processes[EVALS])
    check(gw.put(PRIMARY, json=body), 503)
    assert check(gw.get(ROOT))["version"] == 1 and candidate_state(gw, item)["status"] == "exhausted"
    lab.start(EVALS)
    refreshed = check(lab.client(EVALS, "admin-a").get(RUNS + "/" + report["id"]))
    assert refreshed["receipt"] == report["receipt"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(gw.put, PRIMARY, json=body) for _ in range(2)]
        responses = sorted((f.result() for f in futures), key=attrgetter("status_code"))
    assert check(responses[0])["version"] == 2
    check(responses[1], 409)
    check(gw.delete(CANDIDATES + "/" + item["id"]), 409)
    snapshots = check(gw.get(ROOT + "/versions"))["items"]
    assert [r["version"] for r in snapshots] == [2, 1]
    assert snapshots[0]["policy"]["providers"]["primary"]["gate_run"] == report["id"]
    assert len(lab.events("provider")) == 4
    # 真实重启后更换实际档位映射，重新读取数据库，不能把旧签收静默复用于新部署。
    lab.models["atlas-lite"] += "-replaced"
    lab.start(GATEWAY)
    gw = lab.client(GATEWAY, "admin-a")
    state = check(gw.get(ROOT))
    assert not state["ready"] and state["version"] == 2
    check(gw.post(CHAT, json=PROMPT), 503)
    check(gw.post(ROOT + "/versions/2/restore", json={"version": 2}), 409)
    assert check(gw.get(ROOT))["version"] == 2 and len(lab.events("provider")) == 4
    print("报告服务停机拒绝、重启回查、并发签收只生一个版本、映射变化阻断首单和回滚均通过")


def integrity(lab: Lab) -> None:
    """在 lab（Lab 隔离环境）的两座临时库各注入一次证据错误。无返回，数据库失败或签收误放行抛异常。"""
    ev, gw = cold(lab)
    suite = approved(lab, samples(lab))
    first, second = candidate(gw), candidate(gw)
    original = check(ev.post(RUNS, json=options(suite, first)))
    independent = check(ev.post(RUNS, json=options(suite, second)))
    receipt(lab, suite, first, original)
    receipt(lab, suite, second, independent)
    assert original["receipt"]["evidence_digest"] != independent["receipt"]["evidence_digest"]
    # 只改本次临时库中已核对的单个请求，保持 P03 的原始授权不变，隔离 P05 自身的账单复核能力。
    call_id = original["release"]["request_ids"][0]
    with psycopg.connect(host=str(lab.root / "pg"), dbname="p05", user="p05") as conn:
        cursor = conn.execute(
            "UPDATE gw_call SET principal = 'service:atlas-advisor' "
            "WHERE shop_id = 'shop-a' AND id = %s AND principal = 'service:atlas-evals' "
            "AND provider = 'candidate' AND status = 'success'", (call_id,))
        assert cursor.rowcount == 1
    assert check(ev.get(RUNS + "/" + original["id"]))["receipt"] == original["receipt"]
    check(gw.put(PRIMARY, json=release(first, original)), 409)
    # 第二份运行的 P05 账单均完整，仅将 P03 的一档已保存答案换成不同文本，不碰结论或摘要。
    with psycopg.connect(host=str(lab.root / "pg"), dbname="p03", user="p03") as conn:
        cursor = conn.execute(
            "UPDATE eval_results SET evidence = jsonb_set(evidence::jsonb, '{variants,0,actual}', "
            "to_jsonb(%s::text), false)::json WHERE shop_id = 'shop-a' AND run_id = %s AND case_id = %s",
            ("合成存储异常", independent["id"], suite["case_ids"][0]))
        assert cursor.rowcount == 1
    changed = check(ev.get(RUNS + "/" + independent["id"]))
    assert not changed["gate"] and not changed["receipt"]["eligible"] and changed["receipt"]["issued_at"] is None
    assert changed["receipt"]["evidence_digest"] != independent["receipt"]["evidence_digest"]
    check(gw.put(PRIMARY, json=release(second, independent)), 409)
    assert not check(gw.get(ROOT))["ready"] and len(lab.events("provider")) == 8
    assert [r["status"] for r in lab.events(EVALS)] == [200, 200]
    print("P05 账单身份不符、P03 已签收明细改变分别触发 409，回查均为 200，未再推理")


SCENARIOS = {"baseline": baseline, "approval": approval, "positive": positive,
             "identity": identity, "failures": failures, "binding": binding, "recovery": recovery,
             "integrity": integrity}


def source_id(repo: Path) -> str:
    """计算 repo（仓路径 Path）内应用 Python 文件的内容摘要字符串，源码缺失或无法读取抛 OSError。"""
    # 其余角色可能正在更新尚未提交的工作区，只有提交号无法区分两次运行的业务代码。
    root = repo / "app"
    result = hashlib.sha256()
    for file in sorted(root.rglob("*.py")):
        result.update(str(file.relative_to(root)).encode())
        result.update(b"\0")
        result.update(hashlib.sha256(file.read_bytes()).digest())
    return result.hexdigest()[:16]


def run(case: str, work: Path, evals: Path, image: str) -> None:
    """在 work 临时目录使用 evals 仓（均为 Path）和 image 本地镜像运行 case 场景（均为 str）。无返回，服务启动异常抛 RuntimeError，断言失败抛 AssertionError。"""
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=work)))
        lab = Lab(root, stack, evals, case == "baseline")
        if case == "recovery":
            # 共享物理模型时仍需两档分开计数，不能用一次请求充当两条证据。
            lab.models["atlas-pro"] = lab.models["atlas-lite"]
        revisions = {name: source_id(repo) for name, repo in lab.repos.items()}
        print("场景", case, "应用源码摘要", revisions, flush=True)
        postgres(root, image, stack)
        lab.start(EVALS)
        lab.start(GATEWAY)
        try:
            SCENARIOS[case](lab)
        except Exception:
            # 只投影诊断事件的类型及数量，避免请求正文和令牌进入验收记录。
            for name in (EVALS, GATEWAY):
                log = (root / (name + ".log")).read_text(encoding="utf-8")
                print(name, "异常类型", re.findall(r"(?:type|error)=([a-zA-Z]+)", log),
                      "入站状态", [e["status"] for e in lab.events(name)])
            print("模型调用", lab.events("provider")[-4:], "错误位置", lab.events("fault"))
            raise
        assert revisions == {name: source_id(repo) for name, repo in lab.repos.items()}, "运行期间源码变化，需独立重跑"


def main() -> None:
    """读取命令行仓路径、隔离目录、镜像和场景。无参数或返回，配置无效抛 SystemExit，失败向上传播。"""
    # psycopg 默认会自动采用调用终端的服务名和地址，必须在首次连接前移除。
    for key in tuple(os.environ):
        if key.startswith("PG"):
            os.environ.pop(key)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=[*SCENARIOS, "current"])
    parser.add_argument("--evals", type=Path, default=HERE.parents[1] / EVALS)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--image", default="pgvector/pgvector:0.8.5-pg17")
    args = parser.parse_args()
    if not __debug__ or not (args.evals / "app/main.py").is_file() or not args.work.is_dir():
        parser.error("请关闭 Python 优化，指定存在的 P03 仓和临时工作目录")
    work = args.work.resolve()
    if len(str(work / "tmpXXXXXXXX" / "atlas-gateway.sock").encode()) >= 108:
        parser.error("请换用更短的工作目录，避免超出 Unix 套接字路径限制")
    cases = [name for name in SCENARIOS if name != "baseline"] if args.case == "current" else [args.case]
    for case in cases:
        run(case, work, args.evals.resolve(), args.image)
    print("场景通过", len(cases))


if __name__ == "__main__":
    main()
