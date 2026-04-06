"""
跟隨迴圈熱點計時（perf_counter）

用法：
  1. 設定環境變數後啟動主程式（建議管理員）：
       set AUTO_POE2_PROFILE_FOLLOW=1
       python main.py
  2. 在 GUI 啟動模擬並開始跟隨；約每 5 秒於 stderr 印出平均 analyze / find_path 耗時。

不需單獨執行本檔；僅說明與文件化。實作見 automation/follow_controller.py 之 _loop。
"""

if __name__ == "__main__":
    print(__doc__)
