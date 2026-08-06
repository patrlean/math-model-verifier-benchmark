"""承重件定位：把一篇论文里「最可能是核心建模机制」的段落挑出来。

逐篇写缺陷谱要求真读论文，但 25 页全读效率太低。这个工具不替人做判断，
只把候选位置排出来 —— 定义式、方法论断言、划分与目标函数 —— 剩下的还是得人看。

判定「承重」的信号：
  · 定义式：把一个量定义成别的量的函数（Mt = f(X)、dw/dt = ...）
  · 该量在全文被反复引用（改了它，多处受影响）
  · 方法论断言：训练/测试划分、目标函数方向、求解器、验证方案
"""
import json
import re
import sys
from collections import Counter

import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
from paths import BENCH, ROOT, BUILD, CORPUS, OCR, PAPER_DEFECTS, PROBLEM_DEFECTS, ANSWERS, rel, resolve


# 定义式：某个符号 = 含其它符号的表达式
DEFINE = re.compile(r"(?m)^\s*([A-Za-zΑ-Ωα-ω][\w'′,\s]{0,12})\s*=\s*(?=.*[A-Za-zΑ-Ωα-ω])")
DERIV = re.compile(r"\bd[A-Za-z]\s*\n?\s*d[t s]\s*=|∂[A-Za-z]\s*/\s*∂")
METHOD = [
    (re.compile(r"(?i)\b(training|train)\s+(set|data).{0,60}\b(test|validation)\s+(set|data)"
                r"|\bsplit\b.{0,40}\b(ratio|:)|hold-?out|cross[- ]validat"), "训练/测试划分"),
    (re.compile(r"(?i)\b(maximi[sz]e|minimi[sz]e)\b|\bobjective function\b|\bs\.t\.\b"), "目标函数"),
    (re.compile(r"(?i)\b(we assume|it is assumed|assumption)\b"), "假设"),
    (re.compile(r"(?i)\b(solver|solved (using|by|with)|ode45|gurobi|cplex|scipy|"
                r"we use .{0,20}algorithm)\b"), "求解方式"),
    (re.compile(r"(?i)\bsensitivit|\brobustness\b"), "验证"),
]


def symbols(text):
    return set(re.findall(r"(?<![\w])([A-Za-zΑ-Ωα-ω][\w']{0,3})(?=\s*[=,)\]]|\s*\n)", text))


def score(chunks):
    """给每个块打一个「承重度」分，并说明分从哪来。"""
    # 全文符号频次：定义式里的符号如果全文常见，说明它承重
    allsym = Counter()
    for c in chunks:
        allsym.update(symbols(c["text"]))
    out = []
    for c in chunks:
        if c.get("is_toc") or c.get("degraded"):
            continue
        why, s = [], 0
        defs = [m.group(1).strip() for m in DEFINE.finditer(c["text"])]
        defs = [d for d in defs if 1 <= len(d) <= 8]
        if defs:
            top = sorted(defs, key=lambda d: -allsym.get(d.split()[0], 0))[:3]
            ref = sum(allsym.get(d.split()[0], 0) for d in top)
            if ref >= 4:
                s += min(ref, 30)
                why.append(f"定义式 {top}（全文引用 {ref} 次）")
        if DERIV.search(c["text"]):
            s += 15
            why.append("含微分方程")
        for pat, label in METHOD:
            if pat.search(c["text"]):
                s += 8
                why.append(label)
        if s:
            out.append((s, c, why))
    return sorted(out, key=lambda x: -x[0])


def main(paths):
    gate = {r["file"]: r for r in json.load(open(str(BUILD / "gate-mcm.json"), encoding="utf-8"))}
    for p in paths:
        r = gate.get(p) or next((v for k, v in gate.items() if p in k), None)
        if not r or r["status"] != "OK":
            print(f"✗ {p} 不可用")
            continue
        print(f"\n{'=' * 96}\n### {r['file']}  {r['pages']}页 {len(r['chunks'])}块")
        for s, c, why in score(r["chunks"])[:6]:
            head = re.sub(r"\s+", " ", c["text"])[:120]
            print(f"  [{s:>3}] {c['id']} p.{c['page']:<3} {c['section'][:26]:<26} {'; '.join(why)[:70]}")
            print(f"        {head}")


if __name__ == "__main__":
    main(sys.argv[1:])
