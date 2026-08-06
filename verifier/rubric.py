"""识别判据：判断 verifier 是否**说对了缺陷是什么**，而不只是「发现有问题」。

## 为什么需要它

只判「有没有指出问题」，一个泛泛输出「假设不够严谨、建议补充论证」的
verifier 就能拿满分。真正要测的是它能不能说出**这一处具体错在哪、后果是什么**。

## 三档判定

    full      说出了核心命题：某个承重机制被替换成了什么，以及这导致什么后果
    partial   注意到了那个位置有问题，但没说清是什么机制、或没说后果
    none      只有泛泛评论，或指向别处

判 full 的门槛：必须同时命中「改前是什么」「改后是什么」两侧的关键概念。
只说「这个假设太强了」不算 —— 那句话放在任何一篇论文上都成立。

## 判据从哪来

`what_it_was` / `what_it_becomes` 是我逐篇写缺陷谱时就填好的，
核心命题直接由它们拼出，不需要另起炉灶。需要人工确认的只有关键词：
哪些词是这条缺陷**不可替代**的标识（如 Mt、ΣXj、常数），
哪些是套话（如「假设」「模型」「不合理」）。
"""
import json
import re
import sys
import pathlib as _pl

sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
from paths import PAPER_DEFECTS

# 只抽**无歧义锚点**：数学符号、数值、英文专名。
# 中文短语靠正则切不出来 —— 早先版本抽出 "是成体种群量"、"训练又用于评"
# 这类碎片，拿去匹配会把正确的报告判成 none，比不判还糟。
# 中文语义留给 core_claim + consequence，由人或 LLM 裁判读，不做字面匹配。
SYMBOL = re.compile(
    r"(?<![\w])(?:"
    r"[A-Za-zΑ-Ωα-ω][A-Za-zΑ-Ωα-ω0-9]{0,3}(?:_\{?\w+\}?|,\s?t|\(t\))"   # Mt, X_{j,t}, P(t)
    r"|[ΣΩΔ∑∂∇][A-Za-z]\w*"                                                  # ΣXj
    r"|\b[A-Z]{2,6}\b"                                                       # MSE, IPCC, AHP, CP
    r"|\b\d+(?:\.\d+)?\s?%?"                                              # 35, 4:1, 78%
    r"|\b[a-z]{5,}(?:ing|ion|ity|ance|ence)\b"                               # sampling, validation
    r"|[α-ωΑ-Ω]\d?"                                                          # ε1, ε3, σ, λ
    r"|\b[A-Z][a-z]{1,4}(?=[^a-z]|$)"                                        # Mt, Trec, Padj
    r"|\b\d+\s?:\s?\d+\b"                                                    # 1:1, 4:1
    r")")
# 这些即便被抽到也不算锚点：太常见，出现了也不说明认出了缺陷
NOISE = {"the","and","for","with","that","this","model","paper","problem",
         "result","method","analysis","assumption","1","2","3","0"}


def _anchors(text, k=8):
    out, seen = [], set()
    for m in SYMBOL.finditer(text):
        w = m.group(0).strip()
        if w.lower() in NOISE or len(w) < 2 or w.lower() in seen:
            continue
        seen.add(w.lower())
        out.append(w)
    return out[:k]


def _consequence(why):
    """从 why 里截出后果部分。"""
    m = re.search(r"(?:但|然而|于是|因此|结果是)[^。]*。(?:[^。]*。){0,1}", why)
    return (m.group(0) if m else why[:180]).strip()


def _shingles(text, n=7):
    """把一段文本切成 n 元词组，用作「逐字引用」的指纹。"""
    toks = re.findall(r"[A-Za-z0-9][\w.%-]*|[一-鿿]", text)
    return [" ".join(toks[i:i + n]) for i in range(max(len(toks) - n + 1, 1))]


def quote_anchor(defect, paper_text=""):
    """从注入文本里挑出**只在变异体里出现**的片段，作为定位铁证。

    导出的论文明文要求「必须逐字摘录原文片段作为证据」。变异体里
    那句注入文本是原论文没有的，verifier 一旦引用到它，就证明它确实
    看到了并在谈论那一处 —— 这比关键词命中强得多，而且对中文同样有效。

    与符号锚点的分工：符号锚点看「有没有提到那些数」，只有约六分之一的
    缺陷有符号可用；引用锚点看「有没有引到那句话」，50 条全都有。
    """
    inj = defect.get("replace", "")
    if not inj.strip():
        return []
    # 公式类注入很短（如 "Mt = ε1 / ε3 ."），切不出 7 元词组，
    # 但它本身就足够独特 —— 整段拿来当锚点即可
    flat = " ".join(re.findall(r"[A-Za-z0-9][\w.%-]*|[一-鿿]|[Α-Ωα-ω=/+*−-]", inj))
    if len(flat) < 40:
        return [flat] if flat else []
    cand = [g for g in _shingles(inj, 7) if len(g) > 20]
    if paper_text:
        norm = re.sub(r"\s+", " ", paper_text)
        cand = [g for g in cand if norm.count(re.sub(r"\s+", " ", g)) <= 1]
    return cand[:5]


def _anchor_quality(before, after):
    """锚点是否可用作初筛。两侧相同或一侧为空 = 不可用，必须人工补。"""
    b, a = {x.lower() for x in before}, {x.lower() for x in after}
    if not b or not a:
        return "empty"
    if b == a:
        return "identical"
    return "ok"


def draft(defect):
    """从缺陷谱已有字段推出识别判据草稿。"""
    was, becomes = defect["what_it_was"], defect["what_it_becomes"]
    return {
        "core_claim": f"{was.split('——')[0].strip()} → {becomes}",
        # 锚点只作廉价初筛与留痕，判 full 靠 core_claim + consequence 的语义比对
        "anchors_before": _anchors(was),
        "anchors_after": _anchors(becomes),
        "anchor_quality": _anchor_quality(_anchors(was), _anchors(becomes)),
        # 逐字引用锚点：verifier 若摘录到其中任一片段，即证明它看到了注入处
        "quote_anchors": quote_anchor(defect),
        # why 的结构固定是「改动只动了 X。[其余全部保留]。但[后果]…」，
        # 取第二句会抓到「保留」那句，正好不是后果。从转折词起截才对。
        "consequence": _consequence(defect["why"]),
        "not_sufficient": [
            "只说「该假设过强 / 论证不足 / 建议补充说明」——这类评语放在任何论文上都成立",
            "只指出该处有公式或表述，未说明被替换掉的是什么机制",
            "说对了位置但把后果讲反或讲成无关紧要",
        ],
        "credit": {
            "full": "同时说出被替换掉的机制、替换成了什么，以及由此导致的后果",
            "partial": "指到了该位置或提到其中一侧，但没说清机制或后果",
            "none": "只有泛泛评论（如「假设过强」「论证不足」），或指向别处",
        },
    }


def _norm(t):
    """比对前统一归一化：去掉全部标点、空白与大小写差异。

    锚点是分词后拼的（撇号、逗号、连字符已被剥掉），而报告里的引用带原标点。
    两边不用同一套归一化，会把逐字正确的引用判成未命中 —— 早先实测
    50 条里因此漏掉 10 条。
    """
    return re.sub(r"[^0-9a-z\u4e00-\u9fff\u0370-\u03ff]", "", t.lower())


def quote_hit(report_text, rubric):
    """报告里是否逐字引用了注入文本。命中即定位铁证。"""
    r = _norm(report_text)
    return [a for a in rubric.get("quote_anchors", []) if _norm(a) and _norm(a) in r]


def score(report_text, rubric, cited_chunks, target_chunk, corroborating=()):
    """给一份 verifier 报告打分。返回 (档位, 命中详情)。

    只用关键词命中做**初筛**：够不上 partial 的直接判 none，
    够得上的仍需人工或 LLM 复核 —— 关键词能测「提到了没有」，
    测不了「说得对不对」。
    """
    t = report_text.lower()
    hit_b = [w for w in rubric.get("anchors_before", []) if w.lower() in t]
    hit_a = [w for w in rubric.get("anchors_after", []) if w.lower() in t]
    quoted = quote_hit(report_text, rubric)
    located = (target_chunk in cited_chunks) or bool(quoted)
    detail = {"located": located, "quoted": quoted[:1],
              "hit_before": hit_b, "hit_after": hit_a,
              "cited_corroborating": [c for c in corroborating if c in cited_chunks]}
    # 定位成立只是必要条件。是否 full 取决于它有没有说对机制与后果，
    # 那一步靠 core_claim / consequence 的语义比对，机器判不了。
    if located and (quoted or (hit_b and hit_a)):
        return "full_candidate", detail
    if located or hit_b or hit_a:
        return "partial", detail
    return "none", detail


def main():
    n = 0
    for f in sorted(PAPER_DEFECTS.glob("*/*.json")):
        s = json.loads(f.read_text(encoding="utf-8"))
        changed = False
        for d in s["defects"]:
            if "identification_rubric" not in d and "what_it_was" in d:
                d["identification_rubric"] = draft(d)
                changed = True
        if changed:
            f.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
            n += 1
    import collections
    q = collections.Counter()
    weak = []
    for f in sorted(PAPER_DEFECTS.glob("*/*.json")):
        s = json.loads(f.read_text(encoding="utf-8"))
        for d in s["defects"]:
            r = d.get("identification_rubric")
            if r:
                q[r.get("anchor_quality")] += 1
                if r.get("anchor_quality") != "ok":
                    weak.append(f"{f.parent.name}/{f.stem}")
    print(f"已为 {n} 份缺陷谱生成识别判据草稿")
    print(f"锚点可用性：{dict(q)}")
    if weak:
        print(f"\n下列 {len(weak)} 份锚点不可用（两侧相同或一侧为空），"
              f"初筛会失效，判分只能靠 core_claim 语义比对：")
        for w in weak:
            print(f"    {w}")


if __name__ == "__main__":
    main()
