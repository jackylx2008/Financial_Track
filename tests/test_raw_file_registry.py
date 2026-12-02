from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from flows.modules.financial_attachment_reader import read_attachment_transactions
from flows.modules.raw_file_registry import REPLACE_RETRY_DELAYS, RawFileRegistry


class RawFileRegistryTests(unittest.TestCase):
    def test_transient_replace_permission_failure_retries_and_persists_cache(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "raw_data" / "bank" / "交通银行" / "sample.pdf"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"demo")
            registry = RawFileRegistry(root)
            real_replace = os.replace
            attempts = []

            def replace(temporary: Path, destination: Path) -> None:
                attempts.append((temporary, destination))
                if len(attempts) < 3:
                    raise PermissionError(13, "demo sharing conflict")
                real_replace(temporary, destination)

            expected = [{"transaction_id": "demo"}]
            with patch("flows.modules.raw_file_registry.os.replace", side_effect=replace):
                with patch("flows.modules.raw_file_registry.time.sleep") as sleep:
                    with self.assertLogs("flows.modules.raw_file_registry", level="INFO"):
                        registry.cache_transactions(source, expected, "demo-options")
            self.assertEqual([call.args[0] for call in sleep.call_args_list], list(REPLACE_RETRY_DELAYS[:2]))
            self.assertEqual(len({temporary for temporary, _ in attempts}), 1)
            self.assertEqual(RawFileRegistry(root).get_cached_transactions(source, "demo-options"), expected)
            self.assertEqual(list(source.parents[2].glob(".raw_file_registry.json.*.tmp")), [])

    def test_persistent_replace_failure_preserves_previous_index_and_cleans_temp(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "raw_data" / "sample.pdf"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"demo")
            registry = RawFileRegistry(root)
            previous = registry.path.read_bytes()
            with patch("flows.modules.raw_file_registry.os.replace", side_effect=PermissionError("demo denied")) as replace:
                with patch("flows.modules.raw_file_registry.time.sleep") as sleep:
                    with self.assertRaises(PermissionError):
                        registry.cache_transactions(source, [{"transaction_id": "demo"}])
            self.assertEqual(replace.call_count, len(REPLACE_RETRY_DELAYS) + 1)
            self.assertEqual(sleep.call_count, len(REPLACE_RETRY_DELAYS))
            self.assertEqual(registry.path.read_bytes(), previous)
            self.assertEqual(list(registry.path.parent.glob(".raw_file_registry.json.*.tmp")), [])

    def test_unrelated_replace_error_is_not_retried(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            registry = RawFileRegistry(Path(directory))
            previous = registry.path.read_bytes()
            with patch("flows.modules.raw_file_registry.os.replace", side_effect=OSError(28, "demo disk full")) as replace:
                with patch("flows.modules.raw_file_registry.time.sleep") as sleep:
                    with self.assertRaises(OSError):
                        registry._save()
            self.assertEqual(replace.call_count, 1)
            sleep.assert_not_called()
            self.assertEqual(registry.path.read_bytes(), previous)
            self.assertEqual(list(registry.path.parent.glob(".raw_file_registry.json.*.tmp")), [])

    def test_deferred_ai_cache_uses_each_documents_options(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "manifest.json"
            manifest.write_text(json.dumps([
                {"status": "success", "bank_key": "bocom", "output_files": [f"sample{index}.pdf"]}
                for index in range(2)
            ]), encoding="utf-8")
            registry = Mock()
            registry.get_cached_transactions.return_value = None
            with patch("flows.modules.financial_attachment_reader._read_pdf_transactions", return_value=[]):
                with patch("flows.modules.financial_attachment_reader.read_reviewed_pdf_pages", return_value=None):
                    with patch("flows.modules.financial_attachment_reader._read_attachment_with_ai", return_value=[]):
                        read_attachment_transactions(manifest, ai_fallback=Mock(), registry=registry)
        read_options = {call.args[0]: call.args[1] for call in registry.get_cached_transactions.call_args_list}
        write_options = {call.args[0]: call.args[2] for call in registry.cache_transactions.call_args_list}
        self.assertEqual(read_options, write_options)
        self.assertEqual(len(set(write_options.values())), 2)

    def test_cache_permission_error_does_not_discard_parsed_pdf_rows(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "sample.pdf"
            source.write_bytes(b"demo")
            manifest = Path(directory) / "manifest.json"
            manifest.write_text(json.dumps([{
                "status": "success", "bank_key": "bocom", "output_files": [str(source)],
            }]), encoding="utf-8")
            registry = Mock()
            registry.get_cached_transactions.return_value = None
            registry.cache_transactions.side_effect = PermissionError("demo cache locked")
            expected = [{"transaction_id": "demo", "bank_key": "bocom"}]
            with patch("flows.modules.financial_attachment_reader._read_pdf_transactions", return_value=expected):
                with self.assertLogs("flows.modules.financial_attachment_reader", level="WARNING"):
                    rows, stats = read_attachment_transactions(manifest, registry=registry)
        self.assertEqual(rows, expected)
        self.assertEqual(stats["parse_failures"], [])
        self.assertEqual(stats["unresolved_files"], [])
        self.assertEqual(stats["cache_write_failures"], ["sample.pdf: PermissionError"])

    def test_source_permission_error_remains_unresolved_and_is_not_cached(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "manifest.json"
            manifest.write_text(json.dumps([{
                "status": "success", "bank_key": "bocom", "output_files": ["sample.pdf"],
            }]), encoding="utf-8")
            registry = Mock()
            registry.get_cached_transactions.return_value = None
            with patch("flows.modules.financial_attachment_reader._read_pdf_transactions", side_effect=PermissionError()):
                with self.assertLogs("flows.modules.financial_attachment_reader", level="ERROR"):
                    rows, stats = read_attachment_transactions(manifest, registry=registry)
        self.assertEqual(rows, [])
        self.assertIn("读取文件被拒绝", stats["unresolved_files"][0]["reason"])
        registry.cache_transactions.assert_not_called()

    def test_indexes_file_metadata_and_source_categories(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "raw_data"
            mail_pdf = raw / "bank" / "工商银行" / "statement.pdf"
            manual_csv = raw / "bank" / "工商银行" / "download.csv"
            screenshot = raw / "phone" / "sample.png"
            for path in (mail_pdf, manual_csv, screenshot):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"demo:" + path.suffix.encode())
            manifest_paths = {mail_pdf.resolve()}

            RawFileRegistry(root, manifest_paths)
            payload = json.loads((raw / "raw_file_registry.json").read_text(encoding="utf-8"))
            indexed = {item["relative_path"]: item for item in payload["files"]}

        self.assertEqual(indexed["raw_data/bank/工商银行/statement.pdf"]["source_category"], "email_attachment")
        self.assertEqual(indexed["raw_data/bank/工商银行/download.csv"]["source_category"], "bank_manual_or_extracted")
        self.assertEqual(
            indexed["raw_data/phone/sample.png"]["source_category"],
            "transaction_or_service_screenshot",
        )
        self.assertEqual(indexed["raw_data/bank/工商银行/statement.pdf"]["byte_size"], len(b"demo:.pdf"))
        self.assertEqual(len(indexed["raw_data/bank/工商银行/statement.pdf"]["sha256"]), 64)
        self.assertTrue(indexed["raw_data/bank/工商银行/statement.pdf"]["modified_at_utc"])

    def test_email_normalization_reuses_unchanged_file_and_reprocesses_changed_hash(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "raw_data" / "financial_email" / "extracted" / "sample.pdf"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"demo pdf v1")
            manifest_path = root / "raw_data" / "financial_email" / "manifest.json"
            manifest_path.write_text(
                json.dumps([{"status": "success", "bank_key": "icbc", "output_files": [str(source)]}]),
                encoding="utf-8",
            )
            parser = patch(
                "flows.modules.financial_attachment_reader._read_pdf_transactions",
                return_value=[{"transaction_id": "tx-demo", "bank_key": "icbc"}],
            )
            with parser as parse_pdf:
                first, _ = read_attachment_transactions(manifest_path)
                second, second_stats = read_attachment_transactions(manifest_path)
                source.write_bytes(b"demo pdf v2")
                third, _ = read_attachment_transactions(manifest_path)

        self.assertEqual(len(first), 1)
        self.assertEqual(second, first)
        self.assertEqual(second_stats["files_skipped_unchanged"], 1)
        self.assertEqual(second_stats["files_normalized"], 0)
        self.assertEqual(third, first)
        self.assertEqual(parse_pdf.call_count, 2)

    def test_normalization_creates_registry_even_without_attachment_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "raw_data"
            screenshot = raw / "phone" / "sample.png"
            screenshot.parent.mkdir(parents=True)
            screenshot.write_bytes(b"demo screenshot")
            manifest_path = raw / "financial_email" / "missing_manifest.json"

            rows, _stats = read_attachment_transactions(manifest_path)

            payload = json.loads((raw / "raw_file_registry.json").read_text(encoding="utf-8"))

        self.assertEqual(rows, [])
        self.assertEqual(payload["files"][0]["source_category"], "transaction_or_service_screenshot")


if __name__ == "__main__":
    unittest.main()
