"""Set values in .env without editing it by hand.

    python -m tools.set_env LLM_PROVIDER=ollama OLLAMA_MODEL=qwen2.5:3b

Existing keys are updated in place, new keys are appended. Values of keys that
look secret (KEY, SECRET, TOKEN) are never printed.
"""
import re
import sys
from pathlib import Path

ENV = Path(".env")


def set_values(pairs, path: Path = ENV) -> None:
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    for pair in pairs:
        if "=" not in pair:
            raise SystemExit(f"Expected KEY=VALUE, got: {pair}")
        key, value = pair.split("=", 1)
        key = key.strip()
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
            raise SystemExit(f"Invalid key: {key}")
        pattern = re.compile(rf"^\s*#?\s*{key}=")
        for i, line in enumerate(lines):
            if pattern.match(line):
                lines[i] = f"{key}={value}"
                break
        else:
            lines.append(f"{key}={value}")
        secret = any(word in key for word in ("KEY", "SECRET", "TOKEN"))
        print(f"set {key}={'<hidden>' if secret else value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    set_values(sys.argv[1:])
