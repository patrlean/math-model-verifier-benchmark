"""导出人工复核清单。

变异体不能生成完就直接当真值用 —— 尤其是 OCR 来源的中文论文，
注入点可能落在识别乱码上，产出的"缺陷"其实是 OCR 的锅。

复核者需要的是「改动前后的完整句子」，而不是 diff 出来的那几个字。
只给 "相关→因果" 两个字，人无法判断这算不算缺陷；
给出整句「…之间无明显相关性」，才看得出这是否定句、改了反而更弱，应判 ng。
"""
import csv
import difflib
import json
import re
from pathlib import Path

import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
from paths import BENCH, ROOT, BUILD, CORPUS, OCR, PAPER_DEFECTS, PROBLEM_DEFECTS, ANSWERS, rel, resolve


# 中英文句末标点
SENT_END = "。！？；\n.!?;"


def sentence_around(text, lo, hi):
    """取包含 [lo,hi) 的完整句子。"""
    s = lo
    while s > 0 and text[s - 1] not in SENT_END:
        s -= 1
    e = hi
    while e < len(text) and text[e] not in SENT_END:
        e += 1
    return s, min(e + 1, len(text))


def sentence_pair(before, after):
    """返回 (改前整句, 改后整句, 被删片段, 新增片段)，改动处用【】标出。"""
    ops = [o for o in difflib.SequenceMatcher(None, before, after).get_opcodes()
           if o[0] != "equal"]
    if not ops:
        return "", "", "", ""
    i1, i2 = ops[0][1], ops[-1][2]
    j1, j2 = ops[0][3], ops[-1][4]
    bs, be = sentence_around(before, i1, i2)
    as_, ae = sentence_around(after, j1, j2)
    clean = lambda x: re.sub(r"\s+", " ", x).strip()
    b = clean(before[bs:i1]) + "【" + clean(before[i1:i2]) + "】" + clean(before[i2:be])
    a = clean(after[as_:j1]) + "【" + clean(after[j1:j2]) + "】" + clean(after[j2:ae])
    return b[:400], a[:400], clean(before[i1:i2])[:120], clean(after[j1:j2])[:120]


def prescreen(kind, before_sent, after_sent):
    """机器能判死的先判掉，人只看剩下的。返回 (预判, 理由)。

    注意：乱码类规则只对 OCR 来源（中文扫描件）生效。
    英文语料是 PDF 原生文本，没有 OCR 噪声，套用那些规则会大面积误杀 ——
    "positive correlation between minimum wage and GDP (as" 里的 "(as"
    会被当成公式区，而它其实是一条完全合格的变异。
    """
    b, a = before_sent, after_sent
    inner = re.search(r"【(.*?)】", b)
    inner = (inner.group(1) if inner else "").strip()
    # 纯插入类变异删除片段为空，该看的是改后那句
    judged = b if inner else a
    head = judged[: judged.find("【")] if "【" in judged else judged
    cjk = len(re.findall(r"[一-鿿]", judged))
    lat = len(re.findall(r"[A-Za-z]", judged))
    is_cjk = cjk > lat

    core = re.sub(r"[【】\s]", "", judged)
    if len(core) < (12 if is_cjk else 25):
        return "ng", "语境太短，无法判断"
    # 否定语境：把"无相关性"改成"无因果性"并没有加强主张，不构成过度推断
    if re.search(r"无明显|不明显|无显著|不存在|没有|无关", head[-14:]) or \
       re.search(r"(?i)\b(no|not|little|weak|without|fails? to|cannot)\b[^.]{0,40}$", head):
        return "ng", "否定语境，改后并未加强主张"
    if re.search(r"(?i)^\s*(table|figure|fig\.?)\s*\d+\s*[:.：]", head.strip()) or \
       re.search(r"表\s*\d+\s*[：:]|图\s*\d+\s*[：:]", head.strip()):
        return "ng", "改的是图表标题，不构成建模主张"
    if not is_cjk:
        return "", ""
    # 以下仅对 OCR 来源的中文生效
    if re.search(r"[a-zA-Z]{3,}\s*[-=（(]|\bfor\b|\bend\b|s\.t\.", judged):
        return "ng", "疑似代码/公式区"
    if cjk and len(re.findall(r"\d", judged)) > cjk * 0.6:
        return "ng", "数字密度过高，疑似 OCR 表格/坐标轴乱码"
    return "", ""


def sample_sheet(rows, header, n_per_kind=10, seed=11):
    """分层抽样：每类抽 n 条，用于估计该类的合格率。

    766 条逐条人工复核不现实。抽样判定后按类算合格率，
    合格率高的类整批采用，低的类回去改生成规则 —— 这比全量复核省几十倍工。
    """
    import random
    random.seed(seed)
    by = {}
    for r in rows:
        by.setdefault(r[header.index("变异类型")], []).append(r)
    out = []
    for k in sorted(by):
        pool = by[k]
        out += random.sample(pool, min(n_per_kind, len(pool)))
    return out


def main():
    ms = json.load(open(str(BUILD / "mutants.json"), encoding="utf-8"))
    gate = {r["file"]: r for r in json.load(open(str(BUILD / "gate-out.json"), encoding="utf-8"))}
    out = Path(str(BUILD / "review.csv"))
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["判定(ok/ng)", "自动预判", "预判理由", "序号", "变异类型", "维度",
                    "改前(整句)", "改后(整句)", "这算缺陷吗——真值说明",
                    "母本", "页", "OCR置信度"])
        for i, m in enumerate(sorted(ms, key=lambda x: (x["mutation"]["kind"],
                                                        x["source"])), 1):
            mu = m["mutation"]
            g = gate.get(m["source"], {})
            b, a, _, _ = sentence_pair(m["before"], m["after"])
            pre, why = prescreen(mu["kind"], b, a)
            w.writerow([pre, pre, why, i, mu["kind"], mu["dimension"], b, a,
                        re.sub(r"\s+", " ", mu["description"]),
                        Path(m["source"]).name, mu["page"],
                        g.get("ocr_confidence", "")])
    rows_all = list(csv.reader(open(out, encoding="utf-8-sig")))
    hdr, body_rows = rows_all[0], [r for r in rows_all[1:] if r[0] != "ng"]
    samp = sample_sheet(body_rows, hdr)
    sp = Path(str(BUILD / "review-sample.csv"))
    with sp.open("w", newline="", encoding="utf-8-sig") as f:
        ww = csv.writer(f)
        ww.writerow(hdr)
        ww.writerows(samp)
    print(f"已导出 {len(ms)} 条到 {out}")
    print(f"分层抽样 {len(samp)} 条到 {sp} ← 只需复核这一份")
    import collections
    rows = list(csv.reader(open(out, encoding="utf-8-sig")))[1:]
    ng = [r for r in rows if r[0] == "ng"]
    print(f"其中 {len(ng)} 条已自动预判为 ng，需人工看的只剩 {len(rows) - len(ng)} 条")
    for why, n in collections.Counter(r[2] for r in ng).most_common():
        print(f"    {n:>2} 条  {why}")
    print("\n按变异类型的存活率：")
    tot = collections.Counter(r[4] for r in rows)
    bad = collections.Counter(r[4] for r in ng)
    for k in sorted(tot, key=lambda x: bad[x] / tot[x]):
        print(f"    {k:<26}{tot[k]-bad[k]:>2}/{tot[k]:<3} 存活")
    print("\n复核方法：只看「改前(整句)」和「改后(整句)」两列。")
    print("  两句都通顺、且改后确实引入了一个建模上的毛病  → ok")
    print("  原句本身就是乱码 / 改动不构成缺陷 / 改后不通顺  → ng")


if __name__ == "__main__":
    main()
