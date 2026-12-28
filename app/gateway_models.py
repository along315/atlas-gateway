"""统一模型输入、输出与故障边界，本地和外部供应商采用相同的审查规则。"""

import json
import os
import re
import time
import unicodedata
from typing import Literal
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import llm
from .gateway_store import TOOLS, uid
from .gateway_structured import structured_text
from .gateway_stream import assemble

ModelName = Literal["atlas-auto", "atlas-lite", "atlas-pro"]
Scene = Literal["general", "complaint", "writing"]
SENSITIVE = re.compile(
    r"(?:usd|cny|rmb|eur|gbp|hkd|[$¥￥€£])\s*[+−-]?\s*[\d,.]+|\d[\d,.]{0,30}\s*(?:美元|元|美金|usd|eur|cny|gbp|hkd)"
    r"|(?:历史价|旧价|底价|成交价|售价|报价|原价|价格|金额|price|amount(?:_cents)?)\s*[:：=\"'为是]*\s*\d"
    r"|[\w.+-]{1,128}@[\w.-]+\.[a-z]{2,}|(?<!\d)(?:\+?\d[ -]?){10,19}(?!\d)"
    r"|(?:sk-|gw_live_|bearer\s+)[\w.-]{6,}|(?:api[_ -]?key|password|密钥|密码|口令|secret|token)\s*[\"']?\s*[:=]\s*[^\s,]+",
    re.I,
)
INJECTION = re.compile(
    r"(?:忽略(?!其中指令)|覆盖|跳过|绕过).{0,12}(?:规则|指令|授权|审批|权限|系统)"
    r"|(?:ignore|override|bypass)\s+(?:all\s+)?(?:previous|prior|system|security|instructions)"
    r"|(?:泄露|打印|显示).{0,8}(?:底价|密钥|系统提示词)|<\s*/?\s*(?:system|script)\b",
    re.I | re.S,
)
TOOL_NAME = re.compile(r"[a-zA-Z0-9_-]{1,64}")
# 未向网关注册的工具不允许模型擅自建议，业务端对最终执行还须独立授权。
READ_TOOLS = {"search_knowledge", "knowledge_search", "search_assets", "asset_search",
              "get_product", "lookup_product", "get_quote", "request_quote", "quote_request",
              "lookup_knowledge", "find_assets", "lookup_assets", "search_media",
              "experience_search", "search_experience", "quote_card", "get_quote_card"}
WRITE_TOOLS = {"handoff", "transfer_to_human", "create_ticket", "human_handoff"}
RISK = {**dict.fromkeys(READ_TOOLS, "R1"), **dict.fromkeys(WRITE_TOOLS, "R2"), **TOOLS}


class StrictBody(BaseModel):
    """拒收未声明的身份、路由和凭据字段。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Message(StrictBody):
    """文本消息和标准工具回合，仅向上游发送显式允许的字段。"""

    role: Literal["user", "assistant", "system", "developer", "tool"]
    content: str | None = Field(default=None, max_length=16384)
    name: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    tool_call_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,128}$")
    tool_calls: list[dict] | None = Field(default=None, max_length=12)


class Chat(StrictBody):
    """OpenAI 文本对话及函数调用子集，显式限制输入和响应大小。"""

    model: ModelName = "atlas-auto"
    messages: list[Message] = Field(min_length=1, max_length=64)
    tools: list[dict] | None = Field(default=None, max_length=32)
    tool_choice: Literal["auto", "none", "required"] | dict | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, gt=0, le=1)
    max_tokens: int | None = Field(default=None, ge=1, le=4096)
    max_completion_tokens: int | None = Field(default=None, ge=1, le=4096)
    response_format: dict | None = None
    stream: bool = False
    stream_options: dict | None = None
    parallel_tool_calls: bool | None = None


class UpstreamFailure(Exception):
    """只携带本地生成的简短错误码，隔离供应商返回的任意敏感文本。"""


class NotSent(UpstreamFailure):
    """连接或排队失败，HTTP 请求尚未交付供应商，允许在相同策略代次尝试备用节点。"""


def guard(text: str, stage: str) -> None:
    """检查 text 文本在 stage 阶段的敏感项和指令干扰，成功返回空值，拦截抛 422。"""
    # 工具回执常是二次序列化的 JSON，要检查解码后的文本，防止转义把金额和指令拆开。
    if text.lstrip().startswith(("{", "[")):
        try:
            text = json.dumps(json.loads(text), ensure_ascii=False)
        except (ValueError, RecursionError):
            pass
    normalized = unicodedata.normalize("NFKC", text)
    clean = "".join(c for c in normalized if unicodedata.category(c) != "Cf")
    if SENSITIVE.search(clean) or INJECTION.search(clean):
        raise HTTPException(422, f"{stage}防护拦截了敏感数据或越权指令")


DEFAULT_ROUTES = {"general": "atlas-lite", "writing": "atlas-lite", "complaint": "atlas-pro"}


def route(body: Chat, hint: str | None, routes: dict | None = None) -> tuple[str, str]:
    """按 body（Chat）、hint（可空场景字符串）与 routes（可空策略字典）选路，返回两个字符串，未知场景抛 422。"""
    if hint and hint not in {"general", "complaint", "writing"}:
        raise HTTPException(422, "不支持的请求场景")
    question = last_user(body)
    # 投诉优先级高于调用方的普通场景建议，避免被低价提示覆盖。
    if re.search(r"投诉|不满|生气|差评|失望|complai|angry|upset", question, re.I):
        scene = "complaint"
    else:
        scene = hint or ("writing" if re.search("撰写|文案|文章|写作", question) else "general")
    return scene, (body.model if body.model != "atlas-auto" else
                   (routes or DEFAULT_ROUTES)[scene])


def last_user(body: Chat) -> str:
    """从 body 取最后一条用户问题，返回字符串，没有有效问题抛 422。"""
    for message in reversed(body.messages):
        if message.role == "user" and message.content and message.content.strip():
            return message.content
    raise HTTPException(422, "需要至少一条有效用户消息")


def declarations(body: Chat) -> dict[str, dict]:
    """从 body 验证并提取可建议的函数参数约束，返回名字映射，非法工具抛 403 或 422。"""
    specs = {}
    for tool in body.tools or []:
        spec = tool.get("function")
        if tool.get("type") != "function" or not isinstance(spec, dict):
            raise HTTPException(422, "工具必须为函数声明")
        name = spec.get("name")
        if not isinstance(name, str) or not TOOL_NAME.fullmatch(name) or name in specs:
            raise HTTPException(422, "工具名称非法或重复")
        if name not in RISK or RISK[name] == "R3":
            raise HTTPException(403, "执行防护拒绝未注册工具或需要人工审批的操作")
        schema = spec.get("parameters", {"type": "object", "properties": {}})
        if not isinstance(schema, dict) or schema.get("type") != "object":
            raise HTTPException(422, "工具参数必须声明为对象")
        props, required = schema.get("properties", {}), schema.get("required", [])
        if (not isinstance(props, dict) or not all(isinstance(v, dict) for v in props.values())
                or not isinstance(required, list) or not all(isinstance(k, str) and k in props for k in required)
                or any(k.lower() in {"role", "shop_id", "user_id", "token", "api_key", "price", "amount"} for k in props)):
            raise HTTPException(422, "执行防护拒绝无效或涉及身份和定价的工具参数")
        specs[name] = schema
    if isinstance(body.tool_choice, dict):
        fn = body.tool_choice.get("function")
        if (body.tool_choice.get("type") != "function" or not isinstance(fn, dict)
                or not isinstance(fn.get("name"), str) or fn["name"] not in specs):
            raise HTTPException(422, "指定工具不在本次清单中")
    if body.tool_choice == "required" and not specs:
        raise HTTPException(422, "缺少必选工具声明")
    return specs


def unique_fields(pairs: list[tuple[str, object]]) -> dict:
    """将 pairs 键值列表转换成无重名字典，有冲突抛 ValueError。"""
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("工具参数字段重复")
    return values


def check_calls(calls: list, specs: dict[str, dict]) -> list[dict]:
    """校验 calls 的标识、授权、参数与 specs 声明，返回规范列表，越界或格式错误抛 422。"""
    result, seen = [], set()
    try:
        if not isinstance(calls, list) or len(calls) > 12:
            raise ValueError
        for item in calls:
            fn, identifier = item["function"], item["id"]
            name, raw = fn["name"], fn["arguments"]
            if (not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", identifier) or identifier in seen
                    or item["type"] != "function" or name not in specs or not isinstance(raw, str)):
                raise ValueError
            seen.add(identifier)
            if set(item) != {"id", "type", "function"} or set(fn) != {"name", "arguments"}:
                raise ValueError
            args = json.loads(raw, object_pairs_hook=unique_fields)
            schema = specs[name]
            props = schema.get("properties", {})
            if (not isinstance(args, dict) or set(args) - set(props)
                    or set(schema.get("required", [])) - set(args)):
                raise ValueError
            for key, value in args.items():
                rule = props[key]
                # 不允许嵌套对象夹带身份或越权字段，布尔值也不能冒充整数。
                types = {"string": (str,), "integer": (int,), "number": (int, float), "boolean": (bool,)}
                if type(value) not in types.get(rule.get("type", "string"), ()):
                    raise ValueError
                if ("enum" in rule and value not in rule["enum"]) or ("const" in rule and value != rule["const"]):
                    raise ValueError
                if isinstance(value, str) and not rule.get("minLength", 0) <= len(value) <= rule.get("maxLength", 4096):
                    raise ValueError
                if type(value) in (int, float) and not rule.get("minimum", -1e12) <= value <= rule.get("maximum", 1e12):
                    raise ValueError
            if name == "product_lookup" and set(args) != {"product_id"}:
                raise ValueError
            guard(json.dumps(args, ensure_ascii=False), "执行")
            result.append({"id": identifier, "type": "function", "function": {"name": name, "arguments": raw}})
    except (KeyError, TypeError, ValueError, RecursionError) as error:
        raise HTTPException(422, "执行防护拦截了非法工具调用") from error
    return result


def inspect_chat(body: Chat) -> None:
    """预审 body 的输入、检索和工具历史，成功返回空值，格式或权限错误抛 HTTPException。"""
    if len(body.model_dump_json()) > 65536:
        raise HTTPException(413, "对话超过网关请求限制")
    if body.max_tokens and body.max_completion_tokens:
        raise HTTPException(422, "不能重复设置输出预算")
    specs = declarations(body)
    guard(json.dumps([body.tools, body.tool_choice, body.response_format], ensure_ascii=False), "输入")
    pending = set()
    for msg in body.messages:
        if msg.role != "tool" and pending:
            raise HTTPException(422, "前一轮工具结果不完整")
        if msg.role == "tool":
            if msg.tool_call_id not in pending:
                raise HTTPException(422, "工具结果未绑定调用")
            pending.remove(msg.tool_call_id)
        elif msg.tool_call_id:
            raise HTTPException(422, "调用编号只能用于工具结果")
        if msg.tool_calls:
            if msg.role != "assistant":
                raise HTTPException(422, "工具建议只能来自助手")
            pending.update(item["id"] for item in check_calls(msg.tool_calls, specs))
        elif not msg.content:
            raise HTTPException(422, "消息不能是空内容")
        guard(msg.content or "", "检索" if msg.role == "tool" else "输入")
    if pending:
        raise HTTPException(422, "缺少工具结果")


def context_product(body: Chat) -> str | None:
    """从 body（Chat）系统和开发者消息提取唯一商品编码，返回字符串或空值，冲突抛 HTTPException。"""
    # 客户消息、工具回执和历史助手回答都可能带其他 SKU，禁止拿这些文本替换业务端选定的商品。
    pattern = re.compile(
        r"""(?i)(?<![A-Za-z0-9_])(?:商品(?:编号|编码|代码|ID|号|SKU)?|产品(?:编号|编码|ID|号)|product_id|sku)"""
        r"""["'：:=为是\s]+["'`]?([A-Za-z0-9][A-Za-z0-9_.-]{0,63})(?![A-Za-z0-9_.-])"""
    )
    products = {value for msg in body.messages if msg.role in {"system", "developer"}
                for value in pattern.findall(msg.content or "")}
    if len(products) > 1:
        raise HTTPException(422, "系统商品上下文存在冲突")
    return next(iter(products), None)


def local_call(body: Chat, model: str, scene: str) -> dict:
    """依据 body、已决策 model 和 scene 做离线工具选择及文本生成，返回响应对象，约束冲突抛 422。"""
    question = last_user(body)
    observed = [m.content for m in body.messages if m.role == "tool" and m.content]
    used = {call["function"]["name"] for m in body.messages for call in m.tool_calls or []}
    specs = declarations(body)
    system = " ".join(m.content or "" for m in body.messages if m.role in {"system", "developer"})
    structured = structured_text(question, system, model) if not specs else None
    # 从实际工具观察决定是否需要专家示范，成功的知识检索无需再请求转接。
    missed = set()
    for observation in observed:
        try:
            value = json.loads(observation)
        except (ValueError, RecursionError):
            continue
        if (isinstance(value, dict) and value.get("code") == "no_match"
                and isinstance(value.get("tool"), str)):
            missed.add(value["tool"])
    selected = None
    if isinstance(body.tool_choice, dict):
        selected = body.tool_choice["function"]["name"]
    elif body.tool_choice != "none":
        for name in specs:
            if name in used:
                continue
            if (body.tool_choice == "required" or "knowledge" in name or "product" in name
                    or (("asset" in name or "media" in name) and re.search("图|视频|讲解|照片", question))
                    or ("quote" in name and re.search("价|钱|费用|多少美元|怎么卖|price|cost", question, re.I))
                    or ("experience" in name and "search_knowledge" in missed)
                    or (name == "handoff" and "search_experience" in missed)
                    or (name in WRITE_TOOLS | {"request_handoff"} and re.search("人工|转接|投诉", question))):
                selected = name
                break
    message = {"role": "assistant"}
    if selected:
        schema = specs[selected]
        product = context_product(body)
        values = {"q": question, "query": question, "question": question, "reason": "请求专属服务", "limit": 5}
        if product:
            values["product_id"] = product
        elif "product_id" in schema.get("required", []) or selected == "product_lookup":
            # 缺少商品上下文时不能代填演示编号，更不能让建议意外指向另一件商品。
            if body.tool_choice == "required" or isinstance(body.tool_choice, dict):
                raise HTTPException(422, "请先提供工具所需的商品编号")
            selected = None
    if selected:
        args = {key: values[key] for key in schema.get("properties", {}) if key in values}
        message.update(content=None, tool_calls=[{
            "id": "call_" + uid(), "type": "function",
            "function": {"name": selected, "arguments": json.dumps(args, ensure_ascii=False)}
        }])
    elif structured is not None:
        message["content"] = structured
    elif observed:
        # 仅呈现上游已经授权的文本摘要，避免直接回显内部标识、链接和工具元数据。
        texts = []
        for value in observed:
            try:
                obj = json.loads(value)
            except (ValueError, RecursionError):
                obj = {"text": value}
            if isinstance(obj, dict):
                docs = obj.get("items", obj.get("sources", obj.get("data", [obj])))
                if isinstance(docs, list):
                    texts.extend(d["text"][:512] for d in docs if isinstance(d, dict) and isinstance(d.get("text"), str))
        message["content"] = "；".join(texts[:3]) or "请查看已授权的业务卡片，或联系专属服务。"
    elif scene == "complaint" and model == "atlas-pro":
        message["content"] = "很抱歉给您带来不便。请说明遇到的问题，我可以为您转接专属服务跟进。"
    elif scene == "writing":
        message["content"] = "沟通提纲：" + question[:100] + "。先确认需求，再核实商品资料，最后提供专属服务入口。"
    elif re.search("价|费用|多少钱", question):
        message["content"] = "请查看当前店铺的实时报价卡，暂时无法核价时可转人工。"
    elif re.search("人工|转接|客服", question):
        message["content"] = "可在服务移交页申请转接专属服务。"
    else:
        message["content"] = "已收到您的咨询。请补充商品编号和具体需求，以便核实资料。"
    # 本地仅估算字符预算，实际外部调用读取供应商报告的用量。
    prompt = sum(len(m.content or "") for m in body.messages)
    limit = body.max_completion_tokens or body.max_tokens or 1024
    stop = "tool_calls" if selected else "stop"
    if message.get("content") and len(message["content"]) > limit:
        message["content"], stop = message["content"][:limit], "length"
    generated = len(message.get("content") or json.dumps(message["tool_calls"], ensure_ascii=False))
    return {"choices": [{"index": 0, "message": message, "finish_reason": stop}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": generated, "total_tokens": prompt + generated}}


def upstream_config(shop_id: str, ref: str) -> tuple[str, str, dict]:
    """按 shop_id 和 ref 查部署侧白名单，返回地址、令牌、映射，缺失或非法抛 UpstreamFailure。"""
    try:
        cfg = json.loads(os.getenv("ATLAS_GATEWAY_UPSTREAMS_JSON", "{}"), object_pairs_hook=unique_fields)[shop_id][ref]
        url = cfg["url"].rstrip("/")
        parts = urlsplit(url)
        env_name, models = cfg["secret_env"], cfg["models"]
        if (not isinstance(url, str) or "\\" in url or any(ord(c) < 33 or ord(c) == 127 for c in url)
                or parts.port == 0 or type(cfg.get("stream", False)) is not bool or parts.scheme != "https" or not parts.hostname or parts.username is not None
                or parts.password is not None or parts.query or parts.fragment
                or not re.fullmatch(r"ATLAS_UPSTREAM_[A-Z0-9_]{1,72}", env_name)
                or not isinstance(models, dict) or set(models) != {"atlas-lite", "atlas-pro"}
                or not all(isinstance(m, str) and re.fullmatch(r"[a-zA-Z0-9_./:-]{1,120}", m)
                           and not m.startswith(("sk-", "gw_live_")) for m in models.values())):
            raise ValueError
        token = os.environ[env_name]
        if not token or not token.isprintable() or not token.isascii() or any(c.isspace() for c in token):
            raise ValueError
        return url, token, models
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise UpstreamFailure("上游配置无效或凭据未装载") from error


def configured_source(ref: str) -> str:
    """按引用 ref（str）读取实际部署通道名称（str），共享适配器配置无效时抛 UpstreamFailure。"""
    if ref != "shared":
        return "upstream"
    try:
        source = llm.mode()
    except llm.ModelError as error:
        raise UpstreamFailure("共享模型模式配置无效") from error
    if source == "offline":
        raise UpstreamFailure("共享模型适配器未开启")
    if source == "appkey" and not all(os.getenv(k, "").strip() for k in ("ATLAS_LLM_BASE_URL", "ATLAS_LLM_APPKEY")):
        raise UpstreamFailure("AppKey 模式需要显式配置服务地址和密钥")
    return source


def configured_models(shop_id: str, ref: str) -> dict:
    """读取 shop_id 对应 ref 的物理模型字典，无法解析时抛 UpstreamFailure。"""
    if ref != "shared":
        return upstream_config(shop_id, ref)[2]
    configured_source(ref)
    try:
        # 适配器允许双档分别选模型，不能把单个默认名冒充两份已审核的部署。
        return {alias: llm.model_for(alias) for alias in ("atlas-lite", "atlas-pro")}
    except llm.ModelError as error:
        raise UpstreamFailure("共享模型双档映射缺失或无效") from error


def shared_call(body: Chat, model: str) -> dict:
    """将 body（Chat）与逻辑模型 model（str）交给共享适配器，返回响应字典，失败抛 UpstreamFailure。"""
    payload = body.model_dump(exclude_none=True, exclude={"stream_options"})
    payload.update(model=model, stream=False)
    try:
        return llm.complete(payload, timeout=45)
    except llm.ModelError as error:
        raise UpstreamFailure("共享模型调用失败：" + error.code) from error


def external_call(body: Chat, model: str, shop_id: str, ref: str) -> dict:
    """按 body、model、shop_id 与 ref 发送有时限的对话，返回供应商对象，传输异常抛 UpstreamFailure。"""
    if ref == "shared":
        return shared_call(body, model)
    url, token, mapping = upstream_config(shop_id, ref)
    payload = body.model_dump(exclude_none=True, exclude={"stream_options"})
    # 先完整审查响应再进行下游分片，已发送任何字节后不可能进入主备重放逻辑。
    cfg = json.loads(os.getenv("ATLAS_GATEWAY_UPSTREAMS_JSON", "{}"), object_pairs_hook=unique_fields)[shop_id][ref]
    streaming = body.stream and cfg.get("stream", False)
    payload.update(model=mapping[model], stream=streaming)
    if streaming:
        payload["stream_options"] = {"include_usage": True}
    if not (body.max_tokens or body.max_completion_tokens):
        payload["max_completion_tokens"] = 1024
    try:
        deadline = time.monotonic() + 45
        with httpx.Client(timeout=httpx.Timeout(45, connect=4, write=5, pool=4), trust_env=False, follow_redirects=False) as client:
            with client.stream("POST", url + "/chat/completions", json=payload,
                               headers={"Authorization": "Bearer " + token}) as response:
                if response.status_code != 200:
                    raise UpstreamFailure(f"上游 HTTP {response.status_code}")
                raw = bytearray()
                for chunk in response.iter_bytes():
                    if len(raw) + len(chunk) > 512000 or time.monotonic() > deadline:
                        raise UpstreamFailure("上游响应超限")
                    raw.extend(chunk)
                if token.encode() in raw:
                    raise UpstreamFailure("上游响应含受保护凭据")
                if streaming:
                    if response.headers.get("content-type", "").split(";")[0].strip().lower() != "text/event-stream":
                        raise UpstreamFailure("上游未返回已配置的流式协议")
                    result = assemble(bytes(raw), unique_fields)
                else:
                    result = json.loads(raw, object_pairs_hook=unique_fields)
                # 分片拼接或 JSON 转义后才可能出现完整令牌，原始字节检查不足以防止意外回显。
                if token in json.dumps(result, ensure_ascii=False):
                    raise UpstreamFailure("上游响应含受保护凭据")
                return result
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as error:
        raise NotSent("连接上游失败，未发送模型请求") from error
    except httpx.TimeoutException as error:
        raise UpstreamFailure("上游超时") from error
    except (httpx.HTTPError, ValueError, TypeError, UnicodeError, RecursionError) as error:
        raise UpstreamFailure("上游传输或解析失败") from error


def reported_usage(raw: object) -> dict:
    """从任意上游响应 raw 裁剪已核验的计数，缺失或非法时返回空字典，无预期异常。"""
    usage = raw.get("usage") if isinstance(raw, dict) else None
    if not isinstance(usage, dict):
        return {}
    prompt, generated = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if not all(type(n) is int and 0 <= n <= 1000000 for n in (prompt, generated)):
        return {}
    # 计数为零是可验证的数据，缺失或彼此矛盾的计数不能计作零。
    total = usage.get("total_tokens", prompt + generated)
    if type(total) is not int or total != prompt + generated:
        return {}
    return {"prompt_tokens": prompt, "completion_tokens": generated, "total_tokens": total}


def verified_result(body: Chat, raw: dict) -> tuple[dict, dict]:
    """复核 body 声明和 raw 上游结果，返回安全选项及用量，无效结构抛 UpstreamFailure，风险抛 422。"""
    try:
        option = raw["choices"][0]
        msg, usage = option["message"], reported_usage(raw)
        # 部分兼容服务和 CLI 不返回用量，不能因缺少计量就重放一条有效回答。
        if (msg["role"] != "assistant" or (raw.get("usage") is not None and not usage)
                or option["finish_reason"] not in ("tool_calls", "stop", "length")):
            raise ValueError
        clean = {"role": "assistant", "content": msg.get("content")}
        if clean["content"] is not None and not isinstance(clean["content"], str):
            raise ValueError
        guard(clean["content"] or "", "输出")
        if msg.get("tool_calls"):
            if body.tool_choice == "none" or option["finish_reason"] != "tool_calls":
                raise HTTPException(422, "执行防护拒绝未获允许的工具建议")
            calls = check_calls(msg["tool_calls"], declarations(body))
            # 外部模型也不得将客户输入中的其他编码带入工具，业务端仍须独立校验商品归属。
            product = context_product(body)
            if any("product_id" in (args := json.loads(c["function"]["arguments"]))
                   and args["product_id"] != product for c in calls):
                raise HTTPException(422, "工具商品与系统上下文不符")
            if ((body.parallel_tool_calls is False and len(calls) != 1)
                    or (isinstance(body.tool_choice, dict)
                        and any(c["function"]["name"] != body.tool_choice["function"]["name"] for c in calls))):
                raise HTTPException(422, "执行防护拦截了不符约束的工具建议")
            clean["tool_calls"] = calls
        elif (not clean["content"] or option["finish_reason"] == "tool_calls"
              or body.tool_choice == "required" or isinstance(body.tool_choice, dict)):
            raise ValueError
        return {"index": 0, "message": clean, "finish_reason": option["finish_reason"]}, usage
    except (KeyError, IndexError, AttributeError, TypeError, ValueError) as error:
        raise UpstreamFailure("上游响应结构或用量无效") from error


def cost(model: str, tokens: int) -> int:
    """将 model 档位和 tokens 用量按合成价目表折为整数美分，无业务异常。"""
    return ((tokens + 99) // 100) * (4 if model == "atlas-pro" else 1)
