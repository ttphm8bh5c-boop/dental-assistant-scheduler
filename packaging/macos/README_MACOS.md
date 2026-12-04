# macOS 獨立 App（.app / .dmg）打包指南

這份專案已經完成 **macOS 原生 Qt 6 介面適配** 與 **Apple 規範圖示（`.icns` / `AppIcon.appiconset`）**，所有 Python 與依賴套件（PySide6、OR-Tools、openpyxl、Pillow）都會由 PyInstaller 直接封裝進獨立的 **`牙科助理智慧排班.app`** 內，使用者的 Mac **不需要安裝 Python**，拷貝過去點兩下即可使用。

---

## 1. 從 Windows 拷貝專案到 Mac

直接將整個 `dental assitant` 資料夾拷貝到 Mac 即可；若想省空間與時間，**可以略過 `.venv/` 資料夾**（那是 Windows 專用虛擬環境，Mac 上會自動重建 `.venv_mac`）。

---

## 2. 在 Mac 上請 Antigravity 幫您一鍵打包（推薦）

在 Mac 上打開 Antigravity 並開啟這個專案資料夾後，直接把下面這段話貼給它即可：

```text
請幫我把這個專案打包成可獨立執行、內含 Python 與所有依賴的 macOS .app 與 .dmg：
1. 直接執行 bash build_macos_app.command（如果我鑰匙圈有 Developer ID Application 憑證請自動使用 Hardened Runtime 簽章；若已設定 NOTARY_PROFILE 也請一併公證並 staple）。
2. 打包完成後，幫我驗證 .app 結構、codesign 簽章與開啟測試（確認資料儲存在 ~/Library/Application Support/牙科助理智慧排班/data）。
```

或者您也可以自己在 Mac 終端機執行（或在 Finder 直接點兩下 `build_macos_app.command`）：

```bash
chmod +x build_macos_app.command
./build_macos_app.command
```

---

## 3. 進階：使用您的付費 Apple Developer 帳號做「完全免警告」簽章與公證

`build_macos_app.command` 會**自動偵測**您 Mac 鑰匙圈裡的 `Developer ID Application` 憑證並套用 `packaging/macos/entitlements.plist`（Hardened Runtime）。

如果您希望使用者的 Mac **第一次點開完全不跳 Gatekeeper 警告**，只要在該台 Mac 執行過一次憑證儲存（設定 App 專用密碼）：

```bash
xcrun notarytool store-credentials "DENTAL_NOTARY" \
  --apple-id "您的AppleID信箱" \
  --team-id "您的TeamID" \
  --password "您的App專用密碼"
```

之後打包時帶上 `NOTARY_PROFILE` 就會自動完成簽章 + Apple 公證 + 裝訂（Staple）：

```bash
NOTARY_PROFILE="DENTAL_NOTARY" bash build_macos_app.command
```

---

## 4. 產出檔案與交付給使用者

打包完成後會在 `dist/` 目錄產生：
- `dist/牙科助理智慧排班.app`（獨立 App，內含 Python + PySide6 + OR-Tools）
- `dist/牙科助理智慧排班-macOS.dmg`（可直接傳給使用者，拖進「應用程式」即可使用）

> **資料儲存位置說明**：在 macOS 獨立 `.app` 模式下，排班資料與請假紀錄會安全儲存在 `~/Library/Application Support/牙科助理智慧排班/data/`，匯出的 Excel / PDF / HTML 預設存到桌面（`~/Desktop`），不會破壞 `.app` 簽章完整性。
