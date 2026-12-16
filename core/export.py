"""Ekspor laporan ke Excel (.xlsx) dan CSV tanpa dependensi tambahan.

Pemakaian di view:

    from core import export
    fmt = export.requested(request)            # "xlsx" | "csv" | None (dari ?export=...)
    if fmt:
        return export.response(request, "riwayat-mutasi", "Riwayat Mutasi", headers, rows, fmt)

``rows`` adalah iterabel baris; tiap sel boleh str, int, float, bool, date, datetime, atau None.
Setiap ekspor dicatat di jejak audit berantai (siapa mengunduh laporan apa).
"""
import csv
import datetime
import io
import re
import zipfile
from decimal import Decimal
from xml.sax.saxutils import escape

from django.http import HttpResponse

from . import stock, utils

FORMATS = ("xlsx", "csv")
_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def requested(request):
    """Format ekspor yang diminta lewat ``?export=xlsx|csv``; None bila tidak diminta."""
    fmt = (request.GET.get("export") or "").lower()
    return fmt if fmt in FORMATS else None


def _text(value) -> str:
    """Nilai sel -> teks (tanggal diformat gaya Indonesia, None -> kosong)."""
    if value is None:
        return ""
    if isinstance(value, datetime.datetime):
        return value.strftime("%d-%m-%Y %H:%M")
    if isinstance(value, datetime.date):
        return value.strftime("%d-%m-%Y")
    if isinstance(value, bool):
        return "Ya" if value else "Tidak"
    return _ILLEGAL.sub("", str(value))


def _is_number(value) -> bool:
    return isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)


# ---------------------------------------------------------------- CSV
def _csv_safe(value) -> str:
    """Cegah CSV/formula injection: teks yang diawali = + - @ diberi tanda petik di depan."""
    s = _text(value)
    if s and s[0] in "=+-@\t\r" and not _is_number(value):
        return "'" + s
    return s


def build_csv(headers, rows) -> bytes:
    # Titik koma + BOM UTF-8: terbaca benar di Excel dengan pengaturan regional Indonesia.
    buf = io.StringIO(newline="")
    w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    w.writerow([_csv_safe(h) for h in headers])
    for row in rows:
        w.writerow([value if _is_number(value) else _csv_safe(value) for value in row])
    return b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8")


# ---------------------------------------------------------------- XLSX
def _col(n: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA."""
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _sheet_name(title: str) -> str:
    return re.sub(r"[\[\]\*\?/\\:]", " ", title).strip()[:31] or "Laporan"


def _package(title: str, sheet: str, styles: str) -> bytes:
    """Bungkus satu lembar kerja + gaya menjadi berkas .xlsx (paket OOXML minimal)."""
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{escape(_sheet_name(title), {chr(34): "&quot;"})}" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        "</Relationships>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", root_rels)
        z.writestr("xl/workbook.xml", workbook)
        z.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        z.writestr("xl/styles.xml", styles)
        z.writestr("xl/worksheets/sheet1.xml", sheet)
    return buf.getvalue()


def build_xlsx(title: str, headers, rows) -> bytes:
    headers = list(headers)
    rows = [list(r) for r in rows]
    widths = [min(60, max(8, len(_text(h)) + 2)) for h in headers]
    for r in rows:
        for i, v in enumerate(r[: len(widths)]):
            widths[i] = min(60, max(widths[i], len(_text(v)) + 2))

    def cell(ref, value, style=0):
        if _is_number(value):
            return f'<c r="{ref}" s="{style}"><v>{value}</v></c>'
        text = _text(value)
        if text == "":
            return f'<c r="{ref}" s="{style}"/>'
        return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{escape(text)}</t></is></c>'

    out = []
    out.append('<row r="1" ht="22" customHeight="1">' + "".join(cell(f"{_col(i)}1", h, 1) for i, h in enumerate(headers)) + "</row>")
    for n, r in enumerate(rows, start=2):
        out.append(f'<row r="{n}">' + "".join(cell(f"{_col(i)}{n}", v, 2 if _is_number(v) else 0) for i, v in enumerate(r)) + "</row>")
    last = f"{_col(max(len(headers) - 1, 0))}{max(len(rows) + 1, 1)}"
    cols = "".join(f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths))
    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
        f"<cols>{cols}</cols><sheetData>{''.join(out)}</sheetData>"
        f'<autoFilter ref="A1:{last}"/></worksheet>'
    )
    styles = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<numFmts count="1"><numFmt numFmtId="164" formatCode="#,##0.##"/></numFmts>'
        '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font></fonts>'
        '<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FF5B4B8A"/><bgColor indexed="64"/></patternFill></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="3">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1" applyAlignment="1"><alignment vertical="center"/></xf>'
        '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
        '</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'
    )
    return _package(title, sheet, styles)


# ---------------------------------------------------------------- response
def response(request, filename: str, title: str, headers, rows, fmt: str) -> HttpResponse:
    """Kembalikan unduhan ``fmt`` dan catat di jejak audit."""
    rows = list(rows)
    safe = re.sub(r"[^A-Za-z0-9_-]+", "-", filename).strip("-") or "laporan"
    name = f"{safe}-{utils.today():%Y%m%d}.{fmt}"
    if fmt == "csv":
        body, ctype = build_csv(headers, rows), "text/csv; charset=utf-8"
    else:
        body, ctype = build_xlsx(title, headers, rows), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    stock.log(request.user, "Ekspor", f"Mengunduh {title} ({len(rows)} baris, {fmt.upper()}).")
    resp = HttpResponse(body, content_type=ctype)
    resp["Content-Disposition"] = f'attachment; filename="{name}"'
    resp["Cache-Control"] = "no-store"
    return resp


# ---------------------------------------------------------------- dokumen / formulir (spreadsheet)
def build_form_xlsx(title: str, blocks) -> bytes:
    """Dokumen satu lembar bergaya formulir (surat QC, berita acara), bukan tabel data mentah.

    ``blocks`` adalah daftar blok, dijalankan dari atas ke bawah:
      ("title", teks)                    judul besar
      ("kv", [(label, nilai), ...])      pasangan label | nilai
      ("table", header, baris)           tabel berbingkai; sel angka rata kanan
      ("gap",)                           baris kosong
    """
    rows, widths = [], [10, 10, 10, 10, 10, 10, 10]

    def widen(i, text, cap=46):
        if i < len(widths):
            widths[i] = min(cap, max(widths[i], len(_text(text)) + 3))

    def cell(r, c, value, style):
        ref = f"{_col(c)}{r}"
        if _is_number(value):
            return f'<c r="{ref}" s="{style}"><v>{value}</v></c>'
        text = _text(value)
        if text == "":
            return f'<c r="{ref}" s="{style}"/>'
        return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{escape(text)}</t></is></c>'

    n = 0
    for block in blocks:
        kind = block[0]
        n += 1
        if kind == "title":
            rows.append(f'<row r="{n}" ht="26" customHeight="1">{cell(n, 0, block[1], 2)}</row>')
        elif kind == "gap":
            rows.append(f'<row r="{n}"/>')
        elif kind == "kv":
            pairs = list(block[1])
            for i, (label, value) in enumerate(pairs):
                if i:
                    n += 1
                widen(0, label, 30)
                widen(1, value, 30)  # isian panjang (mis. segel) dibungkus ke baris berikutnya, tidak melebarkan kolom
                rows.append(f'<row r="{n}">{cell(n, 0, label, 3)}{cell(n, 1, value, 4)}</row>')
        elif kind == "table":
            headers, body = list(block[1]), [list(r) for r in block[2]]
            for i, h in enumerate(headers):
                widen(i, h)
            rows.append(f'<row r="{n}" ht="22" customHeight="1">' + "".join(cell(n, i, h, 1) for i, h in enumerate(headers)) + "</row>")
            for r in body:
                n += 1
                for i, v in enumerate(r):
                    widen(i, v)
                rows.append(f'<row r="{n}">' + "".join(cell(n, i, v, 5 if _is_number(v) else 6) for i, v in enumerate(r)) + "</row>")
    cols = "".join(f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths))
    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>'
        '<sheetViews><sheetView workbookViewId="0" showGridLines="0"/></sheetViews>'
        f"<cols>{cols}</cols><sheetData>{''.join(rows)}</sheetData>"
        '<pageMargins left="0.5" right="0.5" top="0.6" bottom="0.6" header="0.3" footer="0.3"/>'
        '<pageSetup paperSize="9" orientation="portrait" fitToWidth="1" fitToHeight="0"/></worksheet>'
    )
    thin = "<left style=\"thin\"><color rgb=\"FF999999\"/></left><right style=\"thin\"><color rgb=\"FF999999\"/></right><top style=\"thin\"><color rgb=\"FF999999\"/></top><bottom style=\"thin\"><color rgb=\"FF999999\"/></bottom><diagonal/>"
    styles = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<numFmts count="1"><numFmt numFmtId="164" formatCode="#,##0.##"/></numFmts>'
        '<fonts count="4"><font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>'
        '<font><b/><sz val="15"/><color rgb="FF3F2F6B"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="4"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FF5B4B8A"/><bgColor indexed="64"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFF1EEF8"/><bgColor indexed="64"/></patternFill></fill></fills>'
        f'<borders count="2"><border><left/><right/><top/><bottom/><diagonal/></border><border>{thin}</border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="7">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>'
        '<xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        '<xf numFmtId="0" fontId="3" fillId="3" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>'
        '<xf numFmtId="164" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="top"/></xf>'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>'
        '</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'
    )
    return _package(title, sheet, styles)


def form_response(request, filename: str, title: str, blocks) -> HttpResponse:
    """Unduhan dokumen formulir (.xlsx) dan catat di jejak audit."""
    safe = re.sub(r"[^A-Za-z0-9_-]+", "-", filename).strip("-") or "dokumen"
    stock.log(request.user, "Ekspor", f"Mengunduh dokumen {title} (XLSX).")
    resp = HttpResponse(build_form_xlsx(title, blocks), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="{safe}.xlsx"'
    resp["Cache-Control"] = "no-store"
    return resp
