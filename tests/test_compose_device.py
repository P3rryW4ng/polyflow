"""Check how the public Compose example interprets Android accessibility hierarchies."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

SPEC = spec_from_file_location("mixed_device", Path(__file__).resolve().parents[1] / "examples/mixed-tabs/device_check.py")
device = module_from_spec(SPEC)
SPEC.loader.exec_module(device)


def node(parent, resource="", text="", description="", **attrs):
    return ET.SubElement(parent, "node", {"package": device.PACKAGE, "resource-id": resource, "text": text,
                                         "content-desc": description, **attrs})


def scene_xml(scene):
    tree = ET.Element("hierarchy")
    if scene in ("04-guide", "05-guide-detail"):
        expanded = scene == "05-guide-detail"
        node(tree, "guide_title", "阅读指南")
        node(tree, "guide_toggle", "收起说明" if expanded else "展开说明",
             **{"class":"android.widget.Button", "clickable":"true"})
        if expanded:
            node(tree, device.PACKAGE + ":id/guide_detail", device.DETAIL)
        return tree
    active = "收藏" if scene in ("02-favorites", "07-select-after-guide") else "首页"
    bar = node(tree, "tabs")
    for index, title in enumerate(device.TABS):
        control = node(bar, f"tab_{index}", clickable=str(title != active).lower(), selected=str(title == active).lower())
        node(control, description=title)
    node(node(tree, "content"), "heading", active)
    node(tree, "guide", "阅读指南", clickable="true")
    return tree


class ComposeHierarchyTest(unittest.TestCase):
    def test_merged_tab_labels_and_actual_selected_bit(self):
        scene = "02-favorites"
        tree = scene_xml(scene)
        self.assertIn("唯一选中 Tab 为收藏", device.inspect_compose_scene(scene, ET.tostring(tree)))
        tree.find(".//*[@resource-id='tab_0']").set("selected", "true")
        with self.assertRaisesRegex(ValueError, "实际选中"):
            device.inspect_compose_scene(scene, ET.tostring(tree))

    def test_extra_content_rejected_even_if_accessibility_label_empty(self):
        tree = scene_xml("02-favorites")
        node(tree.find(".//*[@resource-id='content']"))
        with self.assertRaisesRegex(ValueError, "标题以外"):
            device.inspect_compose_scene("02-favorites", ET.tostring(tree))

    def test_guide_must_expand_before_detail_is_visible(self):
        with self.assertRaises(ValueError):
            device.inspect_compose_scene("04-guide", ET.tostring(scene_xml("05-guide-detail")))

    def test_frozen_assertions_replay_all_scenes_without_project_imports(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            script = folder / "replay_assertions.py"
            script.write_bytes(device.assertion_program())
            for scene in device.COMPOSE_SCENES:
                (folder / (scene + ".xml")).write_bytes(ET.tostring(scene_xml(scene)))
            result = subprocess.run([sys.executable, "-I", str(script), str(folder)], capture_output=True, check=True)
            self.assertEqual(len(result.stdout.splitlines()), len(device.COMPOSE_SCENES))
