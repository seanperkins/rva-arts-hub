"""Static safety checks for the Hub frontend, workflows and portfolio manifest."""

import json
import re
import shutil
import subprocess
import unittest
from html import unescape
from pathlib import Path

from hub_lib.neighborhoods import NEIGHBORHOODS
from scenes.registry import ALL_SCENES

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
REDIRECT_DIR = ROOT / "scripts" / "gh-pages-redirect"
WORKFLOWS = ROOT / ".github" / "workflows"
TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
LEAFLET = "https://unpkg.com/leaflet@1.9.4/"
FRONTEND_MODULES = ("app.mjs", "filter-engine.mjs", "ics-render.mjs")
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
        self.assertEqual(policy["form-action"], ["'self'"])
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

    def test_scene_stamp_text_contrast(self):
        def linearize(channel):
            srgb = int(channel, 16) / 255
            return srgb / 12.92 if srgb <= 0.04045 else ((srgb + 0.055) / 1.055) ** 2.4

        css = read(SITE / "style.css")
        for selector in (":root", ':root[data-theme="dark"]'):
            rule = re.search(rf"(?m)^{re.escape(selector)}\s*\{{([^}}]+)\}}", css)
            self.assertIsNotNone(rule, selector)
            colors = re.findall(r"--stamp-([\w-]+):\s*#([\da-fA-F]{6});", rule.group(1))
            self.assertCountEqual(
                [scene for scene, _ in colors], [scene["id"] for scene in ALL_SCENES] + ["shared"]
            )
            for scene, color in colors:
                with self.subTest(theme=selector, scene=scene):
                    red, green, blue = (linearize(color[i:i + 2]) for i in (0, 2, 4))
                    luminance = 0.2126 * red + 0.7152 * green + 0.0722 * blue
                    self.assertGreaterEqual(1.05 / (luminance + 0.05), 4.5)

    def test_honeypot_is_visually_hidden(self):
        rule = re.search(r"\.hp-field\s*\{([^}]+)\}", read(SITE / "style.css"))
        self.assertIsNotNone(rule)
        declarations = dict(re.findall(r"([\w-]+):\s*([^;]+);", rule.group(1)))
        self.assertEqual(declarations, {
            "position": "absolute", "width": "1px", "height": "1px", "padding": "0",
            "margin": "-1px", "overflow": "hidden", "clip-path": "inset(50%)", "border": "0",
        })

    def submission_form(self):
        form = re.search(r'(<form\b[^>]*\bid="submit-form"[^>]*>)(.*?)</form>', self.html, re.S)
        self.assertIsNotNone(form)
        return form.groups()

    def test_netlify_submission_form_is_static(self):
        tag, form = self.submission_form()
        for attr in ('name="event-submission"', 'method="POST"', 'data-netlify="true"', 'netlify-honeypot="bot-field"'):
            self.assertIn(attr, tag)
        self.assertRegex(form, r'<p class="hp-field" aria-hidden="true">[^<]*<label>[^<]*<input\b[^>]*name="bot-field"')
        self.assertNotIn('name="form-name"', form)

    def test_social_unfurl_metadata_and_og_image(self):
        for tag in (
            'property="og:type" content="website"',
            'property="og:url" content="https://rva-arts-hub.netlify.app/"',
            'property="og:image" content="https://rva-arts-hub.netlify.app/og-image.png"',
            'property="og:image:width" content="1200"',
            'property="og:image:height" content="630"',
            'name="twitter:card" content="summary_large_image"',
            'name="twitter:image" content="https://rva-arts-hub.netlify.app/og-image.png"',
            'rel="icon" type="image/svg+xml" href="favicon.svg"',
        ):
            self.assertIn(tag, self.html)
        og_bytes = (SITE / "og-image.png").read_bytes()
        self.assertTrue(og_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(int.from_bytes(og_bytes[16:20], "big"), 1200)
        self.assertEqual(int.from_bytes(og_bytes[20:24], "big"), 630)
        self.assertTrue((SITE / "favicon.svg").is_file())

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_submission_options_match_python_and_js_registries(self):
        script = (
            f'import {{ SCENES, NEIGHBORHOODS }} from {(SITE / "filter-engine.mjs").as_uri()!r};\n'
            'console.log(JSON.stringify({ scene: Object.entries(SCENES).map(([id, { label }]) => [id, label]), '
            'neighborhood: NEIGHBORHOODS.map(({ id, label }) => [id, label]) }));'
        )
        result = subprocess.run(
            ["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=True
        )
        js_options = json.loads(result.stdout)
        _, form = self.submission_form()
        for name, registry, fallback in (
            ("scene", ALL_SCENES, ["other", "Other / Not sure"]),
            ("neighborhood", NEIGHBORHOODS, ["", "Not sure"]),
        ):
            with self.subTest(select=name):
                select = re.search(rf'<select\b[^>]*name="{name}"[^>]*>(.*?)</select>', form, re.S)
                self.assertIsNotNone(select)
                options = [[value, unescape(label)] for value, label in re.findall(
                    r'<option value="([^"]*)">([^<]+)</option>', select.group(1)
                )]
                expected = [[item["id"], item["label"]] for item in registry]
                self.assertEqual(options.count(fallback), 1)
                self.assertEqual([option for option in options if option != fallback], expected)
                self.assertEqual(js_options[name], expected)

    def test_robots_allows_calendar(self):
        robots = SITE / "robots.txt"
        if robots.exists():
            self.assertNotRegex(read(robots), r"(?im)^\s*disallow:\s*/calendar\.ics")

    def test_combined_events_view_saved_chip_and_archive_status_structure(self):
        self.assertIn('id="tab-events"', self.html)
        self.assertIn('id="panel-events"', self.html)
        self.assertNotIn('id="tab-list"', self.html)
        self.assertNotIn('id="tab-calendar"', self.html)
        self.assertIn('id="download-saved"', self.html)

        saved_btn = re.search(r'<button\b[^>]*id="saved-filter"[^>]*>', self.html)
        self.assertIsNotNone(saved_btn)
        self.assertIn("scene-shared", saved_btn.group(0))
        scene_chips = re.search(r'<div\b[^>]*id="scene-chips"[^>]*>(.*?)</div>', self.html, re.S)
        self.assertIsNotNone(scene_chips)
        self.assertNotIn('id="saved-filter"', scene_chips.group(1))

        scope = re.search(r'<div\b[^>]*id="calendar-scope"[^>]*>(.*?)</div>', self.html, re.S)
        self.assertIsNotNone(scope)
        self.assertNotIn('id="archive-status"', scope.group(1))
        self.assertIn('id="archive-status"', self.html)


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

    def test_reusable_deploy_checks_out_main_and_serializes_pages_deploys(self):
        text = read(WORKFLOWS / "_deploy-pages.yml")
        self.assertIn("workflow_call:", text)
        self.assertNotRegex(text, r"(?m)^\s+inputs:\s*$")
        concurrency = mapping(text, "concurrency", 0)
        self.assertEqual(concurrency["group"].strip("\"'"), "pages")
        self.assertEqual(concurrency["cancel-in-progress"], "false")
        self.assertEqual(
            mapping(job("_deploy-pages.yml", "deploy"), "permissions", 4), DEPLOY_PERMISSIONS
        )
        build_job = job("_deploy-pages.yml", "build")
        self.assertRegex(build_job, r"(?m)^\s+ref: main$")
        self.assertIn("scripts/gh-pages-redirect/index.html", build_job)
        self.assertIn("scripts/gh-pages-redirect/redirect.js", build_job)
        self.assertIn("cp -R site/data pages-dist/data", build_job)
        self.assertIn("path: pages-dist", build_job)

    def test_both_callers_grant_deploy_permissions(self):
        for workflow in ("deploy.yml", "update-hub.yml"):
            caller = job(workflow, "deploy")
            self.assertIn("uses: ./.github/workflows/_deploy-pages.yml", caller)
            self.assertEqual(mapping(caller, "permissions", 4), DEPLOY_PERMISSIONS, workflow)
            self.assertNotRegex(caller, r"(?m)^\s+ref:", workflow)

    def test_pages_callers_are_guarded_to_main(self):
        guard = "if: github.ref == 'refs/heads/main'"
        self.assertIn(guard, job("deploy.yml", "deploy"))
        deploy = job("update-hub.yml", "deploy")
        if guard not in deploy:
            self.assertIn(guard, job("update-hub.yml", "update"))
            self.assertRegex(deploy, r"(?m)^    needs: update$")

    def test_update_hub_serializes_native_data_refreshes_and_retries_push(self):
        text = read(WORKFLOWS / "update-hub.yml")
        concurrency = mapping(text, "concurrency", 0)
        self.assertEqual(concurrency["group"].strip("\"'"), "update-hub")
        self.assertEqual(concurrency["cancel-in-progress"], "false")
        trigger = block(block(text, "on", 0), "push", 2)
        for path in ("scenes/*/data/**", "scenes/manual-events.json"):
            self.assertIn(path, trigger)
        update = job("update-hub.yml", "update")
        self.assertRegex(update, r"(?m)^    if: [^\n]*github\.actor != 'github-actions\[bot\]'")
        self.assertRegex(update, r"(?m)^\s+ref: main$")
        self.assertRegex(update, r"(?ms)for attempt in 1 2 3; do\s+(?:(?!^\s*done\b).)*?git push\b")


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
