"""Build src/led_sign/emoji_data.json from Unicode's emoji-test.txt.

    curl -o emoji-test.txt https://unicode.org/Public/emoji/latest/emoji-test.txt
    uv run python tools/build_emoji_data.py emoji-test.txt

Each group lists its emoji as [emoji, name] or [emoji, name, variants], where
variants are the skin-tone forms of that emoji, each again [emoji, name].
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

OUTPUT = Path(__file__).resolve().parent.parent / "src" / "led_sign" / "emoji_data.json"
LINE = re.compile(r"^([0-9A-F ]+);\s*fully-qualified\s*#\s*\S+\s+E\d+\.\d+\s+(.*)$")
TONES = {chr(code) for code in range(0x1F3FB, 0x1F400)}
SELECTOR = "\ufe0f"


def toneless(emoji: str) -> str:
    return "".join(char for char in emoji if char not in TONES and char != SELECTOR)


def build(source: str) -> dict:
    version = ""
    groups: list[dict] = []
    for line in source.splitlines():
        if line.startswith("# Version:"):
            version = line.split(":", 1)[1].strip()
        elif line.startswith("# group:"):
            groups.append({"name": line.split(":", 1)[1].strip(), "emoji": []})
        else:
            match = LINE.match(line)
            if match:
                emoji = "".join(chr(int(code, 16)) for code in match.group(1).split())
                groups[-1]["emoji"].append([emoji, match.group(2).strip()])
    for group in groups:
        bases: dict[str, list] = {}
        kept = []
        for entry in group["emoji"]:
            emoji = entry[0]
            base = bases.get(toneless(emoji))
            if base is not None and any(char in TONES for char in emoji):
                if len(base) == 2:
                    base.append([])
                base[2].append(entry)
            else:
                bases[toneless(emoji)] = entry
                kept.append(entry)
        group["emoji"] = kept
    return {
        "source": "Unicode emoji-test.txt, version " + version,
        "license": "Copyright Unicode, Inc. Unicode License v3: https://www.unicode.org/license.txt",
        "groups": [group for group in groups if group["emoji"]],
    }


if __name__ == "__main__":
    data = build(Path(sys.argv[1]).read_text(encoding="utf-8"))
    OUTPUT.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    total = sum(1 + len(e[2]) if len(e) > 2 else 1 for g in data["groups"] for e in g["emoji"])
    print(f"{OUTPUT}: {total} emoji in {len(data['groups'])} groups")
