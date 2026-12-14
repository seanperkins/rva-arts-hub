"""Static safety checks for the Hub frontend, workflows and portfolio manifest."""

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
REDIRECT_DIR = ROOT / "scripts" / "gh-pages-redirect"
WORKFLOWS = ROOT / ".github" / "workflows"
TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
LEAFLET = "https://unpkg.com/leaflet@1.9.4/"
FRONTEND_MODULES = ("app.mjs", "filter-engine.mjs")
DEPLOY_PERMISSIONS = {"contents": "read", "pages": "write", "id-token": "write"}


def read(path):
    return path.read_text(encoding="utf-8")


def block(text, key, indent):
    """Return the lines nested under `key:` at the given indent."""
    match = re.search(
        rf"^ {{{indent}}}{re.escape(key)}:[^\n]*\n((?:(?: {{{indent + 1},}}[^\n]*)?\n)*)",
        text,
        re.M,
    )
    if match is None:
        raise AssertionError(f"missing '{key}:' at indent {indent}")
    return match.group(1)


def job(workflow, name):
    return block(block(read(WORKFLOWS / workflow), "jobs", 0), name, 2)


def mapping(text, key, indent):
    return dict(re.findall(r"^\s+([\w-]+):\s*(\S+)\s*$", block(text, key, indent), re.M))


class FrontendSafetyTest(unittest.TestCase):
    def setUp(self):
        self.html = read(SITE / "index.html")
        self.modules = {name: read(SITE / name) for name in FRONTEND_MODULES}
        self.js = self.modules["app.mjs"]

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_frontend_modules_parse(self):
        for name in FRONTEND_MODULES:
            with self.subTest(name=name):
                result = subprocess.run(
                    ["node", "--check", str(SITE / name)], capture_output=True, text=True
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_no_html_string_sinks(self):
        banned = re.compile(
            r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|onclick|\beval\s*\(|divIcon",
            re.I,
        )
        for name, text in {"index.html": self.html, **self.modules}.items():
            self.assertEqual(banned.findall(text), [], name)

    def test_no_inline_script_or_style(self):
        for tag in re.findall(r"<script\b[^>]*>", self.html):
            self.assertIn("src=", tag)
        self.assertNotRegex(self.html, r"<style\b")
        self.assertNotRegex(self.html, r"<[^>]+\sstyle\s*=")
        for text in self.modules.values():
            self.assertNotRegex(text, r"setAttribute\(\s*['\"]style['\"]")

    def test_html_blank_links_set_rel(self):
        anchors = [a for a in re.findall(r"<a\b[^>]*>", self.html) if "_blank" in a]
        for anchor in anchors:
            self.assertIn('rel="noopener noreferrer"', anchor)

    def test_no_links_to_legacy_vertical_sites(self):
        legacy = ("rva-burlesque-calendar", "rva-dance-calendar", "rva-figure-drawing")
        for name, text in {"index.html": self.html, **self.modules}.items():
            for slug in legacy:
                self.assertNotIn(slug, text, f"{name} should not link to {slug}")

    def test_html_external_links_open_safely(self):
        for anchor in re.findall(r"<a\b[^>]*>", self.html):
            if re.search(r'href="https?:', anchor):
                self.assertIn('target="_blank"', anchor)

    def test_js_blank_links_set_rel(self):
        self.assertEqual(self.js.count("_blank"), 1)
        self.assertRegex(self.js, r'"_blank";\s*\n\s*\w+\.rel = "noopener noreferrer";')

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_safe_href_allows_only_http_and_https(self):
        source = re.search(r"^function safeHref\(.*?^}", self.js, re.M | re.S)
        self.assertIsNotNone(source)
        cases = [
            "https://example.com/a",
            "http://example.com/",
            "javascript:alert(1)",
            " JavaScript:alert(1)",
            "data:text/html,x",
            "vbscript:x",
            "//evil.example",
            "/relative",
            "",
            None,
        ]
        script = (
            f'import {{ isSafeHttpUrl }} from {(SITE / "filter-engine.mjs").as_uri()!r};\n'
            f"{source.group(0)}\n"
            f"console.log(JSON.stringify({json.dumps(cases)}.map(safeHref)));"
        )
        result = subprocess.run(
            ["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=True
        )
        self.assertEqual(
            json.loads(result.stdout),
            ["https://example.com/a", "http://example.com/"] + [None] * 8,
        )

    def test_leaflet_is_pinned_with_sri(self):
        for asset, digest in (
            ("leaflet.css", "sha256-p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY="),
            ("leaflet.js", "sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo="),
        ):
            tag = re.search(rf'<(?:link|script)\b[^>]*{re.escape(LEAFLET)}dist/{asset}"[^>]*>', self.html)
            self.assertIsNotNone(tag, asset)
            self.assertIn(f'integrity="{digest}"', tag.group(0))
            self.assertIn('crossorigin=""', tag.group(0))

    def test_csp_matches_pinned_hosts(self):
        meta = re.search(
            r'<meta http-equiv="Content-Security-Policy"\s+content="([^"]+)"', self.html
        )
        self.assertIsNotNone(meta)
        policy = {
            parts[0]: parts[1:]
            for parts in (d.split() for d in meta.group(1).split(";"))
            if parts
        }
        self.assertEqual(policy["default-src"], ["'self'"])
        self.assertEqual(policy["script-src"], ["'self'", LEAFLET])
        self.assertEqual(policy["style-src"], ["'self'", LEAFLET, "https://fonts.googleapis.com"])
        self.assertEqual(policy["font-src"], ["'self'", "https://fonts.gstatic.com"])
        self.assertEqual(policy["connect-src"], ["'self'"])
        self.assertEqual(policy["object-src"], ["'none'"])
        self.assertEqual(policy["base-uri"], ["'none'"])
        self.assertIn(f'"{TILE_URL}"', self.js)
        self.assertEqual(policy["img-src"], [
            "'self'", "data:", TILE_URL.split("/{z}")[0],
            "https://*.tile.openstreetmap.org", LEAFLET,
        ])

    def test_canonical_link_and_module_entry(self):
        self.assertIn('<link rel="canonical" href="https://rva-arts-hub.netlify.app/">', self.html)
        self.assertIn('<script type="module" src="app.mjs"></script>', self.html)

    def test_calendar_links_are_nofollow(self):
        self.assertRegex(self.html, r'<a\b[^>]*id="webcal"[^>]*rel="nofollow"')
        download = re.search(r"^function downloadLink\(.*?^}", self.js, re.M | re.S)
        self.assertIsNotNone(download)
        self.assertIn("/calendar.ics?event=", download.group(0))
        self.assertIn('link.rel = "nofollow"', download.group(0))

    def test_robots_allows_calendar(self):
        robots = SITE / "robots.txt"
        if robots.exists():
            self.assertNotRegex(read(robots), r"(?im)^\s*disallow:\s*/calendar\.ics")


class RedirectSafetyTest(unittest.TestCase):
    def setUp(self):
        self.html = read(REDIRECT_DIR / "index.html")
        self.js = read(REDIRECT_DIR / "redirect.js")

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_redirect_script_parses(self):
        result = subprocess.run(
            ["node", "--check", str(REDIRECT_DIR / "redirect.js")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_redirect_has_no_inline_code_or_sinks(self):
        banned = re.compile(
            r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|onclick|\beval\s*\(",
            re.I,
        )
        for name, text in (("index.html", self.html), ("redirect.js", self.js)):
            self.assertEqual(banned.findall(text), [], name)
        for tag in re.findall(r"<script\b[^>]*>", self.html):
            self.assertIn('src="./redirect.js"', tag)
        self.assertNotRegex(self.html, r"<style\b")
        self.assertNotRegex(self.html, r"<[^>]+\sstyle\s*=")

    def test_redirect_targets_canonical_netlify_origin(self):
        self.assertIn('<link rel="canonical" href="https://rva-arts-hub.netlify.app/">', self.html)
        self.assertIn(
            '<noscript><meta http-equiv="refresh" content="0; url=https://rva-arts-hub.netlify.app/"></noscript>',
            self.html,
        )
        self.assertIn('<a href="https://rva-arts-hub.netlify.app/">', self.html)
        self.assertIn('"https://rva-arts-hub.netlify.app/"', self.js)
        self.assertIn("window.location.search", self.js)
        self.assertIn("window.location.hash", self.js)

    def test_redirect_csp_is_strict(self):
        meta = re.search(
            r'<meta http-equiv="Content-Security-Policy"\s+content="([^"]+)"', self.html
        )
        self.assertIsNotNone(meta)
        policy = {
            parts[0]: parts[1:]
            for parts in (d.split() for d in meta.group(1).split(";"))
            if parts
        }
        self.assertEqual(policy["default-src"], ["'self'"])
        self.assertEqual(policy["script-src"], ["'self'"])
        self.assertEqual(policy["object-src"], ["'none'"])
        self.assertEqual(policy["base-uri"], ["'none'"])


class WorkflowTest(unittest.TestCase):
    def test_third_party_actions_are_sha_pinned(self):
        seen = 0
        for path in sorted(WORKFLOWS.glob("*.yml")):
            for ref in re.findall(r"^\s*(?:- )?uses:\s*(\S+)", read(path), re.M):
                if ref.startswith("./"):
                    continue
                seen += 1
                self.assertRegex(ref, r"@[0-9a-f]{40}$", path.name)
        self.assertTrue(seen)

    def test_reusable_deploy_checks_out_requested_ref(self):
        text = read(WORKFLOWS / "_deploy-pages.yml")
        self.assertRegex(text, r"workflow_call:\s*\n\s+inputs:\s*\n\s+ref:")
        self.assertIn("ref: ${{ inputs.ref || github.sha }}", text)
        self.assertRegex(block(text, "concurrency", 0), r"group:\s*\"?pages\"?")
        self.assertEqual(
            mapping(job("_deploy-pages.yml", "deploy"), "permissions", 4), DEPLOY_PERMISSIONS
        )
        build_job = job("_deploy-pages.yml", "build")
        self.assertIn("scripts/gh-pages-redirect/index.html", build_job)
        self.assertIn("scripts/gh-pages-redirect/redirect.js", build_job)
        self.assertIn("cp -R site/data pages-dist/data", build_job)
        self.assertIn("path: pages-dist", build_job)

    def test_both_callers_grant_deploy_permissions(self):
        for workflow in ("deploy.yml", "update-hub.yml"):
            caller = job(workflow, "deploy")
            self.assertIn("uses: ./.github/workflows/_deploy-pages.yml", caller)
            self.assertEqual(mapping(caller, "permissions", 4), DEPLOY_PERMISSIONS, workflow)

    def test_scheduled_refresh_deploys_the_pushed_commit(self):
        update = job("update-hub.yml", "update")
        self.assertIn("commit_sha: ${{ steps.commit.outputs.commit_sha }}", update)
        self.assertIn('commit_sha=$(git rev-parse HEAD)" >> "$GITHUB_OUTPUT"', update)
        self.assertIn(
            "ref: ${{ needs.update.outputs.commit_sha }}", job("update-hub.yml", "deploy")
        )


class ManifestTest(unittest.TestCase):
    def test_project_manifest(self):
        frontmatter = read(ROOT / ".site" / "project.md").split("---")[1]
        tagline = re.search(r'^tagline:\s*"(.*)"\s*$', frontmatter, re.M)
        self.assertIsNotNone(tagline)
        self.assertLessEqual(len(tagline.group(1)), 90)
        for key in ("status", "updated", "featured"):
            self.assertNotRegex(frontmatter, rf"(?m)^{key}:")


if __name__ == "__main__":
    unittest.main()
