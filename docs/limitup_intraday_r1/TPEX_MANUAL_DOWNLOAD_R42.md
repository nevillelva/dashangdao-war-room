# TPEX_MANUAL_DOWNLOAD_R42：TPEX 來源待人工下載工作單

- 日期：2026-12-19（R42「403 補件與 TWT85U 官方樣本接入」）
- 程式基準：`tools/research/fetch_tw_market_public_data.py`，分支 `r41-official-schema-fix`，head `9257a87f8a56e914d44862e721d581659da52386`
  - HEAD 版本檔案 SHA-256：`87bdec6eafd4838c27d4352ccbf166efd298f0175f6aa9c4bf2f1914fa517697`
  - 下文所有「第 N 行」皆指 HEAD 9257a87 版本的行號。R42 工作樹另有 twse_altered_trading 的修改（Source 類別上方多 3 行註解），TPEX 相關內容未變；核對方式見文末。
- 對照：R41 盤點 `DATA_SOURCE_INVENTORY_R41.md`

---

## 1. 本工作單的性質（請先讀）

1. **這只是一份「待人工自官方站台下載」的工作單**，不是資料、不是 fixture，也不代表任何來源已驗證。
2. **本輪（R42）未取得任何 TPEX 官方原始回應。** Claude 執行環境對 `www.tpex.org.tw` 一律 403（`SOURCE_BLOCKED`），Claude live rows = 0；GPT 本輪補件只有 TWSE TWT85U，沒有任何 TPEX 樣本。
3. **所有 TPEX 來源的驗證等級維持 `UNVERIFIED_LIVE`**，`endpoint_verified_live` 維持 `False`。R42 只把 `twse_altered_trading` 升為 `SCHEMA_VERIFIED_BY_OFFICIAL_SAMPLE`，TPEX 一律不升級。
4. 人工下載檔必須是 **官方站台回傳的原始位元組**（不可重新排版、不可轉碼、不可用瀏覽器「另存完整網頁」改寫過的 HTML、不可手動增刪列或欄位）。
5. 每個下載檔都必須 **附上下載當下由人工記錄的 SHA-256**，匯入時以 `--sha256 <64位SHA-256>`（或同目錄 `<下載檔路徑>.sha256`）交給 `import-official` 比對；不符即拒收（`SHA256_MISMATCH`）。
   - 注意（程式行為）：`import_official()` 在 **沒有** `--sha256` 也沒有 `.sha256` 檔時**不會拒收**，只會把 provenance 標為 `UNVERIFIED_NO_REFERENCE_HASH`（HEAD 第 1161–1166 行）。本工作單規定：**一律提供參考 hash**，沒有 hash 的匯入結果不得送審。
6. **匯入預設 `complete=false`。** 範本一律不加 `--complete`。只有在人工確認檔案涵蓋 `--start..--end` 全部交易日時才可加，且需另外送審核准。snapshot／events 類別無論是否加 `--complete`，程式都強制 `complete=false`（`build_group` 的 `intrinsically_incomplete`）。
7. **不得自製、改寫、補齊或猜測欄位。** 下文列的欄位別名只是「程式目前接受的別名」，**不是已驗證的官方欄位**；若官方實際欄位不在別名內，正確結果就是 `DATA_INVALID` 拒收，**不得為了通過而改檔或改程式別名**（改別名需另案、需官方原始回應佐證）。
8. 匯入成功只代表「該檔通過程式現有驗證」，不會自動把來源升為 `SCHEMA_VERIFIED_BY_OFFICIAL_SAMPLE`；升級需另案審核（比照 R42 TWT85U 流程：原始位元組入 fixtures、hash 釘住、parser regression）。
9. 不得以此工作單繞過 403：不得改用代理、鏡像、快取、第三方轉存或其他主機取得資料。

---

## 2. TPEX 來源總表（依程式 `SOURCES` 實際內容）

程式 `SOURCES` 共 14 個來源，其中 `market == "TPEX"` 的有 **8 個**，與 R41 盤點的 TPEX 列（#4、#5、#5b、#6、#7b、#7c、#8b、#9b）數量一致。

| # | source id | 市場 | kind | staging group | adapter | alt_of | preference | expect | params_fn | snapshot_only | 驗證等級 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | tpex_otc_current | TPEX | snapshot | otc_current | v1 | — | 0 | json | `_none`（不送參數） | True | UNVERIFIED_LIVE |
| 2 | tpex_disposition | TPEX | events | disposition_events | v1 | — | 0 | json | `_none`（不送參數） | True | UNVERIFIED_LIVE |
| 3 | tpex_disposition_history | TPEX | events | disposition_events | v2-web-history | tpex_disposition | 1 | json | `_none`（不送參數） | False | UNVERIFIED_LIVE |
| 4 | tpex_altered_trading | TPEX | events | altered_trading_events | v1 | — | 0 | json | `_none`（不送參數） | True | UNVERIFIED_LIVE |
| 5 | tpex_daily_v2 | TPEX | daily | daily_tpex | v2-current-site | tpex_daily | 0 | json | `_d2_tpex` | False | UNVERIFIED_LIVE |
| 6 | tpex_daily | TPEX | daily | daily_tpex | v1-legacy | — | 1 | json | `_d_tpex` | False | UNVERIFIED_LIVE |
| 7 | tpex_index | TPEX | monthly | market_tpex | v1 | — | 0 | json | `_i_tpex` | False | UNVERIFIED_LIVE |
| 8 | tpex_delisting | TPEX | events | delisting_events | v1 | — | 0 | **html** | `_none`（不送參數） | False | UNVERIFIED_LIVE |

端點 URL（程式登記值，逐字）：

| source id | 端點 URL（`Source.url`） | HEAD 行號 |
|---|---|---|
| tpex_otc_current | `https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O` | 610 |
| tpex_disposition | `https://www.tpex.org.tw/openapi/v1/tpex_disposal_information` | 613 |
| tpex_disposition_history | `https://www.tpex.org.tw/www/zh-tw/bulletin/disposal` | 615 |
| tpex_altered_trading | `https://www.tpex.org.tw/openapi/v1/tpex_cmode` | 620 |
| tpex_daily_v2 | `https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes` | 623 |
| tpex_daily | `https://www.tpex.org.tw/web/stock/aftertrading/daily_close_quotes/stk_quote_result.php` | 626 |
| tpex_index | `https://www.tpex.org.tw/web/stock/aftertrading/index_summary/summary_result.php` | 629 |
| tpex_delisting | `https://www.tpex.org.tw/zh-tw/mainboard/listed/delisted.html` | 631 |

import-official 的 key 規則摘要（來自 `_derive_key`，HEAD 第 1130–1144 行；細節見第 3 節）：

| source id | kind | key 規則 | 範本是否帶 `--key` |
|---|---|---|---|
| tpex_otc_current | snapshot | 匯入當日（台北日期） | 否 |
| tpex_disposition | events | 匯入當日（台北日期） | 否 |
| tpex_disposition_history | events | 匯入當日（台北日期） | 否 |
| tpex_altered_trading | events | 匯入當日（台北日期） | 否 |
| tpex_daily_v2 | daily | 檔案頂層 `date`，否則必須 `--key YYYY-MM-DD`；兩者並存時必須一致 | 是 |
| tpex_daily | daily | 同上 | 是 |
| tpex_index | monthly | `--key YYYY-MM`，否則由檔案第一個表格第一列第一欄推得 | 是 |
| tpex_delisting | events | 匯入當日（台北日期） | 否 |

---

## 3. 共通規則（逐字摘錄與程式行為）

### 3.1 參數函式（逐字摘錄，HEAD 第 601、603–605 行）

> 以下是程式在 **線上抓取** 時會送出的查詢參數。**參數格式未經真實回應驗證**（Claude 環境 403，從未拿到 TPEX 回應）。離線匯入時，這些參數只會寫進 raw meta 的 `params`／`full_url`，不會送出。

```python
def _d_tpex(k): return {"l": "zh-tw", "d": roc_str(parse_date(k)), "o": "json"}
```

```python
def _i_tpex(k): return {"l": "zh-tw", "d": roc_str(parse_date(k + "-01"), with_day=False), "o": "json"}
_none = lambda k: {}
def _d2_tpex(k): return {"date": parse_date(k).strftime("%Y/%m/%d"), "type": "EW", "response": "json"}
```

`roc_str`（HEAD 第 81–82 行）：`f"{d.year - 1911}/{d.month:02d}/{d.day:02d}"`，`with_day=False` 時為 `f"{d.year - 1911}/{d.month:02d}"`。

程式實際輸出（以 Python 呼叫 `params_fn` 取得，僅示範程式行為）：

| source id | 範例 key | params_fn 輸出 | 程式組出的完整 URL（`url + "?" + urlencode(params)`） |
|---|---|---|---|
| tpex_daily_v2 | 2026-12-18 | `{'date': '2026/12/18', 'type': 'EW', 'response': 'json'}` | `https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?date=2026%2F12%2F18&type=EW&response=json` |
| tpex_daily | 2026-12-18 | `{'l': 'zh-tw', 'd': '115/12/18', 'o': 'json'}` | `https://www.tpex.org.tw/web/stock/aftertrading/daily_close_quotes/stk_quote_result.php?l=zh-tw&d=115%2F12%2F18&o=json` |
| tpex_index | 2026-12 | `{'l': 'zh-tw', 'd': '115/12', 'o': 'json'}` | `https://www.tpex.org.tw/web/stock/aftertrading/index_summary/summary_result.php?l=zh-tw&d=115%2F12&o=json` |
| 其餘 5 個 | — | `{}` | 即登記 URL，無查詢字串 |

> 上表 URL 只是「程式會怎麼組」，**不保證官方站台接受這組參數或以 GET 回傳 JSON**。人工下載時應以官方頁面實際提供的查詢／下載方式為準，並在 provenance 記下實際使用的完整 URL。若官方實際請求方式與程式不同，請照實記錄，不得改寫檔案去配合程式。

### 3.2 key 規則（逐字摘錄 `_derive_key`，HEAD 第 1130–1144 行）

```python
def _derive_key(src: Source, body: bytes, clock) -> str:
    today = clock().astimezone(TZ_TAIPEI).date().isoformat()
    if src.kind in ("snapshot", "events"):
        return today
    j = _load_json(body)
    if src.kind == "daily":
        if isinstance(j, dict) and j.get("date"):
            return parse_date(j["date"]).isoformat()
        raise ImportRejected("KEY_REQUIRED: daily file has no date echo; pass --key YYYY-MM-DD")
    try:
        t = _tables(j)[0]
        return parse_date(t["data"][0][0]).strftime("%Y-%m")
    except Exception:
        raise ImportRejected("KEY_REQUIRED: monthly file; pass --key YYYY-MM")
```

說明（依程式讀出的行為）：

- `import_official()` 是 `key = key or _derive_key(...)`：**有給 `--key` 就用 `--key`**，沒給才推導。
- snapshot／events：推導值 = **執行匯入當下的台北日期**，與檔案內容無關；此日期會成為 raw 檔名與事件列的 `observed_date`。因此 **下載與匯入應在同一個台北日完成**；若跨日，`observed_date` 會是匯入日而非下載日（是否改以 `--key <下載日>` 匯入，列為待決策事項，本範本不帶 `--key`）。
- daily：檔案頂層有 `date` 就用它；沒有就必須 `--key YYYY-MM-DD`。另外 `parse_daily` 會比對頂層 `date` 與 key，不一致即 `DATA_INVALID: date echo mismatch`，所以 `--key` 必須與檔案日期相同。
- monthly：沒給 `--key` 時，取 `_tables(j)[0]["data"][0][0]`（第一個表格、第一列、第一欄）當日期推月份；該欄是否真的是日期**未經驗證**，所以範本一律帶 `--key YYYY-MM`。`parse_index` 另會檢查每列日期都落在該月，否則 `DATA_INVALID`。

### 3.3 hash 規則（程式行為，HEAD 第 1161–1166 行）

- `--sha256 <HEX>`：與檔案實際 SHA-256（小寫比對）不符 → `REJECTED: SHA256_MISMATCH`，exit 3。
- 未給 `--sha256` 時，若存在 `<下載檔路徑>.sha256`，讀其第一個以空白分隔的欄位當參考 hash（`sha256sum` 的輸出格式可直接用）。
- 兩者皆無：**程式仍會繼續匯入**，provenance 標 `UNVERIFIED_NO_REFERENCE_HASH`。本工作單規定不得如此送審。
- 空檔 → `INVALID: EMPTY_INPUT_FILE`。

### 3.4 其他共通驗證（程式行為）

- `check_response(src.expect, {}, body)`：expect=json 時，檔案開頭（去空白後）必須是 `{` 或 `[`，且不可像 HTML（`<!doctype`、`<html`、`<?xml`、`<head`、`<body` 開頭）→ 否則 `NOT_JSON_BODY`；expect=html 時，檔案若像 JSON → `JSON_BODY_WHERE_HTML_EXPECTED`。
- 樣本信封拒收：JSON 若為含 `records` 且含 `retrieved_via` 或 `complete` 的物件 → `SAMPLE_ENVELOPE_NOT_ALLOWED`。即 **不可** 把 fixture 格式的檔案拿來匯入。
- JSON 以 `utf-8-sig` 解碼（容許 BOM）。
- 數值欄位以 `to_num` 轉換，以下字串視為缺值（逐字摘錄 HEAD 第 99 行）：

```python
_NULLS = {"", "--", "---", "----", "X", "-", "N/A", "null", "None"}
```

  其他無法轉成數字的字串 → `DATA_INVALID: non-numeric value`。
- 解析結果為 `NO_DATA`（例如空 JSON list）→ `INVALID: NO_DATA in imported file; nothing to publish`，不建 staging。
- 失敗一律 exit 3（DATA_INVALID）並寫 `import_report_<source>.json`；不發布、不覆蓋既有 staging。

### 3.5 輸出目錄建議（依程式行為推得的操作建議）

- **每一次匯入都使用新的乾淨空目錄當 `--out`。** 理由（讀程式所得）：
  - `tpex_disposition` 與 `tpex_disposition_history` 共用 `disposition_events_staging.csv`，且該檔也承載 TWSE 處置事件；events 類發布時程式 **不檢查既有列是否會被丟棄**（只有 daily／monthly 有 `WOULD_DROP_EXISTING_ROWS` 檢查），在同一個 `--out` 先後匯入會以後者整檔取代前者。
  - `tpex_daily_v2` 與 `tpex_daily` 共用 `daily_tpex_staging.csv`；daily 在同一 `--out` 只帶單日 key 匯入第二天時，既有第一天的列不在新列中 → `WOULD_DROP_EXISTING_ROWS` 拒收。多日累積需在同一 `--out` 以一致的 `--start/--end` 逐日匯入，且有缺漏交易日時不加 `--allow-partial` 就不會發布。
  - 以上是程式現狀觀察，本輪不修改程式。

---

## 4. 逐來源說明

> 每一節的「程式目前接受的欄位別名」都是 **逐字摘錄自程式常數**，**這是程式目前接受的別名，非已驗證的官方欄位**。

### 4.1 tpex_otc_current（上櫃公司基本資料快照）

- 市場：TPEX；kind：`snapshot`；group：`otc_current`；adapter：`v1`；alt_of：無；preference：0；expect：`json`；snapshot_only：True；note：（無）
- 端點（程式登記值）：`https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O`
- params_fn：`_none` → 不送查詢參數（參數格式未經真實回應驗證）
- parser：`parse_snapshot("TPEX")`。程式要求：根節點是非空 JSON list、每列是物件；每列必須取得 `symbol` 與 `name`（否則 `snapshot missing symbol/name field (format changed?)`）；`industry`、`listed_date`、`snapshot_date` 為選填（日期須能被 `parse_date` 解析）。產出列一律 `is_pit=false`。
- 程式目前接受的欄位別名（逐字摘錄 `SNAP_MAP`，HEAD 第 379–381 行；**TWSE／TPEX 共用同一組，非 TPEX 已驗證欄位**）：

```python
SNAP_MAP = {"symbol": ["公司代號", "SecuritiesCompanyCode", "Code"], "name": ["公司簡稱", "公司名稱", "CompanyName", "Name"],
            "industry": ["產業別", "SecuritiesIndustryCode", "Industry"],
            "listed_date": ["上市日期", "上櫃日期", "掛牌日期", "DateOfListing"], "snapshot_date": ["出表日期", "Date"]}
```

- key 規則：snapshot → 匯入當日（台北日期）；不需 `--key`。
- 必要 hash：`--sha256 <64位SHA-256>`（或 `<下載檔路徑>.sha256`）。
- 命令範本：

```bash
# 1) 下載後立即計算並人工記錄 SHA-256
sha256sum <下載檔路徑>
# 2) 匯入（在 repo 根目錄執行；--out 用新的乾淨空目錄）
python3 tools/research/fetch_tw_market_public_data.py import-official \
  --source tpex_otc_current \
  --input <下載檔路徑> \
  --out <乾淨空目錄> \
  --sha256 <64位SHA-256>
```

### 4.2 tpex_disposition（上櫃處置公告，OpenAPI 近期視窗）

- 市場：TPEX；kind：`events`；group：`disposition_events`；adapter：`v1`；alt_of：無；preference：0；expect：`json`；snapshot_only：True
- note（程式）：`OpenAPI 僅提供近期公告（非完整歷史）`
- 端點（程式登記值）：`https://www.tpex.org.tw/openapi/v1/tpex_disposal_information`
- params_fn：`_none` → 不送查詢參數（參數格式未經真實回應驗證）
- parser：`parse_event_list("disposition", "TPEX")`。程式要求：根節點是 JSON list（空 list → NO_DATA → 匯入拒收）；每列必須取得 `symbol` 與 `period`（否則 `disposition missing symbol/period field (format changed?)`）。`announcement_date`、`no` 為選填；`DISP_MAP` 雖有 `name`，但此 parser **不讀取** `name`。處置起迄以 `_PERIOD` 正則自 `period` 值擷取，擷取不到則 `effective_from/effective_to` 為空（之後 `flag_date_missing=true`）。事件列一律 `research_eligibility=BLOCKED`、`is_pit=false`。
- 程式目前接受的欄位別名（逐字摘錄 `_PERIOD`、`DISP_MAP`，HEAD 第 414–417 行；**TWSE／TPEX 共用，非 TPEX 已驗證欄位**）：

```python
_PERIOD = re.compile(r"(\d{7}|\d{2,3}/\d{1,2}/\d{1,2})\s*[~～－-]\s*(\d{7}|\d{2,3}/\d{1,2}/\d{1,2})")
DISP_MAP = {"announcement_date": ["公布日期", "Date", "ReleaseDate"], "symbol": ["證券代號", "SecuritiesCompanyCode", "Code", "代號"],
            "name": ["證券名稱", "CompanyName", "Name", "名稱"], "period": ["處置起迄時間", "DispositionPeriod", "處置期間"],
            "no": ["編號", "Number"]}
```

- key 規則：events → 匯入當日（台北日期）；不需 `--key`。
- 必要 hash：`--sha256 <64位SHA-256>`（或 `<下載檔路徑>.sha256`）。
- 命令範本：

```bash
sha256sum <下載檔路徑>
python3 tools/research/fetch_tw_market_public_data.py import-official \
  --source tpex_disposition \
  --input <下載檔路徑> \
  --out <乾淨空目錄> \
  --sha256 <64位SHA-256>
```

### 4.3 tpex_disposition_history（上櫃處置歷史查詢，新站）

- 市場：TPEX；kind：`events`；group：`disposition_events`；adapter：`v2-web-history`；alt_of：`tpex_disposition`；preference：1；expect：`json`；snapshot_only：False
- note（程式）：`TPEX 處置歷史查詢（新站）；請求參數／回應格式尚未以真實回應驗證`
- 端點（程式登記值）：`https://www.tpex.org.tw/www/zh-tw/bulletin/disposal`
- params_fn：`_none` → **程式不送任何查詢參數**（包括日期區間）。也就是說，這個「歷史查詢」adapter 目前在程式中沒有任何查詢條件；參數格式未經真實回應驗證。
- parser：與 4.2 相同（`parse_event_list("disposition", "TPEX")`），因此 **只接受「JSON list、每列為物件」** 的檔案；若官方歷史查詢實際回應是其他結構（例如外層物件包表格），程式會以 `event source must be JSON list` 拒收——這是正確的 fail-closed，不得改寫檔案去配合。
- 程式目前接受的欄位別名：同 4.2 的 `_PERIOD`、`DISP_MAP`（**這是程式目前接受的別名，非已驗證的官方欄位**）。
- key 規則：events → 匯入當日（台北日期）；不需 `--key`。（注意：即使檔案涵蓋多年歷史，key 仍是匯入當日。）
- 必要 hash：`--sha256 <64位SHA-256>`（或 `<下載檔路徑>.sha256`）。
- 命令範本：

```bash
sha256sum <下載檔路徑>
python3 tools/research/fetch_tw_market_public_data.py import-official \
  --source tpex_disposition_history \
  --input <下載檔路徑> \
  --out <乾淨空目錄> \
  --sha256 <64位SHA-256>
```

### 4.4 tpex_altered_trading（tpex_cmode：變更交易／分盤／管理股／停止交易旗標）

- 市場：TPEX；kind：`events`；group：`altered_trading_events`；adapter：`v1`；alt_of：無；preference：0；expect：`json`；snapshot_only：True
- note（程式）：`tpex_cmode 只有最新一天（變更交易／分盤／管理股／停止交易旗標）；除 Date、SecuritiesCompanyCode、CompanyName、SuspensionOfTrading 外欄位名未驗證`
- 端點（程式登記值）：`https://www.tpex.org.tw/openapi/v1/tpex_cmode`
- params_fn：`_none` → 不送查詢參數（參數格式未經真實回應驗證）
- parser：`parse_altered("TPEX")`。程式要求：根節點是 JSON list（空 list → NO_DATA → 匯入拒收）；每列必須取得 `symbol`（否則 `TPEX altered-trading missing symbol field (format changed?)`）與 `name`（否則 `tpex_cmode missing name field (format changed?)`）；`CMODE_FLAGS` 四組旗標欄位中至少要出現一個欄位（否則 `tpex_cmode has none of the known flag fields (format changed?)`）。旗標值在 `_TRUTHY` 內才算成立；一列可產生多筆（每個成立旗標一筆），都不成立時產生 `LISTED_NO_FLAG_SET`。`date` 欄位若有則作為 `observed_date`，否則用 key。
- 程式目前接受的欄位別名（逐字摘錄 `ALT_MAP`、`CMODE_FLAGS`、`_TRUTHY`，HEAD 第 464–475 行；**這是程式目前接受的別名，非已驗證的官方欄位**。程式註解自述只有 `SuspensionOfTrading` 見於公開回報；程式 note 另列 Date、SecuritiesCompanyCode、CompanyName——以上皆為「公開回報」，本輪仍無官方原始回應佐證）：

```python
ALT_MAP = {
    "TWSE": {"symbol": ["Code", "證券代號"], "name": ["Name", "證券名稱"], "periodic": ["PeriodicCallAuctionTrading", "分盤交易"]},
    "TPEX": {"symbol": ["SecuritiesCompanyCode", "證券代號", "Code"], "name": ["CompanyName", "證券名稱", "Name"],
             "date": ["Date", "日期"]},
}
CMODE_FLAGS = {  # trading_method -> 可能的欄位名（別名未經真實回應驗證，僅 SuspensionOfTrading 見於公開回報）
    "ALTERED_TRADING_METHOD": ["AlteredTradingMethod", "ChangeOfTradingMethod", "變更交易"],
    "PERIODIC_CALL_AUCTION": ["PeriodicCallAuctionTrading", "分盤交易"],
    "MANAGED_STOCK": ["ManagedStock", "屬管理股票", "ManagementStock"],
    "TRADING_HALT": ["SuspensionOfTrading", "停止交易"],
}
_TRUTHY = {"Y", "ＹＹ", "Ｙ", "y", "*", "**", "是", "V", "v", "1", "TRUE", "true"}
```

  （TPEX 只使用 `ALT_MAP["TPEX"]`；`"TWSE"` 那一行為逐字摘錄完整常數時一併列出。）
- key 規則：events → 匯入當日（台北日期）；不需 `--key`。
- 必要 hash：`--sha256 <64位SHA-256>`（或 `<下載檔路徑>.sha256`）。
- 命令範本：

```bash
sha256sum <下載檔路徑>
python3 tools/research/fetch_tw_market_public_data.py import-official \
  --source tpex_altered_trading \
  --input <下載檔路徑> \
  --out <乾淨空目錄> \
  --sha256 <64位SHA-256>
```

### 4.5 tpex_daily_v2（上櫃每日行情，現行站）

- 市場：TPEX；kind：`daily`；group：`daily_tpex`；adapter：`v2-current-site`；alt_of：`tpex_daily`；preference：0；expect：`json`；snapshot_only：False
- note（程式）：`TPEX 現行每日行情頁；請求參數與回應格式尚未以真實回應驗證`
- 端點（程式登記值）：`https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes`
- params_fn：`_d2_tpex` → `{"date": "YYYY/MM/DD"（西元）, "type": "EW", "response": "json"}`（**參數格式未經真實回應驗證**）
- parser：`parse_daily("TPEX")`。程式要求：根節點是 JSON 物件；`stat` 若存在必須為 `OK`（含「沒有符合／查無／no data」→ NO_DATA → 匯入拒收）；頂層 `date` 若存在必須等於 key；表格取自 `tables`（list，元素需含 `fields`）或頂層 `fields`+`data`；從有資料的表格中挑出 `DAILY_REQ` 全數到齊者（欄名比對前會去除空白與 HTML 標籤）；`symbol` 不得空白；股票代號以字串保存。
- 程式目前接受的欄位別名（逐字摘錄 `DAILY_MAP`、`DAILY_REQ`，HEAD 第 315–321 行；**這是程式目前接受的別名，非已驗證的官方欄位**；TPEX 只用 `"TPEX"` 項）：

```python
DAILY_MAP = {
    "TWSE": {"symbol": ["證券代號"], "name": ["證券名稱"], "volume_shares": ["成交股數"], "trades": ["成交筆數"],
             "value_twd": ["成交金額"], "open": ["開盤價"], "high": ["最高價"], "low": ["最低價"], "close": ["收盤價"]},
    "TPEX": {"symbol": ["代號", "股票代號"], "name": ["名稱", "股票名稱"], "volume_shares": ["成交股數"], "trades": ["成交筆數"],
             "value_twd": ["成交金額(元)", "成交金額"], "open": ["開盤", "開盤價"], "high": ["最高", "最高價"], "low": ["最低", "最低價"], "close": ["收盤", "收盤價"]},
}
DAILY_REQ = ["symbol", "volume_shares", "value_twd", "open", "high", "low", "close"]
```

- key 規則：daily → 檔案頂層 `date`；沒有就必須 `--key YYYY-MM-DD`；兩者並存必須相同。`--start/--end` 省略時即為 key 當日。範本一律帶 `--key`。
- 必要 hash：`--sha256 <64位SHA-256>`（或 `<下載檔路徑>.sha256`）。
- 品質硬擋（`HARD_FAIL`）：重複鍵衝突、NaN/Inf、非正價格、負量／額、OHLC 不一致、有量無價；任一成立即不發布。
- 命令範本：

```bash
sha256sum <下載檔路徑>
python3 tools/research/fetch_tw_market_public_data.py import-official \
  --source tpex_daily_v2 \
  --input <下載檔路徑> \
  --out <乾淨空目錄> \
  --key <YYYY-MM-DD> \
  --sha256 <64位SHA-256>
```

### 4.6 tpex_daily（上櫃每日收盤行情，舊版端點）

- 市場：TPEX；kind：`daily`；group：`daily_tpex`；adapter：`v1-legacy`；alt_of：無（是 `tpex_daily_v2` 的 alt_of 目標，即同鏈根）；preference：1；expect：`json`；snapshot_only：False
- note（程式）：`舊版端點（保留，不刪除）`
- 端點（程式登記值）：`https://www.tpex.org.tw/web/stock/aftertrading/daily_close_quotes/stk_quote_result.php`
- params_fn：`_d_tpex` → `{"l": "zh-tw", "d": "民國年/MM/DD", "o": "json"}`（**參數格式未經真實回應驗證**）
- parser：`parse_daily("TPEX")`，規則與欄位別名同 4.5（`DAILY_MAP["TPEX"]`、`DAILY_REQ`；**這是程式目前接受的別名，非已驗證的官方欄位**）。
- key 規則：同 4.5（頂層 `date` 或 `--key YYYY-MM-DD`，兩者須一致）。範本一律帶 `--key`。
- 必要 hash：`--sha256 <64位SHA-256>`（或 `<下載檔路徑>.sha256`）。
- 注意：與 `tpex_daily_v2` 共用 `daily_tpex_staging.csv`；兩個 adapter 的檔案請分開匯入不同的乾淨目錄，不得合併（程式設計為同鏈只選一個）。
- 命令範本：

```bash
sha256sum <下載檔路徑>
python3 tools/research/fetch_tw_market_public_data.py import-official \
  --source tpex_daily \
  --input <下載檔路徑> \
  --out <乾淨空目錄> \
  --key <YYYY-MM-DD> \
  --sha256 <64位SHA-256>
```

### 4.7 tpex_index（櫃買指數月表）

- 市場：TPEX；kind：`monthly`；group：`market_tpex`；adapter：`v1`；alt_of：無；preference：0；expect：`json`；snapshot_only：False；note：（無）
- 端點（程式登記值）：`https://www.tpex.org.tw/web/stock/aftertrading/index_summary/summary_result.php`
- params_fn：`_i_tpex` → `{"l": "zh-tw", "d": "民國年/MM", "o": "json"}`（**參數格式未經真實回應驗證**）
- parser：`parse_index("TPEX")`。程式要求：`stat` 若存在必須為 `OK`；以 `INDEX_MAP["TPEX"]` 在表格中找到 `INDEX_REQ` 全數欄位；每列日期須能 `parse_date`（接受民國 `115/12/18`、`1151218` 等），且必須落在 key 的月份內，否則 `row date ... outside month ...`；無資料列 → NO_DATA → 匯入拒收。
- 程式目前接受的欄位別名（逐字摘錄 `INDEX_MAP`、`INDEX_REQ`，HEAD 第 322–326 行；**這是程式目前接受的別名，非已驗證的官方欄位**；TPEX 只用 `"TPEX"` 項）：

```python
INDEX_MAP = {
    "TWSE": {"date": ["日期"], "open": ["開盤指數"], "high": ["最高指數"], "low": ["最低指數"], "close": ["收盤指數"]},
    "TPEX": {"date": ["日期"], "open": ["開市", "開盤"], "high": ["最高"], "low": ["最低"], "close": ["收市", "收盤"]},
}
INDEX_REQ = ["date", "open", "high", "low", "close"]
```

- key 規則：monthly → `--key YYYY-MM`；未給時由檔案第一個表格第一列第一欄推得（該欄為日期一事未經驗證）。範本一律帶 `--key`。
- 必要 hash：`--sha256 <64位SHA-256>`（或 `<下載檔路徑>.sha256`）。
- 命令範本：

```bash
sha256sum <下載檔路徑>
python3 tools/research/fetch_tw_market_public_data.py import-official \
  --source tpex_index \
  --input <下載檔路徑> \
  --out <乾淨空目錄> \
  --key <YYYY-MM> \
  --sha256 <64位SHA-256>
```

### 4.8 tpex_delisting（終止上櫃公司查詢頁，HTML 表格）

- 市場：TPEX；kind：`events`；group：`delisting_events`；adapter：`v1`；alt_of：無；preference：0；expect：**`html`**；snapshot_only：False
- note（程式）：`TPEX 終止上櫃查詢頁（HTML 表格）；表頭未以真實回應驗證`
- 端點（程式登記值）：`https://www.tpex.org.tw/zh-tw/mainboard/listed/delisted.html`
- params_fn：`_none` → 不送查詢參數（參數格式未經真實回應驗證）
- parser：`parse_delisting_html("TPEX")`。程式要求：檔案能以 UTF-8（`utf-8-sig`，嚴格）解碼；至少一個 `<table>` 有「整列皆為 `<th>`」的表頭列；從中找到 `symbol` 與 `effective_from` 兩欄（否則 `missing required fields`）；資料列 `symbol` 不得空白。
- 程式目前接受的欄位別名（逐字摘錄 `DELIST_HTML_MAP`，HEAD 第 556–557 行；**這是程式目前接受的別名，非已驗證的官方欄位**）：

```python
DELIST_HTML_MAP = {"symbol": ["公司代號", "代號", "證券代號"], "name": ["公司名稱", "公司簡稱", "名稱"],
                   "effective_from": ["終止上櫃日期", "終止上市日期", "終止日期", "下櫃日期"]}
```

- 下載注意：必須保存伺服器回傳的 **原始 HTML 位元組**（例如官方頁面本身的原始回應），**不可**使用瀏覽器「另存完整網頁」或從開發者工具複製「渲染後 DOM」，兩者都不是原始位元組。若該頁表格是由前端程式在瀏覽器中產生、原始 HTML 內沒有表格，程式會以 `no HTML table with header row (format changed?)` 拒收——這是正確結果，請照實記錄，不得改用渲染後內容。原始檔若非 UTF-8 編碼，程式會以 `HTML not parseable` 拒收，同樣不得轉碼後匯入（是否支援其他編碼需另案）。
- key 規則：events → 匯入當日（台北日期）；不需 `--key`。
- 必要 hash：`--sha256 <64位SHA-256>`（或 `<下載檔路徑>.sha256`）。
- 命令範本：

```bash
sha256sum <下載檔路徑>
python3 tools/research/fetch_tw_market_public_data.py import-official \
  --source tpex_delisting \
  --input <下載檔路徑> \
  --out <乾淨空目錄> \
  --sha256 <64位SHA-256>
```

### 4.9 關於 `--complete` 與 `--allow-partial`

- 以上範本 **一律不加 `--complete`**。只有人工確認檔案涵蓋 `--start..--end` 全部交易日時才可人工加上，且需另外送審核准。snapshot／events 類加了也無效（程式強制 `complete=false`）。
- `--allow-partial` 只影響 daily 在範圍內有缺漏交易日時是否仍以 `complete=false` 發布；範本不加。如需使用，列為待決策事項。

---

## 5. 下載後人工必須記錄的 provenance 欄位

每一個下載檔填一份（建議存成與下載檔同名的 `.provenance.txt`，與檔案、hash 一同交付）：

| 欄位 | 說明 |
|---|---|
| source id | 本工作單中的來源 id（例如 `tpex_daily_v2`） |
| 官方 URL | 實際下載所用的完整 URL（含查詢字串）；若與程式登記值或程式組出的 URL 不同，照實記錄並註明 |
| 下載時間（台北） | `YYYY-MM-DDTHH:MM:SS+08:00` |
| 下載方式 | 瀏覽器另存（僅原始回應，非「完整網頁」）／官方下載鈕／其他（說明） |
| HTTP 狀態 | 若可得（例如瀏覽器開發者工具 Network 面板），否則填「不可得」 |
| 檔案位元組數 | 例如 `wc -c <下載檔路徑>` 的結果 |
| SHA-256 | 下載完成後立即以 `sha256sum <下載檔路徑>` 計算的 64 位小寫十六進位 |
| 下載者 | 人名或代號 |
| 是否當日快照 | 是／否（snapshot／events 類官方端點多為當下快照；請記錄下載當下的日期，並盡量同日匯入） |
| 資料涵蓋區間 | daily／monthly 檔案所屬日期或月份（對應 `--key`）；events 歷史檔記錄查詢條件 |
| 備註 | 任何異常：重新導向、登入／驗證頁、內容型別、編碼、與程式別名不符等 |

建議的計算與紀錄命令：

```bash
sha256sum <下載檔路徑>
wc -c <下載檔路徑>
TZ=Asia/Taipei date '+%Y-%m-%dT%H:%M:%S+08:00'
```

---

## 6. 與 TPEX 相關、目前「沒有 adapter」的潛在歷史來源

| 名稱 | 出處 | 程式狀態 | 可否 import-official |
|---|---|---|---|
| TPEX 網頁版 cmode 歷史查詢（`web/stock/aftertrading/cmode`；R41 盤點記載「據公開資訊自民國 97/04/09 起有歷史查詢」） | `DATA_SOURCE_INVENTORY_R41.md`「重要限制」第 3 點 | **未建 adapter**：`SOURCES` 中沒有此 URL，也沒有對應 parser；程式中與 cmode 相關的只有 OpenAPI `tpex_cmode`（`tpex_altered_trading`，只有最新一天） | **不可**。`import-official` 只接受 `SOURCES` 內的 source id；不得把此頁下載檔冒充 `tpex_altered_trading` 匯入（兩者格式、語意不同，且前者未驗證） |

說明：

- R41 盤點中提到、且程式尚無 adapter 的 TPEX 潛在歷史來源只有上表一項。R41 另提到的 `tpex_disposition_history`（處置歷史查詢新站）已在程式中註冊為 adapter（見 4.3），但其請求參數為空、回應格式未驗證。
- 上表 URL 為 R41 盤點文字所載路徑，未經本輪驗證，亦受 Claude 環境 403 限制；此處只登錄為待辦，不提供命令範本。
- 附註（非 R41 盤點內容，僅供參考）：repo 其他模組（例如 `warroom_core.py`、`dashangdao_helpers.py`、`premarket.py`、`tpex_broker_top.py`）另使用若干 TPEX OpenAPI 端點（如 `tpex_mainboard_daily_close_quotes`、`tpex_trading_warning_information`、`tpex_exright_prepost`、`mopsfin_t187ap04_O`、`tpex_active_broker_volume` 等）。這些端點 **不在** 研究工具 `SOURCES` 內、沒有研究工具 adapter，不可用 `import-official` 匯入；且 OpenAPI 多為當日資料，非歷史來源。`warroom_core.py` 註解自稱 `tpex_disposal_information` 為「已驗證端點」，那是正式系統其他執行環境的說法，不構成本研究工具的驗證證據，`tpex_disposition` 仍為 `UNVERIFIED_LIVE`。

---

## 7. 與程式核對結果

### 7.1 核對方法

1. 以 `git show 9257a87f8a56e914d44862e721d581659da52386:tools/research/fetch_tw_market_public_data.py` 取出 HEAD 版本（SHA-256 `87bdec6e…7697`），另讀取 R42 工作樹版本（含其他代理對 twse_altered_trading 的修改）。
2. 以 Python 腳本 `/home/user/r42/work_c/verify_tpex_manual_download.py`（`python3 -I` 執行）：
   - 匯入兩個版本的模組（不連網、不執行 main），列出 `market == "TPEX"` 的來源，核對數量與 id 集合是否與本文件總表一致。
   - 逐一核對本文件表格中的 `url`、`kind`、`group`、`adapter`、`alt_of`、`preference`、`expect`、`snapshot_only`、`verification`、`endpoint_verified_live`、`params_fn` 名稱，以及 note 的逐字內容。
   - 以 `params_fn` 實際呼叫（key `2026-12-18`／`2026-12`）比對本文件 3.1 表格的參數輸出與完整 URL。
   - 擷取本文件所有 ```python 區塊，逐一檢查其內容是否為兩個版本原始碼中的 **連續逐字子字串**；並對含常數的區塊以 `ast.literal_eval` 解析，與模組實際物件（`DAILY_MAP`、`DAILY_REQ`、`INDEX_MAP`、`INDEX_REQ`、`SNAP_MAP`、`DISP_MAP`、`ALT_MAP`、`CMODE_FLAGS`、`_TRUTHY`、`DELIST_HTML_MAP`、`_NULLS`）做值比對；`_PERIOD` 比對 `pattern` 字串。
   - 檢查本文件引用的 HEAD 行號，該行內容確實是所引用的定義。
   - 以固定時鐘呼叫 `_derive_key`（body 傳空位元組 `b""`，不建立任何樣本或 fixture）確認 snapshot／events 來源回傳時鐘的台北當日；daily／monthly 的 `KEY_REQUIRED` 分支只以逐字原始碼核對，不以自製資料測試。
3. 核對腳本原始輸出保存於 `/home/user/r42/work_c/verify_tpex_manual_download_output.txt`。

### 7.2 核對結果

- 執行：`cd /tmp && python3 -I -B /home/user/r42/work_c/verify_tpex_manual_download.py`，**exit 0，184 項 PASS、0 項 FAIL**（`TOTAL FAILS: 0`）。
- 核對當下的檔案 hash：
  - HEAD 9257a87 版本：`87bdec6eafd4838c27d4352ccbf166efd298f0175f6aa9c4bf2f1914fa517697`
  - R42 工作樹版本（其他代理修改中，核對當下）：`e5f0ffad46ff7595d6254fb8dfc9656b82f24a4160ed27cd3831cfd87476c5fc`
- 結果摘要（兩個版本皆相同）：
  - `SOURCES` 共 14 個；`market == "TPEX"` 8 個，id 集合與本文件總表一致。
  - 8 個 TPEX 來源的 `url`、`kind`、`group`、`adapter`、`alt_of`、`preference`、`expect`、`snapshot_only`、`params_fn` 名稱、note 全數逐字相符；`verification` 全為 `UNVERIFIED_LIVE`，`endpoint_verified_live` 全為 `False`。
  - `params_fn` 實際輸出與 3.1 表格的參數及完整 URL 相符（`tpex_daily_v2`、`tpex_daily`、`tpex_index`）；其餘 5 個來源的 `params_fn` 確為 `_none`。
  - 本文件 10 個 ```python 摘錄區塊皆為原始碼的連續逐字子字串；11 個常數（`DAILY_MAP`、`DAILY_REQ`、`INDEX_MAP`、`INDEX_REQ`、`SNAP_MAP`、`DISP_MAP`、`ALT_MAP`、`CMODE_FLAGS`、`_TRUTHY`、`DELIST_HTML_MAP`、`_NULLS`）經 `ast.literal_eval` 後與模組物件值相等；`_PERIOD.pattern` 相符。
  - 本文件引用的 HEAD 行號（81、99、315、321、322、326、379、414、415、464、469、475、556、601、603–605、610、613、615、620、623、626、629、631、1130、1161、1166）內容皆為所引用的定義。
  - 以固定時鐘（UTC 2026-12-18 17:30 = 台北 2026-12-19 01:30）呼叫 `_derive_key`，5 個 snapshot／events 來源皆回傳 `2026-12-19`（台北日期，非 UTC 日期）。
- 命令範本使用的參數名（`--source`、`--input`、`--out`、`--key`、`--sha256`）與 `main()` 的 `import-official` argparse 定義一致（人工閱讀 HEAD 第 1208–1218 行核對）。
- 原始輸出：`/home/user/r42/work_c/verify_tpex_manual_download_output.txt`。
- 核對過程未連網、未修改 repo、未建立任何 fixture 或樣本資料。
