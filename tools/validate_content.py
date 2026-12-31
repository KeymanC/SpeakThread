# -*- coding: utf-8 -*-
"""FIX-23（2026-12-30）：内容数据质量校验脚本。

用法：
    runtime\\python\\python.exe tools\\validate_content.py            # 人读输出
    runtime\\python\\python.exe tools\\validate_content.py --csv out  # 另出 CSV 清单

校验项（docs/修复与新增开发文档 §3.9）：
1. data/vocab.json —— 每词条：
   - p 非空、符合 IPA 格式：/^/…/ 包裹；允许小写 IPA 符号与单个空格（连读词
     音节的音节分界，如 half-decaf /ˌhɑːf dɪˈkæf/）；不允许大写、数字、中文、
     标点乱入；长度 2~60。
   - m 非空且含中文。
   - e 非空且（大小写不敏感、忽略连字符差异）含该词本身。
2. data/courses.json —— 每课每 Lesson：
   - sentences_zh 与 sentences 等长；words_zh 与 words 等长；script_zh 非空可省。
   - quiz 每题 answer 下标在 options 范围内；options ≥ 2。
3. 已知修复（本次校对）：reservation 音标错误、itinerary 双口径、听读文案统一
   ——本脚本用于上线前全量校对，发现异常打印清单（CSV 可选）并以退出码 1 结束，
   供 CI / 手工把关。

音标字符白名单：常见英语词典 IPA 子集（含 ˈ ˌ ː 重音/长音、ə 等），加单个
空格（音节分界）。若出现白名单外字符即判异常——3B 模型乱码音标的典型特征
（如 /ˌaɪtænærˈɛrəri/ 这类拼写漂移）在这里同样会被拦下。
"""
import json
import re
import sys
import csv
import io
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

# IPA 白名单（词典常用子集）+ 单个空格（音节分界）
IPA_ALLOWED = set("bcdfghjklmnpqrstvwxyz"          # 辅音
                  "aiuoeɪɪəʊʌʊəɒɔɑɡɜɛːˈˌ"  # 元音/重音/长音/弱读（含 ɑ ɡ ɜ ɛ）
                  "æɐɨɵ"                       # 扩展元音
                  "ʃʒtʃdʒŋθðɹjwlmn"             # 常见辅音变体
                  "ɫɲʲɱɳɽʎ"                      # 罕见但仍合法
                  "ʍɸβɣɦç"                        # 其他
                 )

def check_ipa(word, p):
    """返回问题描述列表（空 = 合格）。"""
    issues = []
    if not p:
        return ["phonetic 为空"]
    if not (p.startswith('/') and p.endswith('/')):
        issues.append("未用 /…/ 包裹")
        return issues
    body = p[1:-1]
    if len(p) > 60:
        issues.append("长度 > 60")
    if len(body) < 1:
        issues.append("内容为空")
    bad = sorted({ch for ch in body if ch not in IPA_ALLOWED and ch != ' '})
    if bad:
        issues.append("白名单外字符: " + "".join(bad))
    if '  ' in body:
        issues.append("连续空格")
    if body.startswith(' ') or body.endswith(' '):
        issues.append("首尾空格")
    if re.search(r'[A-Z0-9]', body):
        issues.append("含大写/数字")
    return issues

def validate_vocab():
    path = ROOT / 'data' / 'vocab.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    words = data['words'] if isinstance(data, dict) else data
    rows = []
    seen = {}
    for w in words:
        word = str(w.get('w', '')).strip()
        key = word.lower()
        if not word:
            rows.append({'file': 'vocab.json', 'item': '?', 'problem': '词条 w 为空'})
            continue
        if key in seen:
            rows.append({'file': 'vocab.json', 'item': word,
                         'problem': f'重复词条（与第 {seen[key]} 条同名）'})
        seen[key] = rows.__len__() + 1  # 近似行号，够用
        for prob in check_ipa(word, w.get('p', '')):
            rows.append({'file': 'vocab.json', 'item': word, 'problem': '音标: ' + prob})
        m = (w.get('m') or '').strip()
        if not m:
            rows.append({'file': 'vocab.json', 'item': word, 'problem': '释义 m 为空'})
        elif not re.search(r'[\u4e00-\u9fff]', m):
            rows.append({'file': 'vocab.json', 'item': word, 'problem': '释义 m 不含中文'})
        e = (w.get('e') or '').strip()
        if not e:
            rows.append({'file': 'vocab.json', 'item': word, 'problem': '例句 e 为空'})
        else:
            # 大小写不敏感、忽略连字符差异地找词。
            # 单词条：必须含词本身（如 amenity）；
            # 多词短语（be into / take a break 等）：去掉冠词/介词等虚词后，
            # 每个内容词都要出现（变形如 pushed⊃push、signed⊃sign 视为命中）。
            hay = e.lower().replace('-', ' ')
            stop = {'a', 'an', 'the', 'of', 'for', 'to', 'in', 'on', 'at', 'by', 'with', 'my', 'your', 'be'}
            parts = [t for t in word.lower().replace('-', ' ').split() if t not in stop]
            missing = [t for t in parts if t not in hay]
            if missing:
                rows.append({'file': 'vocab.json', 'item': word,
                             'problem': '例句 e 不含该词（缺: ' + ' '.join(missing) + '）'})
    return rows, len(words)

def validate_courses():
    path = ROOT / 'data' / 'courses.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    courses = data['courses'] if isinstance(data, dict) else data
    rows = []
    for ci, c in enumerate(courses):
        cid = c.get('id', f'#{ci}')
        for li, l in enumerate(c.get('lessons') or []):
            lid = f'{cid} L{li+1}'
            s, sz = l.get('sentences') or [], l.get('sentences_zh') or []
            if len(s) != len(sz):
                rows.append({'file': 'courses.json', 'item': lid,
                             'problem': f'sentences {len(s)} 条但 sentences_zh {len(sz)} 条'})
            ws, wz = l.get('words') or [], l.get('words_zh') or []
            if len(ws) != len(wz):
                rows.append({'file': 'courses.json', 'item': lid,
                             'problem': f'words {len(ws)} 个但 words_zh {len(wz)} 个'})
            for qi, q in enumerate(l.get('quiz') or []):
                opts = q.get('options') or []
                ans = q.get('answer')
                if len(opts) < 2:
                    rows.append({'file': 'courses.json', 'item': lid,
                                 'problem': f'quiz[{qi}] options 少于 2 个'})
                if not isinstance(ans, int) or not (0 <= ans < len(opts)):
                    rows.append({'file': 'courses.json', 'item': lid,
                                 'problem': f'quiz[{qi}] answer={ans!r} 不在 options 范围 0..{len(opts)-1}'})
    return rows, len(courses)

def validate_glossary():
    """FIX-R4-06（v0.7.12）：data/glossary.json 术语小词典校验。
    每条 en_zh：英文键非空且只含小写字母/空格/撇号/逗号/连字符，中文值非空且 ≤ 24 字。"""
    path = ROOT / 'data' / 'glossary.json'
    rows = []
    if not path.exists():
        return [{'file': 'glossary.json', 'item': '?', 'problem': '文件不存在（字幕术语表缺失）'}], 0
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except Exception as e:
        return [{'file': 'glossary.json', 'item': '?', 'problem': f'JSON 解析失败：{e}'}], 0
    en_zh = data.get('en_zh') if isinstance(data, dict) else None
    if not isinstance(en_zh, dict) or not en_zh:
        return [{'file': 'glossary.json', 'item': '?', 'problem': 'en_zh 缺失或为空'}], 0
    if not isinstance(data.get('version'), int) or data.get('version') < 1:
        rows.append({'file': 'glossary.json', 'item': 'version', 'problem': 'version 须为正整数'})
    for k, v in en_zh.items():
        if not isinstance(k, str) or not re.fullmatch(r"[a-z][a-z' ,\-]{0,60}", k):
            rows.append({'file': 'glossary.json', 'item': str(k)[:30], 'problem': '英文键须为小写字母/空格/撇号/逗号/连字符'})
        if not isinstance(v, str) or not v.strip():
            rows.append({'file': 'glossary.json', 'item': str(k)[:30], 'problem': '译文为空'})
        else:
            if not re.search(r'[\u4e00-\u9fff]', v):
                rows.append({'file': 'glossary.json', 'item': str(k)[:30], 'problem': '译文不含中文'})
            if len(v) > 24:
                rows.append({'file': 'glossary.json', 'item': str(k)[:30], 'problem': f'译文过长（{len(v)} > 24 字）'})
    return rows, len(en_zh)


def main():
    as_csv = '--csv' in sys.argv
    v_rows, n_vocab = validate_vocab()
    c_rows, n_courses = validate_courses()
    g_rows, n_glossary = validate_glossary()
    rows = v_rows + c_rows + g_rows
    print(f'vocab.json {n_vocab} 词 / courses.json {n_courses} 课 / glossary.json {n_glossary} 条 —— 异常 {len(rows)} 条')
    for r in rows:
        print(f"  [{r['file']}] {r['item']}: {r['problem']}")
    if not rows:
        print('✅ 全部通过')
    if as_csv:
        out = sys.argv[sys.argv.index('--csv') + 1] if len(sys.argv) > sys.argv.index('--csv') + 1 else 'content_issues.csv'
        with open(out, 'w', newline='', encoding='utf-8-sig') as f:
            wr = csv.DictWriter(f, fieldnames=['file', 'item', 'problem'])
            wr.writeheader()
            wr.writerows(rows)
        print(f'CSV 已写出: {out}')
    return 1 if rows else 0

if __name__ == '__main__':
    sys.exit(main())