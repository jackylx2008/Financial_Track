from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from flows.modules.business_data_cleanup import clear_business_data, cleanup_targets


class BusinessDataCleanupTests(unittest.TestCase):
    def test_normalized_cleanup_removes_normalized_and_requested_derived_directories(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processed = root / "processed_data"
            to_clear = [root / "normalized_data", processed / "normalization"] + [
                processed / name for name in ("fund_pool", "ledger", "review")
            ]
            to_preserve = [processed / name for name in ("pdf_html_review", "tmp")]
            for folder in to_clear + to_preserve:
                folder.mkdir(parents=True)
                (folder / "sample.json").write_text("{}", encoding="utf-8")

            result = clear_business_data(root, {}, "normalized")

            self.assertEqual(result["status"], "cleared")
            self.assertEqual(len(result["paths"]), 5)
            self.assertTrue(all(not folder.exists() for folder in to_clear))
            self.assertTrue(all(folder.is_dir() for folder in to_preserve))

    def test_email_cleanup_removes_configured_downloads_and_extracted_bank_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            downloads = root / "raw_data" / "email_sample"
            bank = root / "raw_data" / "bank"
            other_source = root / "raw_data" / "orders"
            for folder in (downloads, bank, other_source):
                folder.mkdir(parents=True)
                (folder / "sample.txt").write_text("sample", encoding="utf-8")
            registry = root / "raw_data" / "raw_file_registry.json"
            registry.write_text(
                '{"files":[{"relative_path":"raw_data/email_sample/a.pdf"},'
                '{"relative_path":"raw_data/bank/a.pdf"},'
                '{"relative_path":"raw_data/orders/a.png"}]}',
                encoding="utf-8",
            )
            config = {"financial_email": {"output_dir": "raw_data/email_sample"}}

            result = clear_business_data(root, config, "email_raw")

            self.assertEqual(len(result["paths"]), 2)
            self.assertFalse(downloads.exists())
            self.assertFalse(bank.exists())
            self.assertTrue(other_source.is_dir())
            self.assertEqual(
                json.loads(registry.read_text(encoding="utf-8"))["files"],
                [{"relative_path": "raw_data/orders/a.png"}],
            )

    def test_pdf_html_review_cleanup_removes_review_data_and_preserves_tmp(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf_review = root / "processed_data" / "pdf_html_review"
            temporary = root / "processed_data" / "tmp"
            for folder in (pdf_review, temporary):
                folder.mkdir(parents=True)
                (folder / "sample.json").write_text("{}", encoding="utf-8")

            result = clear_business_data(root, {}, "pdf_html_review")

            self.assertEqual(result["status"], "cleared")
            self.assertFalse(pdf_review.exists())
            self.assertTrue(temporary.is_dir())

    def test_email_cleanup_rejects_output_outside_project_raw_data(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            root.mkdir()
            outside = Path(directory) / "outside"
            outside.mkdir()
            (outside / "sample.txt").write_text("sample", encoding="utf-8")
            config = {"financial_email": {"output_dir": str(outside)}}

            with self.assertRaisesRegex(ValueError, "超出允许的数据目录"):
                clear_business_data(root, config, "email_raw")

            self.assertTrue((outside / "sample.txt").is_file())

    def test_cleanup_targets_expose_exact_descriptions_and_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            targets = cleanup_targets(Path(directory), {})

        self.assertEqual(set(targets), {"normalized", "email_raw", "pdf_html_review"})
        self.assertEqual(
            [path.name for path in targets["normalized"].paths],
            ["normalized_data", "normalization", "fund_pool", "ledger", "review"],
        )
        self.assertEqual(targets["email_raw"].paths[0].name, "financial_email")
        self.assertEqual(targets["email_raw"].paths[1].name, "bank")
        self.assertEqual(targets["pdf_html_review"].paths[0].name, "pdf_html_review")


if __name__ == "__main__":
    unittest.main()
