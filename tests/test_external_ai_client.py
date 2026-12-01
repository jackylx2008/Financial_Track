from __future__ import annotations

import unittest
import urllib.error
import json
from pathlib import Path
from unittest.mock import patch

from flows.context import AppContext
from flows.modules.ai_service_status import probe_ai_service
from flows.modules.llamacpp_client import LlamaCppClient, LlamaCppConfig
from flows.workflows.ai_self_check import run as run_ai_self_check


class ExternalAiClientTests(unittest.TestCase):
    def test_config_only_contains_external_service_connection_values(self) -> None:
        config = LlamaCppConfig.from_config(
            {
                "llamacpp": {
                    "base_url": "http://example.invalid:8080/v1",
                    "model": "demo-model",
                    "api_key": "demo-key",
                    "timeout_sec": 30,
                    "max_tokens": 256,
                    "temperature": 0.2,
                }
            },
            Path("project"),
        )

        self.assertEqual(config.base_url, "http://example.invalid:8080/v1")
        self.assertEqual(config.model, "demo-model")
        self.assertEqual(config.timeout_sec, 30)
        self.assertFalse(hasattr(config, "autostart"))
        self.assertFalse(hasattr(config, "server_path"))

    def test_unavailable_service_does_not_attempt_to_start_a_process(self) -> None:
        config = LlamaCppConfig.from_config({}, Path("project"))
        client = LlamaCppClient(config)

        with (
            patch.object(client, "check_server", side_effect=OSError("offline")),
            self.assertRaisesRegex(RuntimeError, "专用运行时项目"),
        ):
            client.ensure_server()

        self.assertFalse(hasattr(client, "start_server"))

    def test_connection_error_does_not_reveal_service_address(self) -> None:
        base_url = "http://user:sample-secret@example.invalid:8080/v1"
        client = LlamaCppClient(LlamaCppConfig.from_config({"llamacpp": {"base_url": base_url}}, Path("project")))
        with (
            patch.object(client, "check_server", side_effect=OSError(base_url)),
            self.assertRaises(RuntimeError) as error,
        ):
            client.ensure_server()

        self.assertNotIn(base_url, str(error.exception))
        self.assertNotIn("sample-secret", str(error.exception))

    def test_default_model_alias_uses_the_only_loaded_model(self) -> None:
        client = LlamaCppClient(LlamaCppConfig.from_config({}, Path("project")))

        client.assert_model_available({"data": [{"id": "demo-loaded-model"}]})

        self.assertEqual(client.resolved_model, "demo-loaded-model")

    def test_on_demand_probe_keeps_running_state_when_models_require_authentication(self) -> None:
        config = {
            "llamacpp": {
                "base_url": "http://example.invalid:8080/v1",
                "model": "demo-model",
                "status_timeout_sec": 2,
            }
        }
        unauthorized = urllib.error.HTTPError(
            "http://example.invalid:8080/v1/models",
            401,
            "Unauthorized",
            None,
            None,
        )
        with (
            patch.object(LlamaCppClient, "check_health", return_value={"status": "ok"}),
            patch.object(LlamaCppClient, "list_models", side_effect=unauthorized),
        ):
            status = probe_ai_service(config, Path("project"))

        self.assertTrue(status.running)
        self.assertTrue(status.healthy)
        self.assertIsNone(status.model_available)
        self.assertIn("HTTP 401", status.summary)

    def test_on_demand_probe_reports_loaded_model(self) -> None:
        config = {
            "llamacpp": {
                "base_url": "http://demo:secret@example.invalid:8080/v1?token=hidden",
                "model": "demo-model",
            }
        }
        with (
            patch.object(LlamaCppClient, "check_health", return_value={"status": "ok"}),
            patch.object(
                LlamaCppClient,
                "list_models",
                return_value={"data": [{"id": "demo-model"}]},
            ),
        ):
            status = probe_ai_service(config, Path("project"))

        self.assertTrue(status.model_available)
        self.assertFalse(hasattr(status, "available_models"))
        self.assertFalse(hasattr(status, "base_url"))

    def test_on_demand_probe_reports_service_not_started(self) -> None:
        offline = urllib.error.URLError(ConnectionRefusedError("offline"))
        with (
            patch.object(LlamaCppClient, "check_health", side_effect=offline),
            patch.object(LlamaCppClient, "list_models", side_effect=offline),
        ):
            status = probe_ai_service({}, Path("project"))

        self.assertFalse(status.running)
        self.assertFalse(status.healthy)
        self.assertIn("未检测到服务", status.summary)

    def test_self_check_output_does_not_expose_ai_configuration_or_model_paths(self) -> None:
        health = {"status": "ok", "model_path": "D:/private/model.gguf"}
        models = {"data": [{"id": "D:/private/model.gguf"}]}
        ctx = AppContext(
            project_root=Path("project"),
            config={
                "llamacpp": {
                    "base_url": "http://user:sample-secret@example.invalid:8080/v1",
                    "model": "local-model",
                    "api_key": "sample-api-key",
                }
            },
            entry_name="ai_self_check",
        )
        with (
            patch.object(LlamaCppClient, "check_server", return_value=(health, models)),
            patch.object(LlamaCppClient, "chat", return_value="ready"),
        ):
            result = run_ai_self_check(ctx, prompt="hello")

        serialized = json.dumps(result)
        for private_value in ("sample-secret", "sample-api-key", "example.invalid", "model.gguf"):
            self.assertNotIn(private_value, serialized)
        self.assertEqual(result["local_ai"], {"service_available": True, "model_available": True})

    def test_on_demand_probe_can_run_an_explicit_chat_test(self) -> None:
        config = {"llamacpp": {"model": "demo-model"}}
        with (
            patch.object(LlamaCppClient, "check_health", return_value={"status": "ok"}),
            patch.object(
                LlamaCppClient,
                "list_models",
                return_value={"data": [{"id": "demo-model"}, {"id": "demo-model"}]},
            ),
            patch.object(LlamaCppClient, "chat", return_value="你好，我可以帮助你。") as chat,
        ):
            status = probe_ai_service(config, Path("project"), test_prompt="你好")

        chat.assert_called_once_with("你好", max_tokens=64)
        self.assertTrue(status.chat_succeeded)
        self.assertEqual(status.chat_reply, "你好，我可以帮助你。")
        self.assertTrue(status.model_available)


if __name__ == "__main__":
    unittest.main()
