"""ControllerGate 單元測試。"""

from __future__ import annotations

from core.controller_gate import ControllerGate


def test_claim_evicts_previous_owner() -> None:
    gate = ControllerGate()
    evicted: list[str] = []
    gate.claim(0, "follow", "f0", on_evict=lambda: evicted.append("follow"))
    gate.claim(0, "macro", "m0", on_evict=lambda: evicted.append("macro"))
    assert evicted == ["follow"]
    assert gate.owner(0) == ("macro", "m0")


def test_claim_different_controllers_do_not_evict() -> None:
    gate = ControllerGate()
    evicted: list[str] = []
    gate.claim(0, "follow", "f0", on_evict=lambda: evicted.append("f0"))
    gate.claim(1, "macro", "m1", on_evict=lambda: evicted.append("m1"))
    assert evicted == []
    assert gate.owner(0) == ("follow", "f0")
    assert gate.owner(1) == ("macro", "m1")


def test_release_only_matching_owner() -> None:
    gate = ControllerGate()
    gate.claim(1, "follow", "f1")
    gate.release(1, "macro", "m1")
    assert gate.owner(1) == ("follow", "f1")
    gate.release(1, "follow", "f1")
    assert gate.owner(1) is None
