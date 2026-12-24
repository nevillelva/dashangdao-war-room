"""R72-C：績效中心口徑說明須與面板一致（累計損益主欄與曲線已改扣成本）。須在含該面板改版的整合樹上成立。"""
import ui_hub

scope = next(p.scope for p in ui_hub.HUBS["績效中心"] if p.key == "lz_b5bc8cda")
ok = "扣成本" in scope and "曲線為帳面" not in scope
print(("PASS " if ok else "FAIL ") + "累計損益口徑說明為扣成本" + ("" if ok else f"  -> {scope}"))
raise SystemExit(0 if ok else 1)
