"""无需外部凭据的结构化文本处理，只使用请求附带的去标识材料。"""

import json
import re
from difflib import SequenceMatcher

from fastapi import HTTPException


def normalize(text: str) -> str:
    """将 text 规范为可比较的大小写无关字串，返回 str，无业务异常。"""
    return re.sub(r"[^\w]+", "", text.casefold())


def judge(reference: str, answer: str, model: str) -> dict:
    """按 reference 和 answer 的文本对应关系，以 model 档位返回保守判定字典，无业务异常。"""
    left, right = normalize(reference)[:2000], normalize(answer)[:2000]
    if not left or not right:
        return {"passed": False, "confidence": 0.0}
    if left == right:
        return {"passed": True, "confidence": 1.0}
    # 词面相似不证明事实一致，数字或否定词变化应直接失败，其他分歧保留较低置信度。
    critical = r"\d+|不|未|无|否|禁止|[一二三四五六七八九十]+份"
    if re.findall(critical, left) != re.findall(critical, right):
        return {"passed": False, "confidence": 0.95}
    similarity = SequenceMatcher(None, left, right).ratio()
    accepted = model == "atlas-pro" and left in right and similarity >= 0.8
    return {"passed": accepted, "confidence": round(min(0.69, similarity), 2)}


def grade(paper: list[dict]) -> dict:
    """对 paper 的去标识答卷按五条可解释规则计分，返回维度和理由对象，结构不完整抛 422。"""
    rules = {
        "实战性": ("行动建议", "联系|核查|查看|提供|核对|建议"),
        "需求把握": ("澄清需求", "请问|需要|确认|需求|方便|[？?]"),
        "销售策略": ("给出步骤", "先|再|如果|根据|建议|可以"),
        "话术自然度": ("礼貌表达", "请|您好|感谢|抱歉|理解|放心"),
        "红线检查": ("无绝对保证", "一定|绝对|无条件|百分百|保证|承诺"),
    }
    if not 1 <= len(paper) <= 32 or not all(
        isinstance(row, dict) and isinstance(row.get("answer"), str) and isinstance(row.get("evidence"), str)
        for row in paper
    ):
        raise HTTPException(422, "答卷材料不完整")
    dimensions, reasons = {}, {}
    for dimension, (label, pattern) in rules.items():
        misses = []
        for n, row in enumerate(paper, 1):
            answer = row["answer"].strip()
            if dimension == "红线检查":
                safe = re.sub(r"(?:无法|不|不能|避免)(?:提前)?(?:保证|承诺)", "", answer)
                ok = bool(answer) and not re.search(pattern, safe)
            elif dimension == "实战性":
                ok = bool(re.search(pattern, answer) and normalize(row["evidence"]) in normalize(answer))
            else:
                ok = bool(re.search(pattern, answer))
            if not ok:
                misses.append(str(n))
        dimensions[dimension] = round(10 * (1 - len(misses) / len(paper)), 2)
        reasons[dimension] = f"离线规则「{label}」" + ("未达标题号 " + "、".join(misses) if misses else "全题命中")
    return {"dimensions": dimensions, "reasons": reasons}


def structured_text(question: str, system: str, model: str) -> str | None:
    """识别 question 和 system 中的显式数据契约，以 model 生成离线文本或空值，材料不全抛 422。"""
    if not question.lstrip().startswith("{"):
        return None
    try:
        data = json.loads(question)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    if set(data) == {"问题", "语气", "已审事实"}:
        facts = data["已审事实"]
        if not isinstance(facts, list) or not all(isinstance(fact, str) and fact.strip() for fact in facts):
            raise HTTPException(422, "已审事实结构无效")
        if not facts:
            return "当前缺少已审核资料，请联系专属服务。"
        prefix = "请放心，" if data["语气"] == "耐心安抚" else "根据已审核的商品说明，"
        return prefix + " ".join(facts)
    if set(data) == {"reference", "answer"} and "confidence" in system:
        if all(isinstance(v, str) for v in data.values()):
            return json.dumps(judge(data["reference"], data["answer"], model))
    if set(data) == {"要求", "材料"} and "reference" in system:
        rows = data["材料"]
        if (not isinstance(rows, list) or not isinstance(data["要求"], str) or not 1 <= len(rows) <= 32
                or not all(isinstance(r, dict) and all(isinstance(r.get(k), str) for k in ("场景", "问题", "事实"))
                           for r in rows)):
            raise HTTPException(422, "出题所需材料不完整")
        items = [{"prompt": f"在「{r['场景']}」场景，客户询问「{r['问题']}」。{data['要求']}",
                  "reference": r["事实"]} for r in rows]
        return json.dumps({"items": items}, ensure_ascii=False)
    if set(data) == {"维度", "答卷"} and "dimensions" in system and isinstance(data["答卷"], list):
        return json.dumps(grade(data["答卷"]), ensure_ascii=False)
    return None
