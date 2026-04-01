"""
主頁分頁：功能介紹與簡易設定教學（靜態文案）。

字體與 app_window 模組級常數對齊，避免循環 import。
"""

from __future__ import annotations

import tkinter as tk
import webbrowser

import customtkinter as ctk

FONT_H2 = ("Microsoft JhengHei", 18, "bold")
FONT_BODY = ("Microsoft JhengHei", 14)
FONT_SM = ("Microsoft JhengHei", 12)
FONT_MONO = ("Consolas", 12)
HINT_GRAY = "#A0A0A0"
# 換行寬度（像素）：依捲動區寬度動態調整，並設上限避免寬螢幕單行過長
_WRAP_MIN = 280
_WRAP_PAD = 56
_WRAP_FALLBACK = 640
_WRAP_MAX = 800

# ViGEm Bus 官方發佈頁（固定指向最新 Release）
VIGEM_BUS_RELEASES_URL = "https://github.com/ViGEm/ViGEmBus/releases/latest"

# 遊戲 GGPK 拆包相關（教學連結）
LIBGGPK3_URL = "https://github.com/aianlinb/LibGGPK3"
GIMP_URL = "https://www.gimp.org/"


def _section_title(
    scroll: ctk.CTkScrollableFrame,
    text: str,
    wrapped_labels: list[ctk.CTkLabel],
) -> None:
    lbl = ctk.CTkLabel(
        scroll,
        text=text,
        font=FONT_H2,
        anchor="w",
        justify="left",
        wraplength=_WRAP_FALLBACK,
    )
    lbl.pack(fill="x", padx=16, pady=(16, 6))
    wrapped_labels.append(lbl)


def _body(
    scroll: ctk.CTkScrollableFrame,
    text: str,
    wrapped_labels: list[ctk.CTkLabel],
    *,
    small: bool = False,
) -> None:
    kw: dict = {
        "text": text,
        "font": FONT_SM if small else FONT_BODY,
        "anchor": "w",
        "justify": "left",
        "wraplength": _WRAP_FALLBACK,
    }
    if small:
        kw["text_color"] = HINT_GRAY
    lbl = ctk.CTkLabel(scroll, **kw)
    lbl.pack(fill="x", padx=16, pady=(0, 8))
    wrapped_labels.append(lbl)


def _hr(scroll: ctk.CTkScrollableFrame) -> None:
    """主頁主要區塊之間的水平分割線。"""
    ctk.CTkFrame(
        scroll,
        height=1,
        corner_radius=0,
        fg_color=("gray72", "gray34"),
    ).pack(fill="x", padx=22, pady=(12, 12))


def build_home_tab(parent: ctk.CTkFrame) -> None:
    """在已加入 Tabview 的「主頁」分頁容器內建立可捲動內容。"""
    parent.grid_columnconfigure(0, weight=1)
    parent.grid_rowconfigure(0, weight=1)

    scroll = ctk.CTkScrollableFrame(parent, fg_color="transparent")
    scroll.grid(row=0, column=0, sticky="nsew", padx=4, pady=4)
    scroll.grid_columnconfigure(0, weight=1)

    wrapped_labels: list[ctk.CTkLabel] = []

    def _sync_wrap(_event: object | None = None) -> None:
        try:
            sw = int(scroll.winfo_width())
        except tk.TclError:
            return
        if sw <= 1:
            return
        wl = max(_WRAP_MIN, min(sw - _WRAP_PAD, _WRAP_MAX))
        for lbl in wrapped_labels:
            try:
                lbl.configure(wraplength=wl)
            except tk.TclError:
                pass

    # CTkScrollableFrame 本身已 bind <Configure> 以更新 scrollregion；必須用 add="+"，否則會覆蓋而無法捲動
    scroll.bind("<Configure>", lambda _e: _sync_wrap(), add="+")
    scroll.after(80, _sync_wrap)
    scroll.after(400, _sync_wrap)

    hi = ctk.CTkLabel(
        scroll,
        text="歡迎使用 Auto_POE2 1.0",
        font=("Microsoft JhengHei", 22, "bold"),
        anchor="w",
        justify="left",
        wraplength=_WRAP_FALLBACK,
    )
    hi.pack(fill="x", padx=16, pady=(12, 4))
    wrapped_labels.append(hi)

    _body(
        scroll,
        "本程式為《流亡黯道 2》等遊戲情境設計的虛擬 Xbox 360 手把工具：透過 ViGEm 建立虛擬手把，"
        "將鍵盤或實體手把映射到虛擬手把，並支援 JSON 巨集與小地圖視覺自動跟隨。",
        wrapped_labels,
    )

    _hr(scroll)

    _section_title(scroll, "功能導覽（與上方分頁對應）", wrapped_labels)
    _body(
        scroll,
        "• 控制器 1 / 控制器 2：分別設定兩支虛擬手把的鍵盤映射與實體手把映射。\n"
        "• 巨集：載入巨集 JSON、指定熱鍵槽位、播放／暫停／停止；並可設定全局停止熱鍵。\n"
        "• 巨集編輯：以視覺化介面編輯巨集腳本（按鍵、搖桿、等待等動作）。\n"
        "• 自動跟隨：依小地圖顏色偵測自身與目標，以 A* 路徑控制左搖桿跟隨（需正確截圖區域與 HSV）。",
        wrapped_labels,
    )

    _hr(scroll)

    _section_title(scroll, "安裝 ViGEm Bus", wrapped_labels)
    _body(
        scroll,
        "ViGEm Bus 是 Windows 上的虛擬遊戲手把驅動；本程式透過它建立虛擬 Xbox 360 手把。"
        "未安裝或服務未啟動時，左側「啟動模擬」會失敗。",
        wrapped_labels,
    )
    _body(
        scroll,
        "建議步驟：\n"
        "1. 開啟下方連結（或按按鈕），於 GitHub Releases 下載最新的安裝程式（通常為 .exe 安裝包）。\n"
        "2. 以系統管理員身分執行安裝程式，依畫面完成安裝；若提示則重新開機。\n"
        "3. 安裝後在「服務」中確認 ViGEmBus 服務為「執行中」（必要時手動啟動）。\n"
        "4. 再回到本程式按「啟動模擬」測試。",
        wrapped_labels,
    )
    ctk.CTkLabel(
        scroll,
        text="官方下載（最新版）：",
        font=FONT_BODY,
        anchor="w",
    ).pack(fill="x", padx=16, pady=(4, 2))
    vigem_url_lbl = ctk.CTkLabel(
        scroll,
        text=VIGEM_BUS_RELEASES_URL,
        font=FONT_MONO,
        text_color=("#1F6FEB", "#58A6FF"),
        anchor="w",
        justify="left",
        wraplength=_WRAP_FALLBACK,
    )
    vigem_url_lbl.pack(fill="x", padx=16, pady=(0, 6))
    wrapped_labels.append(vigem_url_lbl)
    btn_row = ctk.CTkFrame(scroll, fg_color="transparent")
    btn_row.pack(fill="x", padx=16, pady=(0, 8))
    ctk.CTkButton(
        btn_row,
        text="在瀏覽器開啟 ViGEm Bus 下載頁",
        font=FONT_BODY,
        width=280,
        height=32,
        command=lambda: webbrowser.open(VIGEM_BUS_RELEASES_URL),
    ).pack(anchor="w")
    _body(
        scroll,
        "若安裝後仍有問題，可參考 AGENT_CONTEXT.md 的系統依賴與常見原因（驅動未裝、服務未啟、權限不足等）。",
        wrapped_labels,
        small=True,
    )

    _hr(scroll)

    _section_title(scroll, "建議設定流程", wrapped_labels)
    _body(
        scroll,
        "1. 確認已完成「安裝 ViGEm Bus」，且虛擬手把可正常初始化。\n"
        "2. 建議以「系統管理員身分」執行本程式，以便鍵盤全局熱鍵（keyboard 函式庫）穩定運作。\n"
        "3. 於左側側邊欄按「啟動模擬」後，虛擬手把與映射才會生效；結束使用前請「停止模擬」。\n"
        "4. 在「控制器」分頁設定按鍵對應；若有實體手把，可在「實體手把映射」子分頁一併設定。\n"
        "5. 巨集：在「巨集」分頁載入 .json 腳本並綁定熱鍵；必要時至「巨集編輯」修改內容。\n"
        "6. 自動跟隨：至「自動跟隨」分頁，在「截圖與顏色」內設定小地圖截圖區域（可用手動輸入或"
        "「從螢幕框選…」），並調整 HSV 閾值；完成後儲存，重新啟動跟隨後生效。"
        "「跟隨」分頁內可調「偵測逾時」：預設連續約 30 秒無法偵測自身或目標時會自動停止跟隨（設為 0 可關閉）。",
        wrapped_labels,
    )

    _hr(scroll)

    _section_title(scroll, "自動跟隨：效能提示", wrapped_labels)
    _body(
        scroll,
        "若跟隨時 CPU 偏高或介面卡頓，可優先嘗試：\n"
        "• 截圖區域在能完整包住小地圖的前提下盡量縮小。\n"
        "• 兩個跟隨槽若使用相同截圖區域，程式會自動共用螢幕擷取。\n"
        "• 不需要時關閉「偵錯模式」，減輕預覽與偵錯視窗負擔。\n"
        "• HSV／模板越穩定，越不易長時間找不到標記，間接減少空轉。\n"
        "• 進階參數（循環 FPS、網格縮放等）見專案內 AGENT_CONTEXT.md §5.7。",
        wrapped_labels,
    )

    _hr(scroll)

    _section_title(scroll, "自動跟隨與小地圖圖示（進階）", wrapped_labels)
    _body(
        scroll,
        "自動跟隨會依螢幕上小地圖的像素顏色偵測「自身」與「跟隨目標（例如隊友）」。若遊戲預設圖示顏色太接近、"
        "對比不足或不易穩定辨識，可考慮修改遊戲資源內對應的小地圖圖示，讓 HSV 閾值較容易調準。"
        "以下為常見做法說明；修改遊戲檔案可能違反遊戲服務條款或導致更新後失效，請自行評估風險與責任。",
        wrapped_labels,
    )
    _body(
        scroll,
        "【可選】若不想自行製作圖示：專案內 **User_remarks/player.dds** 為創作者提供的預設替換檔，可用 LibGGPK3 等工具覆寫寫入遊戲 GGPK 之路徑 **art/2dart/minimap/player.dds**。"
        "同資料夾 **player_backup.dds** 為原版備份，僅供對照或還原參考。寫入前請務必備份完整 **Content.ggpk**；遊戲更新後可能需重新套用。",
        wrapped_labels,
    )

    _hr(scroll)

    _body(
        scroll,
        "【自行編輯時】建議流程（概略）：\n"
        "1. 使用 LibGGPK3 生態中的圖形化工具（例如 VisualGGPK3.exe）開啟遊戲的 Content.ggpk。"
        "若倉庫未附預先編譯檔，請依該專案 README／Releases 取得可執行檔或自行建置。\n"
        "2. 在封包內尋找路徑：art/2dart/minimap/player.dds。\n"
        "3. 將該 .dds 提取到本機後：可手動編輯圖示，或改為覆寫為 **User_remarks/player.dds**；"
        "若手動編輯，請將「自身」「隊友／目標」改為與背景差異明顯、且彼此顏色區隔清楚，再以工具寫回 GGPK（實際按鍵與選單依您使用的工具為準）。\n"
        "4. 回到本程式的「自動跟隨 → 截圖與顏色」微調 HSV，並以預覽截圖確認偵測是否穩定。",
        wrapped_labels,
    )
    ctk.CTkLabel(
        scroll,
        text="LibGGPK3（Path of Exile Content.ggpk 函式庫）：",
        font=FONT_BODY,
        anchor="w",
    ).pack(fill="x", padx=16, pady=(4, 2))
    ggpk_url_lbl = ctk.CTkLabel(
        scroll,
        text=LIBGGPK3_URL,
        font=FONT_MONO,
        text_color=("#1F6FEB", "#58A6FF"),
        anchor="w",
        justify="left",
        wraplength=_WRAP_FALLBACK,
    )
    ggpk_url_lbl.pack(fill="x", padx=16, pady=(0, 6))
    wrapped_labels.append(ggpk_url_lbl)
    ggpk_btn_row = ctk.CTkFrame(scroll, fg_color="transparent")
    ggpk_btn_row.pack(fill="x", padx=16, pady=(0, 8))
    ctk.CTkButton(
        ggpk_btn_row,
        text="在瀏覽器開啟 LibGGPK3 專案",
        font=FONT_BODY,
        width=300,
        height=32,
        command=lambda: webbrowser.open(LIBGGPK3_URL),
    ).pack(anchor="w")

    _body(
        scroll,
        "player.dds 為 .dds 點陣圖，通常需使用影像軟體編輯，例如 Adobe Photoshop（需支援 DDS 外掛或匯出流程）"
        "或免費開源的 GIMP（可搭配 DDS 相關外掛／匯出方式，依版本而定）。",
        wrapped_labels,
    )
    ctk.CTkLabel(
        scroll,
        text="GIMP 官方網站：",
        font=FONT_BODY,
        anchor="w",
    ).pack(fill="x", padx=16, pady=(4, 2))
    gimp_url_lbl = ctk.CTkLabel(
        scroll,
        text=GIMP_URL,
        font=FONT_MONO,
        text_color=("#1F6FEB", "#58A6FF"),
        anchor="w",
        justify="left",
        wraplength=_WRAP_FALLBACK,
    )
    gimp_url_lbl.pack(fill="x", padx=16, pady=(0, 6))
    wrapped_labels.append(gimp_url_lbl)
    gimp_btn_row = ctk.CTkFrame(scroll, fg_color="transparent")
    gimp_btn_row.pack(fill="x", padx=16, pady=(0, 8))
    ctk.CTkButton(
        gimp_btn_row,
        text="在瀏覽器開啟 GIMP 官網",
        font=FONT_BODY,
        width=260,
        height=32,
        command=lambda: webbrowser.open(GIMP_URL),
    ).pack(anchor="w")
    _body(
        scroll,
        "編輯 DDS 時請保留與遊戲相容的解析度與格式設定，並建議先備份原始 Content.ggpk。",
        wrapped_labels,
        small=True,
    )

    _hr(scroll)

    _section_title(scroll, "小提示", wrapped_labels)
    _body(
        scroll,
        "設定檔位於 config/profiles.json；變更跟隨或映射後若未自動寫入，請留意各分頁的「儲存」按鈕。"
        "更完整的架構說明、依賴與除錯注意事項，請參考專案根目錄的 AGENT_CONTEXT.md。",
        wrapped_labels,
        small=True,
    )

    ctk.CTkLabel(scroll, text="").pack(pady=12)
