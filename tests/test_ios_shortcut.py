"""Offline tests for the iOS Share Sheet Shortcut builder."""

from __future__ import annotations

import plistlib
import tempfile
import unittest
from pathlib import Path

from scenes.registry import SCENE_IDS
from scripts.build_ios_shortcut import AUTO_SCENE_LABEL, build_shortcut_plist, write_shortcut


class TestIosShortcutBuilder(unittest.TestCase):
    def test_shortcut_plist_structure_and_headers(self):
        doc = build_shortcut_plist(default_url="https://breezy.example.ts.net/v1/flyer")
        self.assertIn("ActionExtension", doc["WFWorkflowTypes"])
        self.assertEqual(doc["WFWorkflowInputContentItemClasses"], ["WFImageContentItem"])

        actions = doc["WFWorkflowActions"]
        ids = [a["WFWorkflowActionIdentifier"] for a in actions]
        self.assertIn("is.workflow.actions.image.convert", ids)
        self.assertIn("is.workflow.actions.downloadurl", ids)
        self.assertIn("is.workflow.actions.notification", ids)

        # Import questions point at the URL and Token text actions.
        questions = doc["WFWorkflowImportQuestions"]
        self.assertEqual(len(questions), 2)
        url_action = actions[questions[0]["ActionIndex"]]
        tok_action = actions[questions[1]["ActionIndex"]]
        self.assertEqual(url_action["WFWorkflowActionIdentifier"], "is.workflow.actions.gettext")
        self.assertEqual(tok_action["WFWorkflowActionIdentifier"], "is.workflow.actions.gettext")
        self.assertEqual(questions[0]["DefaultValue"], "https://breezy.example.ts.net/v1/flyer")
        self.assertEqual(questions[1]["DefaultValue"], "")

        # Scene list matches canonical SCENE_IDS plus the auto option.
        list_action = next(a for a in actions if a["WFWorkflowActionIdentifier"] == "is.workflow.actions.list")
        self.assertEqual(list_action["WFWorkflowActionParameters"]["WFItems"], [AUTO_SCENE_LABEL, *SCENE_IDS])

        # HTTP request uses POST + File body + required headers.
        dl = next(a for a in actions if a["WFWorkflowActionIdentifier"] == "is.workflow.actions.downloadurl")
        params = dl["WFWorkflowActionParameters"]
        self.assertEqual(params["WFHTTPMethod"], "POST")
        self.assertEqual(params["WFHTTPBodyType"], "File")
        headers = {
            item["WFKey"]["Value"]["string"]: item["WFValue"]["Value"]["string"]
            for item in params["WFHTTPHeaders"]["Value"]["WFDictionaryFieldValueItems"]
        }
        self.assertIn("Authorization", headers)
        self.assertTrue(headers["Authorization"].startswith("Bearer "))
        self.assertEqual(headers["Content-Type"], "image/jpeg")
        self.assertIn("X-RVA-Scene", headers)
        self.assertIn("X-RVA-Handle", headers)

    def test_write_unsigned_binary_plist(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "test.shortcut"
            write_shortcut(out, default_url="https://breezy.example.ts.net/v1/flyer", sign=False)
            self.assertTrue(out.is_file())
            with open(out, "rb") as handle:
                parsed = plistlib.load(handle)
            self.assertEqual(parsed["WFWorkflowInputContentItemClasses"], ["WFImageContentItem"])


if __name__ == "__main__":
    unittest.main()
