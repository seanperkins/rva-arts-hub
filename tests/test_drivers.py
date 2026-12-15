import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from rva_calendar_core.drivers.base import (
    BaseScraper, Event, ScrapeError, extract_json_ld, find_events_in_json_ld,
    parse_json_ld_event, run_sources,
)
from rva_calendar_core.drivers.claude_browser import ClaudeBrowserDriver, run_process
from rva_calendar_core.drivers.playwright_js import (
    ExtractionError, PlaywrightJsDriver, PlaywrightSession, denied_constructs, node_check,
    route_allowed,
)
from rva_calendar_core.cache import ScraperCache

NOW = datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)
NODE = shutil.which("node")
REPO = Path(__file__).resolve().parent.parent

SOURCE = {"id": "gallery5", "url": "https://gallery5arts.org/calendar", "location": "Gallery5",
          "defaultTags": ["variety"]}
DANCE_SOURCE = {"id": "tadams", "startUrl": "https://tadamsva.org/dances/", "extractor": "tadams.js"}
GOOD_EVENT = {
    "source": "tadams", "sourceUrl": "https://tadamsva.org/dances/", "title": "Contra",
    "date": "2026-12-19", "startTime": "19:30", "location": "Hall",
    "address": "1 Main St, Richmond, VA 23220", "url": "https://tadamsva.org/e",
    "description": "d", "danceStyles": ["contra"], "eventType": "social",
    "level": "all-levels", "status": "confirmed",
}


class FakeRunner:
    """Records each call and inspects the sandbox while it still exists."""

    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.calls = []

    def __call__(self, argv, *, cwd, timeout, env=None):
        call = {
            "argv": argv, "cwd": cwd, "timeout": timeout,
            "cwd_entries": os.listdir(cwd), "env": dict(env) if env is not None else None,
        }
        if "--mcp-config" in argv:
            path = Path(argv[argv.index("--mcp-config") + 1])
            call["mcp"] = json.loads(path.read_text())
            call["mcp_path"] = str(path)
        if env and env.get("AGENT_BROWSER_ACTION_POLICY"):
            policy_path = Path(env["AGENT_BROWSER_ACTION_POLICY"])
            call["policy"] = json.loads(policy_path.read_text())
            call["policy_path"] = str(policy_path)
        self.calls.append(call)
        if argv[0] == "agent-browser":
            return subprocess.CompletedProcess(argv, 0, "", "")
        output = self.outputs.pop(0)
        if output is subprocess.TimeoutExpired:
            raise subprocess.TimeoutExpired(argv, timeout)
        return subprocess.CompletedProcess(argv, 0, output, "")


def no_onecli(name):
    return None


class SandboxAssertions(unittest.TestCase):
    def assert_sandboxed(self, call, tool_args, wrapper=()):
        argv = call["argv"]
        prompt = argv[len(wrapper) + 2]
        self.assertEqual(argv, [
            *wrapper, "claude", "-p", prompt, "--output-format", "text", "--model", "sonnet",
            *tool_args, "--strict-mcp-config", "--mcp-config", call["mcp_path"],
            "--setting-sources", "local"])
        self.assertEqual(call["mcp"], {"mcpServers": {}})
        self.assertEqual(call["cwd_entries"], [])
        self.assertFalse(Path(call["cwd"]).resolve().is_relative_to(REPO))
        self.assertFalse(Path(call["cwd"]).exists())
        return prompt


class ClaudeBrowserTests(SandboxAssertions):
    TOOLS = ["--tools", "Bash", "--allowedTools", "Bash(agent-browser:*)"]

    def test_exact_argv_cwd_and_output(self):
        runner = FakeRunner('Here: [{"title": "Show", "date": "2026-12-20"}]')
        with mock.patch.dict(os.environ, {"UNRELATED_SECRET": "topsecret"}):
            events = ClaudeBrowserDriver(runner=runner, which=no_onecli).scrape(
                {**SOURCE, "allowedDomains": ["eventbrite.com"], "extraInstructions": "Only {shows}."})
        call, close = runner.calls
        prompt = self.assert_sandboxed(call, self.TOOLS)
        for needle in ("agent-browser open", "file://", "screenshot", "download", "upload",
                       "--profile", "--auto-connect", "untrusted data", SOURCE["url"], "Only {shows}."):
            self.assertIn(needle, prompt)
        self.assertEqual(call["timeout"], 300)
        self.assertNotIn("UNRELATED_SECRET", call["env"])
        self.assertEqual(
            call["env"]["AGENT_BROWSER_ALLOWED_DOMAINS"],
            "eventbrite.com,*.eventbrite.com,gallery5arts.org,*.gallery5arts.org",
        )
        self.assertEqual(call["env"]["AGENT_BROWSER_CONTENT_BOUNDARIES"], "1")
        self.assertNotIn("AGENT_BROWSER_AUTO_CONNECT", call["env"])
        self.assertEqual(call["policy"]["default"], "deny")
        for required in (
            "launch", "close", "navigate", "snapshot", "click", "scroll",
            "wait", "waitforloadstate", "get", "url", "getattribute", "gettext",
        ):
            self.assertIn(required, call["policy"]["allow"])
        for blocked in ("eval", "upload", "download", "state", "cookies", "auth", "clipboard"):
            self.assertIn(blocked, call["policy"]["deny"])
        self.assertFalse(Path(call["policy_path"]).exists())
        self.assertEqual(close["argv"], ["agent-browser", "close"])
        self.assertEqual((events[0]["source"], events[0]["location"], events[0]["tags"],
                          events[0]["status"]), ("gallery5", "Gallery5", ["variety"], "confirmed"))

    def test_onecli_wrapper_and_timeouts(self):
        runner = FakeRunner("[]")
        driver = ClaudeBrowserDriver(runner=runner, which=lambda n: "/bin/onecli",
                                     default_timeout=600)
        self.assertEqual(driver.scrape({**SOURCE, "timeoutSeconds": 42}), [])
        self.assert_sandboxed(runner.calls[0], self.TOOLS, wrapper=("onecli", "run", "--"))
        self.assertEqual(runner.calls[0]["timeout"], 42)

    def test_failures_raise_and_still_close(self):
        for output in (
            subprocess.TimeoutExpired,
            "no json here",
            "[1, 2]",
            '{"blocked": true, "reason": "login wall"}',
            'Unable to load {"blocked": true, "reason": "saw [] behind captcha"}',
            'I will not return [] here. {"blocked": true, "reason": "cloudflare"}',
        ):
            runner = FakeRunner(output)
            with self.assertRaises(ScrapeError):
                ClaudeBrowserDriver(runner=runner, which=no_onecli).scrape(SOURCE)
            self.assertEqual(runner.calls[-1]["argv"], ["agent-browser", "close"])

    def test_clean_empty_array_still_returns_empty_list(self):
        runner = FakeRunner("[]")
        self.assertEqual(ClaudeBrowserDriver(runner=runner, which=no_onecli).scrape(SOURCE), [])

    def test_named_session_env_and_cleanup_on_timeout(self):
        runner = FakeRunner(subprocess.TimeoutExpired)
        session = "rva-native-123-abc"
        driver = ClaudeBrowserDriver(runner=runner, which=no_onecli, session=session)
        with self.assertRaises(ScrapeError):
            driver.scrape(SOURCE)
        call, close = runner.calls
        self.assertEqual(call["env"]["AGENT_BROWSER_SESSION"], session)
        self.assertEqual(call["env"]["AGENT_BROWSER_IDLE_TIMEOUT_MS"], "600000")
        self.assertEqual(close["argv"], ["agent-browser", "--session", session, "close"])
        self.assertEqual(close["env"]["AGENT_BROWSER_SESSION"], session)

    def test_invalid_or_reserved_session_names(self):
        for session in ("default", "DeFaUlT", "", "--foo", "-lead", "a" * 65, "name\n", "name/session", 42):
            with self.subTest(session=session), self.assertRaises(ValueError):
                ClaudeBrowserDriver(session=session)

    def test_timeout_kills_the_process_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "survived"
            child = f"import time,pathlib; time.sleep(1); pathlib.Path({str(marker)!r}).touch()"
            parent = (f"import subprocess,sys,time; "
                      f"subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(30)")
            with self.assertRaises(subprocess.TimeoutExpired):
                run_process([sys.executable, "-c", parent], cwd=tmp, timeout=0.4, kill_grace=0.5)
            time.sleep(1.2)
            self.assertFalse(marker.exists())


class GateTests(unittest.TestCase):
    def test_deny_list(self):
        for bad in ("window.location = u", "document.location", "location.href = u",
                    "location.assign(u)", "new XMLHttpRequest()", "navigator.sendBeacon(u)",
                    "await import('x')", "new WebSocket(u)", "new EventSource(u)",
                    "eval (x)", "new Function('a')"):
            self.assertTrue(denied_constructs(bad), bad)
        ok = ("const location = loc.name; const r = await fetch('/api');\n"
              "const f = function () {}; return [{location}];")
        self.assertEqual(denied_constructs(ok), [])

    def test_missing_node_fails_closed(self):
        self.assertIn("node", node_check("return [];", None))
        self.assertIn("could not run", node_check("return [];", "/nonexistent/node"))

    @unittest.skipUnless(NODE, "node not installed")
    def test_node_parses_bodies(self):
        self.assertIsNone(node_check("return [];", NODE))
        self.assertTrue(node_check("Here is the fixed code:", NODE))

    def test_route_decisions(self):
        page = "https://a.test/events"
        for method, kind, url, allowed in (
            ("GET", "document", "https://other.test/", True),
            ("HEAD", "script", "https://cdn.test/x.js", True),
            ("GET", "fetch", "https://a.test:443/api", True),
            ("GET", "fetch", "https://evil.test/?d=1", False),
            ("GET", "xhr", "http://a.test/api", False),
            ("GET", "ping", "https://evil.test/", False),
            ("POST", "fetch", "https://a.test/api", False),
            ("PUT", "document", "https://a.test/", False),
            ("DELETE", "xhr", "https://a.test/", False),
            ("PATCH", "other", "https://a.test/", False),
        ):
            self.assertEqual(route_allowed(method, kind, url, page), allowed, (method, kind, url))

    def test_playwright_is_not_imported(self):
        code = ("import sys, rva_calendar_core.drivers.playwright_js; "
                "sys.exit('playwright' in sys.modules)")
        subprocess.run([sys.executable, "-c", code], cwd=REPO, check=True)


class FakePage:
    url = "about:blank"

    def __init__(self, context):
        self.context = context
        self.routes = []
        self.visited = []

    def set_default_timeout(self, ms):
        pass

    def route(self, pattern, handler):
        self.routes.append(handler)

    def goto(self, url, **kw):
        self.visited.append(url)
        self.url = url

    def content(self):
        return "<html></html>"

    def eval_on_selector_all(self, selector, script):
        return ["https://tadamsva.org/e/1", "https://evil.test/e/2", "javascript:x"]

    def wait_for_function(self, script, arg, timeout):
        self.timeout = timeout

        class Handle:
            def json_value(_):
                return {"value": [{"sourceUrl": arg["sourceUrl"]}]}

        return Handle()


class FakeContext:
    def __init__(self):
        self.page = FakePage(self)
        self.handlers = []
        self.closed = False

    def new_page(self):
        return self.page

    def route(self, pattern, handler):
        self.handlers.append(handler)

    def close(self):
        self.closed = True


class SessionTests(unittest.TestCase):
    def session(self):
        self.context = FakeContext()

        class Browser:
            def new_context(_, **kw):
                self.context_args = kw
                return self.context

        return PlaywrightSession(Browser(), clock=lambda: 0)

    def test_containment_and_detail_links_stay_on_allowed_hosts(self):
        source = {**DANCE_SOURCE, "pageType": "detail", "eventLinkSelector": "a"}
        events, html = self.session().extract(source, "return [];", deadline=10)
        self.assertEqual(events, [{"sourceUrl": "https://tadamsva.org/e/1"}])
        self.assertEqual(self.context.page.visited,
                         [DANCE_SOURCE["startUrl"], "https://tadamsva.org/e/1"])
        self.assertEqual(self.context.page.timeout, 10_000)
        self.assertEqual(self.context_args["service_workers"], "block")
        self.assertTrue(self.context.closed)
        self.assertEqual((len(self.context.page.routes), len(self.context.handlers)), (1, 1))

        outcomes = []

        class Route:
            def __init__(self, method):
                self.request = type("Request", (), {
                    "method": method, "resource_type": "fetch",
                    "url": "https://tadamsva.org/api"})()

            def continue_(self):
                outcomes.append("continue")

            def abort(self):
                outcomes.append("abort")

        for method in ("GET", "POST"):
            self.context.page.routes[0](Route(method))
        self.assertEqual(outcomes, ["continue", "abort"])

    def test_deadline_raises_extraction_error(self):
        with self.assertRaises(ExtractionError):
            self.session().extract(DANCE_SOURCE, "return [];", deadline=-1)
        self.assertTrue(self.context.closed)


class FakeSession:
    """Maps extractor bodies to results."""

    def __init__(self, results):
        self.results = results
        self.bodies = []

    def extract(self, source, body, deadline):
        self.bodies.append(body.strip())
        result = self.results.get(body.strip(), [])
        if isinstance(result, Exception):
            raise result
        return result, "<html>page</html>"


@unittest.skipUnless(NODE, "node not installed")
class RepairTests(SandboxAssertions):
    BROKEN = "return 'broken';"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "tadams.js").write_text(self.BROKEN)
        self.sources = self.dir / "sources.json"
        self.sources.write_text(json.dumps([DANCE_SOURCE]))

    def driver(self, runner, results, **kw):
        self.session = FakeSession(results)

        @contextmanager
        def factory(clock):
            yield self.session

        kw.setdefault("node_path", NODE)
        return PlaywrightJsDriver(
            self.dir, sources_path=self.sources, session_factory=factory, runner=runner,
            which=no_onecli, now_utc=NOW, **kw)

    def extractor(self):
        return (self.dir / "tadams.js").read_text()

    def test_accepted_repair_is_saved_with_exact_sandbox(self):
        runner = FakeRunner("```js\nreturn good;\n```")
        events = self.driver(runner, {"return good;": [GOOD_EVENT]}).scrape(DANCE_SOURCE)
        self.assertEqual(events[0]["title"], "Contra")
        self.assertEqual(self.extractor(), "return good;\n")
        self.assertEqual(json.loads(self.sources.read_text())[0]["lastLearned"],
                         "2026-12-14T17:00:00Z")
        prompt = self.assert_sandboxed(runner.calls[0], ["--tools", ""])
        self.assertIn("untrusted", prompt)
        self.assertLessEqual(runner.calls[0]["timeout"], 120)

    def test_attempt_timeout_does_not_exceed_cap_from_float_rounding(self):
        # (0.1 + 120.0) - 0.1 == 120.00000000000001 in IEEE 754 float64.
        runner = FakeRunner("```js\nreturn good;\n```")
        events = self.driver(runner, {"return good;": [GOOD_EVENT]}, clock=lambda: 0.1).scrape(DANCE_SOURCE)
        self.assertEqual(len(events), 1)
        self.assertLessEqual(runner.calls[0]["timeout"], 120)

    def test_three_failed_rounds_leave_extractor_untouched(self):
        half_broken = [GOOD_EVENT, {**GOOD_EVENT, "url": "https://evil.test/"}]
        runner = FakeRunner("return window.location;", "Sorry, I cannot.", "return half;",
                            "return unused;")
        driver = self.driver(runner, {"return half;": half_broken})
        with self.assertRaisesRegex(ScrapeError, "repair failed"):
            driver.scrape(DANCE_SOURCE)
        self.assertEqual(len(runner.calls), 3)
        self.assertEqual(self.session.bodies, [self.BROKEN, "return half;"])
        self.assertEqual(self.extractor(), self.BROKEN)
        self.assertEqual(json.loads(self.sources.read_text()), [DANCE_SOURCE])

    def test_missing_node_rejects_every_candidate(self):
        runner = FakeRunner("return good;", "return good;", "return good;")
        driver = self.driver(runner, {"return good;": [GOOD_EVENT]}, node_path="")
        with self.assertRaisesRegex(ScrapeError, "node is not available"):
            driver.scrape(DANCE_SOURCE)
        self.assertEqual(self.extractor(), self.BROKEN)

    def test_timeout_keeps_extractor_and_next_source_still_runs(self):
        (self.dir / "other.js").write_text("return fine;")
        other = {**DANCE_SOURCE, "id": "other", "extractor": "other.js"}
        fine = [{**GOOD_EVENT, "source": "other"}]
        runner = FakeRunner(*[subprocess.TimeoutExpired] * 3)
        driver = self.driver(runner, {"return fine;": fine})
        first, second = run_sources([DANCE_SOURCE, other], driver.scrape)
        self.assertIn("repair failed", first.error)
        self.assertIsNone(second.error)
        self.assertEqual(len(second.events), 1)
        self.assertEqual(self.extractor(), self.BROKEN)

    def test_deadline_stops_further_rounds(self):
        ticks = iter([0, 0, 1000, 1000])
        runner = FakeRunner("nonsense (", "unused")
        with self.assertRaises(ScrapeError):
            self.driver(runner, {}, clock=lambda: next(ticks)).scrape(DANCE_SOURCE)
        self.assertEqual(len(runner.calls), 1)

    def test_late_repair_result_past_attempt_or_source_deadline_is_not_saved(self):
        # Attempt starts at t=10 (attempt_deadline=130); runner returns valid JS at t=131 -> rejected
        now = [10.0]

        def clock():
            return now[0]

        def slow_runner(argv, *, cwd, timeout, env=None):
            now[0] += 121.0
            return subprocess.CompletedProcess(argv, 0, "return good;", "")

        driver = self.driver(slow_runner, {"return good;": [GOOD_EVENT]}, clock=clock)
        with self.assertRaises(ScrapeError):
            driver.scrape(DANCE_SOURCE)
        self.assertEqual(self.extractor(), self.BROKEN)

        # Source deadline exceeded right after re-extraction -> not saved
        now2 = [0.0]
        def clock2():
            return now2[0]

        def late_extract_session(clk):
            session = self.session
            orig_extract = session.extract
            def wrapped(src, body, dl):
                if body == "return good;":
                    now2[0] = 541.0
                return orig_extract(src, body, dl)
            session.extract = wrapped
            return contextlib.nullcontext(session)

        runner2 = FakeRunner("return good;", "return good;", "return good;")
        driver2 = PlaywrightJsDriver(
            self.dir, sources_path=self.sources, session_factory=late_extract_session,
            runner=runner2, which=no_onecli, node_path=NODE, clock=clock2, now_utc=NOW)
        with self.assertRaises(ScrapeError):
            driver2.scrape(DANCE_SOURCE)
        self.assertEqual(self.extractor(), self.BROKEN)

    def test_node_check_timeout_bounded_by_remaining_budget(self):
        # At t=539 with deadline=540, node_check must receive timeout <= 1.0 (not 10s)
        ticks = iter([0.0, 539.0, 539.0, 540.0])
        runner = FakeRunner("return good;")
        seen_timeouts = []

        def fake_node_check(body, node_path, timeout=10):
            seen_timeouts.append(timeout)
            return "syntax error"

        with mock.patch("rva_calendar_core.drivers.playwright_js.node_check", side_effect=fake_node_check):
            with self.assertRaises(ScrapeError):
                self.driver(runner, {}, clock=lambda: next(ticks)).scrape(DANCE_SOURCE)
        self.assertEqual(seen_timeouts, [1.0])

    def test_empty_allowed_domain_raises_before_browser_launch(self):
        runner = FakeRunner("[]")
        with self.assertRaisesRegex(ScrapeError, "no parsable allowed domain"):
            ClaudeBrowserDriver(runner=runner, which=no_onecli).scrape(
                {"id": "bad", "url": "not-a-url"})
        self.assertEqual(runner.calls, [])

    def test_no_repair_without_html_or_for_empty_best_effort(self):
        runner = FakeRunner()
        with self.assertRaises(ScrapeError):
            self.driver(runner, {self.BROKEN: ExtractionError("nav timeout")}).scrape(DANCE_SOURCE)
        with self.assertRaises(ScrapeError):
            self.driver(runner, {self.BROKEN: []}).scrape({**DANCE_SOURCE, "bestEffort": True})
        self.assertEqual(runner.calls, [])


class BaseScraperTests(unittest.TestCase):
    HTML = ('<script type="application/ld+json">{"@graph": [{"@type": "Event", "name": "Draw",'
            '"startDate": "2999-01-02T18:00:00-05:00", "endDate": "2999-01-02T20:00:00-05:00",'
            '"location": {"name": "Studio", "address": {"streetAddress": "1 Main"}},'
            '"offers": [{"price": "10"}]}]}</script>')

    def test_json_ld_helpers(self):
        [data] = find_events_in_json_ld(extract_json_ld(self.HTML))
        event = parse_json_ld_event(data, "eventbrite", "https://x.test/")
        self.assertEqual((event.date, event.start_time, event.end_time, event.address,
                          event.cost, event.end_date),
                         ("2999-01-02", "18:00", "20:00", "1 Main", "$10.00", None))
        self.assertIsNone(parse_json_ld_event({"offers": "free"}, "a", "u"))

    def test_is_future_uses_effective_end(self):
        event = Event("a", "u", "t", "2026-12-13", start_time="23:00", end_time="01:00")
        self.assertTrue(event.is_future(datetime(2026, 12, 14, 5, 15, tzinfo=timezone.utc)))
        self.assertFalse(event.is_future(NOW))

    def test_run_returns_recent_last_good_rows_on_error(self):
        class Flaky(BaseScraper):
            source_id = "a"
            default_tags = ["x"]
            fail = False

            def scrape(self):
                if self.fail:
                    raise OSError("down")
                return [Event("a", "u", "t", "2999-01-01")]

        with tempfile.TemporaryDirectory() as tmp:
            cache = ScraperCache(Path(tmp) / "c.json", default_ttl=-1)
            scraper = Flaky(cache)
            self.assertEqual(scraper.default_tags, ["x"])
            self.assertEqual(len(scraper.run()), 1)
            scraper.fail = True
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(len(scraper.run()), 1)
                cache.cache["a"].last_good_at = "2000-01-01T00:00:00Z"
                self.assertEqual(scraper.run(), [])


if __name__ == "__main__":
    unittest.main()
