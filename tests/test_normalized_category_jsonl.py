from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from flows.workflows.transaction_normalize import _write_category_jsonl


class NormalizedCategoryJsonlTests(unittest.TestCase):
    def test_category_outputs_preserve_utf8_chinese_and_separate_payment_data(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processing = root / "processed_data" / "normalization"
            output = root / "normalized_data"
            processing.mkdir(parents=True)
            output.mkdir()
            bank_rows = [
                {"bank_key": "icbc", "summary": "工资入账"},
                {"bank_key": "alipay", "summary": "支付宝消费"},
                {"bank_key": "wechat", "summary": "微信退款"},
            ]
            orders = [{"platform": "taobao", "title": "示例商品"}]
            (processing / "bank_transactions.jsonl").write_text(
                "\n".join(json.dumps(item, ensure_ascii=False) for item in bank_rows) + "\n",
                encoding="utf-8",
            )
            (processing / "orders.jsonl").write_text(
                json.dumps(orders[0], ensure_ascii=False) + "\n", encoding="utf-8"
            )

            result = _write_category_jsonl(processing, output, ["bank", "orders"])

            self.assertEqual(result["counts"], {"bank": 1, "payment": 2, "service": 1})
            bank_bytes = (output / "bank_transactions.jsonl").read_bytes()
            payment_bytes = (output / "payment_transactions.jsonl").read_bytes()
            service_bytes = (output / "service_transactions.jsonl").read_bytes()
            self.assertFalse(bank_bytes.startswith(b"\xef\xbb\xbf"))
            self.assertIn("工资入账".encode("utf-8"), bank_bytes)
            self.assertIn("支付宝消费".encode("utf-8"), payment_bytes)
            self.assertIn("微信退款".encode("utf-8"), payment_bytes)
            self.assertIn("示例商品".encode("utf-8"), service_bytes)
            self.assertEqual(json.loads(payment_bytes.decode("utf-8").splitlines()[0])['bank_key'], "alipay")

    def test_bank_only_update_keeps_existing_service_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processing = root / "processed_data" / "normalization"
            output = root / "normalized_data"
            processing.mkdir(parents=True)
            output.mkdir()
            (processing / "bank_transactions.jsonl").write_text(
                '{"bank_key":"icbc","summary":"工资"}\n', encoding="utf-8"
            )
            service_path = output / "service_transactions.jsonl"
            service_path.write_text('{"title":"已有订单"}\n', encoding="utf-8")

            _write_category_jsonl(processing, output, ["bank"])

            self.assertEqual(service_path.read_text(encoding="utf-8"), '{"title":"已有订单"}\n')
            self.assertEqual((output / "payment_transactions.jsonl").read_text(encoding="utf-8"), "")


if __name__ == "__main__":
    unittest.main()
