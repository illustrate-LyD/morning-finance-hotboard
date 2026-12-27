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
    data_dir.mkdir(exist_ok=True)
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
            self.assertGreaterEqual(int(captured["body"]["max_tokens"]), 2000)
            prompt_blob = json.dumps(captured["body"]["messages"], ensure_ascii=False)
            self.assertIn("JSON", prompt_blob)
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

    def test_request_payload_forces_json_object_and_prompt_mentions_json(self):
        captured = {}

        def fake_urlopen(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            captured["body"] = body
            user = body["messages"][1]["content"]
            marker = '{"task":'
            payload = json.loads(user[user.find(marker) :])
            items = [
                {
                    "idx": cand["idx"],
                    "title": f"精炼标题{cand['idx']}",
                    "note": f"这是第{cand['idx']}条新闻的中文核心摘要，突出关键市场影响。",
                }
                for cand in payload["candidates"][:10]
            ]
            return FakeResponse(deepseek_ok_payload(items))

        with tempfile.TemporaryDirectory() as raw:
            tmpdir = Path(raw)
            with mock.patch("generate_daily.urllib.request.urlopen", side_effect=fake_urlopen), mock.patch(
                "generate_daily.time.sleep"
            ):
                code, out, err = self.run_generate(tmpdir, extra_env={"DEEPSEEK_API_KEY": FAKE_KEY})
            self.assertEqual(code, 0, err)
            body = captured["body"]
            self.assertEqual(body["response_format"], {"type": "json_object"})
            self.assertGreaterEqual(int(body["max_tokens"]), 2000)
            self.assertGreaterEqual(generate_daily.DEEPSEEK_MAX_TOKENS, 2000)
            system = body["messages"][0]["content"]
            user = body["messages"][1]["content"]
            self.assertIn("JSON", system)
            self.assertIn("JSON", user)
            self.assertIn("mode=deepseek", out)
            self.assertNotIn(FAKE_KEY, out + err)

    def test_http_400_response_format_downgrades_and_retries_without_leaking_key(self):
        bodies = []

        def fake_urlopen(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            bodies.append(body)
            if "response_format" in body:
                raise urllib.error.HTTPError(
                    req.full_url,
                    400,
                    f"response_format is not supported {FAKE_KEY}",
                    hdrs={},
                    fp=io.BytesIO(f"unsupported response_format secret={FAKE_KEY}".encode("utf-8")),
                )
            user = body["messages"][1]["content"]
            marker = '{"task":'
            payload = json.loads(user[user.find(marker) :])
            items = [
                {
                    "idx": cand["idx"],
                    "title": f"降级标题{cand['idx']}",
                    "note": f"这是第{cand['idx']}条降级后的中文核心摘要，突出关键市场影响。",
                }
                for cand in payload["candidates"][:10]
            ]
            return FakeResponse(deepseek_ok_payload(items))

        with tempfile.TemporaryDirectory() as raw:
            tmpdir = Path(raw)
            with mock.patch("generate_daily.urllib.request.urlopen", side_effect=fake_urlopen), mock.patch(
                "generate_daily.time.sleep"
            ):
                code, out, err = self.run_generate(tmpdir, extra_env={"DEEPSEEK_API_KEY": FAKE_KEY})
            self.assertEqual(code, 0, err)
            self.assertGreaterEqual(len(bodies), 4)
            json_mode_calls = [b for b in bodies if b.get("response_format") == {"type": "json_object"}]
            downgraded_calls = [b for b in bodies if "response_format" not in b]
            self.assertEqual(len(json_mode_calls), 2)
            self.assertEqual(len(downgraded_calls), 2)
            for body in bodies:
                self.assertGreaterEqual(int(body["max_tokens"]), 2000)
            payload = json.loads((self.data_dir / "latest.json").read_text(encoding="utf-8"))
            for col in payload["columns"]:
                self.assertEqual(len(col["items"]), 10)
                self.assertTrue(all(it["title"].startswith("降级标题") for it in col["items"]))
            self.assertIn("mode=deepseek", out)
            self.assertNotIn("mode=fallback", out)
            combined = out + err
            self.assertNotIn(FAKE_KEY, combined)
            self.assertNotIn(FAKE_KEY, json.dumps(payload, ensure_ascii=False))

    def test_extract_json_object_tolerates_fences_prose_and_trailing_commas(self):
        fenced = '```json\n{"items":[{"idx":0,"title":"标题","note":"摘要"}]}\n```'
        prose = 'Sure, here is the JSON:\n{"items":[{"idx":1,"title":"标题一","note":"摘要一"}]}\nThanks.'
        trailing = '{"items":[{"idx":2,"title":"标题二","note":"摘要二",},],}'
        nested_braces = (
            'prefix {"items":[{"idx":3,"title":"含}括号","note":"摘要三"}]} suffix } leftover'
        )
        array_payload = '[{"idx":4,"title":"数组标题","note":"数组摘要"}]'
        self.assertEqual(generate_daily.extract_json_object(fenced)["items"][0]["idx"], 0)
        self.assertEqual(generate_daily.extract_json_object(prose)["items"][0]["idx"], 1)
        self.assertEqual(generate_daily.extract_json_object(trailing)["items"][0]["title"], "标题二")
        self.assertEqual(generate_daily.extract_json_object(nested_braces)["items"][0]["idx"], 3)
        self.assertEqual(generate_daily.extract_json_object(array_payload)["items"][0]["idx"], 4)
        with self.assertRaises(ValueError):
            generate_daily.extract_json_object("this is not json {")
        with self.assertRaises(ValueError):
            generate_daily.extract_json_object("   ")

    def test_hardened_json_content_is_accepted_and_malformed_falls_back_per_column(self):
        def fake_urlopen(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            user = body["messages"][1]["content"]
            marker = '{"task":'
            payload = json.loads(user[user.find(marker) :])
            task = payload["task"]
            if "us_stocks" in task:
                items = [
                    {
                        "idx": cand["idx"],
                        "title": f"围栏标题{cand['idx']}",
                        "note": f"这是第{cand['idx']}条新闻的中文核心摘要，突出关键市场影响。",
                    }
                    for cand in payload["candidates"][:10]
                ]
                fenced = "```json\n" + json.dumps({"items": items}, ensure_ascii=False) + ",\n```"
                return FakeResponse(
                    {
                        "choices": [{"message": {"content": "Here is the result:\n" + fenced}}],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
                    }
                )
            return FakeResponse(
                {
                    "choices": [{"message": {"content": "totally malformed not-json {"}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
                }
            )

        with tempfile.TemporaryDirectory() as raw:
            tmpdir = Path(raw)
            with mock.patch("generate_daily.urllib.request.urlopen", side_effect=fake_urlopen), mock.patch(
                "generate_daily.time.sleep"
            ):
                code, out, err = self.run_generate(tmpdir, extra_env={"DEEPSEEK_API_KEY": FAKE_KEY})
            self.assertEqual(code, 0, err)
            payload = json.loads((self.data_dir / "latest.json").read_text(encoding="utf-8"))
            by_id = {col["id"]: col for col in payload["columns"]}
            us_items = by_id["us_stocks"]["items"]
            cn_items = by_id["a_shares"]["items"]
            self.assertEqual(len(us_items), 10)
            self.assertEqual(len(cn_items), 10)
            self.assertTrue(all(it["title"].startswith("围栏标题") for it in us_items))
            self.assertTrue(all(it["href"].startswith("https://example.com/us/") for it in us_items))
            self.assertTrue(all(not it["title"].startswith("围栏标题") for it in cn_items))
            self.assertTrue(all(it["href"].startswith("https://example.com/cn/") for it in cn_items))
            self.assertIn("us_stocks", out)
            self.assertIn("mode=deepseek", out)
            self.assertIn("mode=fallback", out)
            self.assertIn("a_shares DeepSeek failed", err)
            self.assertIn("falling back to deterministic ranking", err)
            self.assertNotIn(FAKE_KEY, out + err)


HYBRID_COLUMNS = [
    {
        "id": "us_stocks",
        "enabled": True,
        "label": "美股",
        "top_n": 10,
        "candidate_limit": 20,
        "source_mode": "rss_api",
        "feeds": [],
    },
    {
        "id": "x_ai",
        "enabled": True,
        "label": "X · AI",
        "top_n": 10,
        "candidate_limit": 0,
        "min_candidates_ok": 0,
        "source_mode": "x_public_read",
        "maintainer": "nibble",
        "feeds": [],
    },
    {
        "id": "a_shares",
        "enabled": True,
        "label": "A 股",
        "top_n": 10,
        "candidate_limit": 20,
        "source_mode": "rss_api",
        "feeds": [],
    },
]


def _x_ai_items(n: int = 12, prefix: str = "kept") -> list[dict]:
    items = []
    for i in range(n):
        items.append(
            {
                "rank": 99 - i,
                "title": f"@lab {prefix} AI headline {i}",
                "href": f"https://x.com/{prefix}/status/{1000 + i}",
                "note": f"preserved note {prefix}-{i}",
            }
        )
    return items


def _board_column(cid: str, title: str, items: list[dict], status: str = "ok") -> dict:
    return {"id": cid, "title": title, "status": status, "items": items}


def _write_hybrid_fixture(tmpdir: Path) -> tuple[Path, Path, Path]:
    return _write_fixture(tmpdir, columns=HYBRID_COLUMNS)


def _write_snapshot(path: Path, columns: list[dict], date: str = DATE) -> None:
    payload = {
        "date": date,
        "timezone": "Asia/Shanghai",
        "updated_at": f"{date}T07:00:00+08:00",
        "columns": columns,
        "footer": [{"name": "Reuters", "sub": "World / Markets", "href": "https://www.reuters.com/"}],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class PreserveAndPatchTests(unittest.TestCase):
    def run_hybrid(
        self,
        tmpdir: Path,
        extra_env: dict | None = None,
        extra_args: list[str] | None = None,
    ) -> tuple[int, str, str, Path, Path, Path]:
        config_path, cand_path, data_dir = _write_hybrid_fixture(tmpdir)
        stdout = io.StringIO()
        stderr = io.StringIO()
        env = extra_env or {}
        argv = [
            "--config",
            str(config_path),
            "--candidates",
            str(cand_path),
            "--data-dir",
            str(data_dir),
            "--date",
            DATE,
        ]
        if extra_args:
            argv.extend(extra_args)
        with EnvGuard(**env), mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
            code = generate_daily.main(argv)
        return code, stdout.getvalue(), stderr.getvalue(), config_path, cand_path, data_dir

    def test_preserve_x_ai_from_latest_without_deepseek(self):
        with tempfile.TemporaryDirectory() as raw:
            tmpdir = Path(raw)
            _config, _cand, data_dir = _write_hybrid_fixture(tmpdir)
            kept = _x_ai_items(12, "latest")
            _write_snapshot(
                data_dir / "latest.json",
                [
                    _board_column("us_stocks", "美股", []),
                    _board_column("x_ai", "X · AI", kept),
                    _board_column("a_shares", "A 股", []),
                ],
            )
            with mock.patch("generate_daily.urllib.request.urlopen") as urlopen:
                urlopen.side_effect = AssertionError("DeepSeek must not be called without a key")
                code, out, err, _c, _r, data_dir = self.run_hybrid(tmpdir)
            self.assertEqual(code, 0, err)
            urlopen.assert_not_called()
            payload = json.loads((data_dir / "latest.json").read_text(encoding="utf-8"))
            self.assertEqual([c["id"] for c in payload["columns"]], ["us_stocks", "x_ai", "a_shares"])
            x_ai = payload["columns"][1]
            self.assertEqual(x_ai["status"], "ok")
            self.assertEqual(len(x_ai["items"]), 10)
            self.assertEqual([it["rank"] for it in x_ai["items"]], list(range(1, 11)))
            self.assertEqual(x_ai["items"][0]["title"], kept[0]["title"])
            self.assertEqual(x_ai["items"][0]["href"], kept[0]["href"])
            self.assertEqual(x_ai["items"][9]["title"], kept[9]["title"])
            self.assertEqual(
                (data_dir / f"{DATE}.json").read_bytes(),
                (data_dir / "latest.json").read_bytes(),
            )
            self.assertIn("mode=preserved", out)
            self.assertIn("source=latest.json", out)
            self.assertIn("preserved=1", out)
            self.assertIn("deterministic=2", out)

    def test_preserve_x_ai_from_latest_does_not_call_deepseek_for_x_ai(self):
        called_labels = []

        def fake_urlopen(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            user = body["messages"][1]["content"]
            marker = '{"task":'
            prompt = json.loads(user[user.find(marker) :])
            called_labels.append(prompt["task"])
            self.assertNotIn("x_ai", prompt["task"])
            self.assertNotIn("X · AI", prompt["task"])
            items = []
            payload = prompt
            for cand in payload["candidates"][:10]:
                items.append(
                    {
                        "idx": cand["idx"],
                        "title": f"精炼标题{cand['idx']}",
                        "note": f"这是第{cand['idx']}条新闻的中文核心摘要，突出关键市场影响。",
                    }
                )
            return FakeResponse(deepseek_ok_payload(items))

        with tempfile.TemporaryDirectory() as raw:
            tmpdir = Path(raw)
            _config, _cand, data_dir = _write_hybrid_fixture(tmpdir)
            kept = _x_ai_items(10, "deepseek")
            _write_snapshot(
                data_dir / "latest.json",
                [_board_column("x_ai", "X · AI", kept)],
            )
            with mock.patch("generate_daily.urllib.request.urlopen", side_effect=fake_urlopen), mock.patch(
                "generate_daily.time.sleep"
            ):
                code, out, err, _c, _r, data_dir = self.run_hybrid(
                    tmpdir, extra_env={"DEEPSEEK_API_KEY": FAKE_KEY, "DEEPSEEK_WORKERS": "2"}
                )
            self.assertEqual(code, 0, err)
            self.assertEqual(len(called_labels), 2)
            payload = json.loads((data_dir / "latest.json").read_text(encoding="utf-8"))
            self.assertEqual([c["id"] for c in payload["columns"]], ["us_stocks", "x_ai", "a_shares"])
            x_ai = payload["columns"][1]
            self.assertEqual([it["title"] for it in x_ai["items"]], [it["title"] for it in kept])
            self.assertEqual([it["href"] for it in x_ai["items"]], [it["href"] for it in kept])
            for col in payload["columns"]:
                if col["id"] == "x_ai":
                    continue
                self.assertTrue(all(it["title"].startswith("精炼标题") for it in col["items"]))
            self.assertIn("mode=preserved", out)
            self.assertIn("source=latest.json", out)
            self.assertIn("preserved=1", out)
            self.assertIn("deepseek=2", out)
            self.assertNotIn(FAKE_KEY, out + err)

    def test_preserve_falls_back_to_most_recent_dated_snapshot(self):
        with tempfile.TemporaryDirectory() as raw:
            tmpdir = Path(raw)
            _config, _cand, data_dir = _write_hybrid_fixture(tmpdir)
            older = _x_ai_items(10, "old")
            newer = _x_ai_items(10, "new")
            _write_snapshot(
                data_dir / "latest.json",
                [
                    _board_column("us_stocks", "美股", [{"rank": 1, "title": "US", "href": "https://example.com/us", "note": "n"}]),
                    _board_column("a_shares", "A 股", [{"rank": 1, "title": "CN", "href": "https://example.com/cn", "note": "n"}]),
                ],
            )
            _write_snapshot(
                data_dir / "2026-12-21.json",
                [_board_column("x_ai", "X · AI", older)],
                date="2026-12-21",
            )
            _write_snapshot(
                data_dir / "2026-12-22.json",
                [_board_column("x_ai", "X · AI", [], status="empty")],
                date="2026-12-22",
            )
            _write_snapshot(
                data_dir / "2026-12-23.json",
                [_board_column("x_ai", "X · AI", newer)],
                date="2026-12-23",
            )
            code, out, err, _c, _r, data_dir = self.run_hybrid(tmpdir)
            self.assertEqual(code, 0, err)
            payload = json.loads((data_dir / "latest.json").read_text(encoding="utf-8"))
            x_ai = next(c for c in payload["columns"] if c["id"] == "x_ai")
            self.assertEqual(payload["columns"][1]["id"], "x_ai")
            self.assertEqual([it["title"] for it in x_ai["items"]], [it["title"] for it in newer])
            self.assertEqual([it["rank"] for it in x_ai["items"]], list(range(1, 11)))
            self.assertIn("mode=preserved", out)
            self.assertIn("source=2026-12-23.json", out)
            self.assertNotIn("source=2026-12-21.json", out)
            self.assertIn("preserved=1", out)

    def test_patch_column_updates_only_x_ai_and_keeps_other_columns(self):
        with tempfile.TemporaryDirectory() as raw:
            tmpdir = Path(raw)
            config_path, _cand, data_dir = _write_hybrid_fixture(tmpdir)
            us_items = [
                {"rank": 1, "title": "US keep 1", "href": "https://example.com/us/keep-1", "note": "us-1"},
                {"rank": 2, "title": "US keep 2", "href": "https://example.com/us/keep-2", "note": "us-2"},
            ]
            cn_items = [
                {"rank": 1, "title": "CN keep 1", "href": "https://example.com/cn/keep-1", "note": "cn-1"},
            ]
            old_x = _x_ai_items(3, "oldx")
            _write_snapshot(
                data_dir / f"{DATE}.json",
                [
                    _board_column("us_stocks", "美股", us_items),
                    _board_column("a_shares", "A 股", cn_items),
                ],
            )
            _write_snapshot(
                data_dir / "latest.json",
                [
                    _board_column("us_stocks", "美股", us_items),
                    _board_column("x_ai", "X · AI", old_x),
                    _board_column("a_shares", "A 股", cn_items),
                ],
            )
            patch_items = [
                {"title": "patched AI 1", "href": "https://x.com/nibble/status/1", "note": "n1"},
                {"rank": 8, "title": "patched AI 2", "href": "https://x.com/nibble/status/2", "note": "n2"},
                {"title": "", "href": "https://x.com/nibble/status/bad", "note": "skip empty title"},
                {"title": "http rejected", "href": "http://x.com/nibble/status/3", "note": "skip"},
                {"title": "patched AI 3", "href": "https://x.com/nibble/status/3", "note": "n3"},
            ]
            patch_path = tmpdir / "x_ai_patch.json"
            patch_path.write_text(json.dumps({"items": patch_items}, ensure_ascii=False), encoding="utf-8")
            stdout = io.StringIO()
            stderr = io.StringIO()
            with mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
                code = generate_daily.main(
                    [
                        "--config",
                        str(config_path),
                        "--data-dir",
                        str(data_dir),
                        "--date",
                        DATE,
                        "--patch-column",
                        "x_ai",
                        "--patch-file",
                        str(patch_path),
                    ]
                )
            self.assertEqual(code, 0, stderr.getvalue())
            dated = data_dir / f"{DATE}.json"
            latest = data_dir / "latest.json"
            self.assertTrue(dated.is_file())
            self.assertTrue(latest.is_file())
            self.assertFalse(dated.is_symlink())
            self.assertFalse(latest.is_symlink())
            self.assertEqual(dated.read_bytes(), latest.read_bytes())
            payload = json.loads(latest.read_text(encoding="utf-8"))
            self.assertEqual(payload["date"], DATE)
            self.assertTrue(str(payload["updated_at"]).endswith("+08:00"))
            self.assertEqual([c["id"] for c in payload["columns"]], ["us_stocks", "x_ai", "a_shares"])
            self.assertEqual(payload["columns"][0]["items"], us_items)
            self.assertEqual(payload["columns"][2]["items"], cn_items)
            x_ai = payload["columns"][1]
            self.assertEqual(x_ai["status"], "ok")
            self.assertEqual(len(x_ai["items"]), 3)
            self.assertEqual([it["rank"] for it in x_ai["items"]], [1, 2, 3])
            self.assertEqual(
                [it["title"] for it in x_ai["items"]],
                ["patched AI 1", "patched AI 2", "patched AI 3"],
            )
            self.assertIn("patched x_ai", stdout.getvalue())

            bare_path = tmpdir / "x_ai_bare.json"
            bare_path.write_text(
                json.dumps(
                    [{"title": "bare AI", "href": "https://x.com/nibble/status/9", "note": "bare"}],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            with mock.patch("sys.stdout", io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
                code = generate_daily.main(
                    [
                        "--config",
                        str(config_path),
                        "--data-dir",
                        str(data_dir),
                        "--date",
                        DATE,
                        "--patch-column",
                        "x_ai",
                        "--patch-file",
                        str(bare_path),
                    ]
                )
            self.assertEqual(code, 0)
            payload = json.loads((data_dir / "latest.json").read_text(encoding="utf-8"))
            self.assertEqual(payload["columns"][0]["items"], us_items)
            self.assertEqual(payload["columns"][2]["items"], cn_items)
            self.assertEqual(payload["columns"][1]["items"][0]["title"], "bare AI")
            self.assertEqual(payload["columns"][1]["items"][0]["rank"], 1)
            self.assertEqual(
                (data_dir / f"{DATE}.json").read_bytes(),
                (data_dir / "latest.json").read_bytes(),
            )


def _valid_item(rank: int, title: str, href: str, note: str = "note") -> dict:
    return {"rank": rank, "title": title, "href": href, "note": note}


def _valid_snapshot(columns: list[dict] | None = None) -> dict:
    return {
        "date": DATE,
        "timezone": "Asia/Shanghai",
        "updated_at": f"{DATE}T07:00:00+08:00",
        "columns": columns
        or [
            _board_column(
                "us_stocks",
                "美股",
                [_valid_item(1, "US headline", "https://example.com/us/story-0")],
            ),
            _board_column(
                "a_shares",
                "A 股",
                [_valid_item(1, "CN headline", "https://example.com/cn/story-0")],
            ),
        ],
        "footer": [{"name": "Reuters", "sub": "World / Markets", "href": "https://www.reuters.com/"}],
    }


class SnapshotValidationTests(unittest.TestCase):
    def _cfg(self) -> dict:
        return {
            "columns": [
                {"id": "us_stocks", "enabled": True, "label": "美股", "source_mode": "rss_api"},
                {"id": "a_shares", "enabled": True, "label": "A 股", "source_mode": "rss_api"},
            ]
        }

    def test_valid_http_url_allowlist(self):
        self.assertTrue(generate_daily.valid_http_url("https://example.com/a"))
        self.assertTrue(generate_daily.valid_http_url("http://example.com/a"))
        self.assertFalse(generate_daily.valid_http_url("javascript:alert(1)"))
        self.assertFalse(generate_daily.valid_http_url("data:text/html,hi"))
        self.assertFalse(generate_daily.valid_http_url("vbscript:msgbox(1)"))
        self.assertFalse(generate_daily.valid_http_url("//evil.example/x"))
        self.assertFalse(generate_daily.valid_http_url("https://"))

    def test_validate_snapshot_accepts_well_formed_payload(self):
        generate_daily.validate_snapshot(_valid_snapshot(), self._cfg())

    def test_validate_snapshot_rejects_invalid_protocol_missing_columns_empty_and_overlength(self):
        cfg = self._cfg()
        bad_href = _valid_snapshot()
        bad_href["columns"][0]["items"][0]["href"] = "javascript:alert(1)"
        with self.assertRaises(generate_daily.SnapshotValidationError):
            generate_daily.validate_snapshot(bad_href, cfg)

        missing = _valid_snapshot()
        missing["columns"] = [missing["columns"][0]]
        with self.assertRaises(generate_daily.SnapshotValidationError):
            generate_daily.validate_snapshot(missing, cfg)

        empty = _valid_snapshot()
        for col in empty["columns"]:
            col["items"] = []
            col["status"] = "error"
        with self.assertRaises(generate_daily.SnapshotValidationError):
            generate_daily.validate_snapshot(empty, cfg)

        long_title = _valid_snapshot()
        long_title["columns"][0]["items"][0]["title"] = "T" * 201
        with self.assertRaises(generate_daily.SnapshotValidationError):
            generate_daily.validate_snapshot(long_title, cfg)

        long_note = _valid_snapshot()
        long_note["columns"][0]["items"][0]["note"] = "N" * 501
        with self.assertRaises(generate_daily.SnapshotValidationError):
            generate_daily.validate_snapshot(long_note, cfg)

    def test_write_snapshot_refuses_to_overwrite_existing_latest_on_validation_failure(self):
        with tempfile.TemporaryDirectory() as raw:
            tmpdir = Path(raw)
            data_dir = tmpdir / "data"
            data_dir.mkdir()
            latest = data_dir / "latest.json"
            dated = data_dir / f"{DATE}.json"
            valid = _valid_snapshot()
            latest.write_text(json.dumps(valid, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            dated.write_text(latest.read_text(encoding="utf-8"), encoding="utf-8")
            before_latest = latest.read_bytes()
            before_dated = dated.read_bytes()

            bad = _valid_snapshot()
            bad["columns"][0]["items"][0]["href"] = "javascript:alert(1)"
            with self.assertRaises(generate_daily.SnapshotValidationError):
                generate_daily.write_snapshot(data_dir, DATE, bad, self._cfg())
            self.assertEqual(latest.read_bytes(), before_latest)
            self.assertEqual(dated.read_bytes(), before_dated)

            too_long = _valid_snapshot()
            too_long["columns"][0]["items"][0]["title"] = "X" * 201
            with self.assertRaises(generate_daily.SnapshotValidationError):
                generate_daily.write_snapshot(data_dir, DATE, too_long, self._cfg())
            self.assertEqual(latest.read_bytes(), before_latest)

    def test_generate_empty_candidates_does_not_overwrite_latest(self):
        with tempfile.TemporaryDirectory() as raw:
            tmpdir = Path(raw)
            config_path, cand_path, data_dir = _write_fixture(tmpdir)
            latest = data_dir / "latest.json"
            dated = data_dir / f"{DATE}.json"
            valid = _valid_snapshot()
            latest.write_text(json.dumps(valid, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            dated.write_text(latest.read_text(encoding="utf-8"), encoding="utf-8")
            before = latest.read_bytes()
            cand_path.write_text(
                json.dumps({"columns": [{"id": "us_stocks", "items": []}, {"id": "a_shares", "items": []}]}, ensure_ascii=False),
                encoding="utf-8",
            )
            stdout = io.StringIO()
            stderr = io.StringIO()
            with EnvGuard(), mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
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
            self.assertNotEqual(code, 0)
            self.assertIn("snapshot validation failed", stderr.getvalue())
            self.assertEqual(latest.read_bytes(), before)
            self.assertEqual(dated.read_bytes(), before)

    def test_patch_column_rejects_overlength_title_without_overwriting_latest(self):
        with tempfile.TemporaryDirectory() as raw:
            tmpdir = Path(raw)
            config_path, _cand, data_dir = _write_hybrid_fixture(tmpdir)
            us_items = [_valid_item(1, "US keep 1", "https://example.com/us/keep-1", "us-1")]
            cn_items = [_valid_item(1, "CN keep 1", "https://example.com/cn/keep-1", "cn-1")]
            old_x = _x_ai_items(3, "oldx")
            _write_snapshot(
                data_dir / "latest.json",
                [
                    _board_column("us_stocks", "美股", us_items),
                    _board_column("x_ai", "X · AI", old_x),
                    _board_column("a_shares", "A 股", cn_items),
                ],
            )
            _write_snapshot(
                data_dir / f"{DATE}.json",
                [
                    _board_column("us_stocks", "美股", us_items),
                    _board_column("x_ai", "X · AI", old_x),
                    _board_column("a_shares", "A 股", cn_items),
                ],
            )
            before = (data_dir / "latest.json").read_bytes()
            patch_path = tmpdir / "bad_patch.json"
            patch_path.write_text(
                json.dumps(
                    {"items": [{"title": "Z" * 201, "href": "https://x.com/nibble/status/1", "note": "n1"}]},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            stdout = io.StringIO()
            stderr = io.StringIO()
            with mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
                code = generate_daily.main(
                    [
                        "--config",
                        str(config_path),
                        "--data-dir",
                        str(data_dir),
                        "--date",
                        DATE,
                        "--patch-column",
                        "x_ai",
                        "--patch-file",
                        str(patch_path),
                    ]
                )
            self.assertNotEqual(code, 0)
            self.assertIn("snapshot validation failed", stderr.getvalue())
            self.assertEqual((data_dir / "latest.json").read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
