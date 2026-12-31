# -*- coding: utf-8 -*-
"""SpeakThread — FIX-R3-01/02：LLM 输出 → dict 的宽容提取。

3B/7B 常见输出瑕疵：markdown 围栏、前后带解说文字、尾随逗号、中文引号/全角冒号。
只返回 dict 或 None，绝不抛异常。
"""
import json
import re

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```\s*$", re.I)
_TRAIL_COMMA = re.compile(r",\s*([}\]])")


def _try_loads(s):
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _balanced_end(s, start):
    """从 s[start]=='{' 起找到与之配对的 '}' 下标；找不到返回 -1。"""
    bal, in_str, esc = 0, False, False
    for j in range(start, len(s)):
        c = s[j]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            bal += 1
        elif c == "}":
            bal -= 1
            if bal == 0:
                return j
    return -1


def extract_json_object(text, max_scan=4096):
    """从 LLM 文本中提取第一个可解析的 JSON 对象；失败返回 None。"""
    if not text or not isinstance(text, str):
        return None
    s = _FENCE.sub("", text.strip())[:max_scan]
    dec = json.JSONDecoder()
    for i, ch in enumerate(s):
        if ch != "{":
            continue
        # ① 先试 raw_decode：尾部还有解说文字也能取到第一个完整对象
        try:
            obj, _ = dec.raw_decode(s[i:])
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
        # ② 截到配对的右括号，去尾随逗号后再试
        end = _balanced_end(s, i)
        if end > i:
            cand = s[i:end + 1]
            obj = _try_loads(cand) or _try_loads(_TRAIL_COMMA.sub(r"\1", cand))
            if obj is not None:
                return obj
            # ③ 中文引号/全角冒号兜底（只影响结构符：模型把 " 写成 “ ”）
            fixed = (cand.replace("“", '"').replace("”", '"')
                         .replace("：", ":").replace("，", ","))
            obj = _try_loads(fixed) or _try_loads(_TRAIL_COMMA.sub(r"\1", fixed))
            if obj is not None:
                return obj
    return None
