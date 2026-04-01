[README.md](https://github.com/user-attachments/files/26394975/README.md)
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
| **巨集** | 載入 JSON 腳本、熱鍵槽位、播放／暫停／停止、全局停止熱鍵 |
| **巨集編輯** | 視覺化編輯巨集（按鍵、搖桿、等待等） |
| **自動跟隨** | 小地圖截圖區域 + HSV 顏色閾值；可「從螢幕框選」截圖範圍 |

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
pip install vgamepad customtkinter keyboard opencv-python mss Pillow pathfinding numpy
```

> 實際匯入模組以專案程式為準；進階架構與陷阱見下方 **AGENT_CONTEXT.md**。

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

---

## 建議設定流程

1. 確認 **ViGEm Bus** 已安裝且虛擬手把可初始化。  
2. **建議以系統管理員身分**執行本程式。  
3. 於左側按 **「啟動模擬」** 後，映射與跟隨才會作用；結束前請 **「停止模擬」**。  
4. 在 **「控制器」** 分頁設定按鍵；實體手把請在 **「實體手把映射」** 子分頁設定。  
5. **巨集**：在 **「巨集」** 載入 `.json` 並綁定熱鍵；需要時至 **「巨集編輯」** 修改。  
6. **自動跟隨**：至 **「自動跟隨」→「截圖與顏色」** 設定小地圖區域（手動或 **「從螢幕框選…」**）、調整 **HSV**，儲存後**重新啟動跟隨**生效。

---

## 自動跟隨與小地圖圖示（進階）

自動跟隨依螢幕小地圖的**像素顏色**辨識「自身」與「跟隨目標（例如隊友）」。若預設圖示對比不足、HSV 難調，可考慮修改遊戲資源內圖示以利偵測。

> **提醒**：修改遊戲檔案可能違反服務條款、更新後失效或導致帳號風險，請自行評估。

**概略流程：**

1. 使用 [LibGGPK3](https://github.com/aianlinb/LibGGPK3) 相關工具（例如 **VisualGGPK3.exe**）開啟遊戲 **Content.ggpk**（若無預編譯檔，請依該專案 README／Releases 建置或下載）。  
2. 尋找路徑：`art/2dart/minimap/player.dds`。  
3. 提取 **.dds**，編輯自身與隊友／目標圖示（高對比、易區隔），再依工具說明寫回 GGPK。  
4. 回本程式的 **自動跟隨 → 截圖與顏色** 微調 HSV，並用預覽確認。

**編輯 DDS**：可使用 Photoshop（含 DDS 外掛／匯出流程）或免費的 [GIMP](https://www.gimp.org/)（依版本搭配 DDS 外掛）。請備份原始 **Content.ggpk**，並維持遊戲相容的解析度與格式。

---

## 設定檔與文件

| 項目 | 路徑 / 說明 |
|------|-------------|
| 使用者設定 | `config/profiles.json`（映射、跟隨、巨集熱鍵等） |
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
