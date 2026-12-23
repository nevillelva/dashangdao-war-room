# 研究資料匯入頁使用說明（R55，R56 更新）

在電腦上開，瀏覽器操作；不連外網、不需要戰情室登入。手機不能直接啟動。

## 啟動
| 電腦 | 做法 | 驗證狀態 |
|---|---|---|
| macOS／Linux | 在程式資料夾執行 `./start_import_ui.sh` | Linux 實跑過；macOS 未測 |
| Windows | 雙擊 `start_import_ui.bat` | **未測** |
| 已有 Python 環境 | `python -m streamlit run research_import_app_r55.py --server.address 127.0.0.1 --server.maxUploadSize 50` | Linux 實跑過 |

需要 Python 3.11 以上。第一次啟動會在資料夾內的 `.venv` 安裝 streamlit 與 pandas，需要網路。
瀏覽器沒有自動開時，開終端機顯示的網址（通常是 http://127.0.0.1:8501）。按 Ctrl＋C 結束。

戰情室主介面裡的入口：主畫面選「策略回測」，打開「研究資料匯入（官方檔／封存回應，先預覽再匯入）」。唯讀帳號可以查看，不能選檔、匯入或核對。

在本機開完整主介面（需要 `requirements.txt` 的套件）：
```
python start_main_local.py                    # 有既有 .streamlit/secrets.toml 就用它；沒有就用本機測試替身
python start_main_local.py --mode standin     # 一定用替身
```
替身是同一支 `dashangdao.py`：登入碼隨機產生並印在終端機，不連資料庫，也不連外網。它只用來操作介面與驗證權限，**不是正式上線驗收**。
既有設定會連到你設定的資料庫；程式只檢查設定檔在不在，不讀也不印內容。
雲端部署的磁碟會隨重啟清空，所以要長期保存的匯入庫請用本機頁。

## 匯入
1. 選市場與來源方式。
2. 選檔案，可一次多個。需要比對鏡像時，在「選填」加上檔名為 `代號.csv` 的鏡像檔。
3. 按「① 預覽驗證」。這一步不寫檔，會列出日期範圍、列數、來源證據、拒收、與庫內的衝突，以及同批檔案的互相比對。
4. 看「按下匯入會處理的 N 列」，裡面逐檔逐列寫明是新增還是不變，可下載 CSV。
5. 按「② 匯入這 N 個檔案」才寫入。改過檔案或選項要重新預覽。

同一批檔案的比對（同一市場、代號、日期）：
| 情況 | 處理 |
|---|---|
| 值相同 | 只寫一次，後面的檔算「不變」 |
| 值不同 | 兩個檔都預設不匯入；確認哪個正確後勾選「改為匯入第 N 檔」。互相衝突的檔不能同時勾 |
| 整個檔內容相同 | 只匯入第一個 |
| 只差仟股、仟元的進位 | 不算衝突，保留先匯入的值（和庫內比對同一規則） |

匯入是逐檔寫入，不是整批一起成功或失敗。有檔案沒寫入時，結果會寫「部分成功」或「部分匯入」並逐檔列出；已寫入的檔不會自動撤回。

| 來源方式 | 標籤 | 用在 | 必填 |
|---|---|---|---|
| 官網人工下載 | `official_manual_download` | 你自己從證交所或櫃買網站下載的 CSV／XLSX | 下載頁網址 |
| 官方封存回應 | `official_archived_response` | 程式先前抓下並封存的 JSON，例如 R47 的 0050、2330 | 原 manifest.json 與它的位置 |
| 測試假檔 | `synthetic_parser_test` | 含 SYNTHETIC 標記的假檔 | 無 |

- 封存回應的網址、HTTP 狀態、抓取時間、列數取自原 manifest，和檔案的代號、年月、列數逐項核對，一項不符就整檔拒收。
- JSON 選成人工下載會被拒收，因為那是端點回應，不是網站下載檔。
- 同一天的值和庫內不同就整檔拒收，既有值不動。確定要更正，用 `official_import_r53.py import … --allow-replace --replace-reason "原因"`。

用 R47 真檔操作：解壓 `R47_validation_package.zip`，來源選「官方封存回應」，manifest 選 `raw/manifest.json`，位置填 `R47_validation_package.zip!/raw/manifest.json`，檔案選 `raw/raw/` 內的 0050、2330 檔。

## 上櫃公司行動（24 份年度表）
在「上櫃公司行動與未知項」分頁：選表別、年度、來源 → 選檔 → 「① 預覽年度表」→ 看讀到的事件 → 「② 匯入」→ 逐列看過後填核對者與說明 → 「③ 標為已核對」。
- 解析與檢查沿用 `tpex_actions_import_r53.py`：年度起訖不足、表別不符、代號或日期有疑問、重複列都會拒收。
- 檔內沒有的值顯示在「unknown 項」，不填 0。
- 測試假檔只進測試區，不改變官方 24 份的計數。
- 同一份已有不同內容的檔時不會覆寫；要更正用命令列的 `--allow-replace --replace-reason`。

## 匯入庫
預設在程式旁的 `research_import_store/`，可用環境變數 `RESEARCH_IMPORT_STORE` 改位置。
- `official/`、`synthetic_test/` 分開放；官方讀取函式讀不到假檔。
- 舊庫可以直接用，舊紀錄不改寫。同一個檔以前記成人工下載的，再匯入時只會提示，標籤維持原樣；要換成新標籤，請用新的匯入庫重新匯入。
- 沒有更新的 R54 以前程式讀不了含新標籤的庫，會停下來報錯。
- 匯入不會改正式策略、回測輸入或資料庫。

## 命令列
```
python official_import_r53.py import 0050_201901.json --store official_store --market TWSE --label official_archived_response \
  --archive-manifest raw/manifest.json --archive-location "R47_validation_package.zip!/raw/manifest.json"
```

## 限制
- 還沒有官網下載的 CSV／XLSX 真檔，也沒有櫃買真檔，這兩種只用假檔測過。
- 封存檔沒有官方簽章；原 manifest 沒記檔案雜湊，抓取時間是整批時間。
- 工具只能指出同批兩個檔的值不同，不能判斷哪一個正確。
- 預覽之後，匯入庫若被別的視窗改動，按下匯入時可能有檔案被拒收；結果會寫成部分成功。
- 在頁面預覽時就被拒收的年度表不會留下「解析失敗」紀錄；要留紀錄請用命令列匯入。
