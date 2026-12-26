"""Android Accessibility UI tree parser and Set-of-Mark (SoM) screenshot annotator."""

from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass

from PIL import Image, ImageDraw, ImageFont

BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


@dataclass
class UiElement:
    mark_id: int
    text: str
    content_desc: str
    resource_id: str
    class_name: str
    package: str
    bounds: tuple[int, int, int, int]
    center: tuple[int, int]
    clickable: bool
    scrollable: bool
    editable: bool
    enabled: bool
    checked: bool
    focused: bool

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def parse_bounds(bounds_str: str) -> tuple[int, int, int, int] | None:
    m = BOUNDS_RE.match(bounds_str or "")
    if not m:
        return None
    x1, y1, x2, y2 = (int(m.group(i)) for i in range(1, 5))
    if x2 <= x1 or y2 <= y1:
        return None
    return x1, y1, x2, y2


def parse_ui_xml(xml_text: str, *, interactive_only: bool = False) -> list[UiElement]:
    """Parse `uiautomator dump` XML into structured UiElement objects."""
    if not xml_text or "<hierarchy" not in xml_text:
        return []
    xml_clean = xml_text[xml_text.find("<hierarchy") :]
    root = ET.fromstring(xml_clean)
    elements: list[UiElement] = []
    mark_counter = 1

    for node in root.iter("node"):
        attrib = node.attrib
        bounds = parse_bounds(attrib.get("bounds", ""))
        if not bounds:
            continue
        clickable = attrib.get("clickable") == "true"
        scrollable = attrib.get("scrollable") == "true"
        cls = attrib.get("class", "")
        editable = "EditText" in cls or attrib.get("focusable") == "true" and clickable
        text = attrib.get("text", "").strip()
        desc = attrib.get("content-desc", "").strip()
        res_id = attrib.get("resource-id", "").strip()
        enabled = attrib.get("enabled", "true") == "true"

        is_interactive = clickable or scrollable or "EditText" in cls
        if interactive_only and not is_interactive:
            continue

        cx = (bounds[0] + bounds[2]) // 2
        cy = (bounds[1] + bounds[3]) // 2
        elements.append(
            UiElement(
                mark_id=mark_counter,
                text=text,
                content_desc=desc,
                resource_id=res_id,
                class_name=cls,
                package=attrib.get("package", ""),
                bounds=bounds,
                center=(cx, cy),
                clickable=clickable,
                scrollable=scrollable,
                editable=editable,
                enabled=enabled,
                checked=attrib.get("checked") == "true",
                focused=attrib.get("focused") == "true",
            )
        )
        mark_counter += 1
    return elements


def annotate_screenshot_som(png_bytes: bytes, elements: list[UiElement]) -> bytes:
    """Draw numbered Set-of-Mark bounding boxes over interactive UI elements for VLM Agents."""
    img = Image.open(io.BytesIO(png_bytes)).convert("RGBA")
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font = ImageFont.load_default()

    palette = [
        (239, 68, 68, 220),
        (37, 99, 235, 220),
        (16, 185, 129, 220),
        (217, 119, 6, 220),
        (147, 51, 234, 220),
    ]

    for el in elements:
        if not (el.clickable or el.scrollable or el.editable):
            continue
        x1, y1, x2, y2 = el.bounds
        color = palette[(el.mark_id - 1) % len(palette)]
        draw.rectangle([x1, y1, x2, y2], outline=color, width=3)
        label = f"{el.mark_id}"
        tag_w = max(22, len(label) * 9 + 10)
        tag_h = 18
        ty = max(0, y1 - tag_h)
        draw.rectangle([x1, ty, x1 + tag_w, ty + tag_h], fill=color)
        draw.text((x1 + 5, ty + 3), label, fill=(255, 255, 255, 255), font=font)

    combined = Image.alpha_composite(img, overlay).convert("RGB")
    out = io.BytesIO()
    combined.save(out, format="PNG")
    return out.getvalue()
