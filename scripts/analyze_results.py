"""Read-only printout of the paired artifacts; opens no database and no secret."""

import json

with open("artifacts/sc-gate-results.json", encoding="utf-8") as fh:
    d = json.load(fh)

print("judge", d["judge_model"])
print("sc", d["second_chance_model"], "passes", d["judge_passes"])
print("paired", d["paired_stats"])
print("\nGRID")
for k, v in d["grid"].items():
    print(k, v)

print("\nPER WINDOW (sorted by raw gain)")
rows = sorted(d["per_window"].items(), key=lambda kv: kv[1]["raw_gain"])
for k, v in rows:
    print(
        f"{k:22s} base={v['baseline_score']:.4f} sc={v['sc_score']:.4f} "
        f"gain={v['raw_gain']:+.4f} dec={v['baseline_decision']}->{v['sc_decision']} "
        f"acc={v['delta_accepted_segments']:+d} fire={v['fired_at_0_05']} "
        f"targets={v['sc_targets']} cost={v['incremental_cost_usd']:.6f} "
        f"lat={v['incremental_latency_ms']}ms"
    )

print("\nby work")
for w in ("wpilot", "wwitness"):
    sub = [v for k, v in d["per_window"].items() if k.startswith(w)]
    g = [v["raw_gain"] for v in sub]
    print(w, "n", len(sub), "mean", sum(g) / len(g), "wins", sum(1 for x in g if x > 0),
          "losses", sum(1 for x in g if x < 0), "max", max(g), "min", min(g))
