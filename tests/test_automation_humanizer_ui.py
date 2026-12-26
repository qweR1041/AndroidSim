"""Tests for Humanizer trajectory/escaping and UI tree XML parsing + SoM annotation."""

from __future__ import annotations

import io
import unittest
from unittest.mock import MagicMock

from PIL import Image

from androidsim.adb import AdbResult
from androidsim.automation.humanizer import Humanizer, generate_human_swipe_path
from androidsim.automation.ui_tree import annotate_screenshot_som, parse_ui_xml

SAMPLE_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node index="0" text="" resource-id="" class="android.widget.FrameLayout" package="com.android.launcher3" content-desc="" clickable="false" scrollable="false" enabled="true" bounds="[0,0][1080,2400]">
    <node index="0" text="设置" resource-id="com.android.launcher3:id/icon" class="android.widget.TextView" package="com.android.launcher3" content-desc="设置" clickable="true" scrollable="false" enabled="true" bounds="[100,200][300,400]" />
    <node index="1" text="" resource-id="com.android.launcher3:id/search" class="android.widget.EditText" package="com.android.launcher3" content-desc="搜索应用" clickable="true" scrollable="false" enabled="true" bounds="[100,500][980,620]" />
  </node>
</hierarchy>"""


class TestAutomation(unittest.TestCase):
    def test_bezier_swipe_path_endpoints(self) -> None:
        pts = generate_human_swipe_path(500, 1800, 500, 400, steps=10)
        self.assertEqual(pts[0], (500, 1800))
        self.assertEqual(pts[-1], (500, 400))
        self.assertEqual(len(pts), 11)

    def test_humanizer_tap_and_type_unicode(self) -> None:
        adb = MagicMock()
        adb.shell.return_value = AdbResult(0, "Broadcasting: Intent\nresult=0", "")
        h = Humanizer(adb, seed=42)

        tap_res = h.tap(500, 600, jitter_px=3.0, pre_delay_ms=0)
        self.assertTrue(480 <= tap_res["x"] <= 520)
        self.assertTrue(580 <= tap_res["y"] <= 620)

        type_res = h.type_text("你好世界")
        self.assertEqual(type_res["method"], "clipboard_paste")

        ascii_res = h.type_text("hello world", wpm_delay=False)
        self.assertEqual(ascii_res["method"], "ascii_chunked")

        adb.get_screen_size.return_value = (720, 1600)
        scroll_res = h.scroll("down")
        self.assertIn("points", scroll_res)

    def test_ui_tree_parse_and_som_annotation(self) -> None:
        elements = parse_ui_xml(SAMPLE_XML, interactive_only=True)
        self.assertEqual(len(elements), 2)
        self.assertEqual(elements[0].text, "设置")
        self.assertEqual(elements[0].center, (200, 300))
        self.assertTrue(elements[1].editable)

        img = Image.new("RGB", (1080, 2400), color=(240, 240, 240))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        annotated = annotate_screenshot_som(buf.getvalue(), elements)
        out_img = Image.open(io.BytesIO(annotated))
        self.assertEqual(out_img.size, (1080, 2400))


if __name__ == "__main__":
    unittest.main()
