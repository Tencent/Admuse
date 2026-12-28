"""Build the gallery with the same pack command used by the agent."""
import argparse
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
TOOLKIT = HERE.parent / "skills/interactive-creative-ad/scripts/agent_toolkit.py"
EXAMPLES = {
    "flux": ("Flux Cup", "Pull back to aim at a corner", "Two goals!", 2),
    "gems": ("Gem Tide", "Tap groups of three or more", "Three groups cleared!", 3),
    "zest": ("Sunburst", "Tap each citrus slice", "Your blend is ready!", 3),
}


def build(name: str, output: Path, sunset: bool = False) -> Path:
    title, hint, win, target = EXAMPLES[name]
    level = {
        "design_size": [720, 1280],
        "style": {"lang": "en", "sunset": sunset},
        "level": {"target_score": target, "time_limit_s": 90},
        "screens": [{"id": screen, "kind": screen, "elements": []}
                    for screen in ("play", "win", "lose")],
        "texts": {"product_name": title, "action_hint": hint, "cta": "Play again",
                  "win_title": win, "lose_title": "Time's up"},
    }
    dest = output / ("flux-sunset.html" if sunset else f"{name}.html")
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "level.json").write_text(json.dumps(level), encoding="utf-8")
        code = "\n".join((HERE / f).read_text(encoding="utf-8") for f in ("stage.js", name + ".js"))
        (work / "game.js").write_text(code, encoding="utf-8")
        subprocess.run([
            sys.executable, str(TOOLKIT), "pack", "--work-dir", tmp, "--lang", "en",
            "--level", str(work / "level.json"), "--out", str(dest),
        ], check=True)
    return dest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("workspace/playable"))
    args = parser.parse_args()
    for example in EXAMPLES:
        build(example, args.out)
    build("flux", args.out, sunset=True)
