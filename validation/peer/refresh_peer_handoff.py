"""Refresh only the user's explicitly requested PEER Progress section."""
import argparse
from pathlib import Path
import sys

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
sys.path.insert(0, str(PEER))
from peer_campaign_status_v2 import load

def update_handoff(state=None, extra=""):
    state = state or load()
    path = PEER.parents[1] / ".agent" / "HANDOFF.md"
    prefix = path.read_text(encoding="utf-8").split("## Progress", 1)[0]
    counts = {name: sum(row["status"] == name for row in state["specimens"].values())
              for name in ("kept", "discarded", "pending", "needs_native_route")}
    number = state.get("next_id")
    row = state["specimens"].get(str(number))
    next_text = f"ID {number}: {row['name']}" if row else "none"
    lines = ["## Progress", "- PEER active; solid/Hex8/Tet10 remains paused. Git is read-only.",
             "- Use .agent/runtime312/python.exe -B. No software, source-data or existing Gill-model edits.",
             "- Scrape/audit complete: all 416 folders have metadata.txt and force_displacement.txt.",
             "  409 usable numeric sources; five still short after one identical refetch",
             "  (165,169,170,171,410); two Resources links unavailable (235,236). No data invented.",
             "- Read [SOFTWARE_FEATURES.md](../validation/peer/SOFTWARE_FEATURES.md) and",
             "  [guide supplement](../validation/peer/MODEL_BUILD_GUIDE_FEATURE_SUPPLEMENT.md).",
             "  MODEL_BUILD_GUIDE.md links both. All agents read them before builds/tuning.",
             "- Give all 7 concrete and 8 steel catalog laws a short initial trial before refinement.",
             "  New trial cap is 90 seconds; absolute limits remain 25 trials or 30 minutes/specimen",
             "  and never more than 10 minutes per analysis. Log unsupported prerequisites per law.",
             "- Keep by complete chronological force-curve error <=20%; report closed-loop energy error.",
             "  Save only model, curve and compact metrics; trials_log.csv retains every trial.",
             "- PEER_SUMMARY.txt refreshed after every specimen. Authoritative resume is",
             "  peer_campaign_status_v2.load(): campaign_status.json PLUS campaign_events/event_*.json.",
             f"  Counts: {counts}; completed tuning/terminal decisions: {state['completed_tuning']}.",
             f"- Exact next unfinished specimen: {next_text}.",
             "- Order: Gill1-4, about10 rectangular, remaining rectangular, then spiral/nonrectangular.",
             "  Native custom fibers, circular/spiral Mander and buckling/fatigue/slip/shear exist.",
             "  Preliminary model/build_status.txt files are not final software-wide discard decisions.",
             "- Only additions under validation/peer and explicitly requested summary/guide/Progress",
             "  tracking refreshes are authorized; preserve all earlier files and trial versions."]
    if extra:
        lines.append("- " + extra.replace("\n", " "))
    path.write_text(prefix + "\n".join(lines) + "\n", encoding="utf-8")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--extra", default="")
    args = parser.parse_args()
    update_handoff(extra=args.extra)
    print("Updated PEER Progress from append-only campaign events")
