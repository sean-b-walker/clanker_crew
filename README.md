# Clanker Crew

A from-scratch multi-agent pipeline. A cheap model plans, a stronger model does the work, a cheap model checks it, a debugger explains failures, and a human decides whether to approve or loop.

The loop lives in `crew.py`. **Models never talk to each other.** They write JSON that the runner accepts or rejects. No agent ever sees another agent's raw output as an instruction.

## How the loop works

```mermaid
flowchart TD
    A([Your prompt]) --> B["Planner<br/>(cheap model)"]
    B -->|"JSON task list"| C{Runner validates<br/>schema}
    C -->|rejected| B
    C -->|accepted| D["Worker<br/>(strong model)"]
    D -->|"JSON result"| E["Checker<br/>(cheap model)"]
    E -->|pass| H{{"Human review"}}
    E -->|fail| F["Debugger<br/>explains the failure"]
    F --> G{Caps hit or same<br/>checks failed twice?}
    G -->|no| D
    G -->|yes| X([Stop])
    H -->|approve| Z([Done: output in runs/id/])
    H -->|loop| B
```

| Role     | Model tier   | Job                                |
| -------- | ------------ | ---------------------------------- |
| Planner  | cheap        | Breaks the prompt into tasks       |
| Worker   | strong       | Does the work                      |
| Checker  | cheap        | Verifies the worker's output       |
| Debugger | cheap/strong | Explains why a check failed        |
| Human    | you          | Approves, or sends it around again |

## Safety limits

Every run is bounded:

- **3 cycles** maximum
- **$1** spend cap
- **8 tasks** maximum per plan
- If the **same checks fail twice**, retry and replan are closed off rather than looping forever

A run writes text to `runs/<id>/`. **It does not edit your files.**

## Setup

You need Python 3 and an API key from a workspace on the **OpenCode Go** plan. Both model tiers use Go.

```bash
git clone https://github.com/sean-b-walker/clanker_crew.git
cd clanker_crew
```

### Providing your API key

The key is read from the `OPENCODE_API_KEY` environment variable. Pick whichever approach suits you.

**Option A: Proton Pass (no key stored on disk)**

Keep the key in your Proton Pass vault and let [`pass-cli`](https://proton.me/pass) inject it at runtime. `secrets.env` holds a _reference_ to the secret, not the secret itself:

```env
# secrets.env
OPENCODE_API_KEY=pass://<vault>/<item>/<field>
```

```bash
pass-cli run --env-file secrets.env -- python3 crew.py "INSERT PROMPT HERE"
```

**Option B: plain environment variable**

```bash
export OPENCODE_API_KEY=your-key-here
python3 crew.py "INSERT PROMPT HERE"
```

**Option C: `secrets.env` with the real key**

If you're happy storing the key locally, put it directly in `secrets.env` and load it with your shell or tool of choice. Make sure the file is gitignored and never committed.

### Choosing models

Optional overrides. Each must name a model your plan serves:

```bash
export CHEAP_MODEL=...    # planner / checker
export STRONG_MODEL=...   # worker
```

## Usage

```bash
python3 crew.py "add a health check"
```

Output lands in `runs/<id>/`. Review it, then approve or loop.

## Tests

```bash
python3 -m unittest discover -s tests -t .
```

## Project layout

```
crew.py       # the loop / runner
models.py     # model tiers and API calls
schemas.py    # JSON schemas the runner accepts or rejects
prompts/      # system prompts for each role
tests/        # unit tests
runs/         # per-run output (created at runtime)
```

## Roadmap

- [ ] **Guardrails**: general input/output checks around each agent step
- [ ] **Prompt-injection protection between agents**: treat inter-agent JSON as untrusted data, never as instructions
- [ ] **LangChain integration**
- [ ] **Langfuse integration** for tracing and cost tracking
- [ ] **Cost-based model routing**: pick the cheapest model that can do each task

## Contributing

Issues and PRs welcome. Please run the tests before opening a PR.

## License

TBD
