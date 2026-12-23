# -*- coding: utf-8 -*-
"""【R53】產生「只用來測試匯入器」的假檔。內容全是編造數字，不是證交所／櫃買市場資料，不得進回測。

每個檔名與檔內首列都含 SYNTHETIC 標記；代號一律用 9999／9998。匯入器只要看到標記就拒收「官方」標籤。
用法：python make_synthetic_fixtures_r53.py --out <目錄>
"""
import argparse
import csv
import io
import os
import zipfile
from xml.sax.saxutils import escape

MARK = "SYNTHETIC TEST ONLY 非官方市場資料"
OHLC = ["開盤價", "最高價", "最低價", "收盤價"]


def csv_bytes(rows, encoding="cp950"):
    s = io.StringIO()
    csv.writer(s, quoting=csv.QUOTE_ALL, lineterminator="\r\n").writerows(rows)
    return s.getvalue().encode(encoding)


def _col(i):
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def xlsx_bytes(sheets, date_style_cells=()):
    """最小 XLSX（標準庫）。sheets: {表名: rows}；int/float 寫成數字，其餘寫 inlineStr。
    date_style_cells: {(列, 欄)}（0 起算）的數字套日期格式。"""
    b = io.BytesIO()
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        def put(name, text):
            z.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), '<?xml version="1.0" encoding="UTF-8"?>' + text)
        put("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                      for i in range(1, len(sheets) + 1)) + "</Types>")
        pr = "http://schemas.openxmlformats.org/package/2006/relationships"
        put("_rels/.rels", f'<Relationships xmlns="{pr}"><Relationship Id="rId1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        put("xl/workbook.xml", f'<workbook xmlns="{ns}" xmlns:r="{rel}"><sheets>'
            + "".join(f'<sheet name="{escape(n)}" sheetId="{i}" r:id="rId{i}"/>' for i, n in enumerate(sheets, 1)) + "</sheets></workbook>")
        put("xl/_rels/workbook.xml.rels", f'<Relationships xmlns="{pr}">'
            + "".join(f'<Relationship Id="rId{i}" Type="{rel}/worksheet" Target="worksheets/sheet{i}.xml"/>' for i in range(1, len(sheets) + 1))
            + f'<Relationship Id="rId{len(sheets) + 1}" Type="{rel}/styles" Target="styles.xml"/></Relationships>')
        put("xl/styles.xml", f'<styleSheet xmlns="{ns}"><fonts count="1"><font/></fonts><fills count="1"><fill><patternFill patternType="none"/></fill></fills>'
            '<borders count="1"><border/></borders><cellStyleXfs count="1"><xf/></cellStyleXfs>'
            '<cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="14" applyNumberFormat="1"/></cellXfs></styleSheet>')
        for i, rows in enumerate(sheets.values(), 1):
            x = []
            for r, row in enumerate(rows):
                cells = []
                for c, v in enumerate(row):
                    ref = f"{_col(c)}{r + 1}"
                    if isinstance(v, (int, float)):
                        st = ' s="1"' if (r, c) in date_style_cells else ""
                        cells.append(f'<c r="{ref}"{st}><v>{v}</v></c>')
                    elif v != "":
                        cells.append(f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{escape(str(v))}</t></is></c>')
                x.append(f'<row r="{r + 1}">{"".join(cells)}</row>')
            put(f"xl/worksheets/sheet{i}.xml", f'<worksheet xmlns="{ns}"><sheetData>{"".join(x)}</sheetData></worksheet>')
    return b.getvalue()


TWSE_HEAD = ["日期", "成交股數", "成交金額", *OHLC, "漲跌價差", "成交筆數", "註記"]


def twse_month(rows=None, title="113年01月 9999 測試股份           各日成交資訊", head=None, mark=True):
    """上市個股單月（逐日）版面。"""
    if rows is None:
        rows = [["113/01/02", "1,234,000", "123,400,000", "100.00", "101.50", "99.00", "100.50", "+0.50", "1,000", ""],
                ["113/01/03", "2,000,500", "202,050,500", "100.50", "102.00", "100.00", "101.00", "+0.50", "1,200", ""],
                ["113/01/04", "0", "0", "--", "--", "--", "--", " 0.00", "0", ""],
                ["113/01/08", "800,000", "80,000,000", "101.00", "101.00", "99.50", "100.00", "X0.00", "700", ""]]
    out = [[MARK]] if mark else []
    return out + [[title], head or TWSE_HEAD, *rows, ["說明:"], ["本檔為編造測試資料"]]


def tpex_day(rows=None, mark=True):
    """上櫃單日全市場版面（單位：股、元）。"""
    if rows is None:
        rows = [["9998", "測試櫃一", "50.50", "+0.50", "50.00", "51.00", "49.50", "50.20", "300,000", "15,060,000", "210"],
                ["9999", "測試櫃二", "20.00", "0.00", "20.10", "20.30", "19.90", "20.05", "1,000", "20,050", "3"]]
    return ([[MARK]] if mark else []) + [
        ["上櫃股票每日收盤行情(不含定價)"], ["資料日期:113/01/02"],
        ["代號", "名稱", "收盤 ", "漲跌", "開盤 ", "最高 ", "最低", "均價 ", "成交股數  ", " 成交金額(元)", " 成交筆數 "],
        *rows, ["共2筆"]]


def tpex_month_rows(mark=True):
    """上櫃個股單月版面（單位：仟股、仟元），供 XLSX。"""
    return ([[MARK]] if mark else []) + [
        ["個股日成交資訊"], ["股票代號:9998"], ["股票名稱:測試櫃一"], ["資料日期:113/01"],
        ["日 期", "成交仟股", "成交仟元", "開盤", "最高", "最低", "收盤", "漲跌", "筆數"],
        ["113/01/02", 300, 15060, 50.0, 51.0, 49.5, 50.5, 0.5, 210],
        ["113/01/03", 410, 20910, 50.5, 51.5, 50.0, 51.0, 0.5, 260],
        ["113/01/04", 120, 6120, 51.0, 51.5, 50.5, 51.0, 0.0, 90]]


EXDAILYQ_HEAD = ["除權息日期", "代號", "名稱", "除權息前收盤價", "除權息參考價", "權值", "息值", "權值+息值", "權/息",
                 "漲停價", "跌停價", "開始交易基準價", "減除股利參考價", "現金股利", "每仟股無償配股", "現金增資股數", "現金增資認購價"]


def tpex_exright(rows=None, year=113, mark=True):
    """上櫃除權息年度表版面（一筆假事件）。"""
    if rows is None:
        rows = [["113/07/15", "9998", "測試櫃一", "50.00", "48.00", "0.00", "2.00", "2.00", "除息", "52.80", "43.20", "48.00",
                 "48.00", "2.00", "0.00", "0", "0.00"]]
    return ([[MARK]] if mark else []) + [["上櫃股票除權除息計算結果表"], [f"資料日期:{year}/01/01~{year}/12/31"], EXDAILYQ_HEAD, *rows]


def write_all(out):
    os.makedirs(out, exist_ok=True)
    bad = [["113/01/02", "1,000", "100,000", "100.00", "101.00", "99.00", "100.00", "0.00", "1", ""],
           ["113/01/02", "1,000", "100,000", "100.00", "101.00", "99.00", "100.00", "0.00", "1", ""],
           ["113/02/30", "1,000", "100,000", "100.00", "101.00", "99.00", "100.00", "0.00", "1", ""],
           ["113/01/03", "1,000", "100,000", "100.00", "98.00", "99.00", "100.00", "0.00", "1", ""],
           ["113/01/05", "1,000", "abc", "100.00", "101.00", "99.00", "100.00", "0.00", "1", ""],
           ["113/01/04", "2,000", "200,000", "100.00", "101.00", "99.00", "100.00", "0.00", "2", ""]]
    changed = [["113/01/02", "1,234,000", "123,400,000", "100.00", "101.50", "99.00", "101.00", "+1.00", "1,000", ""]]
    head = list(TWSE_HEAD)
    head[3] = "開市"
    files = {
        "SYNTHETIC_TWSE_month_9999_11301.csv": csv_bytes(twse_month()),
        "SYNTHETIC_TWSE_bad_rows.csv": csv_bytes(twse_month(bad)),
        "SYNTHETIC_TWSE_conflict_9999_11301.csv": csv_bytes(twse_month(changed)),
        "SYNTHETIC_TWSE_wrong_column.csv": csv_bytes(twse_month(head=head)),
        "SYNTHETIC_TPEx_day_1130102.csv": csv_bytes(tpex_day()),
        "SYNTHETIC_TPEx_month_9998_11301.xlsx": xlsx_bytes({"工作表1": tpex_month_rows()}),
        "SYNTHETIC_TPEx_exDailyQ_2024.csv": csv_bytes(tpex_exright()),
    }
    for n, b in files.items():
        with open(os.path.join(out, n), "wb") as f:
            f.write(b)
    return sorted(files)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    print("\n".join(write_all(ap.parse_args().out)))
