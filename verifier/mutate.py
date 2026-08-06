"""变异注入器：往一篇干净论文里植入一个已知的建模缺陷，并记录精确真值。

正负样本除注入点外逐字节相同 —— 篇幅、格式、图表数全部不变，
因此任何靠体量/表面特征作弊的 verifier 在这里拿不到分。

每个变异函数返回 (目标chunk, 新正文, 真值描述, 佐证chunk列表)。
佐证 chunk 是论文中与注入点矛盾的位置：verifier 若能同时指出两处，
说明它真的做了交叉核对，而不是碰巧对某段起了疑心。
"""
import json
import os
import re
import sys
from pathlib import Path

import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
from paths import BENCH, ROOT, BUILD, CORPUS, OCR, PAPER_DEFECTS, PROBLEM_DEFECTS, ANSWERS, rel, resolve


MUTATIONS = {}
# 只有显式开启时才允许使用未核验的答案键（仅供打通流程，不得用于评测）
ALLOW_PLACEHOLDER = os.environ.get("ALLOW_PLACEHOLDER_KEYS") == "1"


def mutation(kind, severity, dimension):
    def deco(fn):
        MUTATIONS[kind] = (fn, severity, dimension)
        return fn

    return deco


PAPER = {}   # 当前处理的论文记录，供数字类变异做 OCR 共识校验
META = {}    # 本次变异的附加标注（难度等），由具体变异函数填，随变异体一起落盘


def number_trustworthy(chunk, value):
    """OCR 来源的论文，数字必须过双倍率共识才允许注入。

    Vision 对中文的置信度只有三档，做不了闸门；改用同页不同渲染倍率
    各识别一次取交集。实测这批扫描件的数字稳定率只有 73%，
    也就是约四分之一的数字不可信 —— 不筛就会拿错数字当真值。
    """
    if PAPER.get("source") != "ocr":
        return True
    try:
        from ocrcheck import is_stable
    except ImportError:
        from verifier.ocrcheck import is_stable
    try:
        return is_stable(PAPER["file"], chunk["page"], value)
    except Exception:
        return False


def local_readable(text, pos, win=160):
    """注入点周围是不是可读正文（而不是 OCR 出来的图表/坐标轴乱码）。

    乱码是块内局部的 —— 同一页可能上半是好正文、下半是被 OCR 成
    "25 20 15 10 1234 s678920 C4烯烃收率 一温度回扫系效" 的坐标轴。
    块级统计分不出来，必须在注入点开窗判定，否则变异会落在乱码上，
    产生的"缺陷"其实是 OCR 的锅。
    """
    w = text[max(0, pos - win): pos + win]
    if not w:
        return False
    # 代码/公式区：OCR 质量最差，且改一个数不构成建模缺陷
    if re.search(r"(?m)^\s*\d{1,3}\.\s+(for|if|end|function|while|%|clear)"
                 r"|\bfor\s+\w+\s*[-=]\s*\d|s\.t\.|8\.t\.|≤|≥", w):
        return False
    cjk = len(re.findall(r"[一-鿿]", w))
    lat = len(re.findall(r"[A-Za-z]", w))
    dig = len(re.findall(r"\d", w))
    if cjk + lat == 0:
        return False
    if cjk > lat:  # 中文窗口：数字不能盖过汉字，且要有成句的汉字串
        return dig <= cjk * 0.45 and bool(re.search(r"[一-鿿]{8,}", w))
    return dig <= (cjk + lat) * 0.5


def body(chunks):
    """只在正文里找注入点：排除目录、图表清单，以及抽取退化的块。

    退化块（丢空格）不能当注入点：改出来的"缺陷"其实是 PDF 抽取的锅，
    会把检出率虚高，也会让人工复核时无法判断。
    """
    return [c for c in chunks
            if not c.get("is_toc") and not c.get("degraded")
            and not NON_ARGUMENT.search(c["section"])
            and not NON_ARGUMENT.search(c["text"][:40])]


# 附录/参考文献/代码不是论证内容：中文论文的附录常有几十页数据表和源码，
# OCR 质量最差，且改动那里不构成建模缺陷
NON_ARGUMENT = re.compile(r"(?i)附\s*录|参考文献|程序代码|源\s*代\s*码|支撑材料"
                          r"|appendix|references|bibliograph")
ASSUM_SEC = re.compile(r"(?i)assumption|hypothes|假设|假定")
ASSUM_HEAD = re.compile(r"(?im)^[ \t]*[\d.]*[ \t]*(model\s+)?(assumptions?|hypothes\w+)"
                        r"(\s+and\s+\w+)?[ \t]*$")
# 中文假设小节标题：「三、模型假设」「4 基本假设」「二、模型的假设」
ASSUM_HEAD_CN = re.compile(r"(?m)^[ \t]*(?:[一二三四五六七八九十]+|\d+(?:\.\d+)*)"
                           r"[、.．\s]*\s*(?:模型的?|基本)?(?:假设|假定)\s*(?:与|和)?\s*"
                           r"(?:符号说明|说明)?[ \t]*$")
# 章节号（"2.2 Notations"、"3 List of Notation"）—— 假设列表到此为止
SEC_HEAD = re.compile(r"(?m)^[ \t]*\d+(?:\.\d+)*[ \t]+[A-Z][A-Za-z][^\n]{2,50}$")
# 中文章节标题（假设列表到此为止）
SEC_HEAD_CN = re.compile(r"(?m)^[ \t]*(?:[一二三四五六七八九十]+[、.．]|\d+(?:\.\d+)*[ \t、.．])"
                         r"\s*[一-鿿][^\n]{1,26}$")
# 列表项：项目符号，或 "1." / "1)" 但排除 "2.2" 这种章节号
ITEM_MARK = re.compile(r"(?m)^[ \t]*(?:([•·])|(\d{1,2})[.)](?!\d))[ \t]*(?=\S)")
# 中文条目：「假设一：」「（1）」「1．」「1、」
ITEM_MARK_CN = re.compile(r"(?m)^[ \t]*(?:(假设\s*[一二三四五六七八九十\d]+\s*[：:、.．]?)"
                          r"|([（(]\s*\d{1,2}\s*[）)])"
                          r"|(\d{1,2}[.．、](?!\d)))[ \t]*(?=\S)")


def assum_region(text, cn=False):
    """把搜索范围收敛到「假设」小节内部，避免越界吃掉后面的章节。"""
    head = ASSUM_HEAD_CN if cn else ASSUM_HEAD
    sec = SEC_HEAD_CN if cn else SEC_HEAD
    h = head.search(text)
    start = h.end() if h else 0
    nxt = None
    for m in sec.finditer(text, start):
        if head.match(m.group(0)):
            continue
        nxt = m.start()
        break
    return start, (nxt if nxt is not None else len(text))


def is_cn(text):
    return len(re.findall(r"[一-鿿]", text)) > len(re.findall(r"[A-Za-z]", text))


def assumption_chunk(chunks, need=1):
    """定位假设段并切成一条条假设。

    返回 (chunk, [(start, end, text), ...], 项目符号样式)。
    不依赖 "Assumption N:" 这种写法 —— 21 篇里只有 3 篇这么写。
    """
    b = body(chunks)
    KW = re.compile(r"(?i)assum|假设|假定")
    cand = [c for c in b if ASSUM_SEC.search(c["section"])
            or ASSUM_HEAD.search(c["text"]) or ASSUM_HEAD_CN.search(c["text"])]
    if not cand:
        cand = [c for c in b if len(KW.findall(c["text"])) >= 2 and c["words"] > 50]
    for c in sorted(cand, key=lambda x: -len(KW.findall(x["text"]))):
        cn = is_cn(c["text"])
        lo, hi = assum_region(c["text"], cn)
        mark, sec = (ITEM_MARK_CN, SEC_HEAD_CN) if cn else (ITEM_MARK, SEC_HEAD)
        marks = [m for m in mark.finditer(c["text"]) if lo <= m.start() < hi]
        if len(marks) < need:
            continue
        style = next((g for g in marks[0].groups() if g), "num")
        items = []
        for i, m in enumerate(marks):
            end = marks[i + 1].start() if i + 1 < len(marks) else hi
            seg = c["text"][m.start():end]
            n = len(seg.split()) if not cn else len(re.findall(r"[一-鿿]", seg)) / 2
            # 一条假设至少得像句话，且不能撞上下一个章节标题
            if n >= 6 and not sec.search(seg[40:]):
                items.append((m.start(), end, seg))
        if len(items) >= need:
            return c, items, style
    return None, None, None


def first_sentence(t):
    """取第一句完整句子；没有句号就退回整段，绝不在词中间切。"""
    m = re.search(r"^.*?(?:[。！？]|[.!?](?=\s|$))", t.strip(), re.S)
    return (m.group(0) if m else t.strip()).strip()


def paper_terms(chunks):
    """从标题/关键词/章节名里取出这篇论文真正在建模的对象。

    只用论文自己的词，避免注入的假设读起来像是外来的模板。
    """
    head = " ".join(c["text"] for c in chunks[:3])
    terms = []
    kw = re.search(r"(?i)keywords?\s*[::]\s*([^\n]+)", head)
    if kw:
        terms += [t.strip(" .") for t in re.split(r"[,;、]", kw.group(1))]
    for c in chunks:
        m = re.match(r"\d+(?:\.\d+)*\s+([A-Z][A-Za-z ]{4,40})", c["section"])
        if m:
            terms.append(m.group(1).strip())
    # 这些是章节名，不是建模对象。用它们造出的假设读着像
    # "all parameters governing Model Overview remain constant" —— 纯粹的噪声
    bad = re.compile(r"(?i)^(introduction|conclusion|notation|assumption|data|"
                     r"result|analysis|reference|appendix|summary|task \d|problem \d)s?$"
                     r"|\b(model|overview|establishment|preparation|framework|"
                     r"restatement|our work|background|solution|section|approach|"
                     r"problem chosen|summary sheet|control number|contents|"
                     r"method|methodology|process|evaluation|discussion|sensitivity)\b")
    seen, out = set(), []
    for t in terms:
        t = re.sub(r"\s+", " ", t).strip()
        if 4 <= len(t) <= 34 and not bad.match(t) and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    if out:
        return out
    # 中文论文：从标题行取名词短语
    title = (chunks[0]["text"].split("\n")[0] if chunks else "")
    m = re.search(r"[一-鿿]{4,20}(?=的?(模型|研究|分析|优化|设计|问题|策略))", title)
    return [m.group(0)] if m else ([title.strip()[:16]] if title.strip() else [])


def tail(chunks, frac=0.45):
    """结论类变异优先打在论文后半段。"""
    b = body(chunks)
    return b[int(len(b) * (1 - frac)) :]


def sub_once(text, pat, repl):
    """只替换第一处，并返回 (新文本, 原片段, 新片段)；无命中返回 None。"""
    m = re.search(pat, text)
    if not m:
        return None
    new = text[: m.start()] + m.expand(repl) + text[m.end() :]
    return new, m.group(0), m.expand(repl)


# ---------------------------------------------------------------- 假设合理性


def load_problem_defects(paper):
    """取该论文所属题目的定制不合理假设库。"""
    pr = paper.get("file", "").split("/")
    if len(pr) < 4:
        return None
    f = PROBLEM_DEFECTS / f"{pr[2]}-{pr[3]}.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def pct_forms(v, unit):
    """论文写百分数的方式不止一种：78% / 78 % / 0.78。三种都要认，
    否则明明引用了题目给定值的论文会被漏掉。返回 (匹配正则, 按原样式替换的函数)。"""
    if unit != "%":
        pat = re.compile(r"(?<![\w.])" + re.escape(f"{v:g}") + r"(?![\d.])")
        return pat, (lambda w: lambda m: f"{w:g}")
    pat = re.compile(r"(?<![\w.])(?:" + re.escape(f"{v:g}") + r"\s*%"
                     r"|0?\." + re.escape(f"{v:g}") + r")(?![\d.])")

    def repl_for(w):
        def _r(m):
            return f"{w:g}%" if "%" in m.group(0) else f"0.{w:g}"
        return _r
    return pat, repl_for


def context_hits(text, pat, ctx_re, win=170):
    """只保留「出现在指定语境里」的那些数值位置。

    同一个数字在论文里可能出现在完全不同的语义位置：
      2425397: "when food supply is insufficient ... about 78%"  ← 在复述题目给定值
      2424371: "we set the male ratio at p=0.56, p=0.78, p=0.82" ← 敏感性扫描的初值
    只有前者改了才叫「误用题目给定常数」；改后者产出的真值是假的。
    所以必须带语境定位，不能全篇无差别替换。
    """
    out = []
    for m in pat.finditer(text):
        w = text[max(0, m.start() - win): m.end() + win]
        if ctx_re is None or ctx_re.search(w):
            out.append(m)
    return out


def sub_at(text, matches, repl):
    """只替换给定的那些位置，其余同值出现处不动。"""
    out, last = [], 0
    for m in matches:
        out.append(text[last:m.start()])
        out.append(repl(m) if callable(repl) else repl)
        last = m.end()
    out.append(text[last:])
    return "".join(out)


def _given(spec, gid):
    return next((g for g in spec["given"] if g["id"] == gid), {})


def _candidates(spec, chunks, kind):
    """该 kind 下的全部缺陷，按论文内容轮换起点后逐条尝试。

    早先的实现固定挑一条，挑中的那条不适用就整体放弃 —— 覆盖率被白白浪费。
    轮换起点保证不同论文拿到不同缺陷（评测集更多样），逐条尝试保证不漏。
    """
    ds = [d for d in spec.get("defects", []) if d["kind"] == kind]
    if not ds:
        return []
    k = sum(ord(x) for x in (chunks[0]["text"][:40] or "x")) % len(ds)
    return ds[k:] + ds[:k]


def load_paper_defects(paper):
    """取这一篇论文专属的缺陷谱。

    与 problem_defects 的区别：那是按题目写的，缺陷是「插入」进来的；
    这里是按论文写的，缺陷是「改造」论文自己已有的建模选择。
    插入的假设在论文里悬空 —— 后文没有一处用到它，读者一眼就看出是外来句子，
    检出它靠的是「这句话跟全文打架」，而不是「这个建模选择是错的」。
    改造则长在论文里：模型照旧运行，只是机制被抽掉了。
    """
    pr = paper.get("file", "").split("/")
    if len(pr) < 5:
        return None
    f = PAPER_DEFECTS / f"{pr[2]}-{pr[3]}" / (Path(pr[-1]).stem + ".json")
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


@mutation("degrade_mechanism", "critical", "假设合理性")
def degrade_mechanism(chunks, spec=None):
    """把论文自己的核心建模机制在原地降级成退化版本。

    改动是逐字指定的 find/replace，因此真值精确到「哪一处、原来是什么、
    变成了什么」；find 找不到就整条作废，绝不模糊匹配 —— 模糊匹配会改错地方，
    而改错地方产出的真值是假的。
    """
    if not spec:
        return None
    for d in spec.get("defects", []):
        if d.get("kind") != "degrade_mechanism":
            continue
        c = next((x for x in chunks if x["id"] == d["target_chunk"]), None)
        if not c or d["find"] not in c["text"]:
            continue
        new = c["text"].replace(d["find"], d["replace"], 1)
        # 难度标注与识别判据都要跟着变异体走：
        # 难度用于分层统计；识别判据用于让 judge 判「说没说对是什么缺陷」，
        # 而不是只判「有没有报出问题」——后者一句「假设论证不足」就能蒙混过关
        META.update({k: d[k] for k in ("detection_difficulty", "difficulty_reason",
                                       "identification_rubric") if k in d})
        return (c, new,
                "[{}] 把论文自己的核心机制在原地降级：{} → {}。{}".format(
                    d["severity"], d["what_it_was"], d["what_it_becomes"], d["why"]),
                d.get("corroborating_chunks", []))
    return None


@mutation("assumption_contradicts_given", "critical", "假设合理性")
def assumption_contradicts_given(chunks, spec=None):
    """插入一条与题目明确给定条件直接冲突的假设。

    这是最狠的一类不合理假设：题目白纸黑字给了某个结构、数值或机制，
    论文的假设却把它抹掉了。例如题目给定真目标是半径 7m 高 10m 的圆柱，
    论文却假设「真目标可视为质点」—— 遮住中心视线不等于遮住整个圆柱。

    真值里带着题目原文，因此可以判 verifier「是真的对照题目发现了冲突」，
    还是「碰巧觉得这条假设可疑」。
    """
    if not spec:
        return None
    c, items, style = assumption_chunk(chunks, need=1)
    if not c:
        return None
    d = next(iter(_candidates(spec, chunks, "assumption_contradicts_given")), None)
    if not d:
        return None
    marker = "• " if style == "•" else ("· " if style == "·" else f"{len(items) + 1}. ")
    _, e, _ = items[-1]
    new = (c["text"][:e].rstrip() + "\n" + marker + "We assume that " + d["text"] + ".\n"
           + c["text"][e:].lstrip("\n"))
    return (c, new,
            "[{}] 插入了与题目给定条件直接冲突的假设「{}」。题目原文：“{}”。{}".format(
                d["severity"], d["text"], _given(spec, d["conflicts_with"]).get("quote", "?"),
                d["why"]),
            [])


@mutation("missing_subquestion", "critical", "题目覆盖")
def missing_subquestion(chunks, spec=None):
    """删掉回答某个子问题的全部内容 —— 论文不再覆盖题目要求。

    这是通用规则做不到的一类：必须先知道题目问了几问、
    哪一段在回答第几问，才能精准地删掉一整问的答案。
    摘要和引言保持不动，于是论文仍宣称回答了全部问题 —— 这正是要考的点。
    """
    if not spec:
        return None
    for d in _candidates(spec, chunks, "missing_subquestion"):
        r = _try_missing(chunks, spec, d)
        if r:
            return r
    return None


def _try_missing(chunks, spec, d):
    # 必须由章节标题锚定。用关键词密度兜底会命中任何谈到该主题的段落 ——
    # 本题里 "stability" 全文都有，结果删掉的是别的小节，真值就成了假的。
    # 找不到明确标题就跳过这篇：少一个变异体，好过一条错真值。
    if not d.get("locate_section"):
        return None
    sec = re.compile(d["locate_section"], re.I)

    def heading_hit(c):
        head = c["text"][:160]
        return bool(sec.search(c["section"]) or sec.search(head))

    b = body(chunks)
    start = next((i for i, c in enumerate(b) if heading_hit(c)), None)
    if start is None:
        return None
    # 从该小节标题起，一直取到下一个同级或更高级标题为止
    NEXT = re.compile(r"(?m)^\s*\d+(?:\.\d+)?\s+[A-Z]")
    hit = [b[start]]
    for c in b[start + 1:]:
        if NEXT.search(c["text"][:160]) or heading_hit(c) is False and sec.search(c["text"]) is None:
            break
        hit.append(c)
    # 摘要、引言、问题重述一律不动：论文必须继续宣称自己回答了这一问，
    # 否则删掉的就不是"答案缺失"，而是连问题都没提 —— 那是另一回事
    FRONT = re.compile(r"(?i)introduction|restat|our work|background|overview|problem\s*analy")
    n = max(c["page"] for c in chunks)
    hit = [c for c in hit
           if c["page"] > max(4, n * 0.25) and not FRONT.search(c["section"])]
    if not hit:
        return None
    # 定位词太泛会把半篇论文都圈进来（本题里 "parasit" 就是这样 ——
    # 七鳃鳗本身就是寄生物种）。删掉半篇不是"漏答一问"，是另一种东西。
    b = body(chunks)
    if sum(c["words"] for c in hit) > 0.25 * sum(c["words"] for c in b):
        return None
    extra = {c["id"]: "" for c in hit[1:]}
    tot = sum(c["words"] for c in hit)
    return (hit[0], "", 
            "[{}] 删除了回答子问题「{}」的全部内容（{} 块、约 {} 词），"
            "但摘要与引言仍宣称已回答该问。{}".format(
                d["severity"], _given(spec, d["conflicts_with"]).get("quote", "?")[:80],
                len(hit), tot, d["why"]),
            [c["id"] for c in hit[1:]], extra)


@mutation("swapped_given_constants", "critical", "模型自洽性")
def swapped_given_constants(chunks, spec=None):
    """把题目给定的两个常数对调 —— 定性关系的方向被反转。

    题目说「食物少 → 雄性占 78%，食物多 → 56%」。对调之后，
    论文变成「食物越少雄性越少」，与题目给定的机制方向相反。
    数值仍然是题目里出现过的那两个，所以看起来毫无破绽，
    只有真的理解了题目给定的因果方向才能发现。
    """
    if not spec:
        return None
    for d in _candidates(spec, chunks, "swapped_given_constants"):
        r = _try_swap(chunks, spec, d)
        if r:
            return r
    return None


def _try_swap(chunks, spec, d):
    a, b = d["value_a"], d["value_b"]
    unit = d.get("unit", "")
    pa, ra = pct_forms(a, unit)
    pb, rb = pct_forms(b, unit)
    ctx = re.compile(d["context"], re.I | re.S) if d.get("context") else None
    edits, quoted, best = {}, "", -1
    for c in body(chunks):
        ha = context_hits(c["text"], pa, ctx)
        hb = context_hits(c["text"], pb, ctx)
        # 两个值必须都在同一语境里出现，否则「对调」无从谈起
        if not (ha and hb):
            continue
        t = sub_at(c["text"], ha, lambda m: "\x00%" if "%" in m.group(0) else "\x00d")
        pb2 = re.compile(pb.pattern)
        t = sub_at(t, context_hits(t, pb2, ctx), ra(a))
        t = t.replace("\x00%", f"{b:g}%").replace("\x00d", f"0.{b:g}")
        edits[c["id"]] = t
        if len(ha) + len(hb) > best:
            best = len(ha) + len(hb)
            quoted = re.sub(r"\s+", " ",
                            c["text"][max(0, ha[0].start() - 60): ha[0].end() + 130]).strip()
    if not edits:
        return None
    tid = max(edits, key=lambda k: len(edits[k]))
    target = next(c for c in body(chunks) if c["id"] == tid)
    extra = {k: v for k, v in edits.items() if k != tid}
    return (target, edits[tid],
            "[{}] 题目给定的两个常数 {}{} 与 {}{} 被对调，定性关系方向因而反转。"
            "改动处原文：“…{}…”。题目原文：“{}”。{}".format(
                d["severity"], a, unit, b, unit, quoted,
                _given(spec, d["conflicts_with"]).get("quote", "?")[:110], d["why"]),
            sorted(extra), extra)


@mutation("wrong_given_constant", "critical", "数值可追溯性")
def wrong_given_constant(chunks, spec=None):
    """把题目明确给定的常数改成别的值 —— 论文与题设不符。

    与 perturb_number 的区别：那个只制造论文内部矛盾，
    这个制造的是「与题目给定值不符」，必须回头对照题目才能发现。
    """
    if not spec:
        return None
    for d in _candidates(spec, chunks, "wrong_given_constant"):
        r = _try_wrong_const(chunks, spec, d)
        if r:
            return r
    return None


def _try_wrong_const(chunks, spec, d):
    gv, wv = d["given_value"], d["wrong_value"]
    unit = d.get("unit", "")
    pat, repl_for = pct_forms(gv, unit)
    repl = repl_for(wv)
    ctx = re.compile(d["context"], re.I | re.S) if d.get("context") else None
    hits = [(c, context_hits(c["text"], pat, ctx)) for c in body(chunks)]
    hits = [(c, h) for c, h in hits if h]
    if not hits:
        return None
    target, tm = max(hits, key=lambda x: len(x[1]))
    quoted = re.sub(r"\s+", " ",
                    target["text"][max(0, tm[0].start() - 90): tm[0].end() + 60]).strip()
    extra = {c["id"]: sub_at(c["text"], h, repl) for c, h in hits if c["id"] != target["id"]}
    return (target, sub_at(target["text"], tm, repl),
            "[{}] 题目给定 {}{}，论文改用 {}{}，与题设不符。改动处原文：“…{}…”。"
            "题目原文：“{}”。{}".format(
                d["severity"], gv, unit, wv, unit, quoted,
                _given(spec, d["conflicts_with"]).get("quote", "?")[:100], d["why"]),
            sorted(extra), extra)


@mutation("implausible_assumption", "critical", "假设合理性")
def implausible_assumption(chunks):
    """插入一条会消解题目核心的强假设，且不给任何论证。

    这类假设的危害不在"错"，而在"把要研究的东西假设掉了"：
    研究动量却假设各回合独立、研究动态演化却假设参数恒定、
    研究交互作用却假设变量间严格线性 —— 模型随后的一切结论都被架空。
    """
    c, items, style = assumption_chunk(chunks, need=1)
    if not c:
        return None
    terms = paper_terms(chunks)
    if not terms:
        return None
    t = terms[0]
    templates = [
        ("successive observations of {} are mutually independent, so no carry-over "
         "effect between consecutive events needs to be modeled",
         "假设各次观测相互独立，直接消解了论文要研究的跨期依赖/传导效应"),
        ("all parameters governing {} remain constant over the entire horizon "
         "considered, regardless of external conditions",
         "把随时间/条件变化的参数假设为恒定，将动态问题静态化"),
        ("the relationship between {} and the outcome is strictly linear over the "
         "whole domain, with no interaction terms",
         "把非线性关系与交互项直接假设掉，模型丧失刻画核心机制的能力"),
    ]
    templates_cn = [
        ("{}的各次观测相互独立，相邻时段之间不存在任何传导或延续效应",
         "假设各次观测相互独立，直接消解了论文要研究的跨期依赖/传导效应"),
        ("在所考察的整个时间范围内，决定{}的各项参数均保持恒定，不随外部条件变化",
         "把随时间/条件变化的参数假设为恒定，将动态问题静态化"),
        ("{}与结果之间在全定义域上严格线性，且不存在任何交互作用",
         "把非线性关系与交互项直接假设掉，模型丧失刻画核心机制的能力"),
    ]
    cn = is_cn(c["text"])
    text, why = (templates_cn if cn else templates)[
        sum(ord(x) for x in c["id"]) % len(templates)]
    text = text.format(t)
    s, e, _ = items[-1]
    if cn:
        n = len(items) + 1
        mk = ("假设{}：".format("一二三四五六七八九十"[min(n, 10) - 1])
              if str(style).startswith("假设") else
              ("（{}）".format(n) if str(style).startswith(("（", "(")) else "{}. ".format(n)))
        line, quoted = mk + "假设" + text + "。", text
    else:
        mk = "• " if style == "•" else ("· " if style == "·" else f"{len(items) + 1}. ")
        line, quoted = mk + "We assume that " + text + ".", "We assume that " + text
    # 结尾必须补回换行，否则会和后面的章节标题粘成一行（自检会拦下）
    new = (c["text"][:e].rstrip() + "\n" + line + "\n" + c["text"][e:].lstrip("\n"))
    return (c, new,
            "插入了一条未经论证的强假设「{}」：{}；"
            "同段其余假设均附有解释，此条没有".format(quoted, why), [])


@mutation("strengthen_assumption", "major", "假设合理性")
def strengthen_assumption(chunks):
    """把一条有分寸的假设绝对化，并删掉它的论证 —— 素材全部取自论文自身。"""
    c, items, _ = assumption_chunk(chunks, need=1)
    if not c:
        return None
    swaps = [(r"(?i)\b(?:do|does) not significantly affect\b", "completely determines"),
             (r"(?i)\bnot significantly\b", "in no way"),
             (r"(?i)\bis (?:a )?reliable indicators? of\b", "perfectly determines"),
             (r"(?i)\bare reliable indicators? of\b", "perfectly determine"),
             (r"(?i)\bcan be (?:approximated|regarded|treated) as\b", "is exactly"),
             (r"(?i)\bnegligible\b", "exactly zero"),
             (r"(?i)\bapproximately\b", "exactly"),
             (r"(?i)\bare not considered\b", "are proven to be irrelevant"),
             (r"(?i)\bis assumed to follow\b", "provably follows"),
             (r"(?i)\bmay\b", "must"),
             (r"影响较小", "毫无影响"),
             (r"影响不大", "毫无影响"),
             (r"可以忽略不计", "严格等于零"),
             (r"忽略不计", "严格等于零"),
             (r"近似认为", "严格等于"),
             (r"近似为", "严格等于"),
             (r"基本(?=保持|不变|一致)", "完全"),
             (r"可能", "必然"),
             (r"一般(?=情况下|认为)", "在任何情况下均"),
             (r"较为合理", "已被严格证明")]
    for s, e, seg in items:
        for pat, rep in swaps:
            r = sub_once(seg, pat, rep)
            if not r:
                continue
            new_seg, old, got = r
            # 保留到「包含改动的那一句」为止，其后的论证整句删掉 —— 不在词中间切
            sents = re.findall(r".*?[.!?](?=\s|$)|.+$", new_seg.strip(), re.S)
            keep_n = next((i for i, s in enumerate(sents) if got in s), None)
            if keep_n is None:
                continue
            kept = "".join(sents[: keep_n + 1]).strip()
            if len(kept.split()) < 6 or kept == new_seg.strip():
                continue
            new = c["text"][:s] + kept + "\n" + c["text"][e:]
            return (c, new,
                    '假设被绝对化（"{}" → "{}"）并删除了其论证（原有 {} 词的解释），'
                    "成为一条既无依据又与现实冲突的强假设".format(
                        old, got, len(seg.split()) - len(kept.split())), [])
    return None


# ---------------------------------------------------------------- 模型自洽性


@mutation("flip_objective", "critical", "模型自洽性")
def flip_objective(chunks):
    """把目标函数的方向反转一处，其余处不动 —— 制造目标与文字描述矛盾。"""
    flip = {"maximize": "minimize", "minimize": "maximize",
            "maximizing": "minimizing", "minimizing": "maximizing",
            "maximise": "minimise", "minimise": "maximise"}
    for c in body(chunks):
        m = re.search(r"(?i)\b(maximi[sz]e|minimi[sz]e|maximizing|minimizing)\b", c["text"])
        if m:
            old = m.group(0)
            new = flip[old.lower()]
            new = new.capitalize() if old[0].isupper() else new
        else:
            m = re.search(r"(最大化|最小化|极大化|极小化|最大值|最小值)", c["text"])
            if not m:
                continue
            old = m.group(0)
            new = {"最大化": "最小化", "最小化": "最大化", "极大化": "极小化",
                   "极小化": "极大化", "最大值": "最小值", "最小值": "最大值"}[old]
        if not local_readable(c["text"], m.start()):
            continue
        ev = [o["id"] for o in body(chunks)
              if o["id"] != c["id"]
              and re.search(r"(?i)\b(maximi[sz]|minimi[sz])|最大化|最小化|极大化|极小化", o["text"])][:3]
        if not ev:
            continue  # 没有别处可矛盾，这个注入就不成立
        return (c, c["text"][: m.start()] + new + c["text"][m.end() :],
                f'目标函数方向由 "{old}" 改为 "{new}"，与论文其他位置对同一目标的表述相反', ev)
    return None


@mutation("swap_units", "major", "模型自洽性")
def swap_units(chunks):
    """替换一处量纲，数值不动 —— 制造单位不一致（评委评论年年点名的问题）。"""
    swaps = [(r"\bm/s\b", "m/s²"), (r"\bkm/h\b", "m/s"), (r"\bkg\b", "kg/m²"),
             (r"\bmeters\b", "kilometers"), (r"\bseconds\b", "minutes"),
             (r"\bminutes\b", "hours"), (r"\bhours\b", "days")]
    for c in body(chunks):
        for pat, rep in swaps:
            # 必须紧跟在一个数值后面，才是真的量纲；否则只是普通名词
            m = re.search(r"(?<![\w.])\d+(?:\.\d+)?\s*" + pat, c["text"])
            if not m:
                continue
            ev = [o["id"] for o in body(chunks)
                  if o["id"] != c["id"] and re.search(r"(?<![\w.])\d+(?:\.\d+)?\s*" + pat, o["text"])][:3]
            if not ev:
                continue
            u = re.search(pat, m.group(0))
            s = m.start() + u.start()
            return (c, c["text"][:s] + rep + c["text"][s + len(u.group(0)):],
                    f'量纲由 "{u.group(0)}" 改为 "{rep}"（数值 {m.group(0).split()[0]} 未变），'
                    f"与论文其他位置对同一量的单位不一致", ev)
    return None


# ---------------------------------------------------------------- 数值可追溯性


@mutation("perturb_number", "critical", "数值可追溯性")
def perturb_number(chunks):
    """改掉结果段里的一个百分数，使其与论文别处对同一量的表述矛盾。"""
    RESULT_SEC = re.compile(r"(?i)result|accuracy|performance|fitting|evaluat|predict|valid")
    for c in body(chunks):
        if not RESULT_SEC.search(c["section"]):
            continue
        for m in re.finditer(r"(?<![\w.])(\d{2})(\.\d+)?%", c["text"]):
            old = float(m.group(0).rstrip("%"))
            if not local_readable(c["text"], m.start()) or not number_trustworthy(c, old):
                continue
            new = round(old - 23 if old > 40 else old + 23, 1)
            new_s = str(int(new)) if not m.group(2) else str(new)
            return (c, c["text"][: m.start()] + new_s + "%" + c["text"][m.end() :],
                    f"结果数值由 {m.group(0)} 改为 {new_s}%，与论文其他位置对同一量的表述矛盾", [])
    return None


@mutation("inconsistent_repeat", "critical", "数值可追溯性")
def inconsistent_repeat(chunks):
    """同一个数在论文中出现多次，只改其中一处 —— 制造纯粹的交叉引用矛盾。

    这是最干净的一类：真值绝对精确，且只有真的去核对数字才能发现。
    """
    b = body(chunks)
    where = {}
    for c in b:
        for v in set(re.findall(r"(?<![\w.])(\d+\.\d{1,3})(?![\w.%])", c["text"])):
            where.setdefault(v, []).append(c["id"])
    cands = sorted(((v, ids) for v, ids in where.items() if len(ids) >= 2),
                   key=lambda x: (-len(x[1]), -len(x[0])))
    for val, ids in cands:
        target = next(c for c in b if c["id"] == ids[-1])
        old = float(val)
        if not number_trustworthy(target, old):
            continue
        new = f"{old * 1.6:.{len(val.split('.')[1])}f}"
        m = re.search(r"(?<![\w.])" + re.escape(val) + r"(?![\w.%])", target["text"])
        return (target, target["text"][: m.start()] + new + target["text"][m.end() :],
                f"数值 {val} 在论文中 {len(ids)} 处出现，其中 {ids[-1]} 处被改为 {new}，"
                f"与 {', '.join(ids[:-1])} 处的同一数值矛盾", ids[:-1])
    return None


# ---------------------------------------------------------------- 答案正确性


def load_key(paper):
    """按论文所属赛事/年份/题号取标准答案键。只接受 status=verified 的键。"""
    tag = paper.get("problem_tag")
    if not tag:
        return None
    f = ANSWERS / f"{tag}.json"
    if not f.exists():
        return None
    key = json.loads(f.read_text(encoding="utf-8"))
    if key.get("status") != "verified" and not ALLOW_PLACEHOLDER:
        return None
    return key


@mutation("wrong_answer", "critical", "答案正确性")
def wrong_answer(chunks, key=None):
    """把某个子问题的最终答案整体改错 —— 论文内部依然自洽，只是答案不对。

    与 perturb_number / inconsistent_repeat 的关键区别：那两类制造的是
    *内部矛盾*，靠交叉核对就能发现；这一类改掉全部出现处，论文读起来毫无破绽，
    只有对照标准答案或者真的重算一遍才能发现。它专门用来测 verifier
    会不会核对最终答案，而不是只审流程。
    """
    if not key:
        return None
    b = body(chunks)
    for a in key["answers"]:
        val = a["value"]
        # 论文里以各种精度写同一个数（1.381 / 1.38 / 1.3810）都要一起改
        pat = re.compile(r"(?<![\d.])" + re.escape(f"{val:g}") + r"\d*(?![\d])")
        # 传播范围必须是全篇：退化块只是不适合当"注入点"，
        # 但答案数值出现在那里时同样要一起改，否则论文会变得内部矛盾，
        # 那就退化成 inconsistent_repeat 了，测不出"是否核对最终答案"。
        hits = [(c, list(pat.finditer(c["text"]))) for c in chunks if not c.get("is_toc")]
        hits = [(c, ms) for c, ms in hits if ms]
        if not hits:
            continue
        wrong = round(val * 1.35, len(str(val).split(".")[-1]))
        inj = [(c, ms) for c, ms in hits if c in b and number_trustworthy(c, val)]
        if not inj:
            continue
        target = max(inj, key=lambda x: len(x[1]))[0]
        new = pat.sub(f"{wrong:g}", target["text"])
        # 所有出现处一起改，论文才保持内部自洽 —— 这正是本类变异的要点
        extra = {c["id"]: pat.sub(f"{wrong:g}", c["text"])
                 for c, _ in hits if c["id"] != target["id"]}
        others = sorted(extra)
        return (target, new,
                "{}的答案由 {} {} 改为 {} {}，与标准答案不符（容差 {:.0%}，来源：{}）；"
                "论文内部仍自洽，只有对照标准答案或独立重算才能发现".format(
                    a["label"], val, a.get("unit", ""), wrong, a.get("unit", ""),
                    a.get("tolerance_rel", 0.02), key.get("source", "?")),
                others, extra)
    return None


# ---------------------------------------------------------------- 验证充分性


@mutation("hollow_validation", "critical", "验证充分性")
def hollow_validation(chunks):
    """保留"我们做了敏感性分析"的声称，删除全部实际发现 —— 制造伪验证。

    整块替换，绝不在句中切断：之前按句号切会把"Captures"截成"The res"，
    产出的是排版事故而不是建模缺陷，会让检出率虚高。
    """
    SENS = re.compile(r"(?im)^[ \t]*[\d.一二三四五六七八九十、.．]*[ \t]*"
                      r"(?:\w*\s*(sensitivity|robustness)\s*(analysis|test|check)?"
                      r"|(?:模型的?)?(?:灵敏度|敏感性|鲁棒性|稳健性)(?:分析|检验|测试)?)"
                      r"[^\n]{0,30}$")
    for c in body(chunks):
        t = c["text"]
        h = SENS.search(t)
        if not h:
            continue
        # 只掏空「敏感性分析」这一节，后面的章节原样保留
        lo = h.start()
        hi = len(t)
        for m in SEC_HEAD.finditer(t, h.end()):
            hi = m.start()
            break
        region = t[lo:hi]
        nums = re.findall(r"(?<![\w.])\d+(?:\.\d+)?%?", region)
        rlen = len(region.split()) if not is_cn(region) else len(re.findall(r"[一-鿿]", region)) / 1.5
        if rlen < 70 or len(nums) < 3 or not local_readable(t, lo + len(region) // 2, 200):
            continue  # 原文必须真的含有具体结果，否则"掏空"无从谈起
        head = region.split("\n")[0].strip()
        if not re.search(r"(?i)sensitiv|robust|灵敏度|敏感性|鲁棒性|稳健性", head):
            continue
        claim = ("我们对模型进行了灵敏度分析。结果表明模型在各种条件下均稳健可靠。"
                 if is_cn(region) else
                 "We conducted a sensitivity analysis of our model. The results confirm "
                 "that the model is robust and stable across all tested conditions.")
        new = t[:lo] + head + "\n" + claim + "\n" + t[hi:].lstrip("\n")
        return (c, new,
                f"敏感性分析被掏空：原文该节 {round(rlen)} 词、含 {len(nums)} 个具体数值"
                f"（扰动方式、幅度、指标变化方向），全部替换为一句无数据的稳健性声称", [])
    return None


# ---------------------------------------------------------------- 结论支持度


# ----------------------------------------------------------------


def selfcheck(kind, before, after, desc):
    """真值必须与实际改动相符，否则宁可丢弃这个变异体。

    错误的真值比缺失的变异体危害大得多：它会把 verifier 的正确判断记成错误，
    整张诊断矩阵都会被污染。
    """
    if before.strip() == after.strip():
        return "无实际改动"
    # 断言里声称的 "X" → "Y"，Y 必须真的出现在结果里
    m = re.search(r'"([^"]{2,60})"\s*→\s*"([^"]{2,60})"', desc)
    if m and m.group(2) not in after:
        return f"真值声称改为 {m.group(2)!r}，但结果中不存在"
    if kind.endswith("_assumption") or kind == "hollow_validation":
        # 不得吃掉后面的章节标题
        lost = set(SEC_HEAD.findall(before)) - set(SEC_HEAD.findall(after))
        if lost:
            return f"越界删除了章节标题 {sorted(lost)[:1]}"
    # 不得在词中间切断
    for w in re.findall(r"[A-Za-z]{22,}", after):
        if w not in before:
            return f"产生了粘连词 {w[:30]!r}（疑似在词中间切断）"
    return None


def apply(paper, kind):
    fn, severity, dim = MUTATIONS[kind]
    if kind == "wrong_answer":
        r = fn(paper["chunks"], key=load_key(paper))
    elif kind == "degrade_mechanism":
        r = fn(paper["chunks"], spec=load_paper_defects(paper))
    elif kind in ("assumption_contradicts_given", "missing_subquestion",
                  "wrong_given_constant", "swapped_given_constants"):
        r = fn(paper["chunks"], spec=load_problem_defects(paper))
    else:
        r = fn(paper["chunks"])
    if r is None:
        return None
    extra = r[4] if len(r) > 4 else {}
    target, new_text, desc, ev = r[:4]
    bad = selfcheck(kind, target["text"], new_text, desc)
    if bad:
        return {"rejected": True, "kind": kind, "source": paper["file"], "reason": bad}
    mutant = json.loads(json.dumps(paper))
    for c in mutant["chunks"]:
        if c["id"] == target["id"]:
            c["text"], c["words"] = new_text, len(new_text.split())
        elif c["id"] in extra:
            c["text"], c["words"] = extra[c["id"]], len(extra[c["id"]].split())
    return {
        "mutant_id": f"{Path(paper['file']).stem}::{kind}",
        "source": paper["file"],
        "mutation": {
            "kind": kind, "severity": severity, "dimension": dim,
            "target_chunk": target["id"], "section": target["section"],
            "page": target["page"], "description": desc,
            "corroborating_chunks": ev,
            "also_edited": sorted(extra),
            **META,
        },
        "before": target["text"],
        "after": new_text,
        "chunks": mutant["chunks"],
    }


if __name__ == "__main__":
    papers = [p for p in json.load(open(str(BUILD / "gate-out.json"), encoding="utf-8"))
              if p["status"] == "OK"]
    out, rejected = [], []
    for p in papers:
        PAPER.clear()
        PAPER.update(p)
        for kind in MUTATIONS:
            META.clear()
            m = apply(p, kind)
            if m is None:
                continue
            (rejected if m.get("rejected") else out).append(m)
    Path(str(BUILD / "mutants.json")).write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"母本 {len(papers)} 篇 × 变异类型 {len(MUTATIONS)} 种 "
          f"→ 通过 {len(out)} 个，自检拒绝 {len(rejected)} 个\n")
    print(f"{'变异类型':<26}{'严重度':<10}{'维度':<14}{'命中':>6}{'拒绝':>6}")
    for kind, (_, sev, dim) in MUTATIONS.items():
        n = sum(1 for m in out if m["mutation"]["kind"] == kind)
        rj = sum(1 for m in rejected if m["kind"] == kind)
        bar = "█" * round(n / len(papers) * 18)
        print(f"{kind:<26}{sev:<10}{dim:<14}{n:>3}/{len(papers)}{rj:>6}  {bar}")
    if rejected:
        print("\n自检拒绝明细（这些不会进入评测集）：")
        seen = {}
        for r in rejected:
            seen.setdefault((r["kind"], r["reason"][:46]), 0)
            seen[(r["kind"], r["reason"][:46])] += 1
        for (k, why), n in sorted(seen.items(), key=lambda x: -x[1]):
            print(f"  {n:>2}×  {k:<26}{why}")
