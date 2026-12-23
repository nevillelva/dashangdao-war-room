#!/usr/bin/env bash
# 【R53 建立、R54 修正】端到端示範。全部是 SYNTHETIC 假檔（代號 9999／9998），不是市場資料。
# 用法：PY=python OUT=輸出目錄 bash run_r53_demo.sh      （只需 Python 標準庫與 bash）
# 每步宣告預期結束碼：正常步驟只接受 0；故意拒收的步驟只接受指定的 2 或 3，而且輸出必須有匯入器自己印的「（結束碼 N）」，
# 因為 python 找不到腳本時也是 exit 2。任何一步不符，整體結束碼為 1；環境問題（目錄已存在、造檔失敗）也是非 0。
PY=${PY:-python3}; OUT=${OUT:?請設定 OUT}
case $OUT in /*) ;; *) OUT=$PWD/$OUT ;; esac                       # 相對路徑以呼叫者所在目錄為準
case $PY in /*) ;; */*) PY=$PWD/$PY ;; esac
cd "$(dirname "$0")" || exit 1
S=$OUT/store; FX=$OUT/fixtures; L=synthetic_parser_test; P=$S/synthetic_test/prices/TWSE_9999.csv
[ -e "$S" ] && { echo "$S 已存在，請換一個空目錄"; exit 1; }
[ -f data/twse_calendar_2019_2026.csv ] || { echo "缺休市日曆 data/twse_calendar_2019_2026.csv；示範結果：失敗"; exit 1; }
mkdir -p "$OUT/steps" "$OUT/synthetic_mirror" || exit 1
"$PY" make_synthetic_fixtures_r53.py --out "$FX" >/dev/null || { echo "產生假檔失敗；示範結果：失敗"; exit 1; }
N=0; BAD=0; SEC=
printf 'step\texpected\tactual\tok\tsection\tcommand\n' > "$OUT/steps.tsv"
sec() { SEC=$1; echo "== $1"; }
run() {          # run 預期結束碼 命令…
  local want=$1 rc ok=符合 log; shift
  N=$((N + 1)); log=$OUT/steps/$(printf %02d "$N").txt
  echo; echo "\$ $*"
  "$@" > "$log" 2>&1; rc=$?
  cat "$log"
  [ "$rc" -eq "$want" ] || ok=不符合
  if [ "$want" -ne 0 ] && ! grep -q "（結束碼 $want）" "$log"; then ok=不符合; echo "（輸出沒有匯入器的「結束碼 $want」，不是預期的拒收）"; fi
  [ "$ok" = 符合 ] || BAD=$((BAD + 1))
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$N" "$want" "$rc" "$ok" "$SEC" "$*" >> "$OUT/steps.tsv"
  echo "[exit $rc，預期 $want：$ok]"
}
printf 'date,symbol,market,open,high,low,close,volume,value,source\n2024-01-02,9999,TWSE,100.00,101.50,99.00,100.50,1234000,123400000,SYNTHETIC_mirror\n2024-01-03,9999,TWSE,100.50,102.00,100.00,100.90,2000500,202050500,SYNTHETIC_mirror\n' > "$OUT/synthetic_mirror/9999.csv"
I=("$PY" official_import_r53.py); A=("$PY" tpex_actions_import_r53.py)
sec "1 上市單月 CSV：先驗證，再匯入，並與假鏡像分欄比對"
run 0 "${I[@]}" validate "$FX/SYNTHETIC_TWSE_month_9999_11301.csv" --market TWSE --label $L
run 0 "${I[@]}" import "$FX/SYNTHETIC_TWSE_month_9999_11301.csv" --store "$S" --market TWSE --label $L --mirror-dir "$OUT/synthetic_mirror"
run 0 cp "$P" "$OUT/price_after_first_import.csv"
sec "2 同一檔再匯入：不重寫"
run 0 "${I[@]}" import "$FX/SYNTHETIC_TWSE_month_9999_11301.csv" --store "$S" --market TWSE --label $L
run 0 cmp "$P" "$OUT/price_after_first_import.csv"
sec "3 同日不同價：拒絕覆寫"
run 3 "${I[@]}" import "$FX/SYNTHETIC_TWSE_conflict_9999_11301.csv" --store "$S" --market TWSE --label $L
run 0 cmp "$P" "$OUT/price_after_first_import.csv"
sec "4 錯欄：整檔拒收"
run 3 "${I[@]}" import "$FX/SYNTHETIC_TWSE_wrong_column.csv" --store "$S" --market TWSE --label $L
sec "5 重複、錯日期、高低價矛盾、錯數字：逐列拒收（另一個空庫）"
run 2 "${I[@]}" import "$FX/SYNTHETIC_TWSE_bad_rows.csv" --store "$OUT/store_bad_rows" --market TWSE --label $L
sec "6 假檔冒充官方：拒收"
run 3 "${I[@]}" import "$FX/SYNTHETIC_TWSE_month_9999_11301.csv" --store "$S" --market TWSE --label official_manual_download --source-page https://www.twse.com.tw/
sec "7 上櫃單日 CSV（股／元）與單月 XLSX（仟股／仟元）"
run 0 "${I[@]}" import "$FX/SYNTHETIC_TPEx_day_1130102.csv" --store "$S" --market TPEx --label $L
run 0 "${I[@]}" import "$FX/SYNTHETIC_TPEx_month_9998_11301.xlsx" --store "$OUT/store_xlsx" --market TPEx --label $L
sec "8 上櫃公司行動：假檔只進測試區；官方 24 份仍是待人工檔案"
run 0 "${A[@]}" import "$FX/SYNTHETIC_TPEx_exDailyQ_2024.csv" --key exDailyQ_2024 --store "$S" --label $L
run 0 "${A[@]}" status --store "$S" --out "$OUT/tpex_status"
sec "9 匯入紀錄與價格檔（official_* 與 mirror_* 分欄）"
run 0 "${I[@]}" list --store "$S"
run 0 cat "$P"
run 0 cat "$S/synthetic_test/tpex_actions/events.csv"
sec "10 結果頁（由實際輸出檔產生，並逐項核對內容）"
run 0 "$PY" build_demo_page_r54.py --out "$OUT"
echo
if [ "$BAD" -eq 0 ]; then R=通過; else R=失敗; fi
echo "步驟 $N、符合 $((N - BAD))、不符合 $BAD；示範結果：$R"
[ "$BAD" -eq 0 ]
