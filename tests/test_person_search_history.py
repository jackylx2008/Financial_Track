from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from flows.gui.html_workbench import HtmlWorkbenchServer
from flows.modules.person_search_history import HISTORY_FILENAME, load_search_history, save_search_history


class PersonSearchHistoryTests(unittest.TestCase):
    def test_history_round_trip_deduplication_empty_and_recent_order(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.assertEqual(load_search_history(root)["person"], "")
            save_search_history(root, " Demo Person;1234 ", " 示例 ")
            save_search_history(root, "Sample Person", "sample")
            saved = save_search_history(root, "Demo Person;1234", "示例")
            self.assertEqual(load_search_history(root), saved)
            self.assertEqual(saved["person_history"], ["Demo Person;1234", "Sample Person"])
            self.assertEqual(saved["exclude_history"], ["示例", "sample"])
            cleared = save_search_history(root, "", "")
            self.assertEqual(cleared["person"], "")
            self.assertEqual(cleared["exclude"], "")
            self.assertEqual(cleared["person_history"], saved["person_history"])
            self.assertEqual(cleared["exclude_history"], saved["exclude_history"])

    def test_invalid_history_is_reported_and_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / HISTORY_FILENAME
            for value in ("{", "[]", '{"person": 1}', json.dumps({
                "person": "demo", "exclude": "", "person_history": [1], "exclude_history": [],
            })):
                path.write_text(value, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "历史文件格式无效"):
                    save_search_history(root, "demo", "sample")
                self.assertEqual(path.read_text(encoding="utf-8"), value)

    def test_failed_replacement_preserves_previous_history(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            saved = save_search_history(root, "Demo", "sample")
            with patch.object(Path, "replace", side_effect=OSError("demo write failure")):
                with self.assertRaises(OSError):
                    save_search_history(root, "Other", "")
            self.assertEqual(load_search_history(root), saved)

    def test_history_api_authentication_and_server_restart(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "config.yaml").write_text("{}", encoding="utf-8")
            for restart in (False, True):
                server = HtmlWorkbenchServer(root)
                try:
                    base = server.start().split("?", 1)[0] + "api/person-funds/history"
                    with self.assertRaises(HTTPError) as error:
                        urlopen(base, timeout=3)
                    self.assertEqual(error.exception.code, 403)
                    request = Request(base, data=b'{}', method="POST")
                    with self.assertRaises(HTTPError) as error:
                        urlopen(request, timeout=3)
                    self.assertEqual(error.exception.code, 403)
                    headers = {"Authorization": f"Bearer {server.token}"}
                    if not restart:
                        request = Request(base, data=json.dumps({
                            "person": "Demo Person", "exclude": "sample",
                        }).encode("utf-8"), headers=headers, method="POST")
                        with urlopen(request, timeout=3) as response:
                            self.assertEqual(json.load(response)["person"], "Demo Person")
                        request = Request(base, data=b'{"person": []}', headers=headers, method="POST")
                        with self.assertRaises(HTTPError) as error:
                            urlopen(request, timeout=3)
                        self.assertEqual(error.exception.code, 400)
                    with urlopen(Request(base, headers=headers), timeout=3) as response:
                        saved = json.load(response)
                    self.assertEqual(saved["person"], "Demo Person")
                    self.assertEqual(saved["exclude"], "sample")
                    self.assertEqual(saved["person_history"], ["Demo Person"])
                finally:
                    server.close()

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for browser logic tests")
    def test_browser_search_history_behavior(self) -> None:
        script = Path(__file__).with_name("person_search_history_browser.cjs")
        subprocess.run(["node", str(script)], check=True, capture_output=True, text=True)
