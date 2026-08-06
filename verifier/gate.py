"""抽取质量门禁：PDF -> 带 ID 的 chunk，并显式报告每一篇的可用性。

设计原则：任何被丢弃的输入都必须冒泡到报告里，绝不静默跳过。
"""
import json
import re
import sys
from pathlib import Path

import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
from paths import BENCH, ROOT, BUILD, CORPUS, OCR, PAPER_DEFECTS, PROBLEM_DEFECTS, ANSWERS, rel, resolve


MIN_WORDS_PER_PAGE = 80  # 低于此值判定为文本层缺失/损坏，需 OCR


def content_units(s):
    """内容量。中文没有空格，split() 会把整页算成个位数，必须按字计。"""
    cjk = len(re.findall(r"[一-鿿]", s))
    latin = len(re.findall(r"[A-Za-z][A-Za-z'-]*", s))
    return latin + cjk / 1.5


def _clean(s):
    """PDF 抽取偶尔产出不可编码的代理对，会让后续写盘静默失败。"""
    return s.encode("utf-8", "replace").decode("utf-8")


def ocr_sidecar(path):
    """扫描件的 OCR 结果（由 verifier/ocr.py 生成）。"""
    try:
        rel = Path(path).resolve().relative_to(CORPUS.resolve())
    except ValueError:
        return None
    f = OCR / rel.with_suffix(".ocr.json")
    if not f.exists():
        return None
    d = json.loads(f.read_text(encoding="utf-8"))
    return d if "pages" in d else None


def load_pages(path):
    """返回 (pages, repaired, error)。解析失败时先尝试 pikepdf 重建索引。"""
    from pypdf import PdfReader

    def read(p):
        return [_clean(pg.extract_text() or "") for pg in PdfReader(p).pages]

    try:
        return read(path), False, None
    except Exception as first:
        try:
            import pikepdf
            import tempfile

            fixed = Path(tempfile.mkdtemp()) / Path(path).name
            with pikepdf.open(path) as pdf:
                pdf.save(fixed)
            return read(fixed), True, None
        except Exception as second:
            return None, False, f"{type(first).__name__}: {first} | repair: {second}"


HEADING = re.compile(r"^\s*(\d+(?:\.\d+)*)\s+([A-Z][A-Za-z].{2,60})\s*$")
# 中文标题：「三、模型假设」「5.1 模型建立」「4 符号说明」
HEADING_CN = re.compile(r"^\s*(?:([一二三四五六七八九十]+)[、.．]|(\d+(?:\.\d+)*)[\s、.．])"
                        r"\s*([一-鿿][^\n]{1,28})\s*$")
PAGE_HDR = re.compile(r"^\s*Team\s*#?\s*\d+\s+Page\s+\d+\s+of\s+\d+\s*$")
# 目录页的点引导线，例如 "1.1 Problem Background . . . . . . . 3"
TOC_LINE = re.compile(r"\.\s?\.\s?\.\s?\.")


def chunk(pages, line_conf=None):
    """按页 + 空行切块，追踪当前所属章节。每块给一个稳定 ID。

    注意：不按 bullet 切分，否则假设列表会被拆散，
    "删掉一条假设" 这类结构性变异将无处落脚。
    """
    # OCR 来源时，把「行文本 -> 置信度」建成索引，供每个块聚合
    conf_of = {}
    for pg in (line_conf or []):
        for t, c in pg:
            conf_of[t.strip()] = min(c, conf_of.get(t.strip(), 1.0))
    chunks, section = [], "front-matter"
    for pno, text in enumerate(pages, 1):
        for para in re.split(r"\n\s*\n", text):
            lines = [l for l in para.splitlines() if not PAGE_HDR.match(l)]
            para = "\n".join(lines).strip()
            if content_units(para) < 6:
                continue
            # 目录/图表清单不是正文，排除掉，否则会被误当作注入目标
            toc = sum(1 for l in lines if TOC_LINE.search(l))
            is_toc = toc >= max(2, len(lines) // 3)
            m = HEADING.match(lines[0]) if lines else None
            mc = HEADING_CN.match(lines[0]) if lines else None
            if m and not is_toc:
                section = f"{m.group(1)} {m.group(2).strip()}"
            elif mc and not is_toc:
                section = f"{mc.group(1) or mc.group(2)} {mc.group(3).strip()}"
            # 局部丢空格是 PDF 抽取的常见退化（"weidentifiedinstances"），
            # 整篇的平均词长看不出来，必须按块判定，否则会被选成注入点
            toks = para.split()
            lat = [w for w in toks if re.search(r"[A-Za-z]", w)]
            degraded = (len(lat) >= 8
                        and sum(1 for w in lat if len(w) > 18) / len(lat) > 0.03)
            rec = {}
            if conf_of:
                cs = [conf_of[l.strip()] for l in lines if l.strip() in conf_of]
                if cs:
                    # 用 P25 而不是均值：一块里只要有若干行不可信，
                    # 就不该因为其余行很干净而被判为可注入
                    cs.sort()
                    rec = {"conf": round(cs[len(cs) // 4], 3),
                           "conf_min": round(cs[0], 3)}
            chunks.append(
                {
                    **rec,
                    "id": f"c{len(chunks):04d}",
                    "page": pno,
                    "section": section,
                    "text": para,
                    "words": round(content_units(para)),
                    "is_toc": is_toc,
                    "degraded": degraded,
                }
            )
    return chunks


def run(path):
    pages, repaired, err = load_pages(path)
    rec = {"file": str(path), "repaired": repaired, "source": "pdf_text"}
    if pages is None:
        return {**rec, "status": "UNUSABLE", "reason": err, "chunks": []}
    words = round(sum(content_units(p) for p in pages))
    wpp = words / max(len(pages), 1)
    if wpp < MIN_WORDS_PER_PAGE:
        # 文本层不可用时改用 OCR 旁挂结果（若已生成）
        oc = ocr_sidecar(path)
        if oc:
            pages = oc["pages"]
            words = round(sum(content_units(p) for p in pages))
            wpp = words / max(len(pages), 1)
            line_conf = oc.get("lines")
            rec |= {"source": "ocr", "ocr_engine": oc.get("engine"),
                    "ocr_confidence": oc.get("mean_confidence"),
                    "ocr_low_conf_ratio": round(
                        oc.get("low_conf_lines", 0) / max(oc.get("total_lines", 1), 1), 3)}
        if wpp < MIN_WORDS_PER_PAGE:
            return {
                **rec,
                "status": "NEEDS_OCR",
                "reason": f"{wpp:.0f} words/page < {MIN_WORDS_PER_PAGE} (文本层缺失或字体编码异常)",
                "pages": len(pages), "words": words, "chunks": [],
            }
    cs = chunk(pages, locals().get("line_conf"))
    return {
        **rec,
        "status": "OK",
        "pages": len(pages),
        "words": words,
        "words_per_page": round(wpp, 1),
        "chunks": cs,
    }


if __name__ == "__main__":
    out = [run(p) for p in sys.argv[1:]]
    tally = {}
    for r in out:
        tally[r["status"]] = tally.get(r["status"], 0) + 1
    for r in out:
        flag = " [已修复索引]" if r.get("repaired") else ""
        if r.get("source") == "ocr":
            flag += f" [OCR conf={r.get('ocr_confidence')}]"
        line = f"{r['status']:<10} {Path(r['file']).name:<28}{flag}"
        if r["status"] == "OK":
            line += f" {r['pages']:>3}页 {r['words']:>6}词 {len(r['chunks']):>4}块"
        else:
            line += f"  → {r['reason'][:80]}"
        print(line)
    print(f"\n合计: {tally}  (被排除的输入已全部列出，无静默丢弃)")
    BUILD.mkdir(exist_ok=True)
    Path(str(BUILD / "gate-out.json")).write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8"
    )
