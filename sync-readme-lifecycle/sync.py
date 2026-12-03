"""Replace the image-lifecycle block in README.md files with snippet.md."""

import re
import sys
from pathlib import Path

SNIPPET = Path(__file__).with_name("snippet.md")
BEGIN = "<!-- BEGIN image-lifecycle"
END = "<!-- END image-lifecycle -->"
BLOCK = re.compile(
    r"^<!-- BEGIN image-lifecycle.*?^<!-- END image-lifecycle -->\n?", re.M | re.S
)


def _validate_markers(text: str, source: Path, *, require_one: bool = False) -> None:
    markers = []
    for line_number, line in enumerate(text.splitlines(), 1):
        candidate = line.lstrip()
        if candidate.startswith(BEGIN):
            if candidate != line or not line.endswith("-->"):
                raise ValueError(f"{source}:{line_number}: malformed BEGIN marker")
            markers.append("begin")
        elif candidate.startswith("<!-- END image-lifecycle"):
            if candidate != line or line != END:
                raise ValueError(f"{source}:{line_number}: malformed END marker")
            markers.append("end")

    if require_one and markers != ["begin", "end"]:
        raise ValueError(f"{source} must contain exactly one complete lifecycle block")
    if len(markers) % 2 or any(
        markers[i : i + 2] != ["begin", "end"] for i in range(0, len(markers), 2)
    ):
        raise ValueError(f"{source} has unbalanced lifecycle markers")


def sync(root: Path, snippet: str) -> list[Path]:
    _validate_markers(snippet, SNIPPET, require_one=True)
    updates = []
    for readme in sorted(root.rglob("README.md")):
        if ".git" in readme.relative_to(root).parts:
            continue
        text = readme.read_text()
        _validate_markers(text, readme)
        # Lambda avoids backslash processing in the replacement.
        new = BLOCK.sub(lambda _: snippet, text)
        if new != text:
            updates.append((readme, new))

    for readme, new in updates:
        readme.write_text(new)
    return [readme for readme, _ in updates]


if __name__ == "__main__":
    snippet = SNIPPET.read_text()
    if not snippet.endswith("\n"):
        snippet += "\n"
    for path in sync(Path(sys.argv[1] if len(sys.argv) > 1 else "."), snippet):
        sys.stdout.write(f"{path}\n")
