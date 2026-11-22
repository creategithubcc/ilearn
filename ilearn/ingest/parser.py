"""资料解析：PDF / HTML / DOCX / Markdown / 纯文本。

优先用标准库，重型解析器可选装：
    pip install pymupdf trafilatura python-docx
装了就用，没装就降级（纯文本 / 正则去标签），解析失败要在资料库里说清原因。
"""

from __future__ import annotations

import hashlib
import pathlib
import re
import zipfile


class ParseResult:
    def __init__(self, text: str, full_text_status: str, error: str = "", meta: dict | None = None):
        self.text = text
        self.full_text_status = full_text_status  # full|abstract|unknown|failed
        self.error = error
        self.meta = meta or {}


def sha256_of(path: str | pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def parse_file(path: str | pathlib.Path) -> ParseResult:
    p = pathlib.Path(path)
    if not p.exists():
        return ParseResult("", "failed", f"文件不存在：{p}")

    ext = p.suffix.lower()
    try:
        if ext in (".txt", ".md", ".markdown"):
            return ParseResult(p.read_text(encoding="utf-8", errors="replace"), "full")
        if ext == ".pdf":
            return _parse_pdf(p)
        if ext in (".html", ".htm"):
            return _parse_html(p)
        if ext == ".docx":
            return _parse_docx(p)
        return ParseResult(p.read_text(encoding="utf-8", errors="replace"), "full")
    except Exception as exc:  # noqa: BLE001
        return ParseResult("", "failed", f"{type(exc).__name__}: {exc}")


def _parse_pdf(p: pathlib.Path) -> ParseResult:
    try:
        import fitz  # PyMuPDF
    except ImportError:
        return ParseResult(
            "",
            "failed",
            "未安装 PyMuPDF（pip install pymupdf），无法解析 PDF。"
            "可先把 PDF 转成 txt 再上传。",
        )
    doc = fitz.open(p)
    pages = [page.get_text() for page in doc]
    text = "\n\n".join(pages)
    doc.close()
    return ParseResult(text, "full", meta={"pages": len(pages)})


def _parse_html(p: pathlib.Path) -> ParseResult:
    raw = p.read_text(encoding="utf-8", errors="replace")
    try:
        import trafilatura

        text = trafilatura.extract(raw) or ""
        if text:
            return ParseResult(text, "full")
    except ImportError:
        pass
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return ParseResult(text, "full")


def _parse_docx(p: pathlib.Path) -> ParseResult:
    try:
        import docx  # python-docx
    except ImportError:
        pass
    else:
        d = docx.Document(str(p))
        return ParseResult("\n".join(x.text for x in d.paragraphs), "full")

    # 兜底：docx 就是 zip，直接抽 word/document.xml
    with zipfile.ZipFile(p) as z:
        xml = z.read("word/document.xml").decode("utf-8", errors="replace")
    text = re.sub(r"<[^>]+>", "\n", xml)
    text = re.sub(r"\n{2,}", "\n", text).strip()
    return ParseResult(text, "full")
