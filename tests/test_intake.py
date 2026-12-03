"""Checks against an exported Excel workbook and a real text-layer PDF."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import intake

SAMPLES = Path(intake.__file__).parent / "sample-inputs"
PDF = SAMPLES / "03-界面显示.pdf"
BOOK = SAMPLES / "02-边界验收.xlsx"


class TestIntake(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "inputs"
        self.root.mkdir()

    def change_book(self, **changes):
        output = self.root / "copy.xlsx"
        with ZipFile(BOOK) as original, ZipFile(output, "w", ZIP_DEFLATED) as result:
            for part in original.namelist():
                data = original.read(part)
                if part in changes:
                    data = changes[part](data)
                result.writestr(part, data)
        return output

    def test_utf8_and_markdown_hashed_original_line_references(self):
        for suffix in (".md", ".txt"):
            path = self.root / ("a" + suffix)
            raw = "\ufeff第一行\r\n\r\n第二条要求\n".encode("utf-8")
            path.write_bytes(raw)
            doc = intake.read_requirement(path.name, self.root)
            digest = hashlib.sha256(raw).hexdigest()
            self.assertEqual(doc["sha256"], digest)
            self.assertEqual(doc["segments"], [
                {"id": digest[:12]+"#L1", "text": "第一行"},
                {"id": digest[:12]+"#L3", "text": "第二条要求"}])

    def test_bad_path_or_bad_text_does_not_return_success(self):
        outside = self.base / "other.txt"
        outside.write_text("private marker")
        (self.root / "link.txt").symlink_to(outside)
        (self.root / "nested").symlink_to(self.base, target_is_directory=True)
        for name, raw in [("broken.txt", b"\xff"), ("binary.txt", b"x\0y"),
                          ("blank.md", b" \n"), ("unknown.json", b"{}")]:
            (self.root / name).write_bytes(raw)
        for name in [outside, "../other.txt", "link.txt", "nested/other.txt",
                     "broken.txt", "binary.txt", "blank.md", "unknown.json"]:
            with self.subTest(name=name), self.assertRaises(intake.IntakeError) as err:
                intake.read_requirement(name, self.root)
            self.assertNotIn("private marker", str(err.exception))
            self.assertNotIn(str(self.base), str(err.exception))

    def test_real_excel_export_locates_values(self):
        doc = intake.read_requirement(BOOK, SAMPLES)
        self.assertEqual(doc["sha256"], hashlib.sha256(BOOK.read_bytes()).hexdigest())
        values = {cell["id"].split("#", 1)[1]:cell["text"] for cell in doc["segments"]}
        self.assertEqual([values[f"'边界验收'!{address}"] for address in ("A3", "B3", "A4", "B4")],
                         ["0", "今天", "1", "明天"])
        self.assertEqual(doc["warnings"], [])

    def test_hidden_sheet_and_formula_cache(self):
        def hide(data):
            root = ET.fromstring(data)
            root.find("{*}sheets/{*}sheet").set("state", "veryHidden")
            return ET.tostring(root, encoding="utf-8")
        def formulas(data):
            root = ET.fromstring(data)
            for address in ("A3", "A4"):
                c = root.find(".//{*}c[@r='" + address + "']")
                formula = ET.Element(c.tag.replace("}c", "}f"))
                formula.text = "1+1"
                c.insert(0, formula)
                c.find("{*}v").text = "2" if address == "A3" else None
            return ET.tostring(root, encoding="utf-8")
        f = self.change_book(**{"xl/workbook.xml":hide, "xl/worksheets/sheet1.xml":formulas})
        result = intake.read_requirement(f, self.root)
        self.assertTrue(any("veryHidden" in warning for warning in result["warnings"]))
        self.assertTrue(any("=1+1" in row["text"] and "缓存：2" in row["text"] for row in result["segments"]))
        self.assertTrue(any("=1+1" in row["text"] and "缓存未知" in row["text"] for row in result["segments"]))

    def test_workbook_limits_macro_and_malformed_input(self):
        with patch.object(intake, "MAX_EXPANDED", 128), self.assertRaisesRegex(intake.IntakeError, "展开"):
            intake.read_requirement(BOOK, SAMPLES)
        with patch.object(intake, "MAX_FILE", 24), self.assertRaises(intake.IntakeError):
            intake.read_requirement(BOOK, SAMPLES)
        with patch.object(intake, "MAX_SEGMENTS", 1), self.assertRaises(intake.IntakeError):
            intake.read_requirement(BOOK, SAMPLES)
        f = self.change_book()
        with ZipFile(f, "a") as package:
            package.writestr("xl/vbaProject.bin", b"example")
        with self.assertRaisesRegex(intake.IntakeError, "宏"):
            intake.read_requirement(f, self.root)
        f.write_bytes(b"not a zip")
        with self.assertRaises(intake.IntakeError):
            intake.read_requirement(f, self.root)

    def test_pdf_two_real_pages_have_distinct_source_references(self):
        if not shutil.which("pdfunite"):
            self.skipTest("Optional Poppler pdfunite needed to concatenate test pages")
        p = self.root / "two.pdf"
        subprocess.run(["pdfunite", str(PDF), str(PDF), str(p)], capture_output=True, check=True)
        result = intake.read_requirement(p, self.root)
        sentences = [s for s in result["segments"] if "半角空格" in s["text"]]
        self.assertEqual(len(sentences), 2)
        self.assertIn("#P1:L", sentences[0]["id"])
        self.assertIn("#P2:L", sentences[1]["id"])
        self.assertEqual(sentences[0]["text"], sentences[1]["text"])

    def test_real_pdf_single_page_uses_source_hash(self):
        result = intake.read_requirement(PDF, SAMPLES)
        digest = hashlib.sha256(PDF.read_bytes()).hexdigest()
        self.assertTrue(all(s["id"].startswith(digest[:12]+"#P1:L") for s in result["segments"]))
        self.assertTrue(any("12 天后" in s["text"] for s in result["segments"]))

    def test_real_pdf_without_text_or_encrypted_rejected(self):
        try:
            from pypdf import PdfWriter
        except ImportError:
            self.skipTest("Optional pypdf creates encrypted and blank fixtures")
        for fixture in ("blank", "encrypted"):
            writer = PdfWriter()
            writer.add_blank_page(width=100, height=100)
            if fixture == "encrypted":
                writer.encrypt("test-only-password")
            output = self.root / (fixture + ".pdf")
            writer.write(output)
            message = "加密" if fixture == "encrypted" else "文本层"
            with self.subTest(fixture=fixture), self.assertRaisesRegex(intake.IntakeError, message):
                intake.read_requirement(output, self.root)


if __name__ == "__main__":
    unittest.main()
