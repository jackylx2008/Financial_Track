from __future__ import annotations

import io
import logging
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from flows.order_image_ai import append_terminal_summary_log
from logging_config import (
    MAX_LOG_BYTES,
    get_logger,
    mask_log_monetary_value,
    redact_log_monetary_values,
    setup_logger,
)


class LoggingConfigTests(unittest.TestCase):
    def tearDown(self) -> None:
        root = logging.getLogger()
        for handler in root.handlers[:]:
            handler.close()
            root.removeHandler(handler)

    def test_setup_logger_writes_utf8_and_uses_rotation_limit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            log_path = Path(directory) / "nested" / "test.log"
            setup_logger("INFO", log_path)
            get_logger(__name__).info("中文日志")
            for handler in logging.getLogger().handlers:
                handler.flush()

            self.assertIn("中文日志", log_path.read_text(encoding="utf-8"))
            file_handlers = [handler for handler in logging.getLogger().handlers if hasattr(handler, "maxBytes")]
            self.assertEqual(len(file_handlers), 1)
            self.assertEqual(file_handlers[0].maxBytes, MAX_LOG_BYTES)
            self.assertEqual(file_handlers[0].backupCount, 5)
            self._close_root_handlers()

    def test_default_log_file_is_created_below_project_logs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project_root = Path(directory)
            with (
                patch("logging_config.DEFAULT_LOG_DIR", project_root / "logs"),
                patch("logging_config.sys.argv", ["demo_entry.py"]),
            ):
                setup_logger("INFO")
                get_logger(__name__).info("default path")
                for handler in logging.getLogger().handlers:
                    handler.flush()

            log_path = project_root / "logs" / "demo_entry.log"
            self.assertIn("default path", log_path.read_text(encoding="utf-8"))
            self._close_root_handlers()

    def test_log_directory_and_entry_name_build_log_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            log_dir = Path(directory) / "logs"
            setup_logger("INFO", entry_name="workflow", log_dir=log_dir)
            get_logger(__name__).info("workflow path")
            for handler in logging.getLogger().handlers:
                handler.flush()

            self.assertIn(
                "workflow path",
                (log_dir / "workflow.log").read_text(encoding="utf-8"),
            )
            self._close_root_handlers()

    def test_log_file_and_log_directory_are_mutually_exclusive(self) -> None:
        with self.assertRaisesRegex(ValueError, "不能同时指定"):
            setup_logger("INFO", "app.log", log_dir="logs")

    def test_unknown_log_level_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "未知日志级别"):
            setup_logger("NOT_A_LEVEL")

    def test_reconfiguration_closes_previous_file_handler(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "first.log"
            second = root / "second.log"
            setup_logger("INFO", first)
            setup_logger("INFO", second)
            first.unlink()
            self.assertFalse(first.exists())
            self._close_root_handlers()

    def test_amount_is_visible_on_console_but_redacted_from_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            log_path = Path(directory) / "privacy.log"
            console = io.StringIO()
            with redirect_stderr(console):
                setup_logger("INFO", log_path)
                get_logger(__name__).info(
                    "最终余额 1,234.56 人民币；amount=%s；笔数=7",
                    "88",
                )
                for handler in logging.getLogger().handlers:
                    handler.flush()

            displayed = console.getvalue()
            persisted = log_path.read_text(encoding="utf-8")
            self.assertIn("1,234.56", displayed)
            self.assertIn("amount=88", displayed)
            self.assertNotIn("1,234.56", persisted)
            self.assertNotIn("amount=88", persisted)
            self.assertIn("1,***.*6", persisted)
            self.assertIn("amount=8*", persisted)
            self.assertIn("笔数=7", persisted)
            self._close_root_handlers()

    def test_direct_terminal_summary_log_redacts_structured_amounts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            append_terminal_summary_log(
                root,
                {
                    "platform": "demo",
                    "results": [{"paid_amount": "321.00", "order_count": 1}],
                },
            )

            persisted = (root / "logs/order_image_ai.log").read_text(encoding="utf-8")
            self.assertNotIn("321.00", persisted)
            self.assertIn('"paid_amount": "3**.*0"', persisted)
            self.assertIn('"order_count": 1', persisted)

    def test_redactor_covers_currency_labels_and_keeps_dates_and_counts(self) -> None:
        source = (
            "日期=2016-01-01 10:00:00；交易金额：500；USD 12；2,104.81/RMB；"
            "balance=-88；订单笔数=7"
        )

        redacted = redact_log_monetary_values(source)

        for amount in ("500", "12", "2,104.81", "-88"):
            self.assertNotIn(amount, redacted)
        self.assertIn("2016-01-01 10:00:00", redacted)
        self.assertIn("订单笔数=7", redacted)

    def test_money_mask_keeps_first_and_last_only_when_long_enough(self) -> None:
        self.assertEqual(mask_log_monetary_value("1"), "1*")
        self.assertEqual(mask_log_monetary_value("12"), "1*")
        self.assertEqual(mask_log_monetary_value("123"), "1**")
        self.assertEqual(mask_log_monetary_value("1234"), "1**4")
        self.assertEqual(mask_log_monetary_value("-1,234.56"), "-1,***.*6")

    def test_currency_after_masked_amount_is_not_masked_twice(self) -> None:
        line = "邮件应还款额 300.00 CNY；区间净变动金额 -100.00 CNY"
        redacted = redact_log_monetary_values(line)

        self.assertIn("邮件应还款额 3**.*0 CNY", redacted)
        self.assertIn("区间净变动金额 -1**.*0 CNY", redacted)
        self.assertEqual(redact_log_monetary_values(redacted), redacted)

    @staticmethod
    def _close_root_handlers() -> None:
        root = logging.getLogger()
        for handler in root.handlers[:]:
            handler.close()
            root.removeHandler(handler)


if __name__ == "__main__":
    unittest.main()
