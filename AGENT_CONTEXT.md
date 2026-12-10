# Auto_POE2 1.0 — AI Agent 技術總結文檔

> 本文件面向 AI 開發代理（Coding Agent）。  
> 目的：讓接手的 Agent 快速理解整個專案的架構、模組職責、庫依賴、設計慣例，以及過去踩過的坑。  
> 使用者面向的說明請見根目錄 **[README.md](README.md)**（與 `ui/home_tab.py` 主頁教學大致對齊）。

---

## 1. 專案概述

**虛擬手把模擬器**，以 Path of Exile 2（POE2）遊戲為主要使用情境。  
核心功能：
- 將**鍵盤按鍵** / **實體手把按鈕**映射到 **ViGEm 虛擬 Xbox 360 手把**
- 透過 **雙軌協同巨集 v2** 自動執行複雜按鈕序列：支援 P1 / P2 / 雙人同時 / 目前主控 / 目前副手 5 種目標、並行時間軸（`start_ms` + `duration_ms`）、5 種觸發模式（單次／切換循環／按住連發／週期定時倒數／**主控開打連動觸發（支援按下或按住 XX 時續放）**）、實體手把即時錄製（可靜音遊戲輸出）、手把雙鍵組合熱鍵（如 `Select + 十字鍵`）、副手單鍵互動穿透，以及短巨集期間暫停跟隨並於播完自動恢復
- **統一主控切換與自動跟隨（v2 零改檔・全解析度／多螢幕本機雙人同屏）**：按切換主控熱鍵（預設 `F9`）一鍵切換實體手把至 P1 或 P2（附區分音效），同時無縫切換單一統一自動跟隨方向（`P2→P1` ↔ `P1→P2`），自動鎖定 POE2 視窗／指定螢幕並將 720p–4K / 21:9 畫面等比例高度正規化至 1080px，支援「緊貼光環／後方安全站位」兩種跟隨站位模式
- **副手智慧保命監控（零改檔全解析度球體偵測）**：即時量測左下／右下球體生命、護盾（支援 CI 1 血純盾流）與魔力比例（支援 720p–4K / 21:9 左右緣對齊與多螢幕），低於門檻自動喝水／保命／補魔，內建過場靜默與連續確認防誤觸
- **跨電腦通用性基礎設施**：`core/display_utils.py`（多螢幕／POE2 視窗偵測與解析度正規化）、`core/env_diagnostics.py`（設定頁一鍵環境體檢）、`vision/follow_types.py` `cv_imread`/`cv_imwrite`（Windows 中文路徑安全 OpenCV I/O）、Per-Monitor DPI Awareness v2 與筆電／多螢幕視窗與 HUD 自動夾限

**當前狀態**：PySide6 Qt6 UI、統一 F9 主控切換＋單槽自動跟隨 v2、雙軌巨集 v2 與實體手把錄製皆已就緒。細節以原始碼為準。  
**入口點**：`main.py` → `AppWindow()`  
**設定儲存**：`config/profiles.json`（JSON，UTF-8）

---

## 2. 目錄結構與模組職責

```
專案根目錄/
├── main.py                         # 入口點，僅建立 AppWindow 並 mainloop()
├── start.bat                       # 一鍵啟動（pythonw，無主控台）
├── requirements.txt                # 執行時 pip 依賴
├── requirements-build.txt          # 打包用（含 PyInstaller）
├── release.spec                    # PyInstaller onedir（GitHub Release 建置用）
├── .github/workflows/release.yml   # 推送 tag v* 時建置並發佈 Release
├── README.md                       # GitHub / 使用者說明
├── AGENT_CONTEXT.md                # ← 本文件
│
├── config/
│   └── profiles.json               # 持久化設定（自動生成，首次執行建立）
│
├── macros/
│   ├── sample_macro.json           # 巨集格式範例
│   └── …                           # 使用者自訂巨集
│
├── core/                           # 硬體抽象層與基礎設施
│   ├── display_utils.py            # 跨解析度正規化（720p–4K/21:9）、多螢幕列舉與 POE2 視窗客戶區定位
│   ├── env_diagnostics.py          # 跨電腦系統環境一鍵體檢（管理員／ViGEmBus 服務／螢幕／手把／模板）
│   ├── vigem_installer.py          # ViGEmBus v1.22.0 內建離線／線上 SHA-256 校驗一鍵安裝器（runas /qn）
│   ├── item_parser.py              # [v3.0 底層] POE2 繁中／英文 Ctrl+Alt+C 物品解析器與 JSON 規則引擎
│   ├── grid_layout.py              # [v3.0 底層] 全解析度恩賜之物／背包／倉庫網格校準與空格極速濾除器
│   ├── mk_automation.py            # [v3.0 底層] 64 位元安全 SendInput 滑鼠鍵盤操作器（三重安全閥）
│   ├── foreground_guard.py         # Windows 前景視窗關鍵字偵測（Alt+Tab 自動暫停保護）
│   ├── session_stats.py            # 實戰統計（運行時間、跟隨直行率、脫困與巨集計數）
│   ├── paths.py                    # app_base_dir()：開發根目錄 / 打包後 exe 所在目錄
│   ├── constants.py                # 按鍵名稱 ↔ vgamepad 常數的雙向映射表
│   ├── gamepad_manager.py          # 建立/管理 VX360Gamepad 實例
│   ├── gamepad_preset_manager.py   # 手把映射預設載入（控制器分頁）
│   ├── hotkey_manager.py           # 全局熱鍵（keyboard + 實體按鍵分派）封裝
│   ├── hotkey_spec.py              # 熱鍵字串正規化、手把組合鍵格式等
│   ├── hotkey_capture.py           # KeyboardCaptureSession（UI 熱鍵捕獲共用）
│   ├── hotkey_validator.py         # 跨巨集/跟隨/全局熱鍵衝突檢查
│   ├── logging_config.py           # 日誌設定（main.py 啟動時呼叫）
│   ├── platform.py                 # is_admin() 等平台工具
│   ├── mapper.py                   # 鍵盤 + 實體手把 → 虛擬手把映射引擎
│   ├── physical_gamepad.py         # Windows XInput ctypes 輪詢實體手把
│   ├── physical_gamepad_sdl.py     # pygame SDL HID 實體手把（背鍵等）
│   ├── physical_gamepad_factory.py # XInput / SDL 後端選擇
│   ├── controller_gate.py          # 巨集 ↔ 跟隨 虛擬手把所有權仲裁
│   ├── trigger_passthrough.py      # 類比板機直通正規化
│   ├── feedback_sound.py           # 巨集／跟隨開關音效
│   └── profile_manager.py          # 讀寫 config/profiles.json（含多槽 follow_settings）
│
├── automation/                     # 自動化執行引擎
│   ├── macro_engine.py             # Macro v2 雙軌並行時間軸引擎（5 目標 / 5 觸發模式含按住開打連動）
│   ├── macro_recorder.py           # 實體手把即時錄製器（數位鍵 / 背鍵 / LT・RT 邊緣 → 重疊時間軸）
│   ├── survival_monitor.py         # 智慧保命監控引擎（血量 / CI 護盾 / 魔力自動喝水，過場靜默）
│   ├── follow_controller.py        # 自動跟隨（含執行期 switch_role 無縫切換與後方安全站位模式）
│   └── follow_reporter.py          # 跟隨回報 session（manifest + overlay）
│
├── ai/
│   └── pathfinder.py               # 高速扁平陣列 A* + 距離場軟牆距 + LOS 視線檢查與路徑拉直
│
├── vision/
│   ├── follow_types.py             # v2 視覺共用資料結構、1080p 預設區域與模板目錄
│   ├── minimap_palettes.py         # 可插拔小地圖配色（vanilla / 高對比 / config/minimap_palettes/*.json）
│   ├── screen_tag_detector.py      # 主畫面 P1/P2 頭頂標籤 ROI 追蹤 + 帶遮罩模板比對
│   ├── vanilla_minimap_detector.py # 原版小地圖橘/藍 ×（同屏對稱約束）與藍白牆線提取
│   ├── hybrid_tracker.py           # 雙訊號融合、交叉驗證、時間基準平滑與一鍵校準
│   ├── shared_follow_vision.py     # 單一背景 mss 擷取＋雙鎖防競爭分析執行緒
│   ├── vital_globe_detector.py     # 1080p 左右血球／CI 護盾／外圈護盾弧／魔力球像素量測
│   └── templates/                  # 內建 1080p 原版 P1/P2 標籤與小地圖 × 模板
│
├── tests/                          # pytest 單元測試（CI：.github/workflows/test.yml）
│
└── ui/
    ├── app_window.py               # PySide6 Qt6 主視窗（左側導覽列 + 5 頁堆疊 + MiniHudOverlay）
    ├── theme.py                    # POE2 暗金 Design System 與全局 QSS 樣式表
    ├── qt_utils.py                 # MainThreadDispatcher（QueuedConnection）、BGR→QPixmap、元件工廠
    ├── mini_hud.py                 # 遊戲內置頂無邊框半透明迷你戰情條（穿透、記憶位置、極簡膠囊模式）
    ├── dashboard_page.py           # 戰情總覽儀表板（主控切換、保命開關、單槽跟隨、雙軌快速巨集、手把備忘）
    ├── gamepad_diagram.py          # 互動式向量手把圖（點選綁鍵 + 實體按壓即時發光）
    ├── controller_page.py          # P1/P2 控制器映射頁（互動手把圖 + 鍵盤綁定 + 手把外鍵備忘分頁）
    ├── survival_page.py            # 副手智慧保命監控頁（即時血盾魔力條、CI 純盾、選配補魔）
    ├── dual_track_timeline.py      # Qt6 QPainter 互動式 P1/P2 雙軌並行時間軸畫布（拖曳調整 start_ms）
    ├── follow_page.py              # Auto-Follow v2 統一單槽頁面（隨 F9 主控自動切換方向、巨集禮讓恢復）
    ├── follow_calibration_dialog.py# 1080p 原版 POE2 一鍵校準對話框
    ├── follow_debug_window.py      # 置頂小地圖路徑偵錯窗
    ├── follow_preview.py           # 跟隨預覽幀抽樣邏輯
    ├── follow_ui_constants.py      # 跟隨預覽常數
    ├── capture_region_picker.py    # Qt6 全桌面拖曳框選對話框 → minimap_region
    ├── macro_page.py               # 巨集中心 v2（全局熱鍵 + 多槽位 + 雙軌時間軸編輯器與手把錄製）
    ├── settings_page.py            # 設定檔管理、迷你 HUD 控制與快速上手指南
    └── simulation_lifecycle.py     # 模擬啟動輔助（SharedFollowVision 建立）
```

---

## 3. 依賴庫與用途

### 3.1 外部 pip 套件

| 套件 | 用途 | 注意事項 |
|------|------|----------|
| `vgamepad` | 建立並控制虛擬 Xbox 360 / DS4 手把 | 需要 ViGEm Bus Driver（系統層） |
| `PySide6-Essentials` | Qt6 現代化 GUI 框架（暗金 QSS、互動向量手把圖、拖曳時間軸、穿透 HUD） | 取代舊版 CustomTkinter；打包排除 WebEngine 保持輕量 |
| `keyboard` | 全局鍵盤 hook（非 focus 下也能監聽） | **需要系統管理員權限**；`keyboard.add_hotkey` 可設 suppress=True |
| `opencv-python` (`cv2`) | 小地圖圖像分析：HSV、模板比對、形態學 | `cv2.cvtColor(img, cv2.COLOR_BGR2HSV)` |
| `mss` | 快速螢幕截圖 | **thread-local 設計**，`mss.mss()` 必須在使用執行緒內建立，不可跨執行緒傳遞（例外：見 §4.3 共用擷取器） |
| `Pillow` (`PIL`) | OpenCV numpy array → tkinter PhotoImage | `Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))` |
| `pathfinding` | A* / BFS 路徑計算 | `AStarFinder`, `Grid`, `DiagonalMovement`；Grid 每次規劃前需重建或 `cleanup()` |
| `numpy` | 圖像矩陣操作（與 cv2 配合） | 通常隨 cv2 安裝 |
| `pygame` | SDL2 HID 實體手把（`physical_gamepad_sdl`） | 背鍵／非標準 XInput；見 `docs/physical_gamepad_hid.md` |

### 3.2 標準庫（關鍵用法）

| 模組 | 用途 |
|------|------|
| `threading` | `Thread`, `Event`（stop/pause 信號）；背景執行巨集、跟隨控制器、共用擷取執行緒 |
| `tkinter` (`tk`) | 低階 Canvas（框選視窗等）、`after()` 執行緒安全 UI 更新 |
| `json` | 設定檔及巨集腳本讀寫 |
| `pathlib.Path` | 跨平台路徑操作（設定檔位置以 `__file__` 定位） |
| `ctypes` | Windows XInput API 直接呼叫（`physical_gamepad.py`） |
| `dataclasses` | `MacroAction`, `MacroScript`, `MinimapState`, `FollowState`, `ButtonBinding`, `StickBinding` |
| `math` | 距離計算（自動跟隨到達判斷）、EMA 平滑 |
| `time` | 巨集 sleep 精度控制 |

### 3.3 系統依賴

- **ViGEm Bus Driver**：必須安裝，`vgamepad` 才能建立虛擬手把  
  下載：https://github.com/ViGEm/ViGEmBus/releases/latest  
  服務名稱 **ViGEmBus** 應為執行中（README 亦有說明）。
- **管理員權限**：`keyboard` 庫全局 hook 在多數 Windows 場景需要提升權限。

---

## 4. 核心架構說明

### 4.1 啟動流程

```
main.py
  └─ AppWindow.__init__()
       ├─ ProfileManager.load()         # 讀取 config/profiles.json
       ├─ GamepadManager(count=2)        # 延遲建立時機：按「啟動模擬」才真正初始化 ViGEm
       ├─ InputMapper(manager)           # 鍵盤 hook 準備（尚未啟動）
       ├─ PhysicalGamepadListener()      # 實體手把輪詢準備
       ├─ HotkeyManager()                # 熱鍵管理器（鍵盤 + 實體按鍵）
       └─ _build_ui()                    # 側邊欄 + CTkTabview 各分頁
```

**主視窗分頁順序**（`ui/app_window.py` `_build_content`）：
1. **主頁** — `build_home_tab()`（`ui/home_tab.py`）
2. **控制器 1 / 控制器 2** — `ControllerTab`（鍵盤映射 + 實體手把映射子分頁）
3. **巨集** — 多個 `MacroSlotWidget`（預設 2 個，最多 `_MAX_MACRO_SLOTS = 5`）
4. **巨集編輯** — `MacroEditorPanel`
5. **自動跟隨** — 內層 `CTkTabview`：**跟隨 1**、**跟隨 2**（各一個 `FollowSlotPanel`，數量由 `core/profile_manager.FOLLOW_SLOT_COUNT` 決定）

**側邊欄**：啟動/停止模擬、實體手把狀態顯示（細節見 `app_window.py`）。

**模擬啟動（「啟動模擬」）**：
1. `GamepadManager.start()` → 建立 ViGEm 虛擬手把  
2. `InputMapper.start()` → 啟動 keyboard hook  
3. `_reload_all_bindings()` → 從 ProfileManager 讀取綁定，載入 InputMapper  
4. `_register_all_hotkeys()` → 全局停止、實體切槽（`physical_route_toggle`）、雙槽同步（`physical_dual_sync_toggle`）、各巨集槽熱鍵  
5. **跟隨熱鍵**由各 `FollowSlotPanel.on_simulation_start()` 依 `follow_settings` / `follow_settings_1` 的 `follow_hotkey` 自行向 `HotkeyManager` 註冊  
6. 若兩槽的 `capture_region` 相同（`vision/shared_minimap_grab.capture_regions_equal`），建立 **`SharedMinimapGrabber`** 並 `panel.set_shared_grabber(...)`，避免雙執行緒重複 `mss.grab` 同一區域

**實體手把雙槽同步**（`physical_dual_sync_toggle`）：
- `InputMapper.physical_dual_sync` 為 True 時，實體手把數位與類比輸入同時寫入**所有**虛擬手把槽。
- 開啟同步時 `AppWindow._set_physical_dual_sync(True)` 會對各 `FollowSlotPanel` 呼叫 `pause_for_dual_sync()`（若跟隨正在運行）；關閉時 `resume_after_dual_sync()` 恢復。
- 同步進行中，`FollowSlotPanel` 禁止手動開始跟隨。
- 切換 `physical_route_toggle`（實體輸出暫切虛擬控制器 2）前，若 dual sync 已開啟會先關閉 dual sync。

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

實體手把事件鏈：`_on_physical_button_chain` 先交 `HotkeyManager.dispatch_physical_button`，再進 `InputMapper._on_physical_event`。

### 4.3 自動跟隨執行緒架構

```
UI Thread                     Background Thread (FollowController._loop)
    │                                │
    │ FollowSlotPanel 啟動跟隨        │
    │ → FollowController.start()     │
    │                                ├─ 若設定了 shared_minimap_grabber：attach()
    │                                ├─ MinimapAnalyzer（在此執行緒建立；含 mss 或僅 analyze）
    │                                ├─ 每幀：shared 則 get_frame_bgr()，否則 analyzer.capture()
    │                                ├─ analyze(frame) → MinimapState
    │                                ├─ _find_path() → A* 路徑
    │                                ├─ _compute_stick() → (sx, sy)
    │                                ├─ gamepad.joystick_move(sx, sy)
    │                                └─ after(0, ...) 更新 UI / 偵錯
    │                                        │
    │ ← tk.after() callback ────────────────┘
    └─ 更新 Label / Canvas（偵錯視窗）
```

**mss 規則**：
- 無共用擷取時：`MinimapAnalyzer` 在跟隨執行緒內建立 `mss.mss()`，並在 `close()` 釋放。  
- 有 **`SharedMinimapGrabber`** 時：僅擷取執行緒持有 mss；各 `FollowController` 只取幀後交給自己的 `MinimapAnalyzer.analyze(frame)`（不在此路徑跨執行緒傳遞 `mss` 實例）。

### 4.4 設定持久化結構（profiles.json 摘要）

- **控制器**：`controllers[]`，含 `bindings`、`physical_bindings`。  
- **巨集**：`macro_hotkeys`（`global_stop`、`physical_route_toggle`、`physical_dual_sync_toggle`、`slot_0`…）、`macro_scripts`（`slot_*` 路徑）。  
- **跟隨槽 0**（向後相容鍵名 `follow_settings`）、**槽 1**（`follow_settings_1`）：由 `ProfileManager.get_follow_settings(slot)` 合併預設欄位。

```json
{
  "controllers": [ "..." ],
  "macro_hotkeys": {
    "global_stop": "f9",
    "physical_route_toggle": "f12",
    "physical_dual_sync_toggle": "divide",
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
    "debug_mode": false,
    "lost_timeout_sec": 30,
    "coast_stick_sec": 0.35,
    "follow_update_fps": 5.0,
    "follow_hotkey": "f9",
    "capture_region": { "top": 10, "left": 1562, "width": 344, "height": 251 },
    "self_hsv_lower": [50, 180, 180],
    "self_hsv_upper": [75, 255, 255],
    "target_hsv_lower": [138, 210, 180],
    "target_hsv_upper": [165, 255, 255],
    "wall_hsv_lower": [18, 150, 150],
    "wall_hsv_upper": [40, 255, 255]
  },
  "follow_settings_1": {
    "controller": 0,
    "follow_hotkey": "f10",
    "capture_region": { "...": "..." },
    "...": "與上類似，缺欄位時由 get_follow_settings 補預設"
  }
}
```

UI 中「從螢幕框選…」會寫入對應槽的 `capture_region`；變更後需儲存並**重新啟動該槽跟隨**才保證執行中參數一致。

**`lost_timeout_sec`**（秒）：連續處於 `no_self` / `no_target`（無法同時取得自身與目標座標）達此時間後，`FollowController` 自動結束迴圈並歸桿；`0` 表示關閉。計時在任一幀回到 `following` / `at_target` 時歸零。UI「偵測逾時」滑桿 0–120。

**`coast_stick_sec`**（秒）：偵測短暫閃斷時，在 `0`～`1.0` 內可維持上一有效跟隨幀的左搖桿向量（`status="coasting"`）；`0` 表示關閉（與舊版相同、立即歸桿）。**維持期內** `lost_timeout` 計時**暫停**，避免短暫失明吃光逾時；維持結束後若仍缺標記則從該幀起繼續累計 `lost_timeout`。UI「失明維持」滑桿；變更後須**重新啟動跟隨**才套用執行中參數。

**`follow_update_fps`**（Hz）：跟隨主迴圈每秒分析／尋路／搖桿更新次數，對應 `FollowController.update_fps`；範圍建議 **1～20**（UI「跟隨刷新率」滑桿）。越高反應越快、CPU 越高；變更後須**重新啟動跟隨**才套用執行中參數。

---

## 5. 關鍵模組深度說明

### 5.1 `core/constants.py`

定義兩套映射：
- `BUTTON_NAME_TO_CONST` / `BUTTON_CONST_TO_NAME`
- `STICK_NAME_TO_AXIS`（搖桿方向鍵）
- `BUTTON_NAMES`、實體按鍵顯示名等

**新增按鍵支援時**，需同步 UI 可用的名稱與映射表（依現有註解與使用處為準）。

### 5.2 `core/mapper.py`

`InputMapper` 處理鍵盤與實體手把映射；`reload_bindings` / `reload_stick_bindings`；`physical_output_override` 供實體輸出切到指定虛擬控制器。

**實體手把路由與雙槽同步**：
- `physical_output_override`：由 `physical_route_toggle` 熱鍵切換，暫時將實體輸出導向虛擬控制器 2（或恢復預設）。
- `physical_dual_sync`：啟用時 `_physical_digital_targets` / `_physical_analog_targets` 回傳所有虛擬槽；模擬停止時自動重置為 False。
- 切換 route 前若 dual sync 已開，`AppWindow` 會先關閉 dual sync。

### 5.3 `vision/minimap_analyzer.py`

**擷取區域**：
- 類別常數 `CAPTURE_REGION` 為程式內建預設。
- 執行時以建構參數 `capture_region` 為準（通常來自 `profiles.json`，由 `FollowController` 傳入）。

**偵測策略（雙模）**：
1. **模板比對**：`vision/templates/` 下 `self_marker.png`、`target_marker.png` 存在時優先 `cv2.matchTemplate`。  
2. **HSV 備援**：閾值來自設定檔欄位（與 `ProfileManager._FOLLOW_DEFAULTS` 一致），可與類別常數 `SELF_HSV_*`、`TARGET_HSV_*`、`WALL_HSV_*` 對照。

**HSV 備援參考**（OpenCV H∈[0,179]）：

| 目標 | 說明 | 預設約略範圍（見程式常數） |
|------|------|---------------------------|
| Self | 高對比自身標記 | 與 `self_hsv_lower/upper` 一致 |
| Target | 跟隨目標 | 與 `target_hsv_lower/upper` 一致 |
| Wall | 牆壁/邊界 | 與 `wall_hsv_lower/upper` 一致 |

**PositionTracker**：EMA、跳躍過濾、短暫遮擋記憶等（見原始碼）。

### 5.4 `ai/pathfinder.py`

A* 流程：wall_mask →（先縮放再在格子空間做 margin 膨脹）→ `AStarFinder` → 失敗時降級重試。**Grid 每次規劃前須 `cleanup()` 或新建**。

### 5.5 `automation/follow_controller.py`

`FollowState` 重點欄位：
- `status`：字串鍵，如 `following`、`at_target`、`coasting`（短暫失明維持搖桿）、`no_target`、`no_self`、`lost_timeout`、`stopped`、`error`（UI 見 `STATUS_TEXT`）
- `self_pos` / `target_pos`、`path`、`distance`、`path_margin`、`fps`、`frame_bgr`（偵錯疊加後畫面）
- `stick_x` / `stick_y`、`analyze_ms` / `find_path_ms`（回報模式 manifest 用）

可調參數含 **`lost_timeout_sec`**（`<= 0` 關閉逾時自動停止）、**`coast_stick_sec`**（`<= 0` 關閉失明維持）、**`update_fps`**（設定檔 **`follow_update_fps`**，UI「跟隨刷新率」）、`grid_scale` 等。可設定 `shared_minimap_grabber`；迴圈結束時 `analyzer.close()` 並 `shared.detach()`。

### 5.5.1 跟隨回報模式（`automation/follow_reporter.py`）

UI「進階設定 → 回報模式」啟用後，跟隨開始會在 `reports/follow_<slot>_<timestamp>/` 建立 session：

| 檔案 | 內容 |
|------|------|
| `config_snapshot.json` | 跟隨開始時設定 |
| `manifest.jsonl` | 每行一筆快照 metadata |
| `frames/*_overlay.png` | 小地圖 + A* 路徑疊圖 |
| `summary.json` | session 結束統計 |
| `README_for_agent.md` | 欄位說明（給 Cursor Agent） |

**觸發**：定時間隔（`follow_report_interval_sec`）+ 異常事件（`no_path`、`margin_skip`、status 變化等，可關 `follow_report_events_enabled`）。

**分析工作流**：
1. 遊戲內啟用回報並跟隨 1～3 分鐘  
2. `python scripts/summarize_follow_report.py reports/follow_*`  
3. 在 Cursor 請 Agent 讀 `manifest.jsonl` + 異常 overlay PNG + summary

設定鍵：`follow_report_enabled`、`follow_report_interval_sec`、`follow_report_output_dir`（預設 `reports/`，已 `.gitignore`）。

### 5.6 `ui/theme.py` 與 `ui/app_window.py`

**字體常數**（`ui/theme.py`，各 UI 模組 import）：
- `FONT_H1`、`FONT_H2`、`FONT_BODY`、`FONT_SM`、`FONT_MONO`  
- `FONT_TITLE = FONT_H2`（向後相容舊名）  
- `HINT_GRAY`：次要提示色

**`ui/app_window.py`**：主視窗生命週期、模擬啟停、全局熱鍵註冊、dual sync 與跟隨 pause/resume 編排。

**執行緒安全 UI 更新**：背景執行緒不得直接操作 Widget，統一 `self.after(0, lambda: ...)`。

**偵錯視窗**（跟隨）：由 `FollowSlotPanel` / 設定 `debug_mode` 控制；關閉視窗不應單方面停止跟隨（行為以實作為準）。

### 5.7 自動跟隨效能建議（設定與架構）

| 方向 | 說明 |
|------|------|
| 跟隨更新頻率 | `FollowController.update_fps` 預設 **5**；可在 UI「跟隨刷新率」調整 **1～20** Hz（對應設定鍵 `follow_update_fps`），越高越順、越吃 CPU。 |
| 截圖區域 | 僅包住小地圖前提下縮小 `capture_region`，可減少每幀像素與 A* 網格尺寸。 |
| 雙槽共用擷取 | 兩槽 `capture_region` 相同時自動使用 `SharedMinimapGrabber`，避免重複 `mss.grab`。 |
| 偵錯與預覽 | 關閉 `debug_mode`；主面板預覽有幀間隔抽樣，減少 PIL 縮圖與 Canvas 刷新。 |
| A* 成本 | `grid_scale` 越大網格越粗、運算越快（預設 3）；`wall_margin_px` 略降可減輕形態學與可走格複雜度（需權衡貼牆）。 |
| 視覺穩定 | 合適 HSV／模板可降低長時間 `no_self`/`no_target`，減少空轉與搖桿來回。 |
| 失明維持 | `coast_stick_sec`（UI「失明維持」）可緩解單幀偵測抖動造成的搖桿斷續；與 `lost_timeout` 語意見 §4 `coast_stick_sec` 說明。 |
| 系統層 | 減輕遊戲與其他即時繪圖負載；建議以管理員執行本程式以利鍵盤 hook 穩定。 |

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

Action 類型：`press` / `release` / `move_ls` / `move_rs` / `trigger_lt` / `trigger_rt` / `wait`（完整支援以 `macro_engine.py` 為準）。

---

## 7. 開發經驗與已知陷阱

### 7.1 mss 跨執行緒問題（已處理）

**問題**：`mss.mss()` 為 thread-local，在 A 執行緒建立後給 B 執行緒用會異常。  
**解法**：跟隨迴圈所屬執行緒內建立 `MinimapAnalyzer`；或使用 **`SharedMinimapGrabber`** 專用擷取執行緒，跟隨執行緒只取 `numpy` 幀。

### 7.2 A* Grid 狀態殘留（已解決）

每次規劃前 `grid.cleanup()` 或新建 `Grid`。

### 7.3 牆壁膨脹順序（已解決）

先縮放到 Grid 再在格子空間膨脹 margin；起終點清出半徑，避免無法起步。

### 7.4 tkinter 不允許跨執行緒操作

一律 `widget.after(0, callback)`。

### 7.5 keyboard 庫熱鍵衝突

重新載入前 `_unregister_all_hotkeys()`；同一鍵勿重複註冊；`suppress=True` 需謹慎。

### 7.6 vgamepad 按鈕更新機制

`press`/`release` 後需 `update()`；優先透過 `GamepadManager` 已包裝的方法。

### 7.7 ProfileManager 向後相容

新欄位用 `setdefault` 或於 `get_follow_settings` 類似邏輯補預設，避免舊 JSON 崩潰。

### 7.8 CustomTkinter 字體

CTkFont / tuple 字體可共用；全檔統一模組常數較易維護。

### 7.9 CTkScrollableFrame 與 `<Configure>` 綁定

若自訂 `bind("<Configure>", ...)` 更新捲動或換行，**必須** `add="+"`，否則會覆蓋內建 handler 導致**無法捲動**。見 `ui/home_tab.py`。

---

## 8. 功能對應檔案速查表

| 功能 | 主要檔案 |
|------|---------|
| 虛擬手把建立與控制 | `core/gamepad_manager.py` |
| 鍵盤映射邏輯 | `core/mapper.py` |
| 搖桿方向鍵支援 | `core/mapper.py` + `core/constants.py` |
| 實體手把輸入 | `core/physical_gamepad.py`（XInput）、`core/physical_gamepad_sdl.py`（HID）；詳見 `docs/physical_gamepad_hid.md` |
| 設定讀寫 / 跟隨多槽 | `core/profile_manager.py` + `config/profiles.json` |
| 全局熱鍵（鍵盤+手把） | `core/hotkey_manager.py`、`core/hotkey_spec.py`、`core/hotkey_validator.py` |
| 實體手把雙槽同步 | `core/mapper.py` + `ui/app_window.py` + `ui/follow_slot_panel.py` |
| 巨集執行引擎 | `automation/macro_engine.py` |
| 巨集編輯 UI | `ui/macro_editor.py` |
| 主視窗與分頁 | `ui/app_window.py` |
| 主頁教學 | `ui/home_tab.py` |
| 跟隨單槽 UI | `ui/follow_slot_panel.py` |
| 截圖區域框選 | `ui/capture_region_picker.py` |
| 自動跟隨控制 | `automation/follow_controller.py` |
| 共用螢幕擷取 | `vision/shared_minimap_grab.py` |
| A* 路徑計算 | `ai/pathfinder.py` |
| 小地圖圖像分析 | `vision/minimap_analyzer.py` |
| 手把映射預設 | `core/gamepad_preset_manager.py` |

---

## 9. 尚未實作 / 未來可擴展方向

### 9.1 新賽季 v3.0 路線圖（滑鼠＋鍵盤自動化，待新賽季物價確定後開發）

以下三項功能為使用者規劃之下一階段目標，**無須使用 ViGEm 虛擬手把**，統一透過 **滑鼠＋鍵盤操作** 與 **POE2 剪貼簿物品解析（`Ctrl+C` / `Ctrl+Alt+C`）** 實作，並直接複用現有 `core/display_utils.py`（全解析度／POE2 視窗客戶區座標對齊）、`core/foreground_guard.py`（前景視窗保護）與全域 `F12` 急停／手動移動滑鼠即時中止安全閥：

1. **自動祭祀（Ritual）快速選貨**
   - 依規則表與新賽季高價物品／通貨價值清單（外置 JSON，未來可選配市價快照），自動掃描祭祀頁面格子，執行自動標記、延後（Defer）或直接兌換高價值道具。
2. **半自動做裝（Crafting）**
   - 鎖定目標裝備基底格與通貨位置，依使用者勾選的詞綴條件（支援 `AND` / `OR` 與數值門檻）自動重複點通貨並透過 `Ctrl+C` 解析詞綴，命中目標詞條立即停手並播放提示音。
3. **換界石（Waystone）自動製作與分類**
   - 整頁掃描倉庫或背包內換界石，依設定自動上通貨洗詞、避開危險詞綴（如反射／無法回復等），再依階級、詞條品質與用途自動 `Ctrl+Click` 分類至指定倉庫頁（高量刷圖／待腐化／回收重鑄）。

> **實作原則**：規則與物品價值表皆採外部可編輯 JSON 設計（已預建 `config/rules/sample_*.json` 範本與 `core/item_parser.py`、`core/grid_layout.py`、`core/mk_automation.py`、`core/poe2_price_db.py`、`automation/ritual_bot.py`、`ui/ritual_page.py` 並通過真實繁中樣本與 `ritual.png`/`ritual4.png`、`User_remarks/Stock_preview/` 倉庫實圖校準）。各倉庫實機參考圖皆存放於本機 `User_remarks/Stock_preview/`（含 12×12、24×24、資料夾內倉庫、通貨倉、換界石倉等 19 張 1080p 原圖），新賽季若有版面調整可直接覆蓋重校。

### 9.2 既有架構擴展點

- `vision/templates/` 若缺檔，仍可純 HSV 運作；需要時用工具或 `minimap_analyzer` 內建流程產生模板。
- 虛擬控制器數量：`core/profile_manager.CONTROLLER_COUNT`（修改時需同步 UI 分頁與 `GamepadManager`）。
- 跟隨槽數量：`FOLLOW_SLOT_COUNT`（與 `_build_follow_tab` 迴圈、JSON 鍵 `follow_settings_{n}` 策略一併考量）。
- 巨集槽預設數量與上限：`app_window` 中初始 `range(2)` 與 `_MAX_MACRO_SLOTS`。
- 自動跟隨目前以左搖桿為主；右搖桿等需改 `follow_controller`。
- 進階：修改遊戲 GGPK 內小地圖圖示以提高辨識度 — **有 ToS / 更新 / 帳號風險**，README 與 `home_tab` 已提示；技術關鍵字 LibGGPK3、GIMP、player.dds 等見使用者文件。

---

## 10. 授權

若儲存庫根目錄另有 `LICENSE`，以該檔為準；本專案與 GGG 無官方關聯，第三方函式庫各自授權請遵守原作者條款。
