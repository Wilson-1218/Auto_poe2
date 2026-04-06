"""跟隨預覽／偵錯視窗：何時需將 BGR 幀解碼為 RGB／PIL（省主執行緒 CPU）。"""


def follow_preview_needs_decoded_bgr(
    debug_win_open: bool,
    tab_ok: bool,
    frame_counter: int,
    stride: int,
) -> bool:
    """
    偵錯視窗開啟時依 stride 節流；僅跟隨分頁可見時依 stride 更新縮圖。
    """
    if debug_win_open:
        return frame_counter % stride == 0
    if tab_ok:
        return frame_counter % stride == 0
    return False
