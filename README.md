# Auto_POE2 2.0 — Virtual Gamepad & Co-op / Ritual Companion

> **Path of Exile 2 情境**下的 Windows 本機雙人同屏輔助與鍵鼠自動化工具（PySide6 Qt6）：虛擬 Xbox 360 手把映射、雙軌巨集 v2、零改檔自動跟隨 v2、智慧保命監控、**祭祀快速選貨（Beta）**。  
> GUI 以繁體中文為主；內建跨解析度適配（720p–4K / 21:9 / 多螢幕）與一鍵自動安裝 ViGEmBus 驅動。

---

## 簡介

本程式透過 **ViGEm** 建立虛擬手把，將鍵盤或實體手把映射到虛擬輸出，並支援 **JSON 巨集**與依小地圖顏色偵測的 **自動跟隨**（A* 路徑 + 左搖桿）。

---

## 功能一覽

| 區塊 | 說明 |
|------|------|
| **控制器 1 / 2 & 手把備忘** | 互動式向量手把點選映射（含 SDL 背鍵 L4/R4 與實體按壓即時發光）+ 鍵盤映射 + **手把外鍵備忘（自動連動各頁熱鍵標籤）** |
| **主控一鍵切換（F9）& 單鍵互動** | 按 `F9` 即時切換 `P1`/`P2` 主控（附高低音區分提示）並自動反轉跟隨方向；另可綁定**副手單鍵互動（A）**免切主控進傳送門／撿物；全面支援 **XInput 手把雙鍵組合熱鍵**（如 `Select + 十字鍵`） |
| **巨集中心 v2（雙軌協同）** | 支援 **P1 / P2 / 雙人同時 / 目前主控 / 目前副手** 5 種目標與並行時間軸；5 種觸發模式（單次／循環／按住連發／週期定時／**主控開打連動，支援按下或按住 XX 時續放**）；內建**實體手把即時錄製**（支援疊錄雙軌與錄製靜音）；播完自動恢復跟隨 |
| **智慧保命 & 雙人同步閃避** | 全解析度原版左下／右下血盾球像素監控（支援 **720p / 1080p / 1440p / 4K / 21:9 超寬螢幕**、**CI 1 血純盾流** 與選配自動補魔），隨 `F9` 自動監控副手，過場黑屏自動靜默防誤喝；內建**雙人同步閃避（主控按翻滾鍵時副手同步翻滾躲王招）** |
| **自動跟隨（v2 零改檔）** | 專為原版 POE2 本機雙人同屏設計，**自動鎖定 POE2 視窗／多螢幕並將 720p–4K／21:9 畫面無損正規化**；統一單槽跟隨、支援「**緊貼光環／後方安全站位**」、**開啟全螢幕介面自動暫停**、自訂小地圖配色、一鍵校準、卡牆脫困與路徑感知閃現 |
| **🕯 祭祀快速選貨（Beta · 鍵鼠）** | 免啟動虛擬手把即可使用！串接 **`api.poe2scout.com`** 即時同步預兆／通貨／傳奇市價並自動合併 **3,600+ 筆繁中↔英文字典**；跳空白格極速掃描 `12×10` 恩賜之物，支援**安全試跑（Dry-Run）**、**優先延後（點右上→選貨→點下方「暫緩道具」）**、**無法再延後立即 `Ctrl+左鍵` 搶買防洗掉**、**不限次數刷新循環**、最後一頁高價直買與結尾自動點**「向王上貢」**；搭配三重安全閥（`F12` 急停／離開 POE2 自動停／晃動滑鼠立刻交還控制權） |
| **多流派配置、跨電腦體檢與 HUD** | 左側導覽列一鍵切換**多流派設定檔**與**一鍵重啟程式（自動回到原分頁）**；支援 **Alt+Tab 切離 POE2 自動暫停**、**最小化至系統匣**、**系統環境一鍵體檢（管理員／ViGEmBus／多螢幕／手把／中文路徑）**、**Per-Monitor DPI v2 適配**，以及支援多螢幕自動防失落記憶位置與極簡膠囊模式的迷你置頂 HUD |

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

> 含 `vgamepad`、`PySide6-Essentials`（Qt6 介面）、`keyboard`、`opencv-python`、`mss`、`numpy`、`pygame`（SDL HID 實體手把）。進階架構見 **AGENT_CONTEXT.md**。

### 3. ViGEm Bus 驅動（內建一鍵安裝，免手動找載點）

本程式已內建 **⚡ 一鍵自動安裝 ViGEmBus v1.22.0** 功能：
- **可攜版 Release**：已於 `drivers/` 資料夾隨附官方簽章安裝檔（離線可用）。
- **原始碼執行**：若本機缺少驅動，按下 **「▶ 啟動模擬」** 或前往 **「⚙ 設定與教學」→「⚡ 一鍵安裝 ViGEmBus」**，程式會自動下載官方檔並通過 **SHA-256 完整性校驗**，於 UAC 視窗點「是」即自動完成安裝。
- 亦可手動前往 **[ViGEm Bus Releases](https://github.com/nefarius/ViGEmBus/releases/latest)** 下載安裝。

---

## 執行方式

```bash
python main.py
```

或使用專案內 `start.bat`（自動偵測 `.venv` / `pythonw` / `pyw` / `python`，找不到時給予安裝指引）。

首次執行會自動建立 **`config/profiles.json`**（預設已帶 `F9` 切換主控與 `F12` 急停，並完整支援放置於含中文／空白字元的資料夾路徑）。初次在新電腦使用可前往 **「⚙ 設定與教學」→「🩺 系統環境體檢」** 一鍵確認管理員權限、ViGEmBus 驅動、多螢幕解析度與模板狀態。

### 從 GitHub Releases 安裝（Windows 可攜版）

1. 在儲存庫的 **Releases** 下載 `Auto_POE2-<版本>-Windows-portable.zip`。  
2. 解壓縮後進入 **`Auto_POE2`** 資料夾，雙擊 **`Auto_POE2.exe`**（建議**以系統管理員身分執行**）。  
3. 可攜版已內建 Python 環境並於 `drivers/` 隨附官方 **ViGEmBus** 安裝檔；首次在新電腦按下「▶ 啟動模擬」若偵測尚未安裝驅動，點「是」即可離線一鍵完成安裝。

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
5. **巨集中心 v2**：可載入既有 `.json`（完全相容舊版）或切至「✨ 雙軌時間軸編輯器」用實體手把直接錄製 P1/P2 連招、拖曳色塊微調時間、設定單次／循環／按住連發／週期定時。  
6. **自動跟隨 v2 & F9 切換主控**：按跟隨熱鍵（預設 `F6`）開始跟隨；實戰中隨時按 `F9` 切換主控至 `P2` 時，跟隨會無縫自動轉為 `P1 → P2`，再按一次 `F9` 切回 `P1`（`P2 → P1`）。1080p 原版遊戲開箱即用，也可點 **「一鍵校準（1080p）」** 更新模板。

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
