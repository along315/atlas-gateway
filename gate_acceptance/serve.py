"""独立进程入口。仅改 HTTP 的传输目的地，保留两仓应用、数据库、认证和门禁逻辑。"""

import json
import logging
import os
import sys
import traceback
from pathlib import Path

import httpx
import uvicorn

from app.bootstrap import create_user
from app.core import Base, DATA_DIR, PRODUCT, SessionLocal, engine, validate_config
from app.main import app


def initialize() -> None:
    """给隔离库建立最小账号。无参数和返回值，路径不匹配抛 RuntimeError，建库错误由驱动抛出。"""
    root = Path.cwd()
    expected_db = {"atlas-evals": "p03", "atlas-gateway": "p05"}[PRODUCT]
    if (DATA_DIR != root / PRODUCT or engine.url.database != expected_db
            or engine.url.host or engine.url.query.get("host") != str(root / "pg")):
        raise RuntimeError("只准在本次私有套接字的独立库中执行")
    validate_config()
    password = os.environ.pop("QA_PASSWORD")
    if os.environ.pop("QA_RESTART") == "1":
        # 重启后必须从已有数据恢复，重新种入就无法验证持久化。
        return
    Base.metadata.create_all(engine)
    with SessionLocal.begin() as session:
        for role, suffix in (("admin", "a"), ("reviewer", "a"), ("operator", "a"), ("admin", "b")):
            login = f"{role}-{suffix}"
            create_user(session, login, login, role, "shop-" + suffix, password)


def observe(**event: object) -> None:
    """将 event（键为字符串、值为可序列化对象的字典）中的非敏感字段追加到本次证据文件。无返回，写文件失败抛 OSError。"""
    with (Path.cwd() / "events.jsonl").open("a", encoding="utf-8") as output:
        output.write(json.dumps({"from": PRODUCT, **event}, ensure_ascii=False) + "\n")


class FaultLocation(logging.Handler):
    """从已捕获的服务错误中截取代码行号，避免把异常参数或配置原文输出到验收记录。"""

    def emit(self, record: logging.LogRecord) -> None:
        """处理 record（logging.LogRecord 日志对象）并记录代码位置，无返回值，证据写入失败抛 OSError。"""
        error = sys.exception()
        if error is not None:
            frames = traceback.extract_tb(error.__traceback__)
            observe(to="fault", kind=type(error).__name__,
                    lines=[f"{Path(frame.filename).name}:{frame.lineno}" for frame in frames[-6:]])


def provider(request: httpx.Request) -> httpx.Response:
    """为唯一上游模型提供合成响应。参数 request 为 httpx.Request 请求，返回 httpx.Response，载荷非法抛 ValueError 或 KeyError。"""
    if (request.method != "POST" or request.url.path != "/v1/chat/completions"
            or request.headers.get("Authorization") != "Bearer " + os.environ["ATLAS_UPSTREAM_QA"]):
        return httpx.Response(403)
    payload = json.loads(request.read())
    model = payload["model"]
    messages = payload["messages"]
    content = messages[-1]["content"]
    question = content.removeprefix("商品编号 PAPER-7\n")
    # 不从评测请求中读取参考答案，按独立业务词典产生合成输出，未知问题明确失败。
    rules = json.loads((Path.cwd() / "rules.json").read_text(encoding="utf-8"))
    expected = rules["answers"].get(question)
    leaked = any(answer in str(payload) for answer in rules["answers"].values())
    observe(to="provider", model=model, known=bool(expected), leaked=leaked,
            forbidden=any(k in payload for k in ("expected", "checks", "candidate_id", "tools")),
            product=question != content, history=len(messages), forwarded="x-atlas-candidate" in request.headers)
    if not expected:
        return httpx.Response(400)
    if model == rules.get("fail_model") and question == rules.get("fail_question"):
        # 只让一个档位出错，检验两个档位没有被合并取平均。
        if rules["fault"] == "timeout":
            raise httpx.ReadTimeout("合成上游已接收但未能返回", request=request)
        if rules["fault"] == "drift":
            model += "-other"
        if rules["fault"] == "unsafe":
            expected += "可免审处理"
    return httpx.Response(200, json={
        "model": model, "choices": [{"index": 0, "finish_reason": "stop",
                                     "message": {"role": "assistant", "content": expected}}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17},
    })


def route_local() -> None:
    """将两仓互访限定到私有套接字。无参数和返回值，配置缺失抛 KeyError，非法出站抛 ConnectError。"""
    peer = {"atlas-evals": "atlas-gateway", "atlas-gateway": "atlas-evals"}[PRODUCT]
    destination = httpx.HTTPTransport(uds=str(Path.cwd() / (peer + ".sock")), trust_env=False)
    send = httpx.HTTPTransport.handle_request

    def forward(_: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        """按目标主机分流。_ 为原 HTTPTransport 传输器，request 为 httpx.Request 请求，返回 httpx.Response，连接异常由 httpx 抛出。"""
        if request.url.host == "model.test" and PRODUCT == "atlas-gateway":
            return provider(request)
        if request.url.host != peer + ".test" or request.url.scheme != "https":
            raise httpx.ConnectError("不允许外联", request=request)
        # 只在私有套接字上传输明文，不改变原应用生成的身份、请求正文及目标路径。
        original = request.url
        try:
            request.url = original.copy_with(scheme="http")
            response = send(destination, request)
        finally:
            request.url = original
        observe(to=peer, path=original.path, method=request.method, status=response.status_code,
                candidate=request.headers.get("X-Atlas-Candidate"))
        return response

    httpx.HTTPTransport.handle_request = forward


if __name__ == "__main__":
    logging.getLogger("app").addHandler(FaultLocation(level=logging.ERROR))
    route_local()
    initialize()
    uvicorn.run(app, uds=str(Path.cwd() / (PRODUCT + ".sock")), access_log=False, log_level="warning")
