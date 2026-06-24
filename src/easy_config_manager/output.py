from __future__ import annotations

import os
import sys

from easy_config_manager.model import ColorMode


class Output:
    def __init__(self, *, color: ColorMode = ColorMode.AUTO) -> None:
        self.color = color

    @property
    def use_color(self) -> bool:
        if self.color is ColorMode.NEVER:
            return False
        if self.color is ColorMode.ALWAYS:
            return "NO_COLOR" not in os.environ
        return sys.stdout.isatty() and "NO_COLOR" not in os.environ

    def style(self, text: str, code: str) -> str:
        if not self.use_color:
            return text
        return f"\033[{code}m{text}\033[0m"

    def status(self, value: str) -> str:
        upper = value.upper()
        if any(word in upper for word in ("ERROR", "BLOCKED", "FAILED", "UNSAFE")):
            return self.style(upper, "31")
        if any(word in upper for word in ("CHANGED", "UPDATE", "CREATE", "WARNING")):
            return self.style(upper, "33")
        if any(word in upper for word in ("SAME", "OK", "VALID")):
            return self.style(upper, "32")
        return upper


def cast_color_mode(value: str) -> ColorMode:
    for mode in ColorMode:
        if value == mode.value:
            return mode
    raise ValueError(f"unsupported color mode: {value}")
