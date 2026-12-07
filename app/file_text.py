"""把 QQ 发来的文件变成模型读得懂的文字（M3.19）。

分工跟 M3.13 的图一样：**这里只负责抽出文字，不负责理解**。文件本身也存一份到
`brain/inbox/`（模型想自己 `bash` 再看时还在），抽出来的正文另存一个 `.txt`。

为什么 Office 三件套不用 python-docx / openpyxl / python-pptx：
docx/xlsx/pptx 都是 **zip + XML**，抽取正文只要 `zipfile` 与正则，标准库就够。
省掉三个依赖，也省掉「镜像里装的版本跟文档格式版本对不上」这类问题。
（代价写在 `extract()` 的注释里：Excel 只拿公式文本、拿不到算好的值。）

PDF 是唯一省不掉的：它有自己的对象结构，标准库解不了。用 `pypdf`（纯 python，
0.39 MB，走已有的 `PIP_INDEX_URL`）。没有走 `pdftotext`：app 镜像里没有
`APT_MIRROR` 那套开关，加一层 apt 会让构建在慢链路上又回到「等 13 分钟」。
`pypdf` 抽排版复杂的 PDF 不如 poppler，真遇到烂 PDF 再换。
"""

from __future__ import annotations

import io
import re
import zipfile

MAX_FILE = 8 * 1024 * 1024
# 抽出来的正文上限。文件本身可能有几百 KB 纯文字，全塞进 prompt 是烧钱：
# 20 000 字符 ≈ 一万多个汉字，够看清「这份文档在讲什么」。
MAX_TEXT = 20000

TEXT_EXTS = (".txt", ".md", ".csv", ".json", ".log", ".yaml", ".yml", ".sql", ".py")
OFFICE_EXTS = (".docx", ".xlsx", ".pptx")
PDF_EXTS = (".pdf",)
ALLOWED_EXTS = TEXT_EXTS + OFFICE_EXTS + PDF_EXTS

_TAG = re.compile(r"<[^>]+>")


def ext_of(name: str) -> str:
    """文件名里的扩展名（带点、小写）；没有就返回空串。"""
    clean = str(name or "").split("?")[0].rsplit("/", 1)[-1]
    if "." not in clean:
        return ""
    return "." + clean.rsplit(".", 1)[1].lower()


def _clip(text: str) -> str:
    text = text.strip()
    if len(text) <= MAX_TEXT:
        return text
    return text[:MAX_TEXT] + f"\n…（后面还有 {len(text) - MAX_TEXT} 字，先看到这）"


def _unescape(text: str) -> str:
    return (text.replace("&amp;", "&").replace("&lt;", "<")
            .replace("&gt;", ">").replace("&quot;", '"').replace("&apos;", "'"))


def _zip_text(data: bytes, member: str) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        try:
            raw = archive.read(member)
        except KeyError as exc:
            raise ValueError(f"文件里没有 {member}，可能不是真的 {member.split('/')[0]} 文档") from exc
    return _unescape(_TAG.sub("", raw.decode("utf-8", "replace")))


def _docx(data: bytes) -> str:
    """正文：`word/document.xml`。段落结束当换行，其余标签直接剥掉。"""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        try:
            raw = archive.read("word/document.xml")
        except KeyError as exc:
            raise ValueError("docx 里没有 word/document.xml，可能不是 Word 文档") from exc
    xml = raw.decode("utf-8", "replace")
    xml = xml.replace("</w:p>", "\n").replace("<w:br/>", "\n").replace("<w:tab/>", "\t")
    return _unescape(_TAG.sub("", xml))


def _xlsx(data: bytes) -> str:
    """表格：共享字符串表 + 每张表的单元格。值为数字时给的是**公式文本**或缓存值。

    注意：pandas/openpyxl 能给出 Excel 算好的结果，标准库只能读到文件里存的东西。
    公式单元格读到的是 `<f>` 里的公式，不是结果——这点在 `work-as-team-plan-design/docs/handoff.md` 里写明。
    """
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            raw = archive.read("xl/sharedStrings.xml").decode("utf-8", "replace")
            shared = [_unescape(_TAG.sub("", chunk)) for chunk in raw.split("<si>")[1:]]
        sheets = sorted(n for n in names
                        if n.startswith("xl/worksheets/") and n.endswith(".xml"))
        if not sheets:
            raise ValueError("xlsx 里没有工作表，可能不是 Excel 文档")
        out: list[str] = []
        for sheet in sheets:
            raw = archive.read(sheet).decode("utf-8", "replace")
            out.append(f"# {sheet.rsplit('/', 1)[-1]}")
            for row in raw.split("<row")[1:]:
                cells: list[str] = []
                for cell in row.split("<c")[1:]:
                    kind = re.search(r'\bt="([^"]+)"', cell)
                    value = re.search(r"<v>([^<]*)</v>", cell)
                    inline = re.search(r"<t[^>]*>([^<]*)</t>", cell)
                    if inline:
                        cells.append(_unescape(inline.group(1)))
                    elif value and kind and kind.group(1) == "s":
                        index = int(value.group(1))
                        cells.append(shared[index] if 0 <= index < len(shared) else "")
                    elif value:
                        cells.append(_unescape(value.group(1)))
                if any(c.strip() for c in cells):
                    out.append("\t".join(cells))
        return "\n".join(out)


def _pptx(data: bytes) -> str:
    """幻灯片：每页的 `ppt/slides/slideN.xml`，段落当换行。没有版式，只有文字。"""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        slides = [n for n in archive.namelist()
                  if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
        if not slides:
            raise ValueError("pptx 里没有幻灯片，可能不是 PowerPoint 文档")
        slides.sort(key=lambda n: int(re.search(r"(\d+)", n.rsplit("/", 1)[-1]).group(1)))
        out: list[str] = []
        for number, slide in enumerate(slides, start=1):
            xml = archive.read(slide).decode("utf-8", "replace")
            xml = xml.replace("</a:p>", "\n").replace("<a:br/>", "\n")
            out.append(f"# 第 {number} 页")
            out.append(_unescape(_TAG.sub("", xml)))
        return "\n".join(out)


def _pdf(data: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # 依赖不在时给一句人话，别让模型看见 traceback
        raise ValueError("镜像里没有 pypdf，PDF 暂时读不了") from exc
    reader = PdfReader(io.BytesIO(data))
    out: list[str] = []
    for number, page in enumerate(reader.pages[:30], start=1):
        try:
            text = page.extract_text() or ""
        except Exception:  # noqa: BLE001 —— 单页坏掉不该让整份文件哑掉
            text = ""
        if text.strip():
            out.append(f"# 第 {number} 页")
            out.append(text)
    if not out:
        raise ValueError("这份 PDF 抽不出文字（多半是扫描件，得靠 OCR）")
    return "\n".join(out)


def extract(name: str, data: bytes) -> str:
    """按扩展名抽正文。抽不出来抛 `ValueError`（调用方转成一句人话）。"""
    ext = ext_of(name)
    if ext in TEXT_EXTS:
        return _clip(data.decode("utf-8", "replace"))
    if ext == ".docx":
        return _clip(_docx(data))
    if ext == ".xlsx":
        return _clip(_xlsx(data))
    if ext == ".pptx":
        return _clip(_pptx(data))
    if ext in PDF_EXTS:
        return _clip(_pdf(data))
    raise ValueError(f"看不懂 {ext or '没有扩展名'} 这种文件")


__all__ = ["ALLOWED_EXTS", "MAX_FILE", "MAX_TEXT", "TEXT_EXTS", "OFFICE_EXTS", "PDF_EXTS",
           "extract", "ext_of"]
