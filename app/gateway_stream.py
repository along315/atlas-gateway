"""限定大小的单选项 Chat Completions SSE 解析，完整审核前不向下游发送片段。"""

import json
from collections.abc import Callable, Iterator


def payloads(raw: bytes) -> Iterator[str]:
    """按 SSE 记录边界解码 raw（字节串），返回数据行迭代器，编码或协议非法抛 ValueError。"""
    lines = []
    # 仅处理协议允许的换行符，不能让模型文本中的其他 Unicode 分隔符伪造事件。
    for line in raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if not line:
            if lines:
                yield "\n".join(lines)
                lines = []
        elif line.startswith("data:"):
            lines.append(line[5:].removeprefix(" "))
        elif not line.startswith((":", "id:", "event:", "retry:")):
            raise ValueError("未知流式字段")
    if lines:
        raise ValueError("流式记录未正常结束")


def append_tools(tools: dict, deltas: list) -> None:
    """向 tools（索引字典）合并 deltas（函数增量列表），无返回，索引、名称或字段异常抛 ValueError。"""
    if not isinstance(deltas, list):
        raise ValueError
    for delta in deltas:
        if not isinstance(delta, dict) or set(delta) - {"index", "type", "id", "function"}:
            raise ValueError
        index = delta.get("index")
        if type(index) is not int or not 0 <= index < 12:
            raise ValueError
        current = tools.setdefault(index, {"function": {"name": "", "arguments": ""}})
        for key in ("type", "id"):
            if key in delta:
                if key in current or not isinstance(delta[key], str):
                    raise ValueError
                current[key] = delta[key]
        fn = delta.get("function", {})
        if not isinstance(fn, dict) or set(fn) - {"name", "arguments"}:
            raise ValueError
        for field, part in fn.items():
            if not isinstance(part, str):
                raise ValueError
            current["function"][field] += part


def assemble(raw: bytes, unique: Callable[[list], dict]) -> dict:
    """将 raw（SSE 字节串）用 unique（拒绝重复键的回调）重组为兼容响应字典，错误抛 ValueError 或 TypeError。"""
    content, tools, usage, model, request_id, finish, done = [], {}, None, None, None, None, False
    for ordinal, data in enumerate(payloads(raw)):
        if done or ordinal >= 8192:
            raise ValueError
        if data == "[DONE]":
            done = True
            continue
        frame = json.loads(data, object_pairs_hook=unique)
        if not isinstance(frame, dict) or not isinstance(frame.get("choices"), list) or frame.get("error"):
            raise ValueError
        if "model" in frame:
            if not isinstance(frame["model"], str) or model is not None and frame["model"] != model:
                raise ValueError
            model = frame["model"]
        if "id" in frame:
            if not isinstance(frame["id"], str) or request_id is not None and frame["id"] != request_id:
                raise ValueError
            request_id = frame["id"]
        if frame.get("usage") is not None:
            if usage is not None or not isinstance(frame["usage"], dict):
                raise ValueError
            usage = frame["usage"]
        if not frame["choices"]:
            if not finish or not frame.get("usage"):
                raise ValueError
            continue
        if finish or len(frame["choices"]) != 1 or not isinstance(frame["choices"][0], dict):
            raise ValueError
        option = frame["choices"][0]
        delta = option.get("delta")
        if (option.get("index", 0) != 0 or not isinstance(delta, dict)
                or delta.get("role", "assistant") != "assistant" or delta.get("function_call")):
            raise ValueError
        if delta.get("content") is not None:
            if not isinstance(delta["content"], str):
                raise ValueError
            content.append(delta["content"])
        if delta.get("tool_calls") is not None:
            append_tools(tools, delta["tool_calls"])
        finish = option.get("finish_reason")
        if finish is not None and finish not in ("stop", "length", "tool_calls"):
            raise ValueError
        if usage is not None and not finish:
            raise ValueError
    # 无论是否已经收到文本，半截响应都不能视为成功，更不能交给备用模型再次生成。
    if not done or not finish or sorted(tools) != list(range(len(tools))):
        raise ValueError("上游流中断或工具索引缺失")
    message = {"role": "assistant", "content": "".join(content) if content else None}
    if tools:
        message["tool_calls"] = [tools[index] for index in sorted(tools)]
    return {"model": model, "choices": [{"index": 0, "message": message, "finish_reason": finish}], "usage": usage}
