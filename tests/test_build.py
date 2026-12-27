#!/usr/bin/env python3
"""Stdlib unit tests for build.py XSS defenses, URL allowlisting, and CSP."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import build  # noqa: E402


def _sample_data(**overrides):
    data = {
        "date": "2026-12-25",
        "timezone": "Asia/Shanghai",
        "updated_at": "2026-12-25T10:15:30+08:00",
        "columns": [
            {
                "id": "us_stocks",
                "title": "美股",
                "status": "ok",
                "items": [
                    {
                        "rank": 1,
                        "title": "Safe headline",
                        "href": "https://example.com/story",
                        "note": "Safe note",
                    }
                ],
            }
        ],
        "footer": [
            {"name": "Reuters", "sub": "World / Markets", "href": "https://www.reuters.com/"}
        ],
    }
    data.update(overrides)
    return data


class BuildSecurityTests(unittest.TestCase):
    def test_xss_payloads_in_title_and_note_are_escaped(self):
        data = _sample_data()
        data["columns"][0]["items"][0]["title"] = '<script>alert(1)</script>'
        data["columns"][0]["items"][0]["note"] = '<img src=x onerror=alert(1)>'
        data["columns"][0]["title"] = '<svg onload=alert(1)>'
        html_out = build.render_html(data)
        self.assertNotIn("<script>alert(1)</script>", html_out)
        self.assertNotIn("<img src=x onerror=alert(1)>", html_out)
        self.assertNotIn("<svg onload=alert(1)>", html_out)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_out)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html_out)
        self.assertIn("&lt;svg onload=alert(1)&gt;", html_out)

    def test_javascript_and_data_hrefs_are_not_clickable(self):
        data = _sample_data()
        data["columns"][0]["items"] = [
            {
                "rank": 1,
                "title": "JS payload",
                "href": "javascript:alert(1)",
                "note": "blocked",
            },
            {
                "rank": 2,
                "title": "Data payload",
                "href": "data:text/html,<script>alert(1)</script>",
                "note": "blocked",
            },
            {
                "rank": 3,
                "title": "VB payload",
                "href": "vbscript:msgbox(1)",
                "note": "blocked",
            },
            {
                "rank": 4,
                "title": "Protocol relative",
                "href": "//evil.example/phish",
                "note": "blocked",
            },
        ]
        data["footer"] = [
            {"name": "Bad", "sub": "js", "href": "javascript:alert(1)"},
            {"name": "Also bad", "sub": "data", "href": "data:text/html,hi"},
        ]
        html_out = build.render_html(data)
        self.assertNotIn('href="javascript:', html_out)
        self.assertNotIn("href='javascript:", html_out)
        self.assertNotIn('href="data:', html_out)
        self.assertNotIn('href="vbscript:', html_out)
        self.assertNotIn('href="//evil.example/phish"', html_out)
        self.assertIn("JS payload", html_out)
        self.assertIn("Data payload", html_out)
        self.assertIn('<div class="row-link', html_out)
        self.assertIn('<div class="ext">', html_out)

    def test_safe_http_https_links_keep_noopener_noreferrer(self):
        data = _sample_data()
        data["columns"][0]["items"][0]["href"] = "http://example.com/plain"
        html_out = build.render_html(data)
        self.assertIn(
            'href="http://example.com/plain" target="_blank" rel="noopener noreferrer"',
            html_out,
        )
        self.assertIn(
            'href="https://www.reuters.com/" target="_blank" rel="noopener noreferrer"',
            html_out,
        )

    def test_csp_meta_is_present_without_frame_ancestors(self):
        html_out = build.render_html(_sample_data())
        self.assertIn('http-equiv="Content-Security-Policy"', html_out)
        self.assertIn("default-src 'none'", html_out)
        self.assertIn("style-src 'unsafe-inline'", html_out)
        self.assertIn("script-src 'unsafe-inline'", html_out)
        self.assertIn("connect-src 'none'", html_out)
        self.assertNotIn("frame-ancestors", html_out)

    def test_date_and_updated_at_are_escaped(self):
        data = _sample_data(date='2026-12-25"><script>alert(1)</script>')
        html_out = build.render_html(data)
        self.assertNotIn("<script>alert(1)</script>", html_out)
        self.assertIn("晨间财经热榜 · 2026-12-25&quot;&gt;&lt;script&gt;alert(1)&lt;/script&gt;", html_out)

    def test_client_js_does_not_assign_unescaped_innerhtml(self):
        self.assertNotIn("innerHTML", build.REORDER_JS)
        self.assertNotIn("innerHTML", build.THEME_JS)
        self.assertNotIn("innerHTML", build.THEME_FOUC_JS)

    def test_safe_http_url_allowlist(self):
        self.assertEqual(build.safe_http_url("https://example.com/a"), "https://example.com/a")
        self.assertEqual(build.safe_http_url("http://example.com/a"), "http://example.com/a")
        self.assertIsNone(build.safe_http_url("javascript:alert(1)"))
        self.assertIsNone(build.safe_http_url("data:text/html,hi"))
        self.assertIsNone(build.safe_http_url("vbscript:msgbox(1)"))
        self.assertIsNone(build.safe_http_url("//evil.example/x"))
        self.assertIsNone(build.safe_http_url("https://"))
        self.assertIsNone(build.safe_http_url("not a url"))


if __name__ == "__main__":
    unittest.main()
