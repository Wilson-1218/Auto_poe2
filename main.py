"""
虛擬手把模擬器 - 主程式進入點 (Phase 4)

啟動 CustomTkinter 圖形介面，整合：
  - GamepadManager          (虛擬 Xbox 360 手把，延遲初始化)
  - InputMapper             (鍵盤 + 實體手把映射)
  - PhysicalGamepadListener (實體手把輸入監聽)
  - HidHideManager          (裝置屏蔽，解決 Double Input)
  - ProfileManager          (設定讀寫 config/profiles.json)

執行方式：
  python main.py    （建議以系統管理員身份執行）

前置需求：
  pip install vgamepad customtkinter keyboard inputs
  安裝 ViGEm Bus Driver：https://github.com/ViGEm/ViGEmBus/releases/latest
  安裝 HidHide（選用）：https://github.com/nefarius/HidHide/releases
"""

from ui.app_window import AppWindow


def main() -> None:
    app = AppWindow()
    app.mainloop()


if __name__ == "__main__":
    main()

