"""路径解析。所有脚本一律走这里，不使用相对 cwd 的路径。

理由：这些脚本会被从不同目录调用（仓库根、benchmark 目录、verifier 目录），
写死相对路径会在换目录时静默读到空文件或直接崩。全部从 __file__ 反推。

    BENCH   benchmark 目录本身（缺陷谱、答案库、构建产物都在这里）
    ROOT    仓库根（原始论文 knowledge-base/ 与 OCR 产物 derived/ 在这里）
    BUILD   构建产物（gate 输出、变异体、复核表）

语料（knowledge-base/、derived/）**不在** benchmark 目录内 —— 那是受版权
保护的原始论文，不随本仓库分发。开源时只发 benchmark 目录，使用者需自备语料。
"""
from pathlib import Path

BENCH = Path(__file__).resolve().parent.parent
ROOT = BENCH.parent
BUILD = BENCH / "build"
CORPUS = ROOT / "knowledge-base"
OCR = ROOT / "derived" / "ocr"

PAPER_DEFECTS = BENCH / "paper_defects"
PROBLEM_DEFECTS = BENCH / "problem_defects"
ANSWERS = BENCH / "answers"

BUILD.mkdir(parents=True, exist_ok=True)


def rel(p):
    """把路径转成相对仓库根的形式，便于在 JSON 里存成可移植的引用。

    注意：传进来的可能已经是相对仓库根的字符串（缺陷谱里存的就是这种）。
    此时不能按当前工作目录去 resolve —— 那会拼出
    "math-model-verifier-benchmark/knowledge-base/..." 这种错路径。
    """
    p = Path(p)
    if not p.is_absolute():
        return str(p) if (ROOT / p).exists() else str(p)
    try:
        return str(p.relative_to(ROOT))
    except ValueError:
        return str(p)


def resolve(p):
    """把 JSON 里存的相对路径还原成绝对路径。"""
    p = Path(p)
    return p if p.is_absolute() else (ROOT / p)
