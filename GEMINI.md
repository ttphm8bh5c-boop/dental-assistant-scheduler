# Dental Assistant Scheduler — 專案開發與驗收鐵律

本專案為 Windows 原生 PySide6 + OR-Tools CP-SAT 牙科助理智慧排班系統。所有修改必須嚴格遵守下列不變量。

## 1. 診所固定休診、計診與求解硬規則

- **週日全天與週六晚診固定休診（永久禁排）**：
  - 任何新增、匯入、範本套用、Qt／Tk「復原」、手動補班與序列化載入路徑皆須透過 `is_clinic_slot_allowed()` / `validate_clinic_slot()` / `set_clinic_cancelled()` 防護；禁止重新啟用已停診的週日或週六晚診（週六早、午診仍須可正常復原）。
  - 保留「顯示與輸出過濾」vs「違規檢測」分層：`AppState.active_clinics(include_disallowed=False)` 預設過濾禁排時段（GUI、範本、`print_sheet.py` 皆受保護）；僅 `validate_locks()`、`check_manual_assignment()`、`evaluate_manual_clinic_assignment()` 與 `solve_schedule()` 以 `include_disallowed=True` 讀取，才能對記憶體誤注入的禁排項目回報衝突並強制歸空。
- **核心排班與配額公式（不可擅改）**：
  - 每週依**週日～週六**獨立結算，禁止跨週補償；標準目標每週 **12 診**（Ruby/Lily 預設 **10 診**）、四週期 **48 診**；單週最多工作 **5 天**（至少 1 天排休），**禁止單診日（除極端 1 診特例外至少 2 診）**、**禁止午休空班 AM+EVE**、**禁止連續兩天 3 診全天班**。
  - **單日上限 3 診（`HARD_DAILY_CLINIC_CAP = 3`）**與 **日 9h／週 40h 工時上限**一律為硬上限（納入跨月已排班與 16:30 合併口徑），同步套用於求解、鎖班、手動補班與替補候選。
  - 特休固定每日折抵 **2 診**；國定假日（排除教師節與小年夜，春節為除夕～初五）同週多個只折抵 **2 診**且假日週上限 **10 診**。
  - 16:30 交接（Dr.I PM 至 16:30 ＋ Dr.K PM 自 16:30 起）預設 `combined` 算 1 診、工時實算聯集分鐘。
  - 見習助理不得計入最低必要人力；完整開診判定同時納入 `min_staff`、`min_independent` 與 `designated_min_count`。
- **跨月國假與可排日規則細節**：
  - `resolve_holidays_for_week(state, week_key, adjacent_states)` 須跨月對稱解析，但內建 `TAIWAN_NATIONAL_HOLIDAYS` fallback **僅限於 `week_key` 接觸 `(state.year, state.month)` 時啟用**，避免在單月物件測試第 2/3 週期時誤塞非當月內建假日。
  - `min_one_avail_day` 必須尊重剩餘週配額與雙診日規則（`max_days_by_cap = 1 if rem_cap_wk == 1 else rem_cap_wk // 2`），且在 `trial` 模式未完整週或尚未排休（`len(open_avail_dates) > rem_mwd`）時略過。

## 2. 手動補班、即時同步與 UI 版面規範

- **補班排序與三頁即時同步**：
  - 手動補班清單（及週摘要排序）須讓**尚未補滿者自動置頂、補滿後自動下移**；`GapsTab` 缺口清單在手動補完後須自動消隱；「四週期彙總」排序必須先比 **各週缺額加總 `-shortfall`**（不得因他週超排抵銷淨差額而埋沒缺額），再比淨差額。
  - **三處週差額數字必須即時一致**：主畫面右上摘要徽章、`ScheduleTab` 週差額標籤、`GapsTab` KPI 皆須使用相同週次範圍並透過 `compute_shortfall_totals()` 計算；局部週（partial-week）結果僅統計實際已求解之目標週次。
  - 手動補班送出前必須經過 `evaluate_manual_clinic_assignment()` 結構化硬阻擋（攔截不上晚診、`can_evening=False`、未具備醫師資格、休假重疊、單日 3 診與 9h/40h 硬上限），同時保留超過週目標的合法 `+1` 補班；`rebuild_result_after_manual_edits(..., validate_assignments=True)` 提交前全量檢查硬規則。
- **固定按鈕配置（禁止擅自加回已移除按鈕）**：
  - **「本週助理摘要」區只保留單一 `➕ 手動補班` 按鈕**；已移除「確認／列印」按鈕。
  - **列印唯一入口固定在主畫面右上方 `🖨️ 預覽列印`**。
  - `GapsTab` 上方維持「表 1（門診缺口，較小）」、下方為「表 2（配額差額）」。

## 3. 持久化、匯出與執行緒安全

- `print_sheet.export_weeks_pdf(..., allow_stale=False)` 預設拒絕 `stale` 或 `unverified` 結果。
- `MainWindow.apply_manual_result()` 必須在 `save_current_state()` 成功後才算提交；寫入失敗時立即回滾狀態與畫面。
- Qt 與舊版 `ui/`（Tk）載入 `state.json` 失敗或遇到未知 `schema_version` 時，必須鎖定不自動覆寫損毀原檔，並統一共用 `finalized` 鎖定與禁排防護。
- `_SupercomputerSolveDialog` 必須保留「取消求解」按鈕並透過 `_solve_with_cancel()`（背景監視執行緒呼叫 `solver.StopSearch()`）在尚未找到首個解前即可中斷；`wait_for_solve()` 結束時須於 `finally` 釋放未設 parent 的 `QTimer` / `QEventLoop` 防止 Qt 子物件洩漏。

## 4. Windows 開發、測試與正式資料保護鐵律

- 一律使用專案虛擬環境 `.\.venv\Scripts\python.exe -B`（Windows PowerShell 5.1 語法使用 `;` 檢查 `$LASTEXITCODE`，勿用 `&&`）。
- **嚴禁設定 `QT_QPA_PLATFORM=offscreen`**（Windows 原生 Qt 直接執行測試）。
- **嚴禁將實檔 `data\state.json` 或 `data\default_doctor_schedule.json` 當成測試寫入目標**：任何會存檔、改版或求解寫回的測試皆須使用 `tempfile.TemporaryDirectory()`，跑完後可執行唯讀驗證確保 SHA-256 與筆數未受污染。
- **嚴禁強制終止使用者開啟中的桌面 `pythonw.exe` 視窗**；每次改版完成後須提醒使用者關閉舊視窗並從桌面捷徑 **`牙科助理智慧排班系統 v1.1.lnk`** 重啟。
