# -*- coding: utf-8 -*-
"""【R53】人工匯入共用：把 CSV／XLSX／證交所 STOCK_DAY JSON（R54）讀成 {表名: 列}。只用標準庫、只讀本機檔、不執行公式與巨集。

XLSX 只取儲存格的值；日期格式的數字轉成 YYYY-MM-DD。其他數字照原樣轉成文字（不補前導零）。
"""
import csv
import datetime as dt
import io
import json
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile

MAX_BYTES = 50 * 1024 * 1024
MAX_UNZIPPED = 400 * 1024 * 1024
MAX_CELLS = 5_000_000
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
RID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


class ReadError(ValueError):
    pass


def _xml(z, name):
    data = z.read(name)
    if b"<!DOCTYPE" in data[:4096] or b"<!ENTITY" in data:
        raise ReadError("XLSX 內含 DTD／實體宣告，拒讀")
    return ET.fromstring(data)


def _col_index(ref):
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group():
        n = n * 26 + ord(ch) - 64
    return n - 1


def _is_date_format(fid, custom):
    if 14 <= fid <= 17 or fid == 22 or 27 <= fid <= 36 or 50 <= fid <= 58:
        return True
    code = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", custom.get(fid, ""))
    return bool(re.search(r"[yde]", code, re.I))


def _num_text(v):
    f = float(v)
    return str(int(f)) if f.is_integer() and abs(f) < 1e15 else repr(f)


def _xlsx(body):
    try:
        z = zipfile.ZipFile(io.BytesIO(body))
        if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED:
            raise ReadError("XLSX 解壓後過大")
        names = set(z.namelist())
        wb = _xml(z, "xl/workbook.xml")
        rels = {r.get("Id"): r.get("Target") for r in _xml(z, "xl/_rels/workbook.xml.rels")}
        shared = []
        if "xl/sharedStrings.xml" in names:
            shared = ["".join(t.text or "" for t in si.iter(NS + "t")) for si in _xml(z, "xl/sharedStrings.xml").findall(NS + "si")]
        styles = []
        if "xl/styles.xml" in names:
            st = _xml(z, "xl/styles.xml")
            custom = {int(n.get("numFmtId")): n.get("formatCode", "") for n in st.iter(NS + "numFmt")}
            xfs = st.find(NS + "cellXfs")
            styles = [_is_date_format(int(x.get("numFmtId", 0)), custom) for x in (xfs if xfs is not None else [])]
        pr = wb.find(NS + "workbookPr")
        base = dt.date(1904, 1, 1) if pr is not None and pr.get("date1904") in ("1", "true") else dt.date(1899, 12, 30)
        out, cells = {}, 0
        for sh in wb.iter(NS + "sheet"):
            target = rels[sh.get(RID)]
            path = target.lstrip("/") if target.startswith("/") else posixpath.normpath("xl/" + target)
            if path not in names or "worksheet" not in path:
                continue
            rows = []
            for row in _xml(z, path).iter(NS + "row"):
                line = []
                for c in row.findall(NS + "c"):
                    cells += 1
                    if cells > MAX_CELLS:
                        raise ReadError("XLSX 儲存格過多")
                    i = _col_index(c.get("r")) if c.get("r") else len(line)
                    if i > 16383:
                        raise ReadError("XLSX 欄位超出範圍")
                    line += [""] * (i + 1 - len(line))
                    t, v = c.get("t", "n"), c.find(NS + "v")
                    if t == "inlineStr":
                        s = "".join(x.text or "" for x in c.iter(NS + "t"))
                    elif v is None or v.text is None:
                        s = ""
                    elif t == "s":
                        s = shared[int(v.text)]
                    elif t == "n":
                        k = int(c.get("s", 0))
                        if k < len(styles) and styles[k]:
                            s = (base + dt.timedelta(days=int(float(v.text)))).isoformat()
                        else:
                            s = _num_text(v.text)
                    else:
                        s = v.text
                    line[i] = s
                rows.append(line)
            out[sh.get("name")] = rows
        if not out:
            raise ReadError("XLSX 沒有工作表")
        return out
    except ReadError:
        raise
    except Exception as e:
        raise ReadError(f"XLSX 損壞或格式不支援：{type(e).__name__}") from e


JSON_KEYS = {"stat", "date", "title", "fields", "data", "notes", "total"}


def _json(body):
    """【R54】只收 R47 既有官方原始檔出現過的結構；多一個鍵、少一欄都拒讀，不猜其他版面。"""
    def pairs(p):
        d = dict(p)
        if len(d) != len(p):
            raise ReadError("JSON 有重複鍵")
        return d

    def texts(x):
        return isinstance(x, list) and all(isinstance(c, str) for c in x)
    try:
        d = json.loads(body.decode("utf-8-sig"), object_pairs_hook=pairs)
    except ReadError:
        raise
    except (ValueError, RecursionError) as e:
        raise ReadError(f"JSON 無法解析：{type(e).__name__}") from e
    if not isinstance(d, dict) or d.get("stat") != "OK":
        raise ReadError(f"JSON 狀態不是 OK：{str(d.get('stat') if isinstance(d, dict) else type(d).__name__)[:80]}")
    if set(d) - JSON_KEYS:
        raise ReadError(f"JSON 有未知欄位 {sorted(set(d) - JSON_KEYS)}，版面與已驗證的 STOCK_DAY 不同")
    title, fields, data, notes = d.get("title"), d.get("fields"), d.get("data"), d.get("notes", [])
    if not isinstance(title, str) or not texts(fields) or not fields or not texts(notes) or not isinstance(data, list):
        raise ReadError("JSON 缺標題、欄名或資料列，或型別不符")
    for i, r in enumerate(data, 1):
        if not texts(r) or len(r) != len(fields):
            raise ReadError(f"JSON 第 {i} 列不是 {len(fields)} 個文字欄")
    if d.get("total") != len(data):
        raise ReadError(f"JSON 宣告 {d.get('total')} 列，實際 {len(data)} 列")
    m = re.match(r"(\d{2,3})年(\d{2})月", title)
    if not m or not str(d.get("date", "")).startswith(f"{int(m[1]) + 1911}{m[2]}"):
        raise ReadError("JSON 的 date 與標題年月不一致")
    return {"json": [[title], fields, *data, *([n] for n in notes)]}


def is_json(body):
    return body.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] in (b"{", b"[")


def read_tables(body):
    """bytes → {表名: [[文字…]…]}；無法安全判讀丟 ReadError。以內容判斷格式，不信副檔名。"""
    if not body.strip():
        raise ReadError("空檔")
    if len(body) > MAX_BYTES:
        raise ReadError("檔案超過 50 MB")
    if body.startswith(b"\xd0\xcf\x11\xe0"):
        raise ReadError("舊版 .xls 或加密檔，請另存成未加密的 .xlsx 或 .csv")
    if body.startswith(b"PK"):
        return _xlsx(body)
    if body.lstrip(b"\xef\xbb\xbf \t\r\n")[:200].lower().startswith((b"<html", b"<!doctype", b"<?xml", b"<table")):
        raise ReadError("內容是網頁而不是 CSV／XLSX／JSON（可能存成錯誤頁）")
    if is_json(body):
        return _json(body)
    for enc in ("utf-8-sig", "cp950"):
        try:
            text = body.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ReadError("編碼不是 UTF-8 或 Big5（cp950）")
    if "\x00" in text:
        raise ReadError("內含空字元，不是文字 CSV")
    try:
        return {"csv": list(csv.reader(io.StringIO(text, newline="")))}
    except csv.Error as e:
        raise ReadError(f"CSV 無法解析：{e}") from e
