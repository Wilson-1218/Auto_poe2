# Auto_poe2 — AI Agent 技術總結文檔

> 本文件面向 AI 開發代理（Coding Agent）。  
> 目的：讓接手的 Agent 快速理解整個專案的架構、模組職責、庫依賴、設計慣例，以及過去踩過的坑。

---

## 1. 專案概述

**虛擬手把模擬器**，以 Path of Exile 2（POE2）遊戲為使用情境。  
核心功能：
- 將**鍵盤按鍵** / **實體手把按鈕**映射到 **ViGEm 虛擬 Xbox 360 手把**
- 透過 **JSON 巨集腳本**自動執行複雜按鈕序列
- **自動跟隨**：即時分析遊戲小地圖 → A* 路徑計算 → 控制左搖桿移動角色

**當前版本**：Phase 5（全功能完成）  
**入口點**：`main.py` → `AppWindow()`  
**設定儲存**：`config/profiles.json`（JSON，UTF-8）

---

## 2. 目錄結構與模組職責

```
Auto_poe2/
├── main.py                         # 入口點，僅建立 AppWindow 並 mainloop()
├── start.bat                       # 一鍵啟動腳本
├── PROJECT_STATE.md                # 人類可讀的歷史進度記錄
├── AGENT_CONTEXT.md                # ← 本文件
│
├── config/
│   └── profiles.json               # 持久化設定（自動生成，首次執行建立）
│
├── macros/
│   ├── sample_macro.json           # 巨集格式範例
│   └── 1.json                      # 使用者自訂巨集
│
├── core/                           # 硬體抽象層與基礎設施
│   ├── constants.py                # 按鍵名稱 ↔ vgamepad 常數的雙向映射表
│   ├── gamepad_manager.py          # 建立/管理 VX360Gamepad 實例
│   ├── hotkey_manager.py           # 全局熱鍵（keyboard 庫）封裝
│   ├── mapper.py                   # 鍵盤 + 實體手把 → 虛擬手把映射引擎
│   ├── physical_gamepad.py         # Windows XInput ctypes 輪詢實體手把
│   └── profile_manager.py         # 讀寫 config/profiles.json
│
├── automation/                     # 自動化執行引擎
│   ├── macro_engine.py             # JSON 巨集腳本解析 + 背景執行緒執行
│   └── follow_controller.py       # 自動跟隨主控制器（分析→路徑→搖桿輸出）
│
├── ai/
│   └── pathfinder.py               # A* 路徑計算（pathfinding 庫封裝）
│
├── vision/
│   ├── minimap_analyzer.py         # 小地圖螢幕截圖分析（mss + OpenCV）
│   └── extract_templates_from_ref.py  # 一次性工具：從截圖提取模板圖
│
└── ui/
    ├── app_window.py               # 主視窗（~2400 行，CustomTkinter）
    └── macro_editor.py             # 巨集 JSON 視覺化編輯器面板
```

---

## 3. 依賴庫與用途

### 3.1 外部 pip 套件

| 套件 | 用途 | 注意事項 |
|------|------|----------|
| `vgamepad` | 建立並控制虛擬 Xbox 360 / DS4 手把 | 需要 ViGEm Bus Driver（系統層） |
| `customtkinter` | 現代化 Tkinter GUI 框架 | 縮寫 `ctk`；主題用 `set_appearance_mode` |
| `keyboard` | 全局鍵盤 hook（非 focus 下也能監聽） | **需要系統管理員權限**；`keyboard.add_hotkey` 可設 suppress=True |
| `opencv-python` (`cv2`) | 小地圖圖像分析：HSV 色域遮罩、模板比對、形態學操作 | `cv2.cvtColor(img, cv2.COLOR_BGR2HSV)` |
| `mss` | 快速螢幕截圖 | **thread-local 設計**，`mss.mss()` 必須在使用執行緒內建立，不可跨執行緒傳遞 |
| `Pillow` (`PIL`) | OpenCV numpy array → tkinter PhotoImage | `Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))` |
| `pathfinding` | A* / BFS 路徑計算 | `AStarFinder`, `Grid`, `DiagonalMovement`；Grid 每次規劃前需重建或 `cleanup()` |
| `numpy` | 圖像矩陣操作（與 cv2 配合） | 通常隨 cv2 安裝 |

### 3.2 標準庫（關鍵用法）

| 模組 | 用途 |
|------|------|
| `threading` | `Thread`, `Event`（stop/pause 信號）；背景執行巨集、跟隨控制器 |
| `tkinter` (`tk`) | 低階 Canvas（debug 視窗）、`after()` 執行緒安全 UI 更新 |
| `json` | 設定檔及巨集腳本讀寫 |
| `pathlib.Path` | 跨平台路徑操作（設定檔位置以 `__file__` 定位） |
| `ctypes` | Windows XInput API 直接呼叫（`physical_gamepad.py`） |
| `dataclasses` | `MacroAction`, `MacroScript`, `MinimapState`, `FollowState`, `ButtonBinding`, `StickBinding` |
| `math` | 距離計算（自動跟隨到達判斷）、EMA 平滑 |
| `time` | 巨集 sleep 精度控制 |

### 3.3 系統依賴

- **ViGEm Bus Driver**：必須安裝，`vgamepad` 才能建立虛擬手把  
  下載：https://github.com/ViGEm/ViGEmBus/releases/latest  
- **管理員權限**：`keyboard` 庫全局 hook 在多數 Windows 場景需要提升權限

---

## 4. 核心架構說明

### 4.1 啟動流程

```
main.py
  └─ AppWindow.__init__()
       ├─ ProfileManager.load()         # 讀取 config/profiles.json
       ├─ GamepadManager(count=2)        # 建立 2 個虛擬手把（延遲初始化，模擬啟動時才建立）
       ├─ InputMapper(manager)           # 鍵盤 hook 準備（尚未啟動）
       ├─ PhysicalGamepadListener()     # 實體手把輪詢準備
       ├─ HotkeyManager()               # 熱鍵管理器
       └─ _build_ui()                   # 建立所有分頁 UI
```

**模擬啟動（"開始模擬" 按鈕）**：
1. `GamepadManager.start()` → 建立 ViGEm 虛擬手把
2. `InputMapper.start()` → 啟動 keyboard hook
3. `_reload_all_bindings()` → 從 ProfileManager 讀取綁定，載入 InputMapper
4. `_register_all_hotkeys()` → 巨集熱鍵 + F9（自動跟隨）

### 4.2 資料流：鍵盤 → 虛擬手把

```
keyboard 事件 (background thread)
  └─ InputMapper._on_keyboard_event()
       ├─ 按鍵在 _bindings (ButtonBinding)?
       │    └─ gamepad.press_button() / release_button()
       └─ 按鍵在 _stick_bindings (StickBinding)?
            └─ _compute_ls() → _apply_stick()
                 └─ gamepad.joystick_move(x, y)
```

### 4.3 自動跟隨執行緒架構

```
UI Thread                     Background Thread (FollowController._loop)
    │                                │
    │ _toggle_follow()               │
    │ → FollowController.start()     │
    │                                ├─ MinimapAnalyzer（在此執行緒建立 mss！）
    │                                ├─ analyze() → MinimapState
    │                                ├─ _find_path() → A* 路徑
    │                                ├─ _compute_stick() → (sx, sy)
    │                                ├─ gamepad.joystick_move(sx, sy)
    │                                └─ after(0, _update_ui_from_thread)
    │                                        │
    │ ← tk.after() callback ────────────────┘
    └─ 更新 Label / Canvas（偵錯視窗）
```

**重要**：mss 的 `mss()` 物件必須在其使用的執行緒內建立（thread-local）。  
`MinimapAnalyzer` 在 `FollowController._loop()` 內部建立，並在 `try...finally` 中 `analyzer.close()`。

### 4.4 設定持久化結構（profiles.json）

```json
{
  "controllers": [
    {
      "id": 0,
      "name": "Controller 1",
      "bindings": [{"key": "w", "button": "D-PAD UP"}, ...],
      "physical_bindings": [{"physical_button": "BTN_SOUTH", "button": "A"}, ...]
    },
    {
      "id": 1,
      "name": "Controller 2",
      "bindings": [
        {"key": "up",    "button": "LS UP"},
        {"key": "down",  "button": "LS DOWN"},
        {"key": "left",  "button": "LS LEFT"},
        {"key": "right", "button": "LS RIGHT"},
        {"key": "num 1", "button": "A"},
        {"key": "num 2", "button": "B"}
      ],
      "physical_bindings": []
    }
  ],
  "macro_hotkeys": {
    "global_stop": "f9",
    "slot_0": "f1",
    "slot_1": "f2"
  },
  "macro_scripts": {
    "slot_0": "C:/path/to/macro.json"
  },
  "follow_settings": {
    "controller": 1,
    "stop_distance": 25.0,
    "stick_magnitude": 1.0,
    "invert_y": false,
    "wall_margin_px": 5,
    "debug_mode": false
  }
}
```

---

## 5. 關鍵模組深度說明

### 5.1 `core/constants.py`

定義兩套映射：
- `BUTTON_NAME_TO_CONST`: `str → vg.XUSB_BUTTON`（用於 JSON/UI → vgamepad）
- `BUTTON_CONST_TO_NAME`: `vg.XUSB_BUTTON → str`（反向，讀設定時還原）
- `STICK_NAME_TO_AXIS`: `{"LS UP": ("LS_Y", +1.0), ...}`（搖桿方向鍵）
- `BUTTON_NAMES`: 所有可選按鍵名稱清單（UI 下拉選單的 `values`）

**新增按鍵支援時**，三個地方都要更新：`BUTTON_DISPLAY_NAMES`、`STICK_NAME_TO_AXIS`、`BUTTON_NAMES`。

### 5.2 `core/mapper.py`

`InputMapper` 同時處理兩種輸入：

| 類型 | 資料結構 | 更新方式 |
|------|---------|---------|
| 按鍵 → 數位按鈕 | `_bindings: dict[str, ButtonBinding]` | `reload_bindings()` |
| 按鍵 → 搖桿軸 | `_stick_bindings: dict[str, StickBinding]` | `reload_stick_bindings()` |

搖桿狀態追蹤：`_held_stick: set[str]`（目前按下的搖桿鍵），每次按下/釋放後呼叫 `_compute_ls()` 重算並 `_apply_stick()`。

`paused.setter` 會同時重置所有搖桿輸出（避免暫停時搖桿卡在某方向）。

### 5.3 `vision/minimap_analyzer.py`

**小地圖截圖區域**（`CAPTURE_REGION`）：
```python
{"top": 10, "left": 1562, "width": 344, "height": 251}
```
→ 實際對應螢幕座標 `(1562, 10)` 至 `(1906, 261)`

**顏色偵測**（HSV）：

| 目標 | 顏色 | HSV Lower | HSV Upper |
|------|------|-----------|-----------|
| Self（自己） | 純綠 #00FF00 | (55, 200, 200) | (65, 255, 255) |
| Target（跟隨目標） | 純洋紅 #FF00FF | (140, 200, 200) | (160, 255, 255) |
| Wall（牆壁） | 亮黃色 | (20, 150, 150) | (35, 255, 255) |

**PositionTracker**（位置追蹤器）：
- EMA 平滑（alpha=0.4）
- Jump filter（最大位移閾值）+ 確認幀機制
- Occlusion memory：連續遺失 N 幀後使用最後記憶位置，超過上限才清除

### 5.4 `ai/pathfinder.py`

A* 路徑計算流程：
1. 接收 `wall_mask`（numpy bool array，True=可走）
2. 對 wall_mask 做膨脹（`wall_margin_px`），縮小可走區域
3. 縮放到較小的 Grid（避免計算過慢）
4. 呼叫 `AStarFinder(DiagonalMovement.only_when_no_obstacle)`
5. 失敗時重試（不用 margin），仍失敗返回空列表

**Grid 每次規劃前必須重新建立或呼叫 `grid.cleanup()`**，否則路徑狀態殘留。

### 5.5 `automation/follow_controller.py`

`FollowState` dataclass 欄位：
- `status`: 狀態文字（IDLE / RUNNING / STOPPED / TARGET_LOST 等）
- `self_pos`, `target_pos`: 當前偵測到的座標（可為 None）
- `path`: 路徑節點列表
- `path_margin`: A* 實際使用的 margin（0 = 降級使用無 margin）
- `fps`: 當前處理幀率

### 5.6 `ui/app_window.py`

**字體常數**（全文件統一使用）：
```python
FONT_TITLE = ("Microsoft JhengHei", 18, "bold")  # 大標題、啟動按鈕
FONT_BODY  = ("Microsoft JhengHei", 14)           # 一般 Label、Button、Tab
FONT_MONO  = ("Consolas", 14)                     # 座標、熱鍵、巨集清單
```

**執行緒安全 UI 更新**：背景執行緒絕對不能直接操作 tkinter Widget，統一用：
```python
self.after(0, lambda: self._some_ui_method(data))
```

**偵錯視窗**（自動跟隨）：
- 只在 `self._follow_debug_var.get()` 為 True 時開啟
- 用 `tk.Toplevel` 建立，`wm_attributes("-topmost", True)`
- 關閉視窗（`WM_DELETE_WINDOW`）只關視窗，不停止跟隨
- 停止跟隨時才呼叫 `_close_follow_debug_win()`

---

## 6. 巨集 JSON 格式規範

```json
{
  "name": "巨集名稱",
  "description": "說明文字",
  "loop": false,
  "controller": 0,
  "actions": [
    {"type": "press",   "button": "A",    "duration": 0.1},
    {"type": "release", "button": "A"},
    {"type": "move_ls", "x": 0.0, "y": 1.0, "duration": 2.0},
    {"type": "wait",    "duration": 1.0}
  ]
}
```

Action 類型：`press` / `release` / `move_ls` / `move_rs` / `trigger_lt` / `trigger_rt` / `wait`

---

## 7. 開發經驗與已知陷阱

### 7.1 mss 跨執行緒問題（已解決）

**問題**：`mss.mss()` 使用 thread-local 儲存，在主執行緒建立後傳到子執行緒使用會拋出：
```
AttributeError: '_thread_local' object has no attribute '...'
```
**解法**：在 `FollowController._loop()` 開頭建立 `MinimapAnalyzer`（含 mss），在 `try...finally` 中 `analyzer.close()`。

### 7.2 A* Grid 狀態殘留（已解決）

**問題**：`pathfinding.Grid` 路徑計算後節點被標記為 visited，下次規劃時無法找到路徑。  
**解法**：每次呼叫前執行 `grid.cleanup()` 或重新建立 Grid 物件。

### 7.3 牆壁膨脹順序（已解決）

**問題**：在像素空間膨脹 wall_mask 後再縮放，導致窄走廊被完全封閉。  
**解法**：先縮放到 Grid 空間，再用 `margin_cells = round(wall_margin_px / scale)` 在格子空間膨脹。  
同時在起/終點強制清出 `clear_r` 半徑的可走格，防止 A* 無法起步。

### 7.4 tkinter 不允許跨執行緒操作

**問題**：直接在非 UI 執行緒呼叫 `label.configure()` 會導致隨機 crash 或行為異常。  
**解法**：所有來自背景執行緒的 UI 更新，都透過 `widget.after(0, callback)` 排進 UI 事件迴圈。

### 7.5 keyboard 庫熱鍵衝突

- 同一按鍵不能用 `add_hotkey` 登記兩次（不會報錯但行為不定）
- 每次重新載入設定前必須先 `_unregister_all_hotkeys()` 清除舊登記
- `suppress=True` 會攔截鍵盤事件，在遊戲中使用時需謹慎

### 7.6 vgamepad 按鈕更新機制

執行 `press_button()` 或 `release_button()` 後，**必須呼叫 `update()`** 才會將狀態送到虛擬手把驅動。  
`GamepadManager` 的方法已包裝好 `update()`，直接呼叫 Manager 方法即可。

### 7.7 ProfileManager 向後相容

新增設定欄位時，使用 `dict.setdefault()` 或遍歷 defaults 補全，確保舊版 profiles.json 不會因缺少欄位而崩潰。  
參考 `get_follow_settings()` 的實作方式。

### 7.8 CustomTkinter 字體設定

CTkFont 物件建立後可共用（不需每個 Widget 各建一個）。  
目前統一使用模組級常數 `FONT_TITLE / FONT_BODY / FONT_MONO`，對應 `("Microsoft JhengHei", 18, "bold")` 等 tuple 格式，直接傳入 `font=` 參數。

---

## 8. 功能對應檔案速查表

| 功能 | 主要檔案 |
|------|---------|
| 虛擬手把建立與控制 | `core/gamepad_manager.py` |
| 鍵盤映射邏輯 | `core/mapper.py` |
| 搖桿方向鍵支援 | `core/mapper.py` (`StickBinding`) + `core/constants.py` |
| 實體手把輸入 | `core/physical_gamepad.py` |
| 設定讀寫 | `core/profile_manager.py` + `config/profiles.json` |
| 全局熱鍵 | `core/hotkey_manager.py` |
| 巨集執行引擎 | `automation/macro_engine.py` |
| 巨集編輯 UI | `ui/macro_editor.py` |
| 自動跟隨控制 | `automation/follow_controller.py` |
| A* 路徑計算 | `ai/pathfinder.py` |
| 小地圖圖像分析 | `vision/minimap_analyzer.py` |
| 主視窗 UI | `ui/app_window.py` |
| 字體常數 | `ui/app_window.py` 頂部（`FONT_TITLE/BODY/MONO`） |

---

## 9. 尚未實作 / 未來可擴展方向

- `vision/templates/` 目錄（模板匹配圖片）可能尚未建立，需執行 `extract_templates_from_ref.py` 從截圖生成
- 目前支援 2 個虛擬控制器（`CONTROLLER_COUNT = 2`），如需擴展修改 `core/profile_manager.py` 中此常數
- 巨集槽位數量（目前 UI 有幾個 `MacroSlotWidget`）若需增加，在 `ui/app_window.py` 的巨集分頁建構處修改
- 自動跟隨目前只支援左搖桿，若需右搖桿/其他輸出需修改 `follow_controller.py` 的 `_compute_stick()`
- 小地圖截圖區域硬編碼於 `vision/minimap_analyzer.py` 的 `CAPTURE_REGION`，若 UI 解析度/位置改變需更新
