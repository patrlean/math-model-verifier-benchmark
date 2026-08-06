"""OCR 数字可信性校验：同一页用不同渲染倍率各识别一次，取共识。

为什么不用 Vision 自己的置信度：它对中文只输出 0.3/0.5/1.0 三档，
阈值 0.4 和 0.5 筛出的块数完全相同 —— 量化太粗，做不了细粒度闸门。

双倍率共识是独立证据：两次渲染的像素网格不同，OCR 的错误模式也不同。
两次都认成同一个数字，它是对的概率就高得多。数字类变异（wrong_answer /
inconsistent_repeat / perturb_number）注入前必须过这一关，否则会拿
OCR 认错的数字当真值 —— 那是比漏检严重得多的污染。
"""
import re
from functools import lru_cache

import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
from paths import BENCH, ROOT, BUILD, CORPUS, OCR, PAPER_DEFECTS, PROBLEM_DEFECTS, ANSWERS, rel, resolve


SCALES = (3.0, 5.0)
NUM = re.compile(r"(?<![\w.])\d+(?:\.\d+)?(?![\w.])")


@lru_cache(maxsize=256)
def _page_numbers(pdf_path, page_no, scale):
    import pypdfium2 as pdfium
    from ocrmac import ocrmac

    doc = pdfium.PdfDocument(pdf_path)
    img = doc[page_no - 1].render(scale=scale).to_pil()
    items = ocrmac.OCR(img, language_preference=["zh-Hans", "en-US"],
                       recognition_level="accurate").recognize()
    return tuple(sorted(NUM.findall(" ".join(t for t, _, _ in items))))


def stable_numbers(pdf_path, page_no):
    """返回两种倍率下都识别出的数字集合。"""
    a, b = (set(_page_numbers(pdf_path, page_no, s)) for s in SCALES)
    return a & b, a ^ b


def is_stable(pdf_path, page_no, value):
    """某个数值在该页是否稳定可信。"""
    same, _ = stable_numbers(pdf_path, page_no)
    return f"{value:g}" in same or str(value) in same


if __name__ == "__main__":
    import sys
    import json

    d = json.load(open(str(BUILD / "gate-out.json"), encoding="utf-8"))
    d = [r for r in d if r.get("source") == "ocr"][: int(sys.argv[1]) if len(sys.argv) > 1 else 6]
    print(f"{'论文':<8}{'页':>4}{'两倍率一致':>10}{'仅一次出现':>11}  稳定率")
    tot_s = tot_d = 0
    for r in d:
        pages = sorted({c["page"] for c in r["chunks"] if NUM.search(c["text"])})[:3]
        for pg in pages:
            same, diff = stable_numbers(r["file"], pg)
            tot_s += len(same)
            tot_d += len(diff)
            rate = len(same) / max(len(same) + len(diff), 1)
            print(f"{r['file'].split('/')[-1][:-4]:<8}{pg:>4}{len(same):>10}{len(diff):>11}  {rate:>6.0%}")
    print(f"\n合计 稳定 {tot_s} 个 / 不一致 {tot_d} 个 → 数字稳定率 "
          f"{tot_s / max(tot_s + tot_d, 1):.1%}")
