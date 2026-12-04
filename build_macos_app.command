#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
ROOT_DIR="$(pwd)"
APP_NAME="牙科助理智慧排班.app"
APP_PATH="$ROOT_DIR/dist/$APP_NAME"
DMG_PATH="$ROOT_DIR/dist/牙科助理智慧排班-macOS.dmg"
ENTITLEMENTS="$ROOT_DIR/packaging/macos/entitlements.plist"
SPEC_FILE="$ROOT_DIR/packaging/macos/DentalScheduler.spec"
REQ_FILE="$ROOT_DIR/packaging/macos/requirements-mac.txt"
VENV_DIR="$ROOT_DIR/.venv_mac"

echo "============================================================"
echo " 牙科助理智慧排班 — macOS 獨立 .app / .dmg 自動打包工具"
echo "============================================================"

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "❌ 此腳本必須在 macOS 上執行。"
  exit 1
fi

# 1. 尋找 Python 3.10–3.13
PYTHON_BIN=""
for candidate in python3.12 python3.11 python3.13 python3; do
  if command -v "$candidate" >/dev/null 2>&1; then
    if "$candidate" -c "import sys; exit(0 if (3, 10) <= sys.version_info[:2] <= (3, 13) else 1)" >/dev/null 2>&1; then
      PYTHON_BIN="$(command -v "$candidate")"
      break
    fi
  fi
done

if [[ -z "$PYTHON_BIN" ]]; then
  echo "❌ 找不到 Python 3.10–3.13。"
  echo "請先安裝（建議 Homebrew）：brew install python@3.12"
  exit 1
fi

echo "✅ 使用 Python: $PYTHON_BIN ($($PYTHON_BIN --version))"

# 2. 建立 / 更新 macOS 專用虛擬環境
if [[ ! -d "$VENV_DIR" ]]; then
  echo "📦 建立隔離虛擬環境 .venv_mac ..."
  "$PYTHON_BIN" -m venv "$VENV_DIR"
fi

if command -v uv >/dev/null 2>&1; then
  echo "⚡ 使用 uv 安裝 macOS 依賴套件 ..."
  uv pip install --python "$VENV_DIR/bin/python" -r "$REQ_FILE"
else
  echo "📦 使用 pip 安裝 macOS 依賴套件 ..."
  "$VENV_DIR/bin/python" -m pip install --upgrade pip
  "$VENV_DIR/bin/python" -m pip install -r "$REQ_FILE"
fi

# 3. 偵測 Apple Developer ID 憑證（有付費帳號時自動啟用 Hardened Runtime 簽章）
DETECTED_ID="${CODESIGN_IDENTITY:-}"
if [[ -z "$DETECTED_ID" ]]; then
  DETECTED_ID="$(security find-identity -v -p codesigning 2>/dev/null | awk -F'"' '/Developer ID Application:/ {print $2; exit}')"
fi

export CODESIGN_IDENTITY="$DETECTED_ID"

# 4. 執行 PyInstaller 打包成獨立 .app（內含 Python + PySide6 + OR-Tools + openpyxl + Pillow）
echo "🔨 開始使用 PyInstaller 封裝 $APP_NAME ..."
rm -rf "$ROOT_DIR/build" "$APP_PATH" "$DMG_PATH"
"$VENV_DIR/bin/pyinstaller" --clean --noconfirm "$SPEC_FILE"

if [[ ! -d "$APP_PATH" ]]; then
  echo "❌ 找不到產出的 $APP_PATH"
  exit 1
fi

# 5. 簽章（優先 Developer ID Application + Hardened Runtime；否則使用 Ad-hoc 簽章）
if [[ -n "$DETECTED_ID" ]]; then
  echo "🔐 偵測到開發者憑證：$DETECTED_ID"
  echo "🔏 正在進行由內而外（bottom-up）Hardened Runtime 簽章 ..."
  find "$APP_PATH/Contents" -type f \( -name "*.so" -o -name "*.dylib" \) -print0 | xargs -0 -I {} codesign --force --timestamp --options runtime --sign "$DETECTED_ID" "{}"
  find "$APP_PATH/Contents/Frameworks" -type d -name "*.framework" -print0 2>/dev/null | xargs -0 -I {} codesign --force --timestamp --options runtime --sign "$DETECTED_ID" "{}" || true
  codesign --force --deep --timestamp --options runtime --entitlements "$ENTITLEMENTS" --sign "$DETECTED_ID" "$APP_PATH"
else
  echo "ℹ️ 未偵測到 Developer ID Application 憑證，改用本地 Ad-hoc 簽章 ..."
  codesign --force --deep --sign - "$APP_PATH"
fi

echo "🔎 驗證 .app 簽章完整性 ..."
codesign --verify --deep --strict --verbose=2 "$APP_PATH"

# 6. 建立可拖曳安裝的 .dmg
echo "💿 正在封裝 $DMG_PATH ..."
STAGING_DIR="$(mktemp -d)"
trap 'rm -rf "$STAGING_DIR"' EXIT
cp -R "$APP_PATH" "$STAGING_DIR/"
ln -s /Applications "$STAGING_DIR/Applications"
hdiutil create -volname "牙科助理智慧排班" -srcfolder "$STAGING_DIR" -ov -format UDZO "$DMG_PATH" >/dev/null

if [[ -n "$DETECTED_ID" ]]; then
  codesign --force --timestamp --sign "$DETECTED_ID" "$DMG_PATH"
fi

# 7. 若有設定 NOTARY_PROFILE，自動送交 Apple 公證並裝訂 (Staple)
if [[ -n "${NOTARY_PROFILE:-}" && -n "$DETECTED_ID" ]]; then
  echo "☁️ 正在送交 Apple Notarization（Profile: $NOTARY_PROFILE）..."
  xcrun notarytool submit "$DMG_PATH" --keychain-profile "$NOTARY_PROFILE" --wait
  xcrun stapler staple "$DMG_PATH"
  xcrun stapler staple "$APP_PATH" || true
  echo "✅ Apple 公證與裝訂完成！使用者的 Mac 可直接雙擊開啟無任何警告。"
elif [[ -n "$DETECTED_ID" ]]; then
  echo ""
  echo "💡 提示：您已有 Developer ID 憑證！若要一併完成 Apple 公證（讓別台 Mac 零警告開啟），"
  echo "   先執行一次：xcrun notarytool store-credentials \"DENTAL_NOTARY\" --apple-id <信箱> --team-id <TeamID> --password <App專用密碼>"
  echo "   再執行：NOTARY_PROFILE=\"DENTAL_NOTARY\" bash build_macos_app.command"
fi

echo ""
echo "🎉 打包完成！"
echo "   App：$APP_PATH"
echo "   DMG：$DMG_PATH"
if [[ -z "$DETECTED_ID" ]]; then
  echo "   ⚠️ 未經 Apple 公證的 App 在別台 Mac 首次開啟時，請對 App 按右鍵 → 打開（或執行 xattr -cr）。"
fi
