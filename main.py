"""
虛擬手把模擬器 - 主程式進入點 (Phase 5)

啟動 CustomTkinter 圖形介面，整合：
  - GamepadManager          (虛擬 Xbox 360 手把，延遲初始化)
  - InputMapper             (鍵盤 + 實體手把映射)
  - PhysicalGamepadListener (實體手把輸入監聽)
  - ProfileManager          (設定讀寫 config/profiles.json)
  - MacroEngine             (JSON 腳本巨集自動化，背景執行緒執行)

執行方式：
  python main.py

前置需求：
  pip install vgamepad customtkinter keyboard
  安裝 ViGEm Bus Driver：https://github.com/ViGEm/ViGEmBus/releases/latest
"""

from core.logging_config import setup_logging
from ui.app_window import AppWindow


def main() -> None:
    setup_logging()
    app = AppWindow()
    app.mainloop()


if __name__ == "__main__":
    main()

