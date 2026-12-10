# 實體 HID 手把支援經驗總結（IINE Avant T1）

本文件記錄 IINE Avant T1 接入本專案時的問題、根因與最終解法，供日後維護或其他類似 HID 手把參考。

---

## 1. 裝置識別

| 項目 | 值 |
|------|-----|
| 商品名稱 | IINE Avant T1 |
| USB VID / PID | `0x0079` / `0x181c` |
| Windows 裝置管理員 | HID-compliant game controller |
| 製造商 / 產品字串 | SHANWAN · **Android Gamepad** |
| SDL GameController 名稱 | **STK-7024X** |
| pygame 顯示名稱 | IINE Avant T1 |

**重點：** 此手把**不是** XInput 裝置，也**不是** Switch Pro；在系統裡不會出現在 XInput 槽位 0–3，因此僅依 `XInputGetState` 的舊路徑**完全收不到輸入**。

---

## 2. 架構：兩條輸入後端

```
實體手把
    ├─ XInput 相容（Xbox / BetterJoy 包裝後）→ core/physical_gamepad.py
    └─ HID / DirectInput（IINE 等）        → core/physical_gamepad_sdl.py
                                              ↑
                         core/physical_gamepad_factory.py 自動選擇
```

啟動模擬時，`create_physical_gamepad_listener()` 會：

1. 掃描 SDL 可見的**非虛擬** GameController（排除 ViGEm 的 Xbox 360）
2. 若有 IINE 等 HID → 使用 **SDL-GameController** 後端
3. 否則退回 **XInput** 後端

側邊欄「實體手把」應顯示類似：`已偵測 HID：IINE Avant T1（啟動後以 SDL 讀取）`。

**依賴：** `pygame>=2.5.0`（見 `requirements.txt`）。

---

## 3. 為什麼不能用手寫「任天堂按鈕索引表」

曾嘗試依 Switch Pro 的 SDL 按鈕順序（b4=Select、b9=LB…）映射 IINE，結果**肩鍵、-/+、L3/R3 全错位**。

實測 IINE 的 `get_mapping()` 為：

```text
a:b0   b:b1   x:b3   y:b4
back:b10   start:b11
leftshoulder:b6   rightshoulder:b7
leftstick:b13   rightstick:b14
lefttrigger:b8   righttrigger:b9   （板機為數位按鈕，非類比軸）
leftx:a0   lefty:a1   rightx:a3   righty:a4
dpup/dpdown/dpleft/dpright → hat0
```

與 Switch Pro 標準配置**完全不同**，因此：

- **數位鍵：** 使用 `pygame.CONTROLLER_BUTTON_*` 語意 API（由 SDL GameController DB 轉換），**不要**手寫 raw `joystick` 按鈕索引。
- **環境變數：** 啟動 pygame 前設定 `SDL_GAMECONTROLLER_USE_BUTTON_LABELS=0`，以**物理位置**讀 ABXY（底/右/左/頂），與專案 `BTN_SOUTH` 等事件碼一致。

---

## 4. 預設設定檔（虛擬鍵映射）

| 預設檔 | 適用情境 |
|--------|----------|
| `presets/iine_avant_t1.json` | **IINE Avant T1 / STK-7024X**（HID 直連） |
| `presets/switch_pro.json` | Switch Pro 經 **BetterJoy / Steam XInput** |
| `presets/xbox360.json` | 原生 Xbox XInput 直通 |

IINE 使用者請載入 **「IINE Avant T1」**，不要載入 Switch Pro。

虛擬映射語意（與 `profile_manager` 內建一致）：

- 實體**位置**對齊 Xbox 虛擬手把畫面提示：底→A、右→B、左→X、頂→Y
- L/R、Back/Start、L3/R3、十字鍵、板機：**直通**

`physical_bindings` JSON 結構不變；`InputMapper` 無需修改。

---

## 5. 搖桿校正（最終成功配置）

### 問題現象

- 順時針畫圈 → 虛擬輸出逆時針（X/Y 相對符號不一致）
- 單獨對某軸取負會修好一邊、弄壞另一邊

### 正確做法

1. 依 SDL `get_mapping()` 從**原始軸**讀取：`leftx=a0`、`lefty=a1`、`rightx=a3`、`righty=a4`
2. 套用 **8% 死區**（`_STICK_DEADZONE`）
3. 轉成 `AnalogState` 慣例：**+X 右、+Y 上**（與 XInput / `physical_gamepad.py` 相同）
4. IINE / STK-7024X 使用 `_STK7024X_STICKS`：

```python
# core/physical_gamepad_sdl.py
_STK7024X_STICKS = _StickCalibration(lx=1.0, ly=-1.0, rx=1.0, ry=-1.0)
```

| 軸 | 乘數 | 說明 |
|----|------|------|
| left_x / right_x | `+1` | SDL 右推為正 |
| left_y / right_y | `-1` | SDL 上推為負，取負後對齊 +Y 上 |

左右搖桿**使用相同規則**；左搖桿先調通後，將 `ry` 從 `+1` 改為 `-1` 與 `ly` 一致，右搖桿即正確。

**不要**混用 `controller.get_axis()` 與手動對 raw 軸取負；統一走 `_read_stick_axes()`。

---

## 6. 資料流（端到端）

```mermaid
flowchart LR
  IINE[IINE HID STK-7024X]
  SDL[SdlPhysicalGamepadListener]
  EVT[PhysicalEvent / AnalogState]
  MAP[profiles physical_bindings]
  IM[InputMapper]
  VG[ViGEm 虛擬手把]

  IINE --> SDL
  SDL --> EVT
  MAP --> IM
  EVT --> IM
  IM --> VG
```

1. SDL 產生標準事件碼（`BTN_SOUTH`、`DPAD_UP`…）
2. `profiles.json` / 預設決定對應虛擬鍵（`A`、`LB`…）
3. 模擬執行中變更映射 → `_on_bindings_changed()` → `reload_physical_bindings()`

---

## 7. 除錯檢查清單

| 症狀 | 可能原因 |
|------|----------|
| 完全無輸入 | 手把是 HID 但未裝 pygame；或程式只讀到 ViGEm 虛擬 XInput 槽位 |
| 按鍵錯位、多鍵對調 | 用手寫 raw 索引；或載錯預設（Switch Pro 用於 IINE） |
| 搖桿順逆時針相反 | X/Y 符號混用；應統一用 `_read_stick_axes()` |
| 單邊搖桿上下反 | 該側 Y 乘數與另一側不一致；對齊 `_StickCalibration` |
| 板機無反應 | STK-7024X 板機在 `b8`/`b9`；已由 `_trigger_from_mapping()` 處理 |

### 快速診斷指令

```powershell
python -c "
import os
os.environ['SDL_GAMECONTROLLER_USE_BUTTON_LABELS']='0'
os.environ['SDL_JOYSTICK_HIDAPI']='1'
import pygame
from pygame._sdl2 import controller as ctl
pygame.init(); ctl.init()
for i in range(ctl.get_count()):
    if ctl.is_controller(i):
        c = ctl.Controller(i)
        print(i, c.name, c.as_joystick().get_name())
        print(c.get_mapping())
"
```

---

## 8. 新增其他 HID 手把時

1. 用上方指令確認 `sdl_name` 與 `get_mapping()`
2. 若按鍵錯位：優先依賴 GameController 語意 API，必要時才擴充裝置專用邏輯
3. 若搖桿錯位：在 `_stick_calibration_for()` 新增裝置名稱條件與 `_StickCalibration` 乘數
4. 新增 `presets/<device>.json`，並在說明中註明**不適用**哪些其他預設
5. 實測：八方向、順時針畫圈、板機、十字鍵

---

## 9. 相關原始碼

| 檔案 | 職責 |
|------|------|
| `core/physical_gamepad_factory.py` | 選擇 SDL / XInput、側邊欄探測 |
| `core/physical_gamepad_sdl.py` | HID 輪詢、按鍵語意、搖桿校正 |
| `core/physical_gamepad.py` | XInput 輪詢（ViGEm 相容手把） |
| `core/mapper.py` | 事件碼 → 虛擬手把輸出 |
| `presets/iine_avant_t1.json` | IINE 虛擬鍵映射預設 |
| `ui/app_window.py` | 啟動模擬、`_reload_all_bindings()` |

---

*最後驗證：IINE Avant T1，左右搖桿與全按鍵映射正常（2026）。*
