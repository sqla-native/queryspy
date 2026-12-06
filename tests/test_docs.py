"""Version numbers quoted in the docs follow the release."""

from __future__ import annotations

import re
from pathlib import Path

import queryspy

CI_DOC = Path(__file__).resolve().parent.parent / "docs" / "ci.md"


def test_ci_doc_quotes_the_current_release() -> None:
    text = CI_DOC.read_text(encoding="utf-8")
    pinned = re.findall(r"`@v(\d+\.\d+\.\d+)`", text)
    reported = re.findall(r'"version": "(\d+\.\d+\.\d+)"', text)
    assert pinned == [queryspy.__version__], "docs/ci.md: the exact-release pin example"
    assert reported == [queryspy.__version__], "docs/ci.md: the JSON report example"
