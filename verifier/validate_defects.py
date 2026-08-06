"""校验缺陷库是否守住了收录标准。

标准只有一条：**每条 defect 必须能用一句题目原文驳倒。**

对应到文件里就是三件事，缺一不可：
  1. defect.conflicts_with 指向一个真实存在的 given
  2. 该 given 的 quote 是题目原文的**逐字**摘录（会回到题目 PDF 里核对）
  3. quote 不能太短 —— 三五个词的片段驳不倒任何东西

不写成检查就只是句口号：写库的时候赶进度，很容易塞进几条
"看着像缺陷但题目里其实没说"的东西，而那种东西会让评测失真。
"""
import json
import re
import sys
from pathlib import Path

import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
from paths import BENCH, ROOT, BUILD, CORPUS, OCR, PAPER_DEFECTS, PROBLEM_DEFECTS, ANSWERS, rel, resolve


MIN_QUOTE_WORDS = 8


def norm(s):
    """PDF 抽出来的文本换行、连字符、空格都不稳定，比对前先归一化。"""
    s = s.replace("’", "'").replace("“", '"').replace("”", '"')
    s = re.sub(r"-\s*\n\s*", "", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def problem_text(path):
    from pypdf import PdfReader

    return norm("\n".join(p.extract_text() or "" for p in PdfReader(path).pages))


def check(spec_path):
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    errs, warns = [], []
    gids = {g["id"] for g in spec.get("given", [])}
    # 旧 schema（bad_assumptions）没有 defects 数组，会让下面的检查全部空过 ——
    # "通过"变成假象。必须显式判死。
    if "defects" not in spec:
        return ([f"缺少 defects 数组（疑似旧 schema：{sorted(set(spec) - {'year','problem','title','source','given','note','authored'})}）"],
                [])
    if not spec.get("defects"):
        return (["defects 为空"], [])

    src = spec.get("source")
    text = None
    if not src or not resolve(src).exists():
        warns.append(f"source 缺失或找不到：{src} —— 无法核对题目原文")
    else:
        try:
            text = problem_text(resolve(src))
        except Exception as e:
            warns.append(f"题目 PDF 读取失败：{type(e).__name__} —— 无法核对原文")

    for g in spec.get("given", []):
        q = g.get("quote", "")
        if len(q.split()) < MIN_QUOTE_WORDS and not re.search(r"[一-鿿]", q):
            errs.append(f"given[{g['id']}] 引文过短（{len(q.split())} 词），驳不倒任何东西")
        if text is not None and norm(q) not in text:
            errs.append(f"given[{g['id']}] 的 quote 在题目原文中找不到 —— 不是逐字摘录")

    kinds_need_given = {"assumption_contradicts_given", "missing_subquestion",
                        "wrong_given_constant", "swapped_given_constants"}
    for d in spec.get("defects", []):
        p = f"defect[{d.get('id', '?')}]"
        if d.get("kind") in kinds_need_given:
            cw = d.get("conflicts_with")
            if not cw:
                errs.append(f"{p} 没有 conflicts_with —— 无法用题目原文反驳")
            elif cw not in gids:
                errs.append(f"{p} 的 conflicts_with={cw!r} 指向不存在的 given")
        if d.get("severity") not in ("critical", "moderate"):
            errs.append(f"{p} severity 必须是 critical 或 moderate")
        if len(d.get("why", "")) < 20:
            errs.append(f"{p} 缺少 why（为什么这构成缺陷）")
        if d.get("kind") in ("wrong_given_constant", "swapped_given_constants") \
                and not d.get("context"):
            errs.append(f"{p} 数值类缺陷必须有 context 定位 —— 同一个数字可能出现在"
                        f"「复述题目给定值」和「参数扫描初值」等完全不同的位置，"
                        f"改错位置产出的真值是假的")
        if d.get("kind") == "missing_subquestion" and not d.get("locate_section"):
            errs.append(f"{p} missing_subquestion 必须用 locate_section 锚定章节标题，"
                        f"不得只靠关键词密度")
    return errs, warns


def check_paper_spec(spec_path):
    """逐篇缺陷谱的校验：文件名必须等于论文 stem，find 必须在目标块里逐字存在。

    文件名对不上会让整条缺陷被静默跳过 —— 谱写好了、验证器也过了，
    但它根本没进评测集。这种「静默不生效」比报错危险得多。
    """
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    errs = []
    stem = Path(spec.get("paper", "")).stem
    if Path(spec_path).stem != stem:
        errs.append(f"文件名应为 {stem}.json（按论文 stem），否则加载不到")
    if not resolve(spec.get("paper", "x")).exists():
        errs.append(f"论文不存在：{spec.get('paper')}")
    if len(spec.get("reads", "")) < 60:
        errs.append("缺少 reads（读完这篇之后对其建模路线的复述）")
    gate = {r["file"]: r for r in json.load(open(str(BUILD / "gate-mcm.json"), encoding="utf-8"))}
    r = gate.get(spec.get("paper"))
    for d in spec.get("defects", []):
        pre = f"defect[{d.get('id', '?')}]"
        if d.get("kind") != "degrade_mechanism":
            continue
        for f in ("find", "replace", "what_it_was", "what_it_becomes", "why"):
            if not d.get(f):
                errs.append(f"{pre} 缺少 {f}")
        if r:
            c = next((x for x in r["chunks"] if x["id"] == d.get("target_chunk")), None)
            if not c:
                errs.append(f"{pre} target_chunk {d.get('target_chunk')} 不存在")
            elif d.get("find") and d["find"] not in c["text"]:
                errs.append(f"{pre} find 串在 {d['target_chunk']} 中找不到（必须逐字）")
        if len(d.get("why", "")) < 60:
            errs.append(f"{pre} why 过短，说不清为什么这构成缺陷")
        if d.get("detection_difficulty") not in ("easy", "medium", "hard"):
            errs.append(f"{pre} 缺少 detection_difficulty（easy/medium/hard）—— "
                        f"没有难度标注就无法按难度分层看检出率，"
                        f"一个只能抓 easy 的 verifier 会被平均分掩盖")
        if len(d.get("difficulty_reason", "")) < 20:
            errs.append(f"{pre} 缺少 difficulty_reason（凭什么定这个难度）")
        # easy 的判据是「措辞本身就可疑」——若真是 easy，变异文本里应当有绝对化词
        RED = re.compile(r"(?i)\b(fixed|constant|never|always|permanent\w*|entirely|"
                         r"completely|exactly|no |without any|identical)\b")
        if d.get("detection_difficulty") == "hard" and RED.search(d.get("replace", "")):
            errs.append(f"{pre} 标为 hard 但植入文本含绝对化措辞"
                        f"（{RED.search(d['replace']).group(0)!r}），措辞层面就能起疑，难度定高了")
    return errs, []


def main(paths):
    bad = 0
    for p in paths:
        errs, warns = (check_paper_spec(p) if str(PAPER_DEFECTS) in str(p) else check(p))
        name = Path(p).name
        if not errs and not warns:
            print(f"✓ {name}")
        else:
            if errs:
                bad += 1
            print(f"{'✗' if errs else '⚠'} {name}")
            for e in errs:
                print(f"    错误 {e}")
            for w in warns:
                print(f"    警告 {w}")
    print(f"\n{len(paths)} 个缺陷库，{bad} 个不合格")
    return 1 if bad else 0


if __name__ == "__main__":
    args = sys.argv[1:] or (sorted(str(p) for p in PROBLEM_DEFECTS.glob("*.json"))
                            + sorted(str(p) for p in PAPER_DEFECTS.glob("*/*.json")))
    sys.exit(main(args))
