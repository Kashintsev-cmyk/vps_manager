"""Unit tests for the optional read-only analysis features."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from vps_manager.analysis import (
    AnalysisConfig,
    AnalysisError,
    build_payload,
    parse_answer,
)
from vps_manager.diagnostics import _scan_directory


class AnalysisTests(unittest.TestCase):
    def test_disabled_by_default(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(AnalysisConfig.from_env())

    def test_remote_config_requires_tls_and_key(self) -> None:
        env = {
            "LLM_ENABLED": "1",
            "LLM_MODEL": "example",
            "LLM_API_KEY": "never-log-this",
            "LLM_URL": "http://example.org/v1/chat/completions",
        }
        with (
            patch.dict(os.environ, env, clear=True),
            self.assertRaises(AnalysisError) as exc,
        ):
            AnalysisConfig.from_env()
        self.assertNotIn(env["LLM_API_KEY"], str(exc.exception))
        env["LLM_URL"] = "https://example.org/v1/chat/completions"
        with patch.dict(os.environ, env, clear=True):
            config = AnalysisConfig.from_env()
        self.assertIsNotNone(config)
        self.assertNotIn(env["LLM_API_KEY"], repr(config))

    def test_local_endpoint_without_key(self) -> None:
        env = {
            "LLM_ENABLED": "1",
            "LLM_MODEL": "example",
            "LLM_URL": "http://127.0.0.1:11434/v1/chat/completions",
        }
        with patch.dict(os.environ, env, clear=True):
            self.assertIsNotNone(AnalysisConfig.from_env())

    def test_payload_has_no_tools_or_key(self) -> None:
        config = AnalysisConfig(
            "https://example.org/v1/chat/completions", "example", "secret-key"
        )
        payload = build_payload(config, "CPU?", {"cpu_percent": 10})
        text = json.dumps(payload)
        self.assertNotIn("secret-key", text)
        self.assertNotIn("tools", payload)
        self.assertFalse(payload["stream"])
        with self.assertRaises(AnalysisError):
            build_payload(config, "x" * 1001, {})

    def test_invalid_provider_output_does_not_leak_body(self) -> None:
        self.assertEqual(
            parse_answer(b'{"choices":[{"message":{"content":"ok"}}]}'), "ok"
        )
        for body in (b"secret-body", b"{}", b'{"choices":[]}'):
            with self.assertRaises(AnalysisError) as exc:
                parse_answer(body)
            self.assertNotIn("secret-body", str(exc.exception))


class CleanupTests(unittest.TestCase):
    def test_scan_only_old_regular_non_linked_files(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            old = root / "stale"
            old.write_bytes(b"x" * 4096)
            timestamp = time.time() - 9 * 24 * 60 * 60
            os.utime(old, (timestamp, timestamp))
            fresh = root / "fresh"
            fresh.write_text("new")
            (root / "symlink").symlink_to(old)
            (root / "subdirectory").mkdir()
            hardlinked = root / "hardlinked"
            hardlinked.write_text("old")
            os.utime(hardlinked, (timestamp, timestamp))
            os.link(hardlinked, root / "another")
            before = set(root.iterdir())
            result = _scan_directory(folder, "test", min_age=7 * 24 * 60 * 60)
            self.assertEqual(result.files, 1)
            self.assertEqual(result.allocated_bytes, old.stat().st_blocks * 512)
            self.assertTrue(result.available)
            self.assertEqual(before, set(root.iterdir()))
            self.assertEqual(old.read_bytes(), b"x" * 4096)

    def test_suffix_and_entry_limit(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "package.deb").write_bytes(b"cache")
            (root / "other").write_bytes(b"file")
            self.assertEqual(_scan_directory(folder, "apt", suffix=".deb").files, 1)
            with patch("vps_manager.diagnostics.MAX_SCAN_ENTRIES", 1):
                result = _scan_directory(folder, "test")
                self.assertTrue(result.incomplete)
                self.assertLessEqual(result.files, 1)

    def test_reject_directory_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            real = root / "real"
            real.mkdir()
            symlink = root / "link"
            symlink.symlink_to(real, target_is_directory=True)
            self.assertFalse(_scan_directory(str(symlink), "test").available)


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_request_uses_bounded_non_redirecting_transport(self) -> None:
        from unittest.mock import MagicMock

        from vps_manager.analysis import ask

        async def chunks():
            yield b'{"choices":[{"message":{"content":"ok"}}]}'

        response = MagicMock()
        response.status = 200
        response.content.iter_chunked.return_value = chunks()
        session = MagicMock()
        session.post.return_value.__aenter__.return_value = response
        config = AnalysisConfig(
            "https://example.org/v1/chat/completions", "example", "key"
        )
        with patch("vps_manager.analysis.aiohttp.ClientSession") as factory:
            factory.return_value.__aenter__.return_value = session
            result = await ask(config, "CPU?", {"cpu_percent": 15})
        self.assertEqual(result, "ok")
        self.assertFalse(session.post.call_args.kwargs["allow_redirects"])
        self.assertEqual(factory.call_args.kwargs["timeout"].total, 45)
        self.assertNotIn("Authorization", session.post.call_args.kwargs["json"])
