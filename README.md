Clanker Crew is a from-scratch multi-agent pipeline. A cheap model plans, a stronger model does the work, a cheap model checks it, a debugger explains failures, and a human decides whether to approve or loop.

The loop lives in `crew.py`. Models never talk to each other. They write JSON the runner accepts or rejects.

```
python3 -m unittest discover -s tests -t .
python3 crew.py "add a health check"
```

Set `OPENCODE_API_KEY` to a key from a workspace on the OpenCode Go plan. Both tiers use Go. Optional: `CHEAP_MODEL`, `STRONG_MODEL`, which must name a model your plan serves.

A run stores text under `runs/<id>/`. It does not edit your files. Caps are 3 cycles, $1, and 8 tasks. The same failed checks twice close retry and replan.
