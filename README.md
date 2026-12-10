# Auto_POE2 1.0 — Virtual Gamepad Simulator

> **Path of Exile 2 情境**下的 Windows 虛擬 Xbox 360 手把工具：鍵盤／實體手把映射、JSON 巨集、小地圖視覺自動跟隨。  
> GUI 以繁體中文為主；本說明與程式內「主頁」教學內容大致相同，方便從 GitHub 瀏覽。

---

## 簡介

本程式透過 **ViGEm** 建立虛擬手把，將鍵盤或實體手把映射到虛擬輸出，並支援 **JSON 巨集**與依小地圖顏色偵測的 **自動跟隨**（A* 路徑 + 左搖桿）。

---

## 功能一覽

| 區塊 | 說明 |
|------|------|
| **控制器 1 / 2** | 各一支虛擬手把的鍵盤映射與實體手把（XInput）映射 |
| **巨集** | 載入 JSON 腳本、熱鍵槽位、播放／暫停／停止、全局停止熱鍵；**實體手把切換虛擬槽**（`physical_route_toggle`）；**雙槽同步**（`physical_dual_sync_toggle`，啟用時實體輸入同時映射至虛擬手把 1 與 2，同步進行中會自動暫停跟隨） |
| **巨集編輯** | 視覺化編輯巨集（按鍵、搖桿、等待等） |
| **自動跟隨** | 小地圖截圖區域 + HSV；可框選範圍；**偵測逾時**（預設連續 30 秒找不到自身或目標則自動停止，可調或關閉）；**失明維持**（短暫偵測閃斷時可維持上一左搖桿方向，可調或關閉） |

---

## 系統需求

- **作業系統**：Windows（ViGEm、XInput、`keyboard` 全局熱鍵）
- **權限**：建議以**系統管理員身分**執行，以利鍵盤 Hook 穩定
- **驅動**：[ViGEm Bus](https://github.com/ViGEm/ViGEmBus/releases/latest)（必裝；服務名稱 **ViGEmBus** 需為執行中）

---

## 安裝

### 1. 取得原始碼

```bash
git clone https://github.com/Wilson-1218/Auto_poe2_1.0.git
cd Auto_poe2_1.0
```

### 2. Python 依賴

建議 Python 3.10+（依本機環境為準）。

```bash
pip install -r requirements.txt
```

> 含 `vgamepad`、`customtkinter`、`keyboard`、`opencv-python`、`mss`、`Pillow`、`pathfinding`、`numpy`、`pygame`（SDL HID 實體手把）。進階架構見 **AGENT_CONTEXT.md**。

### 3. 安裝 ViGEm Bus

1. 開啟 **[ViGEm Bus 最新 Release](https://github.com/ViGEm/ViGEmBus/releases/latest)** 下載安裝程式。  
2. 以系統管理員身分安裝；必要時重新開機。  
3. 在「服務」中確認 **ViGEmBus** 為「執行中」。  
4. 若啟動模擬仍失敗，請檢查驅動、服務與管理員權限（詳見 `AGENT_CONTEXT.md`）。

---

## 執行方式

```bash
python main.py
```

或使用專案內 `start.bat`（以 `pythonw` 無主控台視窗啟動）。

首次執行會建立 **`config/profiles.json`**（若不存在）。

### 從 GitHub Releases 安裝（Windows 可攜版）

1. 在儲存庫的 **Releases** 下載 `Auto_POE2-<版本>-Windows-portable.zip`。  
2. 解壓縮後進入 **`Auto_POE2`** 資料夾，雙擊 **`Auto_POE2.exe`**（建議**以系統管理員身分執行**）。  
3. 仍需事先安裝 **ViGEm Bus**（見上文）；可攜版不包含 Python，無須另外 `pip install`。

原始碼 zip 僅含追蹤中的檔案；若要從原始碼執行，解壓後執行 `pip install -r requirements.txt` 再 `python main.py`。

### 維護者：如何發佈新版本

1. 確認 `main`（或預設分支）已包含要發佈的提交。  
2. 建立並推送語意化標籤，例如：  
   `git tag v1.0.0`  
   `git push origin v1.0.0`  
3. GitHub Actions 工作流程 **Release**（`.github/workflows/release.yml`）會自動建置 Windows 可攜 zip 與原始碼 zip，並建立/更新該標籤的 **GitHub Release**。  
4. 僅想試建置而不發 Release：在 Actions 頁面手動執行 **Release → Run workflow**，完成後在該次執行結果下載 **Artifacts**。

本機自行打包：安裝 `requirements-build.txt`（內含執行時依賴與 PyInstaller）後於專案根目錄執行 `pyinstaller --noconfirm release.spec`，產物在 `dist/Auto_POE2/`。`release.spec` 會打入與 exe 同層的 **macros**、**presets**、**vision/templates**，並將 **vgamepad** 的 **win** 目錄（含 **ViGEmClient.dll**）放入 `_internal`。首次執行會在 exe 旁自動建立 **config/**（`profiles.json` 等），無須預先包進 zip。

**跟隨迴圈效能除錯**：於啟動前設定環境變數 `AUTO_POE2_PROFILE_FOLLOW=1`（PowerShell：`$env:AUTO_POE2_PROFILE_FOLLOW=1`），開始跟隨後約每 5 秒在主控台輸出平均 `analyze`／`find_path` 耗時（毫秒）。實作見 `automation/follow_controller.py`；說明亦在 `scripts/profile_follow_hotspots.py`。

---

## 建議設定流程

1. 確認 **ViGEm Bus** 已安裝且虛擬手把可初始化。  
2. **建議以系統管理員身分**執行本程式。  
3. 於左側按 **「啟動模擬」** 後，映射與跟隨才會作用；結束前請 **「停止模擬」**。  
4. 在 **「控制器」** 分頁設定按鍵；實體手把請在 **「實體手把映射」** 子分頁設定。  
5. **巨集**：在 **「巨集」** 載入 `.json` 並綁定熱鍵；需要時至 **「巨集編輯」** 修改。  
6. **自動跟隨**：至 **「自動跟隨」→「截圖與顏色」** 設定小地圖區域（手動或 **「從螢幕框選…」**）、調整 **HSV**，儲存後**重新啟動跟隨**生效。在 **「跟隨」** 分頁可調 **跟隨刷新率**（主迴圈 Hz）、**偵測逾時**（預設 30 秒內若持續無法偵測自身或目標會自動停止跟隨；設為 0 可關閉）與 **失明維持**（偵測短暫閃斷時維持上一搖桿方向；維持期內不計偵測逾時；設為 0 可關閉）。

### 自動跟隨：效能提示

若跟隨時感到 **CPU 偏高** 或 **介面卡頓**，可優先嘗試：

- **截圖區域**：在仍能**完整包住小地圖**的前提下盡量縮小，可減少每幀影像與尋路計算量。  
- **雙跟隨槽**：兩槽的截圖區域若**完全相同**，程式會**自動共用**螢幕擷取，無須額外設定。  
- **偵錯模式**：不需要即時路徑預覽時請**關閉偵錯視窗**，可減輕繪圖與縮圖負擔。  
- **偵測穩定**：**HSV** 與（若有）**模板**越穩定，越不容易長時間處於「找不到自身／目標」，間接減少空轉運算。  
- **進階**：**跟隨刷新率**（設定檔 `follow_update_fps`）、`grid_scale`、牆壁距離等調校說明見 **[AGENT_CONTEXT.md](AGENT_CONTEXT.md)** 的 **§5.7 自動跟隨效能建議**。

---

## 自動跟隨與小地圖圖示（進階）

自動跟隨依螢幕小地圖的**像素顏色**辨識「自身」與「跟隨目標（例如隊友）」。若預設圖示對比不足、HSV 難調，可考慮修改遊戲資源內圖示以利偵測。

> **提醒**：修改遊戲檔案可能違反服務條款、更新後失效或導致帳號風險，請自行評估。

### 使用專案附檔（可選，免自行畫圖示）

若**不想自行製作或編輯**小地圖圖示，可改用本儲存庫 **`User_remarks/player.dds`**：此為創作者提供的**預設替換用** `player.dds`，請以 LibGGPK3 等工具將該檔**覆寫寫入**遊戲 GGPK 內之路徑 **`art/2dart/minimap/player.dds`**（實際選單與按鍵依您使用的工具為準）。  

同資料夾內 **`User_remarks/player_backup.dds`** 為**原版 `player.dds` 備份**，僅供對照或手動還原參考。**寫入遊戲前仍請務必自行備份完整的 `Content.ggpk`**；遊戲更新後可能被覆寫，需自行重新套用。

---

**自行編輯圖示時的概略流程：**

1. 使用 [LibGGPK3](https://github.com/aianlinb/LibGGPK3) 相關工具（例如 **VisualGGPK3.exe**）開啟遊戲 **Content.ggpk**（若無預編譯檔，請依該專案 README／Releases 建置或下載）。  
2. 尋找路徑：`art/2dart/minimap/player.dds`。  
3. 提取 **.dds**，編輯自身與隊友／目標圖示（高對比、易區隔），再依工具說明寫回 GGPK（或改為覆寫為上節所述之 **`User_remarks/player.dds`**）。  
4. 回本程式的 **自動跟隨 → 截圖與顏色** 微調 HSV，並用預覽確認。

**編輯 DDS**：可使用 Photoshop（含 DDS 外掛／匯出流程）或免費的 [GIMP](https://www.gimp.org/)（依版本搭配 DDS 外掛）。請備份原始 **Content.ggpk**，並維持遊戲相容的解析度與格式。

---

## 設定檔與文件

| 項目 | 路徑 / 說明 |
|------|-------------|
| 使用者設定 | `config/profiles.json`（映射、跟隨、巨集熱鍵等） |
| 小地圖 DDS 附檔（可選） | **`User_remarks/player.dds`**（創作者預設替換檔）、**`User_remarks/player_backup.dds`**（原版備份，供對照） |
| 架構與除錯 | 根目錄 **[AGENT_CONTEXT.md](AGENT_CONTEXT.md)**（給開發者／Agent 的技術總覽） |

變更後若未自動寫入，請在介面中按各區塊的 **「儲存」**。

---

## 聲明

- 本專案為第三方工具，與 Grinding Gear Games 無關。  
- 使用自動化、修改客戶端或違反遊戲 ToS 之行為，風險由使用者自行承擔。  
- LibGGPK3 等外部專案各有授權條款，請遵守原作者規範。

---

## 授權

若儲存庫根目錄另有 `LICENSE` 檔案，以該檔為準；否則請視為未特別聲明，複製前請與維護者確認。
