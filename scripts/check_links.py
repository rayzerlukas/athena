"""Check relative links and anchors in the repository's Markdown files.

Every `[text](target)` whose target is not a URL must point to an existing file or
directory; a `#anchor` must match a heading of the target Markdown file (GitHub's slug
rules). Links inside code blocks and inline code are ignored.

Run: uv run python scripts/check_links.py   (exit code 1 on broken links)
"""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)|!\[[^\]]*\]\(([^)\s]+)\)")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")
INLINE_CODE = re.compile(r"`[^`]*`")
EXTERNAL = re.compile(r"^[a-z][a-z0-9+.-]*:", re.IGNORECASE)  # http:, mailto:, ...


def slug(heading: str) -> str:
    """GitHub's anchor for a heading: lower case, punctuation dropped, spaces to dashes."""
    text = re.sub(r"`|\*\*|__|\[([^\]]*)\]\([^)]*\)", r"\1", heading).strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def strip_code(text: str, inline: bool = True) -> list[str]:
    """Lines of `text` with fenced blocks blanked and (if `inline`) inline code removed."""
    lines, fenced = [], False
    for line in text.splitlines():
        if FENCE.match(line):
            fenced = not fenced
            lines.append("")
            continue
        if fenced:
            lines.append("")
        else:
            lines.append(INLINE_CODE.sub("", line) if inline else line)
    return lines


def anchors(path: Path) -> set[str]:
    found: set[str] = set()
    counts: dict[str, int] = {}
    for line in strip_code(path.read_text(encoding="utf-8"), inline=False):
        if m := HEADING.match(line):
            base = slug(m.group(2))
            n = counts.get(base, 0)
            counts[base] = n + 1
            found.add(base if n == 0 else f"{base}-{n}")
    # explicit anchors: <a id="..."> / <a name="...">
    found |= set(re.findall(r"<a\s+(?:id|name)=\"([^\"]+)\"", path.read_text(encoding="utf-8")))
    return found


def check_file(path: Path, root: Path) -> list[str]:
    problems = []
    for lineno, line in enumerate(strip_code(path.read_text(encoding="utf-8")), 1):
        for m in LINK.finditer(line):
            target = m.group(1) or m.group(2)
            if EXTERNAL.match(target) or target.startswith("<"):
                continue
            file_part, _, anchor = target.partition("#")
            dest = (path.parent / file_part).resolve() if file_part else path
            where = f"{path.relative_to(root)}:{lineno}"
            if not dest.exists():
                problems.append(f"{where}: {target} does not exist")
            elif anchor and dest.suffix == ".md" and anchor not in anchors(dest):
                problems.append(f"{where}: no heading for #{anchor} in {dest.relative_to(root)}")
    return problems


def markdown_files(root: Path) -> list[Path]:
    """Tracked and untracked (not ignored) Markdown files."""
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "*.md"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return sorted(root / p for p in out.splitlines() if (root / p).is_file())


def main() -> int:
    files = markdown_files(ROOT)
    problems = [p for f in files for p in check_file(f, ROOT)]
    for p in problems:
        print(p)
    if not problems:
        print(f"links ok ({len(files)} files)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
