"""通用文档解析函数集合。"""

import csv
import io
import re
import tempfile
import zipfile
from datetime import date, datetime, time
from pathlib import Path


def scan_files_by_extension(
    root_dir: str | Path,
    extension: str,
) -> list[Path]:
    """递归扫描根目录下指定扩展名的所有文件，返回完整路径列表（按路径排序）。

    参数:
        root_dir: 要扫描的根文件夹路径（会递归检查所有子目录）
        extension: 文件扩展名，如 ".pdf" 或 "pdf"（不区分大小写）

    返回:
        list[Path]: 匹配到的文件完整路径列表，按路径排序

    异常:
        FileNotFoundError: 根目录不存在
        NotADirectoryError: 根路径不是文件夹
        ValueError: 扩展名为空
    """
    root = Path(root_dir).expanduser().resolve()

    if not root.exists():
        raise FileNotFoundError(f"文件夹不存在: {root}")

    if not root.is_dir():
        raise NotADirectoryError(f"路径不是文件夹: {root}")

    suffix = (extension or "").strip().lower()
    if not suffix:
        raise ValueError("扩展名不能为空")
    if not suffix.startswith("."):
        suffix = f".{suffix}"

    return sorted(
        path
        for path in root.rglob("*")
        if path.is_file() and path.suffix.lower() == suffix
    )


# ============================ TXT 读取 ============================

def read_txt_text(txt_path: str | Path, encoding: str | None = None) -> str:
    """读取 .txt 文本文件并返回全文文本。

    未指定 encoding 时自动识别：UTF-16（按 BOM）、UTF-8、GB18030。

    参数:
        txt_path: .txt 文件路径
        encoding: 可选，指定文本编码；默认自动识别

    返回:
        str: 文件文本内容（换行符统一为 \\n）

    异常:
        FileNotFoundError: 文件不存在
        ValueError: 不是 .txt 文件或无法按支持的编码解码
    """
    txt_path = Path(txt_path).expanduser().resolve()

    if not txt_path.exists():
        raise FileNotFoundError(f"文件不存在: {txt_path}")

    if not txt_path.is_file():
        raise ValueError(f"不是文件: {txt_path}")

    if txt_path.suffix.lower() != ".txt":
        raise ValueError(f"文件不是 TXT 格式: {txt_path}")

    raw = txt_path.read_bytes()

    if encoding:
        try:
            text = raw.decode(encoding)
        except (LookupError, UnicodeDecodeError) as exc:
            raise ValueError(
                f"无法按编码 {encoding!r} 读取 TXT: {txt_path.name}（{exc}）"
            ) from exc
        return text.replace("\r\n", "\n").replace("\r", "\n")

    # 按 BOM 判断 UTF-16；UTF-8 BOM 由 utf-8-sig 自动去除
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings = ["utf-16"]
    else:
        encodings = ["utf-8-sig", "gb18030"]

    for candidate in encodings:
        try:
            text = raw.decode(candidate)
        except UnicodeDecodeError:
            continue
        return text.replace("\r\n", "\n").replace("\r", "\n")

    raise ValueError(
        f"无法识别 TXT 文件编码（已尝试: {', '.join(encodings)}）: {txt_path.name}"
    )


# ============================ CSV 读取 ============================

def read_csv_text(csv_path: str | Path, encoding: str | None = None) -> str:
    """读取 .csv 文件并转换为 Markdown 表格文本。

    - 未指定 encoding 时自动识别：UTF-16（按 BOM）、UTF-8、GB18030；
    - 自动识别分隔符（逗号 / 分号 / 制表符 / 竖线），失败时按逗号处理；
    - 第一行作为表头，空行跳过，单元格中的空白会压缩并转义竖线。

    参数:
        csv_path: .csv 文件路径
        encoding: 可选，指定文本编码；默认自动识别

    返回:
        str: Markdown 表格文本

    异常:
        FileNotFoundError: 文件不存在
        ValueError: 不是 .csv 文件或无法按支持的编码解码
    """
    csv_path = Path(csv_path).expanduser().resolve()

    if not csv_path.exists():
        raise FileNotFoundError(f"文件不存在: {csv_path}")

    if not csv_path.is_file():
        raise ValueError(f"不是文件: {csv_path}")

    if csv_path.suffix.lower() != ".csv":
        raise ValueError(f"文件不是 CSV 格式: {csv_path}")

    raw = csv_path.read_bytes()

    if not raw.strip():
        return ""

    text: str | None = None

    if encoding:
        try:
            text = raw.decode(encoding)
        except (LookupError, UnicodeDecodeError) as exc:
            raise ValueError(
                f"无法按编码 {encoding!r} 读取 CSV: {csv_path.name}（{exc}）"
            ) from exc
    else:
        # 按 BOM 判断 UTF-16；UTF-8 BOM 由 utf-8-sig 自动去除
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            candidates = ["utf-16"]
        else:
            candidates = ["utf-8-sig", "gb18030"]

        for candidate in candidates:
            try:
                text = raw.decode(candidate)
                break
            except UnicodeDecodeError:
                continue

        if text is None:
            raise ValueError(
                "无法识别 CSV 文件编码"
                f"（已尝试: {', '.join(candidates)}）: {csv_path.name}"
            )

    try:
        dialect = csv.Sniffer().sniff(
            text[:8192],
            delimiters=",;\t|",
        )
    except csv.Error:
        dialect = None

    stream = io.StringIO(text, newline="")
    reader = (
        csv.reader(stream, dialect)
        if dialect is not None
        else csv.reader(stream)
    )

    rows: list[list[str]] = []

    for row in reader:
        cells = [_clean_cell(cell) for cell in row]

        if any(cells):
            rows.append(cells)

    return _rows_to_markdown(rows)


# ============================ DOCX 读取 ============================

def _heading_level(style_name: str) -> int:
    """从段落样式名解析标题级别（如 Heading 1 / 标题 1），非标题返回 0。"""
    name = (style_name or "").strip()

    match = re.match(r"^(?:Heading|标题)\s*(\d+)$", name, re.IGNORECASE)
    if match:
        return int(match.group(1))

    if name.lower() in ("title", "标题"):
        return 1

    return 0


def _clean_cell(text: str) -> str:
    """清理单元格文本：压缩空白并转义 Markdown 表格中的竖线。"""
    return " ".join((text or "").split()).replace("|", r"\|")


def _rows_to_markdown(rows: list[list[str]]) -> str:
    """将二维字符串表格转换为 Markdown 表格文本（第一行作为表头）。"""
    rows = [row for row in rows if any(cell.strip() for cell in row)]

    if not rows:
        return ""

    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]

    lines = ["| " + " | ".join(rows[0]) + " |"]
    lines.append("| " + " | ".join(["---"] * width) + " |")
    for row in rows[1:]:
        lines.append("| " + " | ".join(row) + " |")

    return "\n".join(lines)


def _table_to_markdown(table) -> str:
    """将 python-docx 的 Table 转换为 Markdown 表格文本。"""
    rows: list[list[str]] = []

    for row in table.rows:
        cells: list[str] = []
        prev_tc = None

        for cell in row.cells:
            # 横向合并的单元格会重复返回同一个单元格，只保留第一列
            if cell._tc is prev_tc:
                cells.append("")
                continue

            prev_tc = cell._tc
            cells.append(_clean_cell(cell.text))

        if any(cells):
            rows.append(cells)

    return _rows_to_markdown(rows)


def read_docx_text(docx_path: str | Path) -> str:
    """读取 .docx 文档并转换为文本（段落与表格按文档顺序）。

    - 标题段落转为 Markdown 标题（# / ## ...）；
    - 表格转为 Markdown 表格；
    - 仅处理正文，页眉/页脚/脚注/文本框不包含在内。

    参数:
        docx_path: .docx 文件路径

    返回:
        str: 转换后的文本

    异常:
        FileNotFoundError: 文件不存在
        ValueError: 不是 .docx 文件或文件无法打开
        RuntimeError: 未安装 python-docx
    """
    try:
        from docx import Document
        from docx.opc.exceptions import PackageNotFoundError
        from docx.table import Table
    except ImportError as exc:
        raise RuntimeError(
            "未安装 python-docx，请先执行: pip install python-docx"
        ) from exc

    docx_path = Path(docx_path).expanduser().resolve()

    if not docx_path.exists():
        raise FileNotFoundError(f"文件不存在: {docx_path}")

    if not docx_path.is_file():
        raise ValueError(f"不是文件: {docx_path}")

    if docx_path.suffix.lower() != ".docx":
        raise ValueError(f"文件不是 DOCX 格式: {docx_path}")

    try:
        document = Document(str(docx_path))
    except PackageNotFoundError as exc:
        raise ValueError(
            f"无法打开 DOCX（可能已损坏或实际为 .doc 老格式）: {docx_path.name}"
        ) from exc

    blocks: list[str] = []

    for item in document.iter_inner_content():
        if isinstance(item, Table):
            table_text = _table_to_markdown(item)
            if table_text:
                blocks.append(table_text)
            continue

        # 其余为 Paragraph
        text = item.text.strip()
        if not text:
            continue

        level = _heading_level(item.style.name if item.style else "")
        if level:
            blocks.append(f"{'#' * min(level, 6)} {text}")
        else:
            blocks.append(text)

    return "\n\n".join(blocks)


# ============================ PPTX 读取 ============================

def _pptx_table_to_markdown(table) -> str:
    """将 python-pptx 的 Table 转换为 Markdown 表格文本。"""
    rows = [
        [_clean_cell(cell.text) for cell in row.cells]
        for row in table.rows
    ]
    return _rows_to_markdown(rows)


def read_pptx_text(pptx_path: str | Path) -> str:
    """读取 .pptx 演示文稿并转换为文本（按幻灯片顺序）。

    - 每张幻灯片以 "## 幻灯片 N" 标记开头，幻灯片标题转为三级标题；
    - 文本框按形状顺序提取，表格转为 Markdown 表格；
    - 组合形状会递归展开；不含演讲者备注、图表数据、图片文字。

    参数:
        pptx_path: .pptx 文件路径

    返回:
        str: 转换后的文本

    异常:
        FileNotFoundError: 文件不存在
        ValueError: 不是 .pptx 文件或文件无法打开
        RuntimeError: 未安装 python-pptx
    """
    try:
        from pptx import Presentation
        from pptx.exc import PackageNotFoundError
    except ImportError as exc:
        raise RuntimeError(
            "未安装 python-pptx，请先执行: pip install python-pptx"
        ) from exc

    pptx_path = Path(pptx_path).expanduser().resolve()

    if not pptx_path.exists():
        raise FileNotFoundError(f"文件不存在: {pptx_path}")

    if not pptx_path.is_file():
        raise ValueError(f"不是文件: {pptx_path}")

    if pptx_path.suffix.lower() != ".pptx":
        raise ValueError(f"文件不是 PPTX 格式: {pptx_path}")

    try:
        presentation = Presentation(str(pptx_path))
    except PackageNotFoundError as exc:
        raise ValueError(
            f"无法打开 PPTX（可能已损坏或实际为 .ppt 老格式）: {pptx_path.name}"
        ) from exc

    def collect_shapes(shapes, blocks: list[str], title_id: int | None) -> None:
        for shape in shapes:
            # 组合形状递归展开
            if hasattr(shape, "shapes"):
                collect_shapes(shape.shapes, blocks, None)
                continue

            if getattr(shape, "has_table", False) and shape.has_table:
                table_text = _pptx_table_to_markdown(shape.table)
                if table_text:
                    blocks.append(table_text)
                continue

            if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
                text = shape.text_frame.text.strip()
                if not text:
                    continue

                if title_id is not None and shape.shape_id == title_id:
                    blocks.append(f"### {text}")
                else:
                    blocks.append(text)

    slide_blocks: list[str] = []

    for slide_no, slide in enumerate(presentation.slides, start=1):
        blocks: list[str] = []
        title_shape = slide.shapes.title
        title_id = title_shape.shape_id if title_shape is not None else None

        collect_shapes(slide.shapes, blocks, title_id)

        if not blocks:
            continue

        slide_blocks.append(
            f"## 幻灯片 {slide_no}\n\n" + "\n\n".join(blocks)
        )

    return "\n\n".join(slide_blocks)


# ============================ Excel 公共处理 ============================

def _datetime_to_text(value: date | datetime | time) -> str:
    """将日期/时间值转换为文本。"""
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    return value.isoformat()


def _excel_value_to_text(value) -> str:
    """将 Excel 单元格值转换为文本。"""
    if value is None:
        return ""

    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"

    if isinstance(value, (datetime, date, time)):
        return _datetime_to_text(value)

    if isinstance(value, float) and value.is_integer():
        return str(int(value))

    return _clean_cell(str(value))


# ============================ XLSX 读取 ============================

def read_xlsx_text(xlsx_path: str | Path) -> str:
    """读取 .xlsx 工作簿并转换为文本（按工作表顺序）。

    - 每个工作表以 "## 工作表名" 作为标题，内容逐行转为 Markdown 表格；
    - 公式单元格取缓存的计算结果（data_only=True），无缓存结果时为空；
    - 合并单元格仅左上角保留值；空工作表跳过。

    参数:
        xlsx_path: .xlsx 文件路径

    返回:
        str: 转换后的文本

    异常:
        FileNotFoundError: 文件不存在
        ValueError: 不是 .xlsx 文件或文件无法打开
        RuntimeError: 未安装 openpyxl
    """
    try:
        from openpyxl import load_workbook
        from openpyxl.utils.exceptions import InvalidFileException
    except ImportError as exc:
        raise RuntimeError(
            "未安装 openpyxl，请先执行: pip install openpyxl"
        ) from exc

    xlsx_path = Path(xlsx_path).expanduser().resolve()

    if not xlsx_path.exists():
        raise FileNotFoundError(f"文件不存在: {xlsx_path}")

    if not xlsx_path.is_file():
        raise ValueError(f"不是文件: {xlsx_path}")

    if xlsx_path.suffix.lower() != ".xlsx":
        raise ValueError(f"文件不是 XLSX 格式: {xlsx_path}")

    try:
        workbook = load_workbook(
            str(xlsx_path),
            data_only=True,
            read_only=True,
        )
    except (InvalidFileException, zipfile.BadZipFile) as exc:
        raise ValueError(
            f"无法打开 XLSX（可能已损坏或实际为 .xls 老格式）: {xlsx_path.name}"
        ) from exc

    sheet_blocks: list[str] = []

    try:
        for sheet in workbook.worksheets:
            rows: list[list[str]] = []

            for row_values in sheet.iter_rows(values_only=True):
                cells = [_excel_value_to_text(value) for value in row_values]

                # 去掉行尾空单元格，保留行首位置
                while cells and not cells[-1]:
                    cells.pop()

                if any(cells):
                    rows.append(cells)

            table_text = _rows_to_markdown(rows)
            if table_text:
                sheet_blocks.append(f"## {sheet.title}\n\n{table_text}")
    finally:
        workbook.close()

    return "\n\n".join(sheet_blocks)


# ============================ XLS 读取 ============================

def read_xls_text(xls_path: str | Path) -> str:
    """读取 .xls（Excel 97-2003 二进制格式）并转换为文本（按工作表顺序）。

    规则与 read_xlsx_text 一致；xls 中的日期按工作簿日期系统转换后输出。

    参数:
        xls_path: .xls 文件路径

    返回:
        str: 转换后的文本

    异常:
        FileNotFoundError: 文件不存在
        ValueError: 不是 .xls 文件或文件无法打开
        RuntimeError: 未安装 xlrd
    """
    try:
        import xlrd
        from xlrd.biffh import XLRDError, error_text_from_code
    except ImportError as exc:
        raise RuntimeError(
            "未安装 xlrd，请先执行: pip install xlrd"
        ) from exc

    xls_path = Path(xls_path).expanduser().resolve()

    if not xls_path.exists():
        raise FileNotFoundError(f"文件不存在: {xls_path}")

    if not xls_path.is_file():
        raise ValueError(f"不是文件: {xls_path}")

    if xls_path.suffix.lower() != ".xls":
        raise ValueError(f"文件不是 XLS 格式: {xls_path}")

    # 有些 .xls 实际是改名的 .xlsx
    if zipfile.is_zipfile(xls_path):
        return read_xlsx_text(xls_path)

    try:
        workbook = xlrd.open_workbook(str(xls_path))
    except XLRDError as exc:
        raise ValueError(
            f"无法打开 XLS（可能已损坏或已加密）: {xls_path.name}（{exc}）"
        ) from exc

    sheet_blocks: list[str] = []

    try:
        for sheet in workbook.sheets():
            rows: list[list[str]] = []

            for row_index in range(sheet.nrows):
                cells: list[str] = []

                for col_index in range(sheet.ncols):
                    cell = sheet.cell(row_index, col_index)

                    if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                        cells.append("")
                    elif cell.ctype == xlrd.XL_CELL_DATE:
                        value = xlrd.xldate_as_datetime(
                            cell.value, workbook.datemode
                        )
                        cells.append(_datetime_to_text(value))
                    elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                        cells.append("TRUE" if cell.value else "FALSE")
                    elif cell.ctype == xlrd.XL_CELL_ERROR:
                        cells.append(
                            error_text_from_code.get(
                                cell.value, str(cell.value)
                            )
                        )
                    else:
                        cells.append(_excel_value_to_text(cell.value))

                # 去掉行尾空单元格，保留行首位置
                while cells and not cells[-1]:
                    cells.pop()

                if any(cells):
                    rows.append(cells)

            table_text = _rows_to_markdown(rows)
            if table_text:
                sheet_blocks.append(f"## {sheet.name}\n\n{table_text}")
    finally:
        workbook.release_resources()

    return "\n\n".join(sheet_blocks)


# ============================ DOC 读取（老格式） ============================

def read_doc_text(doc_path: str | Path) -> str:
    """读取 .doc（Word 97-2003 二进制格式）并转换为文本。

    通过本机 Microsoft Word COM 将 .doc 转为临时 .docx，
    再复用 read_docx_text 解析；需要本机安装 Word 和 pywin32。

    参数:
        doc_path: .doc 文件路径

    返回:
        str: 转换后的文本

    异常:
        FileNotFoundError: 文件不存在
        ValueError: 不是 .doc 文件
        RuntimeError: 缺少依赖或 Word 转换失败
    """
    doc_path = Path(doc_path).expanduser().resolve()

    if not doc_path.exists():
        raise FileNotFoundError(f"文件不存在: {doc_path}")

    if not doc_path.is_file():
        raise ValueError(f"不是文件: {doc_path}")

    if doc_path.suffix.lower() != ".doc":
        raise ValueError(f"文件不是 DOC 格式: {doc_path}")

    # 有些 .doc 实际是改名的 .docx
    if zipfile.is_zipfile(doc_path):
        return read_docx_text(doc_path)

    try:
        import pythoncom
        import win32com.client
    except ImportError as exc:
        raise RuntimeError(
            "未安装 pywin32，无法转换 .doc，请先执行: pip install pywin32"
        ) from exc

    with tempfile.TemporaryDirectory(prefix="doc_parse_") as tmp_dir:
        out_path = Path(tmp_dir) / f"{doc_path.stem}.docx"

        pythoncom.CoInitialize()
        word = None
        document = None
        try:
            word = win32com.client.DispatchEx("Word.Application")
            word.Visible = False
            word.DisplayAlerts = 0  # wdAlertsNone
            word.AutomationSecurity = 3  # msoAutomationSecurityForceDisable，禁用宏

            # 参数依次为 FileName, ConfirmConversions, ReadOnly, AddToRecentFiles
            document = word.Documents.Open(str(doc_path), False, True, False)
            # 12 = wdFormatXMLDocument（.docx）
            document.SaveAs2(str(out_path), 12)
        except Exception as exc:
            raise RuntimeError(f"Word 转换 .doc 失败: {exc}") from exc
        finally:
            if document is not None:
                try:
                    document.Close(False)  # SaveChanges=False
                except Exception:
                    pass
            if word is not None:
                try:
                    word.Quit(False)  # SaveChanges=False
                except Exception:
                    pass
            pythoncom.CoUninitialize()

        if not out_path.exists():
            raise RuntimeError(f"Word 未生成转换文件: {doc_path.name}")

        return read_docx_text(out_path)


# ============================ PPT 读取（老格式） ============================

def read_ppt_text(ppt_path: str | Path) -> str:
    """读取 .ppt（PowerPoint 97-2003 二进制格式）并转换为文本。

    通过本机 Microsoft PowerPoint COM 将 .ppt 转为临时 .pptx，
    再复用 read_pptx_text 解析；需要本机安装 PowerPoint 和 pywin32。

    参数:
        ppt_path: .ppt 文件路径

    返回:
        str: 转换后的文本

    异常:
        FileNotFoundError: 文件不存在
        ValueError: 不是 .ppt 文件
        RuntimeError: 缺少依赖或 PowerPoint 转换失败
    """
    ppt_path = Path(ppt_path).expanduser().resolve()

    if not ppt_path.exists():
        raise FileNotFoundError(f"文件不存在: {ppt_path}")

    if not ppt_path.is_file():
        raise ValueError(f"不是文件: {ppt_path}")

    if ppt_path.suffix.lower() != ".ppt":
        raise ValueError(f"文件不是 PPT 格式: {ppt_path}")

    # 有些 .ppt 实际是改名的 .pptx
    if zipfile.is_zipfile(ppt_path):
        return read_pptx_text(ppt_path)

    try:
        import pythoncom
        import win32com.client
    except ImportError as exc:
        raise RuntimeError(
            "未安装 pywin32，无法转换 .ppt，请先执行: pip install pywin32"
        ) from exc

    with tempfile.TemporaryDirectory(prefix="ppt_parse_") as tmp_dir:
        out_path = Path(tmp_dir) / f"{ppt_path.stem}.pptx"

        pythoncom.CoInitialize()
        powerpoint = None
        presentation = None
        try:
            powerpoint = win32com.client.DispatchEx("PowerPoint.Application")
            # 参数依次为 FileName, ReadOnly, Untitled, WithWindow
            presentation = powerpoint.Presentations.Open(
                str(ppt_path), True, False, False
            )
            # 24 = ppSaveAsOpenXMLPresentation（.pptx）
            presentation.SaveAs(str(out_path), 24)
        except Exception as exc:
            raise RuntimeError(f"PowerPoint 转换 .ppt 失败: {exc}") from exc
        finally:
            if presentation is not None:
                try:
                    presentation.Close()
                except Exception:
                    pass
            if powerpoint is not None:
                try:
                    powerpoint.Quit()
                except Exception:
                    pass
            pythoncom.CoUninitialize()

        if not out_path.exists():
            raise RuntimeError(f"PowerPoint 未生成转换文件: {ppt_path.name}")

        return read_pptx_text(out_path)


# ============================ 读取函数注册表 ============================

FILE_READERS = {
    ".txt": read_txt_text,
    ".csv": read_csv_text,
    ".docx": read_docx_text,
    ".doc": read_doc_text,
    ".pptx": read_pptx_text,
    ".xlsx": read_xlsx_text,
    ".ppt": read_ppt_text,
    ".xls": read_xls_text,
}


if __name__ == "__main__":
    documents_root = Path(r"D:\Agent\Datasets\RAG\Documents")

    total_success = 0
    total_failed = 0

    for extension, reader in FILE_READERS.items():
        files = scan_files_by_extension(documents_root, extension)
        print(f"\n========== {extension}：找到 {len(files)} 个文件 ==========")

        for idx, file_path in enumerate(files, start=1):
            print(f"\n----- [{idx}/{len(files)}] {file_path.name} -----")
            print(f"  路径: {file_path}")

            try:
                text = reader(file_path)
            except Exception as exc:
                print(f"  读取失败: {exc}")
                total_failed += 1
                continue

            total_success += 1
            preview = text[:200].replace("\n", " ")
            print(f"  字符数: {len(text)}")
            print(f"  内容预览: {preview}...")

    print("\n===== 汇总 =====")
    print(f"成功: {total_success} 个文件，失败: {total_failed} 个文件")
