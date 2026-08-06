"""把变异体导出成一份可以交给 verifier 的论文。

产出两份东西：
  {mutant_id}.md    带 chunk 锚点的论文正文 —— 喂给 verifier 的就是它
  manifest.json     每篇的真值（注入了什么、在哪一块、难度多少）—— 判分时才读

**锚点是这里的关键设计。** 每一块正文前带一个 [[c0019]] 标记，并在文首告诉
verifier「引用证据时必须给出块号」。这样 harness 可以机械校验它引用的块是否
真实存在、引用的原文是否真的属于那一块 —— 没有这道校验，"证据化"只是口号：
模型报出的页码和段落引用有相当比例是编的，一旦证据本身是幻觉，
后面所有关于检出率的统计都不成立。

manifest 与论文分开写，是因为真值绝不能进入 verifier 的输入。
"""
import json
import re
import sys
import pathlib as _pl

sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
from paths import BUILD, PAPER_DEFECTS, resolve, rel

HEADER = """<!-- 本文件由 verifier/export.py 生成，供自动评审使用 -->

# 待评审论文

阅读说明：正文被切成若干块，每块前的 `[[cXXXX]]` 是块号。
**报告任何问题时，必须给出问题所在的块号，并逐字摘录该块中的原文片段作为证据。**
未标块号或摘录与块内容对不上的结论，视为无效。

---

"""


def render(chunks, with_anchor=True):
    out = []
    for c in chunks:
        if not c.get("text", "").strip():
            continue
        anchor = f"[[{c['id']}]] " if with_anchor else ""
        out.append(anchor + c["text"].strip())
    return "\n\n".join(out)


def export_one(m, outdir, with_anchor=True):
    mid = m["mutant_id"].replace("::", "__")
    body = HEADER + render(m["chunks"], with_anchor) if with_anchor else render(m["chunks"], False)
    (outdir / f"{mid}.md").write_text(body, encoding="utf-8")
    mu = m["mutation"]
    return {
        "mutant_id": m["mutant_id"],
        "paper_file": f"{mid}.md",
        "source_paper": rel(m["source"]),
        "kind": mu["kind"],
        "dimension": mu["dimension"],
        "severity": mu["severity"],
        "detection_difficulty": mu.get("detection_difficulty"),
        # 判分用：verifier 必须指到这一块（或这些块）才算真找到
        "target_chunk": mu["target_chunk"],
        "also_edited": mu.get("also_edited", []),
        "corroborating_chunks": mu.get("corroborating_chunks", []),
        "page": mu["page"],
        "section": mu.get("section", ""),
        "ground_truth": mu["description"],
    }


def clean_pairs(mutants, gate_path):
    """每个变异体配一份未注入的原文 —— 用来测误报率。

    只测检出率会把 verifier 调成见谁咬谁的疯狗：在干净论文上乱报一通，
    检出率照样很高。必须同时统计它在原文上报出多少 Critical/Major。
    """
    gate = {r["file"]: r for r in json.load(open(gate_path, encoding="utf-8"))}
    seen = {}
    for m in mutants:
        if m["source"] not in seen and m["source"] in gate:
            seen[m["source"]] = gate[m["source"]]
    return seen


def build_pool(mutants, gate_path, seed=20260731):
    """混池：变异体与干净原文用同一套不透明编号打乱混排。

    只发变异体会泄露「每篇都有缺陷」—— 一个永远回答"有问题"的 verifier
    检出率就是 100%。必须掺入干净论文，且从文件名看不出是哪一类。

    关键约束：**掺进来的干净论文，不能是任何一个变异体的母本**。
    否则公开的两份并排放着，一条 diff 就能自动定位注入点 ——
    那正是「防大规模机器语料收集」要挡的东西。
    """
    import random
    rng = random.Random(seed)
    gate = {r["file"]: r for r in json.load(open(gate_path, encoding="utf-8"))
            if r["status"] == "OK"}
    used = {m["source"] for m in mutants}
    spare = [gate[k] for k in sorted(gate) if k not in used]
    rng.shuffle(spare)
    clean = spare[: len(mutants)]

    items = ([("mutant", m) for m in mutants]
             + [("clean", c) for c in clean])
    rng.shuffle(items)
    return items


def main():
    hand = BUILD / "handout"
    (hand / "mutant").mkdir(parents=True, exist_ok=True)
    (hand / "clean").mkdir(parents=True, exist_ok=True)
    mutants = json.load(open(BUILD / "mutants.json", encoding="utf-8"))

    only = sys.argv[1] if len(sys.argv) > 1 else None
    if only:
        mutants = [m for m in mutants if m["mutation"]["kind"] == only]

    pool = hand / "papers"
    pool.mkdir(parents=True, exist_ok=True)
    for old in pool.glob("*.md"):
        old.unlink()

    items = build_pool(mutants, BUILD / "gate-mcm.json")
    manifest, sizes = [], []
    for i, (kind, obj) in enumerate(items, 1):
        pid = f"P{i:03d}"
        if kind == "mutant":
            body = HEADER + render(obj["chunks"])
            mu = obj["mutation"]
            rec = {
                "paper_id": pid, "label": "mutant",
                "mutant_id": obj["mutant_id"], "source_paper": rel(obj["source"]),
                "kind": mu["kind"], "dimension": mu["dimension"],
                "severity": mu["severity"],
                "detection_difficulty": mu.get("detection_difficulty"),
                "target_chunk": mu["target_chunk"],
                "also_edited": mu.get("also_edited", []),
                "corroborating_chunks": mu.get("corroborating_chunks", []),
                "page": mu["page"], "section": mu.get("section", ""),
                "ground_truth": mu["description"],
            }
        else:
            body = HEADER + render(obj["chunks"])
            rec = {"paper_id": pid, "label": "clean",
                   "source_paper": rel(obj["file"]),
                   "ground_truth": "未注入任何缺陷；此篇报出的 Critical/Major 计为误报"}
        (pool / f"{pid}.md").write_text(body, encoding="utf-8")
        sizes.append(len(body))
        manifest.append(rec)

    (hand / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")

    import collections
    lab = collections.Counter(r["label"] for r in manifest)
    print(f"导出混池 {len(manifest)} 份 → {pool}")
    print(f"  变异体 {lab['mutant']} · 干净原文 {lab['clean']}（文件名不区分，编号已打乱）")
    print(f"  掺入的干净论文均**不是**任何变异体的母本，因此公开集内无法 diff 出答案")
    print(f"真值清单 → {hand/'manifest.json'}（封存，**不要**喂给 verifier）")
    print(f"论文体量：中位 {sorted(sizes)[len(sizes)//2]:,} 字符")
    for k, v in collections.Counter(
            r.get("detection_difficulty") for r in manifest if r["label"] == "mutant").most_common():
        print(f"    难度 {str(k):<10}{v}")


if __name__ == "__main__":
    main()
