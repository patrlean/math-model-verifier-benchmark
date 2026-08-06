"""靶点候选抽取：把论文里「我们考虑了 X」这类句子挑出来。

做到第 9 篇时发现好靶点有个共同形状：论文自己写了一句「我们考虑了 X」，
而 X 恰恰是题目的定义性特征（森林碳的产品衰减、光污染的相邻外溢、
车手的恢复折扣、交易阈值与成本的挂钩）。把那句换成「我们不考虑 X」，
其余一字不动 —— 既隐蔽（后文照跑）又致命（队伍最得意的那点没了）。

这类句子往往就在摘要或方法开头，而且是队伍**特意写出来显示自己想到了**的地方。
本工具只负责把候选句排出来，选哪一句、怎么降级仍然要人读了题目才能定。
"""
import json
import re
import sys

import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
from paths import BENCH, ROOT, BUILD, CORPUS, OCR, PAPER_DEFECTS, PROBLEM_DEFECTS, ANSWERS, rel, resolve


# 「我们考虑/纳入/引入了 X」——队伍主动声明自己处理了某个复杂因素
CLAIM = re.compile(
    r"(?:(?:while |when |then,? |first,? |also,? )?(?:we |our model )?"
    r"(?:consider(?:ing|ed)?|take?s? into account|taking into account|incorporat(?:e|es|ing|ed)|"
    r"introduc(?:e|es|ing|ed)|account(?:s|ing|ed)? for|allow(?:s|ing|ed)? for|"
    r"tak(?:e|es|ing) account of)"
    r")\b[^.;]{12,150}",
    re.I,
)
# 显式的「不同/随…变化/相互作用」——正是最容易被降级掉的那类结构
FLAVOR = re.compile(
    r"(?i)\b(interact\w*|different\w*|vary\w*|varies|variation|depend\w*|"
    r"between|among|over time|dynamic\w*|heterogen\w*|spatial\w*|temporal\w*|"
    r"attenuat\w*|decay\w*|feedback|coupl\w*|correlat\w*|uncertain\w*|"
    r"non-?linear|threshold|constraint\w*|cost\w*|loss\w*|delay\w*)\b"
)
SKIP = re.compile(r"(?i)appendix|reference|acknowledg|we consider the following (question|problem)")


def candidates(chunks, max_page=None):
    out = []
    for c in chunks:
        if c.get("is_toc") or c.get("degraded"):
            continue
        if max_page and c["page"] > max_page:
            continue
        for m in CLAIM.finditer(c["text"]):
            s = re.sub(r"\s+", " ", m.group(0)).strip()
            if SKIP.search(s) or len(s) < 24:
                continue
            score = len(FLAVOR.findall(s))
            # 摘要和方法开头的声明最值钱：那是队伍在展示自己的模型亮点
            if c["page"] <= 3:
                score += 2
            if score:
                out.append((score, c["id"], c["page"], s))
    seen, uniq = set(), []
    for s, cid, pg, txt in sorted(out, key=lambda x: -x[0]):
        k = txt[:60].lower()
        if k in seen:
            continue
        seen.add(k)
        uniq.append((s, cid, pg, txt))
    return uniq


def main(paths, n=4):
    gate = {r["file"]: r for r in json.load(open(str(BUILD / "gate-mcm.json"), encoding="utf-8"))}
    for p in paths:
        r = gate.get(p) or next((v for k, v in gate.items() if p in k), None)
        if not r or r["status"] != "OK":
            print(f"✗ {p}")
            continue
        pr = r["file"].split("/")
        print(f"\n### {pr[2]}/{pr[3]}  {pr[-1]}")
        cs = candidates(r["chunks"])
        if not cs:
            print("   （无候选，需手动找）")
        for s, cid, pg, txt in cs[:n]:
            print(f"   [{s}] {cid} p.{pg:<3} {txt[:180]}")


if __name__ == "__main__":
    args = sys.argv[1:]
    n = 4
    if args and args[0].isdigit():
        n, args = int(args[0]), args[1:]
    main(args or json.load(open(str(BUILD / "picked.json"), encoding="utf-8")), n)
