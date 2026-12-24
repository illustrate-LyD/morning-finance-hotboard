#!/usr/bin/env python3
"""Stdlib unit tests for generate_daily.py DeepSeek refinement and fallback."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import generate_daily  # noqa: E402

FAKE_KEY = "sk-test-secret-key-DO-NOT-LEAK-9f3a"
DATE = "2026-12-24"


_TOPICS = [
    "Nvidia beats estimates as data-center revenue jumps",
    "Federal Reserve holds rates steady after CPI surprise",
    "Apple unveils cheaper iPhone for emerging markets",
    "Tesla deliveries rebound in China and Europe",
    "Oil slides after unexpected US inventory build",
    "Treasury yields climb as auction demand softens",
    "Microsoft cloud growth offsets PC weakness",
    "Gold hits record on haven demand and dollar dip",
    "Boeing wins large freighter order from Atlas Air",
    "JPMorgan lifts buyback after stress-test clearance",
    "Amazon expands same-day pharmacy to 20 new cities",
    "Samsung flags memory shortage through next quarter",
]


def _candidates(n: int = 12, prefix: str = "us") -> list[dict]:
    items = []
    for i in range(n):
        topic = _TOPICS[i % len(_TOPICS)]
        items.append(
            {
                "title": f"{prefix.upper()} {topic} [{prefix}-{i}]",
                "url": f"https://example.com/{prefix}/story-{i}",
                "source": f"Desk {prefix}-{i}",
                "published_at": "2026-12-24T07:10:00+08:00",
                "snippet": f"{topic}. Distinct figure {100 + i} and ticker {prefix.upper()}{i}.",
            }
        )
    return items


def _write_fixture(tmpdir: Path, columns: list[dict] | None = None) -> tuple[Path, Path, Path]:
    cfg = {
        "defaults": {"window_hours": 36, "snippet_max_chars": 120},
        "columns": columns
        or [
            {
                "id": "us_stocks",
                "enabled": True,
                "label": "美股",
                "top_n": 10,
                "candidate_limit": 20,
                "feeds": [],
            },
            {
                "id": "x_ai",
                "enabled": False,
                "label": "X · AI",
                "top_n": 10,
                "candidate_limit": 0,
                "feeds": [],
            },
            {
                "id": "a_shares",
                "enabled": True,
                "label": "A 股",
                "top_n": 10,
                "candidate_limit": 20,
                "feeds": [],
            },
        ],
    }
    raw = {
        "columns": [
            {"id": "us_stocks", "items": _candidates(12, "us")},
            {"id": "a_shares", "items": _candidates(12, "cn")},
            {"id": "x_ai", "items": _candidates(5, "ai")},
        ]
    }
    config_path = tmpdir / "columns_config.json"
    cand_path = tmpdir / "raw_candidates.json"
    data_dir = tmpdir / "data"
    data_dir.mkdir()
    config_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    cand_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    return config_path, cand_path, data_dir


class FakeResponse:
    def __init__(self, payload, status: int = 200):
        self.status = status
        if isinstance(payload, (bytes, bytearray)):
            self._raw = bytes(payload)
        elif isinstance(payload, str):
            self._raw = payload.encode("utf-8")
        else:
            self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def getcode(self) -> int:
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def deepseek_ok_payload(items: list[dict], usage: dict | None = None) -> dict:
    return {
        "choices": [{"message": {"content": json.dumps({"items": items}, ensure_ascii=False)}}],
        "usage": usage
        or {"prompt_tokens": 111, "completion_tokens": 22, "total_tokens": 133},
    }


class EnvGuard:
    KEYS = (
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_BASE_URL",
        "DEEPSEEK_MODEL",
        "DEEPSEEK_TIMEOUT",
        "DEEPSEEK_WORKERS",
    )

    def __init__(self, **overrides):
        self.overrides = overrides
        self.saved = {}

    def __enter__(self):
        for key in self.KEYS:
            self.saved[key] = os.environ.get(key)
            os.environ.pop(key, None)
        for key, value in self.overrides.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        return self

    def __exit__(self, *args):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class GenerateDailyTests(unittest.TestCase):
    def run_generate(self, tmpdir: Path, extra_env: dict | None = None) -> tuple[int, str, str]:
        config_path, cand_path, data_dir = _write_fixture(tmpdir)
        stdout = io.StringIO()
        stderr = io.StringIO()
        env = extra_env or {}
        with EnvGuard(**env), mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
            code = generate_daily.main(
                [
                    "--config",
                    str(config_path),
                    "--candidates",
                    str(cand_path),
                    "--data-dir",
                    str(data_dir),
                    "--date",
                    DATE,
                ]
            )
        self.data_dir = data_dir
        return code, stdout.getvalue(), stderr.getvalue()

    def test_no_api_key_deterministic_writes_identical_regular_files(self):
        with tempfile.TemporaryDirectory() as raw:
            tmpdir = Path(raw)
            with mock.patch("generate_daily.urllib.request.urlopen") as urlopen:
                urlopen.side_effect = AssertionError("DeepSeek must not be called without a key")
                code, out, err = self.run_generate(tmpdir, extra_env={"DEEPSEEK_API_KEY": "   "})
            self.assertEqual(code, 0, err)
            urlopen.assert_not_called()
            dated = self.data_dir / f"{DATE}.json"
            latest = self.data_dir / "latest.json"
            self.assertTrue(dated.is_file())
            self.assertTrue(latest.is_file())
            self.assertFalse(dated.is_symlink())
            self.assertFalse(latest.is_symlink())
            self.assertEqual(dated.read_bytes(), latest.read_bytes())
            payload = json.loads(latest.read_text(encoding="utf-8"))
            ids = [c["id"] for c in payload["columns"]]
            self.assertEqual(ids, ["us_stocks", "a_shares"])
            self.assertNotIn("x_ai", ids)
            for col in payload["columns"]:
                self.assertEqual(col["status"], "ok")
                self.assertEqual(len(col["items"]), 10)
                self.assertEqual([it["rank"] for it in col["items"]], list(range(1, 11)))
                for it in col["items"]:
                    self.assertTrue(it["href"].startswith("https://"))
            self.assertIn("mode=deterministic", out)
            self.assertIn("engine=deterministic", out)
            self.assertNotIn(FAKE_KEY, out + err)

    def test_mocked_deepseek_uses_chinese_copy_and_backfills_original_href(self):
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["timeout"] = timeout
            captured["auth"] = req.get_header("Authorization")
            body = json.loads(req.data.decode("utf-8"))
            captured["body"] = body
            user = body["messages"][1]["content"]
            # Recover candidate idx/url mapping from the prompt payload.
            marker = '{"task":'
            payload = json.loads(user[user.find(marker) :])
            items = []
            for cand in payload["candidates"][:10]:
                items.append(
                    {
                        "idx": cand["idx"],
                        "title": f"精炼标题{cand['idx']}",
                        "note": f"这是第{cand['idx']}条新闻的中文核心摘要，突出关键市场影响。",
                        "url": "https://evil.example/injected",
                        "href": "https://evil.example/also-injected",
                    }
                )
            return FakeResponse(deepseek_ok_payload(items))

        with tempfile.TemporaryDirectory() as raw:
            tmpdir = Path(raw)
            with mock.patch("generate_daily.urllib.request.urlopen", side_effect=fake_urlopen), mock.patch(
                "generate_daily.time.sleep"
            ):
                code, out, err = self.run_generate(
                    tmpdir, extra_env={"DEEPSEEK_API_KEY": FAKE_KEY, "DEEPSEEK_WORKERS": "2"}
                )
            self.assertEqual(code, 0, err)
            self.assertEqual(captured["url"], "https://api.deepseek.com/v1/chat/completions")
            self.assertEqual(captured["timeout"], 45)
            self.assertEqual(captured["body"]["model"], "deepseek-chat")
            self.assertEqual(captured["body"]["temperature"], 0.2)
            self.assertEqual(captured["body"]["response_format"], {"type": "json_object"})
            payload = json.loads((self.data_dir / "latest.json").read_text(encoding="utf-8"))
            self.assertEqual(
                (self.data_dir / f"{DATE}.json").read_bytes(),
                (self.data_dir / "latest.json").read_bytes(),
            )
            raw_by_col = {
                "us_stocks": {f"https://example.com/us/story-{i}": i for i in range(12)},
                "a_shares": {f"https://example.com/cn/story-{i}": i for i in range(12)},
            }
            for col in payload["columns"]:
                self.assertEqual(len(col["items"]), 10)
                for it in col["items"]:
                    self.assertTrue(it["title"].startswith("精炼标题"))
                    self.assertIn("中文核心摘要", it["note"])
                    self.assertNotIn("evil.example", it["href"])
                    self.assertIn(it["href"], raw_by_col[col["id"]])
                    idx = int(it["title"].replace("精炼标题", ""))
                    prefix = "us" if col["id"] == "us_stocks" else "cn"
                    self.assertEqual(it["href"], f"https://example.com/{prefix}/story-{idx}")
            self.assertIn("mode=deepseek", out)
            self.assertIn("tokens=111 / 22 / 133", out)
            self.assertNotIn(FAKE_KEY, out + err)
            self.assertNotIn(FAKE_KEY, json.dumps(payload))

    def test_invalid_duplicate_idx_are_ignored_and_slots_backfilled(self):
        def fake_urlopen(req, timeout=None):
            items = [
                {"idx": 0, "title": "有效标题零", "note": "第一条有效摘要，包含关键市场事实与影响。"},
                {"idx": 0, "title": "重复标题零", "note": "重复 idx 应当被忽略，不能覆盖已选项。"},
                {"idx": 99, "title": "越界标题", "note": "越界 idx 应当被丢弃，不得写入结果。"},
                {"idx": "nope", "title": "非法标题", "note": "非法 idx 应当被丢弃，不得写入结果。"},
                {"title": "缺失idx", "note": "缺少 idx 的条目应当被丢弃，不得写入结果。"},
                {"idx": 1, "title": "", "note": "空标题应当被拒绝，即使 idx 合法也不能采用。"},
                {"idx": 2, "title": "有效标题二", "note": "第二条有效摘要，包含关键市场事实与影响。"},
            ]
            return FakeResponse(deepseek_ok_payload(items))

        with tempfile.TemporaryDirectory() as raw:
            tmpdir = Path(raw)
            with mock.patch("generate_daily.urllib.request.urlopen", side_effect=fake_urlopen), mock.patch(
                "generate_daily.time.sleep"
            ):
                code, out, err = self.run_generate(tmpdir, extra_env={"DEEPSEEK_API_KEY": FAKE_KEY})
            self.assertEqual(code, 0, err)
            payload = json.loads((self.data_dir / "latest.json").read_text(encoding="utf-8"))
            for col in payload["columns"]:
                items = col["items"]
                self.assertEqual(len(items), 10)
                self.assertEqual([it["rank"] for it in items], list(range(1, 11)))
                titles = [it["title"] for it in items]
                self.assertEqual(titles[0], "有效标题零")
                self.assertEqual(titles[1], "有效标题二")
                self.assertNotIn("重复标题零", titles)
                self.assertNotIn("越界标题", titles)
                self.assertNotIn("非法标题", titles)
                hrefs = [it["href"] for it in items]
                self.assertEqual(len(hrefs), len(set(hrefs)))
                prefix = "us" if col["id"] == "us_stocks" else "cn"
                self.assertEqual(items[0]["href"], f"https://example.com/{prefix}/story-0")
                self.assertEqual(items[1]["href"], f"https://example.com/{prefix}/story-2")
                for it in items:
                    self.assertTrue(it["href"].startswith("https://example.com/"))
            self.assertIn("llm=2", out)
            self.assertIn("fill=8", out)
            self.assertNotIn(FAKE_KEY, out + err)

    def test_api_failure_retries_once_falls_back_and_never_leaks_key(self):
        calls = {"n": 0}

        def fake_urlopen(req, timeout=None):
            calls["n"] += 1
            raise urllib.error.HTTPError(
                req.full_url,
                500,
                f"upstream exploded {FAKE_KEY}",
                hdrs={},
                fp=io.BytesIO(f"secret={FAKE_KEY}".encode("utf-8")),
            )

        with tempfile.TemporaryDirectory() as raw:
            tmpdir = Path(raw)
            with mock.patch("generate_daily.urllib.request.urlopen", side_effect=fake_urlopen), mock.patch(
                "generate_daily.time.sleep"
            ) as sleeper:
                code, out, err = self.run_generate(tmpdir, extra_env={"DEEPSEEK_API_KEY": FAKE_KEY})
            self.assertEqual(code, 0, err)
            # Two enabled columns, each retried once → 4 HTTP attempts.
            self.assertEqual(calls["n"], 4)
            self.assertGreaterEqual(sleeper.call_count, 2)
            payload = json.loads((self.data_dir / "latest.json").read_text(encoding="utf-8"))
            for col in payload["columns"]:
                self.assertEqual(col["status"], "ok")
                self.assertEqual(len(col["items"]), 10)
            combined = out + err
            self.assertIn("mode=fallback", out)
            self.assertIn("falling back to deterministic ranking", err)
            self.assertNotIn(FAKE_KEY, combined)
            self.assertNotIn(FAKE_KEY, json.dumps(payload, ensure_ascii=False))

    def test_timeout_and_invalid_json_also_fallback(self):
        cases = [
            ("timeout", TimeoutError(f"timed out {FAKE_KEY}")),
            ("invalid-json", None),
        ]
        for name, exc in cases:
            with self.subTest(name=name):
                calls = {"n": 0}

                def fake_urlopen(req, timeout=None, _exc=exc):
                    calls["n"] += 1
                    if _exc is not None:
                        raise _exc
                    return FakeResponse("this is not json {")

                with tempfile.TemporaryDirectory() as raw:
                    tmpdir = Path(raw)
                    with mock.patch(
                        "generate_daily.urllib.request.urlopen", side_effect=fake_urlopen
                    ), mock.patch("generate_daily.time.sleep"):
                        code, out, err = self.run_generate(
                            tmpdir, extra_env={"DEEPSEEK_API_KEY": FAKE_KEY}
                        )
                    self.assertEqual(code, 0, err)
                    self.assertEqual(calls["n"], 4)
                    payload = json.loads((self.data_dir / "latest.json").read_text(encoding="utf-8"))
                    self.assertTrue(all(len(c["items"]) == 10 for c in payload["columns"]))
                    self.assertIn("mode=fallback", out)
                    self.assertNotIn(FAKE_KEY, out + err)

    def test_endpoint_normalization_and_worker_clamp(self):
        self.assertEqual(
            generate_daily.normalize_deepseek_endpoint("https://api.deepseek.com/v1"),
            "https://api.deepseek.com/v1/chat/completions",
        )
        self.assertEqual(
            generate_daily.normalize_deepseek_endpoint("https://api.deepseek.com/v1/chat/completions"),
            "https://api.deepseek.com/v1/chat/completions",
        )
        self.assertEqual(generate_daily.clamp_workers("0"), 1)
        self.assertEqual(generate_daily.clamp_workers("99"), 8)
        self.assertEqual(generate_daily.clamp_workers("nope"), 4)


if __name__ == "__main__":
    unittest.main()
