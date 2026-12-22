#!/usr/bin/env python3
"""Generate (and optionally sign on macOS) the iOS Share Sheet Shortcut for RVA Arts Hub.

Usage:
    python3 scripts/build_ios_shortcut.py \
        --url "https://breezy.<your-tailnet>.ts.net/v1/flyer" \
        --out data/inbox/Send-to-RVA-Arts-Hub.shortcut \
        --sign
"""

from __future__ import annotations

import argparse
import plistlib
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from scenes.registry import SCENE_IDS  # noqa: E402

AUTO_SCENE_LABEL = "auto (let OCR guess)"
DEFAULT_URL_PLACEHOLDER = "https://breezy.YOUR-TAILNET.ts.net/v1/flyer"
DEFAULT_TOKEN_PLACEHOLDER = "REPLACE_WITH_FLYER_INBOX_TOKEN"
OBJECT_REPLACEMENT = "\ufffc"


def _token_string(parts: list[str | dict]) -> dict:
    """Build a WFTextTokenString with inline attachments at U+FFFC offsets."""
    text_chunks: list[str] = []
    attachments: dict[str, dict] = {}
    offset = 0
    for part in parts:
        if isinstance(part, str):
            text_chunks.append(part)
            offset += len(part)
        else:
            attachments[f"{{{offset}, 1}}"] = part
            text_chunks.append(OBJECT_REPLACEMENT)
            offset += 1
    return {
        "Value": {
            "attachmentsByRange": attachments,
            "string": "".join(text_chunks),
        },
        "WFSerializationType": "WFTextTokenString",
    }


def _var_attachment(action_uuid: str, output_name: str) -> dict:
    return {
        "OutputName": output_name,
        "OutputUUID": action_uuid,
        "Type": "ActionOutput",
    }


def _extension_input_attachment() -> dict:
    return {"Type": "ExtensionInput"}


def _token_attachment(attachment: dict) -> dict:
    return {
        "Value": attachment,
        "WFSerializationType": "WFTextTokenAttachment",
    }


def _dict_item(key: str, value_parts: list[str | dict]) -> dict:
    return {
        "WFItemType": 0,  # Text
        "WFKey": _token_string([key]),
        "WFValue": _token_string(value_parts),
    }


def build_shortcut_plist(
    *,
    default_url: str = DEFAULT_URL_PLACEHOLDER,
    default_token: str = DEFAULT_TOKEN_PLACEHOLDER,
    name: str = "Send to RVA Arts Hub",
) -> dict:
    """Return an unsigned Apple Shortcuts plist dictionary."""
    uid_url = str(uuid.uuid4()).upper()
    uid_token = str(uuid.uuid4()).upper()
    uid_scene_list = str(uuid.uuid4()).upper()
    uid_scene_choice = str(uuid.uuid4()).upper()
    uid_scene_clean = str(uuid.uuid4()).upper()
    uid_handle = str(uuid.uuid4()).upper()
    uid_converted = str(uuid.uuid4()).upper()
    uid_response = str(uuid.uuid4()).upper()

    scene_choices = [AUTO_SCENE_LABEL, *SCENE_IDS]

    actions = [
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.comment",
            "WFWorkflowActionParameters": {
                "WFCommentActionText": (
                    f"{name}: converts a shared Instagram screenshot to JPEG and POSTs it "
                    "to your breezy RVA Arts Hub flyer inbox. Nothing publishes until you "
                    "approve it via scripts/review_inbox.py."
                ),
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.gettext",
            "WFWorkflowActionParameters": {
                "UUID": uid_url,
                "CustomOutputName": "Flyer Inbox URL",
                "WFTextActionText": default_url,
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.gettext",
            "WFWorkflowActionParameters": {
                "UUID": uid_token,
                "CustomOutputName": "Flyer Inbox Token",
                "WFTextActionText": default_token,
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.list",
            "WFWorkflowActionParameters": {
                "UUID": uid_scene_list,
                "CustomOutputName": "RVA Scenes",
                "WFItems": scene_choices,
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.choosefromlist",
            "WFWorkflowActionParameters": {
                "UUID": uid_scene_choice,
                "CustomOutputName": "Chosen Scene",
                "WFInput": _token_attachment(_var_attachment(uid_scene_list, "RVA Scenes")),
                "WFChooseFromListActionPrompt": "Which RVA scene is this flyer for?",
                "WFChooseFromListActionSelectMultiple": False,
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.text.replace",
            "WFWorkflowActionParameters": {
                "UUID": uid_scene_clean,
                "CustomOutputName": "Scene Header",
                "WFInput": _token_string([_var_attachment(uid_scene_choice, "Chosen Scene")]),
                "WFReplaceTextFind": AUTO_SCENE_LABEL,
                "WFReplaceTextReplace": "",
                "WFReplaceTextCaseSensitive": True,
                "WFReplaceTextRegularExpression": False,
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.ask",
            "WFWorkflowActionParameters": {
                "UUID": uid_handle,
                "CustomOutputName": "Instagram Handle",
                "WFInputType": "Text",
                "WFAskActionPrompt": "Instagram handle (optional, e.g. dreamhausrva)",
                "WFAskActionDefaultAnswer": "",
                "WFAllowsMultilineText": False,
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.image.convert",
            "WFWorkflowActionParameters": {
                "UUID": uid_converted,
                "CustomOutputName": "Flyer JPEG",
                "WFInput": _token_attachment(_extension_input_attachment()),
                "WFImageFormat": "JPEG",
                "WFImageCompressionQuality": 0.85,
                "WFImagePreserveMetadata": False,
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
            "WFWorkflowActionParameters": {
                "UUID": uid_response,
                "CustomOutputName": "Upload Response",
                "WFURL": _token_string([_var_attachment(uid_url, "Flyer Inbox URL")]),
                "WFHTTPMethod": "POST",
                "WFHTTPBodyType": "File",
                "WFRequestVariable": _token_attachment(_var_attachment(uid_converted, "Flyer JPEG")),
                "ShowHeaders": True,
                "WFHTTPHeaders": {
                    "Value": {
                        "WFDictionaryFieldValueItems": [
                            _dict_item(
                                "Authorization",
                                ["Bearer ", _var_attachment(uid_token, "Flyer Inbox Token")],
                            ),
                            _dict_item("Content-Type", ["image/jpeg"]),
                            _dict_item(
                                "X-RVA-Scene",
                                [_var_attachment(uid_scene_clean, "Scene Header")],
                            ),
                            _dict_item(
                                "X-RVA-Handle",
                                [_var_attachment(uid_handle, "Instagram Handle")],
                            ),
                        ],
                    },
                    "WFSerializationType": "WFDictionaryFieldValue",
                },
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.notification",
            "WFWorkflowActionParameters": {
                "WFNotificationActionTitle": "RVA Arts Hub Flyer Inbox",
                "WFNotificationActionBody": _token_string(
                    [_var_attachment(uid_response, "Upload Response")]
                ),
                "WFNotificationActionSound": True,
            },
        },
    ]

    return {
        "WFWorkflowActions": actions,
        "WFWorkflowClientVersion": "2605.0.5",
        "WFWorkflowHasOutputFallback": False,
        "WFWorkflowHasShortcutInputVariables": True,
        "WFWorkflowIcon": {
            "WFWorkflowIconGlyphNumber": 59771,
            "WFWorkflowIconStartColor": 4282601983,  # warm coral-red
        },
        "WFWorkflowImportQuestions": [
            {
                "ActionIndex": 1,
                "Category": "Parameter",
                "DefaultValue": default_url,
                "ParameterKey": "WFTextActionText",
                "Text": "Your breezy RVA Flyer Inbox endpoint URL (https://.../v1/flyer):",
            },
            {
                "ActionIndex": 2,
                "Category": "Parameter",
                "DefaultValue": "",
                "ParameterKey": "WFTextActionText",
                "Text": "Your FLYER_INBOX_TOKEN secret (16+ characters):",
            },
        ],
        "WFWorkflowInputContentItemClasses": ["WFImageContentItem"],
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowNoInputBehavior": {
            "Name": "WFWorkflowNoInputBehaviorAskForInput",
            "Parameters": {
                "ItemClass": "WFPhotoMediaContentItem",
            },
        },
        "WFWorkflowOutputContentItemClasses": [],
        "WFWorkflowTypes": ["ActionExtension", "NCWidget", "Watch"],
    }


def write_shortcut(
    out_path: Path,
    *,
    default_url: str = DEFAULT_URL_PLACEHOLDER,
    default_token: str = DEFAULT_TOKEN_PLACEHOLDER,
    sign: bool = False,
    sign_mode: str = "anyone",
) -> Path:
    data = build_shortcut_plist(default_url=default_url, default_token=default_token)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if not sign:
        with open(out_path, "wb") as handle:
            plistlib.dump(data, handle, fmt=plistlib.FMT_BINARY)
        return out_path

    shortcuts_bin = shutil.which("shortcuts")
    if not shortcuts_bin:
        raise RuntimeError("macOS 'shortcuts' CLI not found; omit --sign to write an unsigned file")
    with tempfile.TemporaryDirectory() as tmp:
        unsigned = Path(tmp) / "unsigned.shortcut"
        signed = Path(tmp) / "signed.shortcut"
        with open(unsigned, "wb") as handle:
            plistlib.dump(data, handle, fmt=plistlib.FMT_BINARY)
        result = subprocess.run(
            [shortcuts_bin, "sign", "--mode", sign_mode, "--input", str(unsigned), "--output", str(signed)],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise RuntimeError(f"shortcuts sign failed: {result.stderr.strip() or result.stdout.strip()}")
        shutil.copyfile(signed, out_path)
    return out_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the RVA Arts Hub iOS Share Sheet Shortcut.")
    parser.add_argument("--url", default=DEFAULT_URL_PLACEHOLDER, help="Default flyer inbox POST URL")
    parser.add_argument("--token", default=DEFAULT_TOKEN_PLACEHOLDER, help="Default token (leave blank to prompt on import)")
    parser.add_argument("--out", default="data/inbox/Send-to-RVA-Arts-Hub.shortcut", help="Output .shortcut path")
    parser.add_argument("--sign", action="store_true", help="Sign with macOS 'shortcuts sign' for direct iOS import")
    parser.add_argument("--mode", choices=("anyone", "people-who-know-me"), default="anyone", help="Signing mode")
    args = parser.parse_args(argv)
    out = write_shortcut(Path(args.out), default_url=args.url, default_token=args.token, sign=args.sign, sign_mode=args.mode)
    print(f"Wrote {'signed ' if args.sign else ''}shortcut: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
