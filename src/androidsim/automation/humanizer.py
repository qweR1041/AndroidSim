"""Humanized input generator for Agent-driven Android control."""

from __future__ import annotations

import math
import random
import time
from typing import Literal, Sequence

from ..adb import AdbClient, posix_quote


def cubic_bezier_points(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    steps: int = 16,
) -> list[tuple[int, int]]:
    """Sample points along a cubic Bezier curve with ease-in-out timing."""
    pts: list[tuple[int, int]] = []
    steps = max(2, steps)
    for i in range(steps + 1):
        u = i / steps
        t = u * u * (3.0 - 2.0 * u)
        mt = 1.0 - t
        x = (mt**3) * p0[0] + 3 * (mt**2) * t * p1[0] + 3 * mt * (t**2) * p2[0] + (t**3) * p3[0]
        y = (mt**3) * p0[1] + 3 * (mt**2) * t * p1[1] + 3 * mt * (t**2) * p2[1] + (t**3) * p3[1]
        pts.append((int(round(x)), int(round(y))))
    return pts


def generate_human_swipe_path(
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    *,
    steps: int = 14,
    curvature: float = 0.12,
    rng: random.Random | None = None,
) -> list[tuple[int, int]]:
    """Generate a slightly curved human-like drag/swipe trajectory between two points."""
    gen = rng or random.Random()
    dx = x2 - x1
    dy = y2 - y1
    dist = math.hypot(dx, dy)
    if dist < 2:
        return [(x1, y1), (x2, y2)]

    nx = -dy / dist
    ny = dx / dist
    arc = dist * curvature * gen.uniform(-1.0, 1.0)
    p1 = (x1 + dx * 0.30 + nx * arc, y1 + dy * 0.30 + ny * arc)
    p2 = (x1 + dx * 0.72 + nx * arc * 0.6, y1 + dy * 0.72 + ny * arc * 0.6)
    return cubic_bezier_points((float(x1), float(y1)), p1, p2, (float(x2), float(y2)), steps=steps)


class Humanizer:
    """Simulates realistic human touch, swipe, scroll, and typing cadence over ADB."""

    def __init__(self, adb: AdbClient, *, seed: int | None = None) -> None:
        self.adb = adb
        self.rng = random.Random(seed)

    def _jitter(
        self,
        x: int,
        y: int,
        sigma: float,
        max_bounds: tuple[int, int] | None = None,
    ) -> tuple[int, int]:
        if sigma <= 0:
            tx, ty = x, y
        else:
            tx = x + int(round(self.rng.gauss(0, sigma)))
            ty = y + int(round(self.rng.gauss(0, sigma)))
        tx = max(0, tx)
        ty = max(0, ty)
        if max_bounds:
            tx = min(max(0, max_bounds[0] - 1), tx)
            ty = min(max(0, max_bounds[1] - 1), ty)
        return tx, ty

    def tap(self, x: int, y: int, *, jitter_px: float = 3.0, pre_delay_ms: int = 35) -> dict[str, int]:
        if pre_delay_ms > 0:
            time.sleep(self.rng.uniform(0.5, 1.3) * pre_delay_ms / 1000.0)
        tx, ty = self._jitter(x, y, jitter_px)
        hold_ms = self.rng.randint(45, 95)
        self.adb.shell(f"input touchscreen swipe {tx} {ty} {tx} {ty} {hold_ms}", check=True)
        return {"x": tx, "y": ty, "hold_ms": hold_ms}

    def double_tap(self, x: int, y: int, *, jitter_px: float = 2.0) -> dict[str, int]:
        tx, ty = self._jitter(x, y, jitter_px)
        self.adb.shell(f"input tap {tx} {ty}", check=True)
        time.sleep(self.rng.uniform(0.08, 0.14))
        self.adb.shell(f"input tap {tx} {ty}", check=True)
        return {"x": tx, "y": ty}

    def long_press(self, x: int, y: int, *, duration_ms: int = 850, jitter_px: float = 2.0) -> dict[str, int]:
        tx, ty = self._jitter(x, y, jitter_px)
        dur = max(300, duration_ms + self.rng.randint(-60, 80))
        self.adb.shell(f"input touchscreen swipe {tx} {ty} {tx} {ty} {dur}", check=True)
        return {"x": tx, "y": ty, "duration_ms": dur}

    def swipe(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        *,
        duration_ms: int = 380,
        human_curve: bool = True,
    ) -> dict[str, object]:
        sx, sy = self._jitter(x1, y1, 2.5)
        ex, ey = self._jitter(x2, y2, 2.5)
        dur = max(120, duration_ms + self.rng.randint(-35, 55))
        if not human_curve:
            self.adb.shell(f"input touchscreen swipe {sx} {sy} {ex} {ey} {dur}", check=True)
            return {"points": [(sx, sy), (ex, ey)], "duration_ms": dur}

        points = generate_human_swipe_path(sx, sy, ex, ey, steps=8, rng=self.rng)
        step_sleep = max(0.01, (dur / 1000.0) / max(1, len(points) - 1))
        cmds: list[str] = [f"input motionevent DOWN {points[0][0]} {points[0][1]}"]
        for px, py in points[1:-1]:
            cmds.append(f"sleep {step_sleep:.3f}")
            cmds.append(f"input motionevent MOVE {px} {py}")
        cmds.append(f"sleep {step_sleep:.3f}")
        cmds.append(f"input motionevent UP {points[-1][0]} {points[-1][1]}")
        res = self.adb.shell(" && ".join(cmds), timeout=max(15.0, dur / 1000.0 + 5.0))
        if not res.ok:
            self.adb.shell(f"input touchscreen swipe {sx} {sy} {ex} {ey} {dur}", check=True)
        return {"points": points, "duration_ms": dur}

    def scroll(
        self,
        direction: Literal["down", "up", "left", "right"] = "down",
        *,
        distance_ratio: float = 0.52,
        duration_ms: int = 380,
    ) -> dict[str, object]:
        """Resolution-adaptive human scroll (`down` reveals content below by dragging finger upward)."""
        w, h = self.adb.get_screen_size()
        ratio = max(0.15, min(0.82, distance_ratio))
        cx, cy = w // 2, h // 2
        if direction == "down":
            dy = int(h * ratio / 2)
            return self.swipe(cx, cy + dy, cx, cy - dy, duration_ms=duration_ms)
        if direction == "up":
            dy = int(h * ratio / 2)
            return self.swipe(cx, cy - dy, cx, cy + dy, duration_ms=duration_ms)
        if direction == "right":
            dx = int(w * ratio / 2)
            return self.swipe(cx + dx, cy, cx - dx, cy, duration_ms=duration_ms)
        if direction == "left":
            dx = int(w * ratio / 2)
            return self.swipe(cx - dx, cy, cx + dx, cy, duration_ms=duration_ms)
        raise ValueError(f"Unsupported scroll direction: {direction}")

    def type_text(self, text: str, *, clear_first: bool = False, wpm_delay: bool = True) -> dict[str, object]:
        if clear_first:
            self.adb.shell("input keyevent KEYCODE_CTRL_A && input keyevent KEYCODE_DEL")

        if not text:
            return {"method": "empty", "length": 0}

        is_ascii = all(32 <= ord(c) < 127 for c in text)
        if is_ascii:
            chunks: list[str] = []
            i = 0
            while i < len(text):
                step = self.rng.randint(2, 6) if wpm_delay else len(text)
                chunks.append(text[i : i + step])
                i += step
            for chunk in chunks:
                escaped = self._escape_adb_input_text(chunk)
                self.adb.shell(f"input text {posix_quote(escaped)}", check=True)
                if wpm_delay and len(chunks) > 1:
                    time.sleep(self.rng.uniform(0.06, 0.16))
            return {"method": "ascii_chunked", "length": len(text)}

        # Safe POSIX single-quoted Unicode / Chinese input (prevents `$` or backtick expansion)
        q_txt = posix_quote(text)
        bcast = self.adb.shell(f"am broadcast -a ADB_INPUT_TEXT --es msg {q_txt}")
        if bcast.ok and "result=0" not in bcast.stdout:
            return {"method": "adb_keyboard", "length": len(text)}

        self.adb.shell(f"cmd clipboard set text {q_txt}")
        time.sleep(0.06)
        self.adb.shell("input keyevent KEYCODE_PASTE", check=True)
        return {"method": "clipboard_paste", "length": len(text)}

    @staticmethod
    def _escape_adb_input_text(chunk: str) -> str:
        # Inside single-quoted `input text '...'`, Android's `input` command itself only needs `%s` for spaces.
        return chunk.replace(" ", "%s")

    def press_key(self, key: str | int) -> dict[str, str]:
        key_str = str(key).upper()
        aliases = {
            "HOME": "KEYCODE_HOME",
            "BACK": "KEYCODE_BACK",
            "RECENT": "KEYCODE_APP_SWITCH",
            "RECENTS": "KEYCODE_APP_SWITCH",
            "ENTER": "KEYCODE_ENTER",
            "DEL": "KEYCODE_DEL",
            "BACKSPACE": "KEYCODE_DEL",
            "POWER": "KEYCODE_POWER",
            "VOLUME_UP": "KEYCODE_VOLUME_UP",
            "VOLUME_DOWN": "KEYCODE_VOLUME_DOWN",
            "ESCAPE": "KEYCODE_ESCAPE",
            "MENU": "KEYCODE_MENU",
            "TAB": "KEYCODE_TAB",
        }
        keycode = aliases.get(
            key_str,
            key_str if key_str.startswith("KEYCODE_") or key_str.isdigit() else f"KEYCODE_{key_str}",
        )
        self.adb.shell(f"input keyevent {keycode}", check=True)
        return {"keycode": keycode}

    def run_sequence(self, actions: Sequence[dict[str, object]]) -> list[dict[str, object]]:
        results: list[dict[str, object]] = []
        for act in actions:
            kind = str(act.get("type", "")).lower()
            if kind == "tap":
                results.append(self.tap(int(act["x"]), int(act["y"])))  # type: ignore[arg-type]
            elif kind == "double_tap":
                results.append(self.double_tap(int(act["x"]), int(act["y"])))  # type: ignore[arg-type]
            elif kind == "long_press":
                results.append(
                    self.long_press(int(act["x"]), int(act["y"]), duration_ms=int(act.get("duration_ms", 850)))  # type: ignore[arg-type]
                )
            elif kind == "swipe":
                results.append(
                    self.swipe(int(act["x1"]), int(act["y1"]), int(act["x2"]), int(act["y2"]))  # type: ignore[arg-type]
                )
            elif kind == "scroll":
                results.append(self.scroll(str(act.get("direction", "down"))))  # type: ignore[arg-type]
            elif kind == "type":
                results.append(self.type_text(str(act.get("text", ""))))
            elif kind == "key":
                results.append(self.press_key(str(act.get("key", "HOME"))))
            elif kind == "wait":
                sec = float(act.get("seconds", 1.0))  # type: ignore[arg-type]
                time.sleep(max(0.0, sec))
                results.append({"waited": sec})
            else:
                raise ValueError(f"Unsupported action type: {kind}")
        return results
