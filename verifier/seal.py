"""封存与解封：把答案ключ加密成一个可以公开提交的文件。

## 为什么不是「只加密 manifest」

真值不只在 manifest 里。答案实际散布在四处：

  build/handout/manifest.json    注入在哪一块、什么难度
  paper_defects/*.json           find / replace 逐字原文 —— 这就是答案本身
  problem_defects/*.json         defects 数组同理
  build/handout/mutant/*.md      **与公开可查的原论文一 diff 就全出来了**

最后一条最要命：MCM 优秀论文本身在网上公开，变异版一旦公开，
diff 即答案。只加密 manifest 是安全假象。

## 切法

公开：verifier/（工具）、README、problem_defects 里的 given（题目原文摘录，不是答案）
封存：paper_defects 全部、problem_defects 的 defects、manifest
不提交：任何派生产物（build/），拿到密钥后本地重新生成即可

于是仓库里没有任何一份可直接用的答案，也没有任何派生论文可供 diff。
拿到密钥的人 unlock 之后，用自己那份语料重跑 gate + mutate + export
就能得到完全相同的评测集。

## 用法

    python3 verifier/seal.py keygen  > ~/.mmv-benchmark.key   # 只做一次，放仓库外
    export MMV_KEY_FILE=~/.mmv-benchmark.key

    python3 verifier/seal.py lock     # 生成 sealed/answers.enc，可提交
    python3 verifier/seal.py unlock   # 从 sealed/answers.enc 还原出明文

密钥**绝不要**放进仓库。丢了密钥 = 丢了整个评测集的答案。
"""
import base64
import hashlib
import io
import json
import os
import sys
import tarfile
import pathlib as _pl

sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
from paths import BENCH, BUILD, PAPER_DEFECTS, PROBLEM_DEFECTS

SEALED = BENCH / "sealed" / "answers.enc"
# 封存范围：相对 BENCH 的路径
# answers/ 一旦录入真实标准答案，同样是真值，必须一起封存
TARGETS = ["paper_defects", "problem_defects", "answers"]
EXTRA_FILES = [BUILD / "handout" / "manifest.json"]
# clean/ 不公开（与 mutant/ 并排会让 diff 自动出答案），一并封存
EXTRA_DIRS = []


def load_key():
    k = os.environ.get("MMV_KEY")
    if not k:
        f = os.environ.get("MMV_KEY_FILE")
        if not f:
            sys.exit("缺少密钥：请设置 MMV_KEY 或 MMV_KEY_FILE（密钥文件放在仓库之外）")
        k = _pl.Path(f).expanduser().read_text(encoding="utf-8").strip()
    from cryptography.fernet import Fernet

    return Fernet(k.encode())


def keygen():
    from cryptography.fernet import Fernet

    print(Fernet.generate_key().decode())


def _add(tar, path, arcname):
    data = path.read_bytes()
    info = tarfile.TarInfo(arcname)
    info.size = len(data)
    tar.addfile(info, io.BytesIO(data))


def lock():
    f = load_key()
    buf = io.BytesIO()
    manifest = []
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for t in TARGETS:
            root = BENCH / t
            for p in sorted(root.rglob("*.json")):
                arc = str(p.relative_to(BENCH))
                _add(tar, p, arc)
                manifest.append(arc)
        for p in EXTRA_FILES:
            if p.exists():
                arc = str(p.relative_to(BENCH))
                _add(tar, p, arc)
                manifest.append(arc)
        for d in EXTRA_DIRS:
            for p in sorted(d.glob("*.md")) if d.exists() else []:
                arc = str(p.relative_to(BENCH))
                _add(tar, p, arc)
                manifest.append(arc)
    raw = buf.getvalue()
    SEALED.parent.mkdir(parents=True, exist_ok=True)
    SEALED.write_bytes(f.encrypt(raw))
    # 指纹让人能确认「我手里的密文和你说的那份是同一份」，且不泄露内容
    digest = hashlib.sha256(raw).hexdigest()
    (SEALED.parent / "MANIFEST.txt").write_text(
        "封存内容清单（仅文件名，不含内容）\n\n"
        + "\n".join(f"  {m}" for m in manifest)
        + f"\n\n共 {len(manifest)} 个文件\n"
        f"明文 sha256: {digest}\n"
        f"密文大小: {SEALED.stat().st_size:,} 字节\n",
        encoding="utf-8")
    print(f"已封存 {len(manifest)} 个文件 → {SEALED}")
    print(f"明文 sha256 {digest[:16]}…（记在 sealed/MANIFEST.txt）")
    print(f"密文 {SEALED.stat().st_size:,} 字节，可以提交")


def unlock(dest=None):
    f = load_key()
    if not SEALED.exists():
        sys.exit(f"找不到 {SEALED}")
    raw = f.decrypt(SEALED.read_bytes())
    out = _pl.Path(dest) if dest else BENCH
    n = 0
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
        for m in tar.getmembers():
            target = out / m.name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(tar.extractfile(m).read())
            n += 1
    print(f"已解封 {n} 个文件 → {out}")
    print(f"明文 sha256 {hashlib.sha256(raw).hexdigest()[:16]}…（应与 MANIFEST.txt 一致）")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "keygen":
        keygen()
    elif cmd == "lock":
        lock()
    elif cmd == "unlock":
        unlock(sys.argv[2] if len(sys.argv) > 2 else None)
    else:
        print(__doc__)
