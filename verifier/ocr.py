"""对扫描件论文做 OCR，产出可被 gate.py 消费的文本层。

用 macOS 自带的 Vision 框架：本地运行、中文识别质量好、无需外部服务。
输出写到 derived/ocr/，与 knowledge-base 分离 —— 原始资料不被改动。

可恢复：已完成的论文会跳过，中断后重跑即可续上。
"""
import json
import re
import sys
import time
from pathlib import Path

import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
from paths import BENCH, ROOT, BUILD, CORPUS, OCR, PAPER_DEFECTS, PROBLEM_DEFECTS, ANSWERS, rel, resolve


SCALE = 4.0
OUT = OCR
# Vision 的置信度低于此值的行标出来，供人工抽查
LOW_CONF = 0.5


def page_text(items):
    """把 Vision 返回的文本框按版面重建成行。

    Vision 给的是散落的文本框，直接 join 会把整页糊成一行，
    章节标题、表格、公式的结构全部丢失，后续切块就无从下手。
    """
    boxes = []
    for text, conf, bbox in items:
        x, y, w, h = bbox
        boxes.append({"t": text, "c": conf, "x": x, "y": y + h / 2, "h": h})
    if not boxes:
        return [], []
    boxes.sort(key=lambda b: -b["y"])
    lines, cur = [], [boxes[0]]
    for b in boxes[1:]:
        # 同一行：垂直中心差小于半个字高
        if abs(b["y"] - cur[-1]["y"]) < max(cur[-1]["h"], b["h"]) * 0.6:
            cur.append(b)
        else:
            lines.append(cur)
            cur = [b]
    lines.append(cur)
    out, confs = [], []
    for ln in lines:
        ln.sort(key=lambda b: b["x"])
        txt = " ".join(b["t"] for b in ln).strip()
        # 逐行置信度要留下来：下游的变异器需要据此判断
        # "这一行的数字能不能信"，否则会拿 OCR 错认的数字当真值
        c = min(b["c"] for b in ln)
        out.append((txt, round(c, 3)))
        confs += [b["c"] for b in ln]
    return out, confs


def ocr_pdf(path, ocrmac, pdfium):
    doc = pdfium.PdfDocument(str(path))
    pages, all_conf, low = [], [], 0
    for i in range(len(doc)):
        img = doc[i].render(scale=SCALE).to_pil()
        items = ocrmac.OCR(img, language_preference=["zh-Hans", "en-US"],
                           recognition_level="accurate").recognize()
        lines, confs = page_text(items)
        pages.append(lines)
        all_conf += confs
        low += sum(1 for c in confs if c < LOW_CONF)
    mean = sum(all_conf) / len(all_conf) if all_conf else 0.0
    return {
        "source": str(path),
        "engine": f"AppleVision/zh-Hans scale={SCALE}",
        "pages": ["\n".join(t for t, _ in pg) for pg in pages],
        "lines": pages,
        "n_pages": len(pages),
        "chars": sum(len(t) for pg in pages for t, _ in pg),
        "mean_confidence": round(mean, 4),
        "low_conf_lines": low,
        "total_lines": len(all_conf),
    }


def target(path):
    rel = Path(path).relative_to(str(CORPUS))
    return OUT / rel.with_suffix(".ocr.json")


def main(paths):
    from ocrmac import ocrmac
    import pypdfium2 as pdfium

    todo = [p for p in paths if not target(p).exists()]
    print(f"待处理 {len(todo)} / {len(paths)} 篇（其余已有结果，跳过）", flush=True)
    t0 = time.time()
    for n, p in enumerate(todo, 1):
        try:
            rec = ocr_pdf(p, ocrmac, pdfium)
        except Exception as e:
            rec = {"source": str(p), "error": f"{type(e).__name__}: {e}"}
        out = target(p)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        el = time.time() - t0
        eta = el / n * (len(todo) - n)
        if "error" in rec:
            print(f"[{n}/{len(todo)}] ERROR {Path(p).name}: {rec['error'][:60]}", flush=True)
        else:
            print(f"[{n}/{len(todo)}] {Path(p).name:<12} {rec['n_pages']:>3}页 "
                  f"{rec['chars']:>6}字 conf={rec['mean_confidence']:.3f} "
                  f"低置信行={rec['low_conf_lines']:>4}  ETA {eta/60:.0f}min", flush=True)
    print(f"完成，用时 {(time.time()-t0)/60:.1f} 分钟", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
