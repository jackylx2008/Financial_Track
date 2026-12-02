from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from flows.workflows.bank_transaction_consolidate import _write_jsonl_atomically


class BankTransactionJsonlWriteTests(unittest.TestCase):
    def test_writes_utf8_jsonl_and_replaces_existing_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bank_transactions.jsonl"
            path.write_text('{"previous":true}\n', encoding="utf-8")
            records = [{"counterparty": "示例对象", "amount": "12.34"}, {"source": "demo"}]

            _write_jsonl_atomically(path, records)

            self.assertEqual([json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()], records)
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
