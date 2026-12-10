"""
實體手把板機（LT/RT）類比直通輔助。

支援具按壓力度感應的 XInput 手把（如 GameSir 超新星 Nova Pro）：
  - 保留 0~255 連續力度（非僅 0/255）
  - 僅過濾極小雜訊死區
"""

from __future__ import annotations

# XInput / 虛擬手把板機：0~255，僅過濾接近 0 的雜訊
XINPUT_TRIGGER_DEADZONE = 2

# 類比回呼：板機值變化 ≥ 此量即更新（1 = 保留力度解析度）
ANALOG_TRIGGER_DELTA = 1

# 板機按住期間定期重送，避免虛擬手把被 reset 後不同步
TRIGGER_HEARTBEAT_SEC = 0.08


def normalize_xinput_trigger(raw: int) -> int:
    """XInput bLeftTrigger / bRightTrigger（0~255）→ 虛擬手把板機值。"""
    v = int(raw)
    if v <= XINPUT_TRIGGER_DEADZONE:
        return 0
    return min(255, v)


def normalize_sdl_trigger_axis(raw: float) -> int:
    """
    SDL 板機軸原始值 → 0~255。

    相容：
      - 0.0~1.0 或 -1.0~1.0 浮點
      - 0~32767（僅正向）
      - -32768~32767（常見 GameController 板機軸）
    """
    if -1.0 <= raw <= 1.0:
        half = (float(raw) + 1.0) * 0.5 if raw < 0.0 else float(raw)
        v = int(max(0.0, min(1.0, half)) * 255)
    elif raw < 0.0:
        span = 32767.0 + 32768.0
        half = (float(raw) + 32768.0) / span
        v = int(max(0.0, min(1.0, half)) * 255)
    else:
        v = int(max(0.0, min(32767.0, float(raw))) * 255 // 32767)
    if v <= XINPUT_TRIGGER_DEADZONE:
        return 0
    return min(255, v)


def normalize_sdl_trigger_button(pressed: bool) -> int:
    """數位板機鍵（部分 HID 映射為 button）。"""
    return 255 if pressed else 0


def analog_triggers_changed(
    lt: int, rt: int, prev_lt: int, prev_rt: int
) -> bool:
    return (
        abs(lt - prev_lt) >= ANALOG_TRIGGER_DELTA
        or abs(rt - prev_rt) >= ANALOG_TRIGGER_DELTA
    )


def should_trigger_heartbeat(
    lt: int,
    rt: int,
    *,
    last_push_at: float,
    now: float,
) -> bool:
    """板機按住時定期重送類比狀態。"""
    if lt <= 0 and rt <= 0:
        return False
    return (now - last_push_at) >= TRIGGER_HEARTBEAT_SEC
