"""Replace the image-lifecycle block in README.md files with snippet.md."""

import re
import sys
from pathlib import Path

SNIPPET = Path(__file__).with_name("snippet.md")
# From the BEGIN line (any trailing text) through the END marker.
BLOCK = re.compile(
    r"^<!-- BEGIN image-lifecycle.*?^<!-- END image-lifecycle -->\n?", re.M | re.S
)


def sync(root: Path, snippet: str) -> list[Path]:
    changed = []
    for readme in sorted(root.rglob("README.md")):
        if ".git" in readme.relative_to(root).parts:
            continue
        text = readme.read_text()
        # Lambda avoids backslash processing in the replacement.
        new = BLOCK.sub(lambda _: snippet, text)
        if new != text:
            readme.write_text(new)
            changed.append(readme)
    return changed


if __name__ == "__main__":
    snippet = SNIPPET.read_text()
    if not snippet.endswith("\n"):
        snippet += "\n"
    for path in sync(Path(sys.argv[1] if len(sys.argv) > 1 else "."), snippet):
        print(path)
