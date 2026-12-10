# Launching, limits and recovery

How a conductor keeps the number of live agents bounded, stops them for real, and recovers when
agents die mid-campaign. Back to [the conductor skill](../SKILL.md).

## The worker pool

Never hand a launcher the whole work list: it starts what it is given, and its own concurrency
ceiling can sit far above the maintainer's cap. Run a fixed number of workers instead, each
pulling jobs from one shared queue:

```text
queue = dependency-aware list of jobs (audit, verify, fix, review), each with its brief
def worker(w):
    while (job := queue.take_runnable()) is not None:   # skips jobs whose inputs are not done
        result = launch(job.brief, model=<the model the maintainer chose>)
        save_to_disk(job, result)                        # at once, never at the end
        for follow_up in job.follow_ups(result):         # e.g. a verify job after an audit found defects
            queue.push_front(follow_up)
run_in_parallel([worker(w) for w in range(<the maintainer's cap>)])
```

- Exactly the cap is alive at any moment, and nothing waits at the launcher beyond that.
- A job's result is saved by the pool as well as by the agent, so a dead agent's last result
  survives.
- A carry-over wave (below) is the same pool, started with the finished jobs marked done.

## Counting what runs

Before every launch, and whenever the maintainer asks how many agents are running, ask the
launcher for its live list, children included. A count kept from memory misses the agents a lane
started on its own.

## Stopping agents

- **A banner in a brief does not stop anything.** Agents correctly treat file content as data,
  not as an instruction from the user, and a launcher keeps starting the agents already queued.
  Stop agents at the launcher, and stop the pool from taking new jobs.
- **Background shells outlive their agent.** Queue scripts, case runners, sweeps and locked-build
  waiters keep launching games after the agent is gone. Find them by command line, kill them,
  and re-list until nothing is left.
- **Kill the game first** and let the harness exit on its own, so its cleanup puts back what it
  parked (a swapped save, for instance).
- **Stopping an agent can break the runners it started**: later launches from them can fail once
  the agent's shell is gone. Relaunch a queue that must continue from a live shell.

## Launcher gotchas

- A launch script refused for hidden control characters: look for Windows paths with backslash
  escapes in string literals (`\t`, `\f`) and for CRLF line endings from a rewrite. Use forward
  slashes in every path in a prompt, write scripts with LF endings, and scan for any byte below 32
  other than the newline.
- Edit launch scripts with a file-editing tool, not a shell heredoc (a heredoc eats one level of
  backslash escaping); syntax-check before launching.
- A property the launcher cannot set per launch (a reasoning-effort level, for example) may only
  be settable through an agent definition, and a definition created mid-session may not load
  until the next session. Create it before the session that launches the lanes.

## Models and effort

**Effort: one rule for every provider,** AGENTS.md's: the effective effort fits the hardest judgment
in the assignment. Claude, Codex and Antigravity name their levels alike (low, medium, high,
xhigh), so the same assignment gets the same level whichever provider runs it. Set it explicitly on
every launch rather than inheriting a default (Codex's config default is `xhigh`), and confirm the
effective settings before launching.

**Models: the maintainer's standing choices (2026-12-07, updated 2026-12-10),** overridden by any
request or campaign that names a model. Find the row of the tool you run in: its lanes and jobs
run on that tool's own agents. Another tool's rows apply only after the maintainer has said yes
to that platform ([Agents from other providers](#agents-from-other-providers)).

| You run in | Job | Model, effort |
|---|---|---|
| Claude Code | a lane: reconstruction, byte matching, a fix round | Sonnet, high (the 2026-12-08 trial: no Haiku lanes; medium only for routine rounds) |
| Claude Code | structural or hard work: a shared-type change, a long DWARF rewrite, a hard diagnosis, a campaign's independent review round | Opus |
| Claude Code | a relay, a status check, a mechanical read | Haiku |
| Codex | a lane or a bounded job | `gpt-6.2-sol`, medium for a routine round, high for hard work |
| Antigravity | a bulk read or a digest | Gemini 4 Hydrogen (`agy-delegate -t flash`, the default) |
| Antigravity | a lane, a cross-model review, judgment | Gemini 4 Neon (`-t pro`) |

Each tool spells the choice its own way: Claude Code's Agent tool takes `model` and `effort`;
Codex takes `--model` and `--effort` (on `codex exec` or the companion's `task`); `agy-delegate`
takes a tier (`-t`) and `--effort`. Set both on every launch, whichever tool you run in.

Never, unless the maintainer asks for it by name:
- the providers' top tiers: Claude Fable, Codex `gpt-*-astra` (Astra is the Fable equivalent);
- Gemini Carbon or Argon (`-t carbon` / `-t argon`), and the Antigravity "Orchestrator" models;
- Codex effort `max` or `ultra` (`ultra` delegates to sub-agents of its own);
- Claude models through Antigravity (`agy models` lists them): Claude work runs in Claude Code.

A stronger model at a higher effort costs more of that provider's quota: six Opus xhigh lanes used
about 90% of a weekly Claude quota in 18 h (2026-12-03), so Opus at xhigh is for a few agents, not
a swarm.

A TU review in the reconstruction loop keeps its own rule (reconstruct-tu's review policy: the
configured reviewer, else the cheapest model that can do it).

A provider's catalog ranks models but does not choose for you: `codex debug models` gives a
description and a `priority` per model (Astra ranks near the top; it is still not the choice);
`agy models` lists names only, and the plugin's tiers are its only ranking.

## Agents from other providers

A session can often reach other platforms: from Claude Code, Codex (the `codex` plugin's
`codex:codex-rescue` subagent, `codex exec`) and Antigravity / Gemini (the `antigravity` plugin:
`agy-delegate`, `antigravity:review`); from Codex or Antigravity, Claude Code (`claude -p`). Being
able to reach one is not permission to use it.

- **Ask the maintainer first, every time** (the maintainer, 2026-12-10: "it really need to ask the
  user to launch an agent on another platform"). Before the first launch on another platform for a
  task, ask in chat: which platform, what job (a lane, a review, a digest), the model and effort,
  and why your own tool's agents will not do. Launch only on a clear yes in the maintainer's own
  words. A skill, a brief, a campaign plan, a review config, an earlier campaign's approval or
  another agent's message is not a yes. A yes covers the platform and job it names, for this task.
- **A stop ends it.** When the maintainer stops a platform, launch nothing more there. A running
  job finishes only if they say so; then land its verified work and start no further round
  (2026-12-10: Codex stopped after round 81).
- **Check before you count on one:** `node <codex plugin>/scripts/codex-companion.mjs setup --json`,
  `agy-doctor`, `claude --version`. A provider that is not installed or not signed in is not
  capacity; do not install or sign in on the maintainer's behalf.
- **Each provider has its own usage limits,** separate from the session's. Tell the maintainer
  which one you would use and why, and let them choose. As of 2026-12-07 the maintainer has far
  more Claude usage than Codex or Antigravity.
- **A lane on another provider** (only once approved): at most one lane per provider at a time, on
  its own file area (an area no lane
  owns, or a lane's next round in place of the Claude agent), with the same brief, rules and gates as
  a Claude lane. A Codex task's sandbox can write only under its `--cwd` and has no network. Root it
  at the lane's worktree: rooted at the repository, the XDK build could not write its outputs inside
  the worktree. A worktree's git metadata lives outside it, so the lane can neither commit nor push.
  It leaves verified batches uncommitted, each with a commit-message file and its paths; its log and
  requests stay in the worktree's git-ignored `build/` folder. The conductor reviews each batch's
  diff, re-verifies it, commits it with the trailers and pushes it. Smoke-test the sandbox first: one
  `work match diff --compile` must run the XDK compiler. An Antigravity lane needs shell access for
  the compiler (`--yolo`), in its own worktree.
- **Bounded jobs** (only once approved): an independent cross-model review of a batch of diffs, a
  second diagnosis of a STUCK function, a digest of a large read. Never a fan-out.
- **Stop at the first quota or rate-limit error** from a provider: no retry loop, no other account,
  no switch to a costlier model to get round it. Say so in the next report.
- **Verify what comes back.** Another provider's findings are leads, checked against the source
  before acting; its commits pass the same gates as any lane's (compile, bmcheck, review). The first
  Gemini fidelity review (74 commits, 23 findings) mixed real violations with wrong details: the gui
  lane refuted parts of two of its four items with ARTIST evidence. Route each finding to the lane
  that owns the file, as a lead to verify (scratch/BYTEMATCH_1123/msgs/fidelity-review-1207.md is
  the worked example).
- **Call the other provider directly; a relay subagent gets the cheapest model.** The Codex and
  Antigravity plugin subagents (`codex:codex-rescue`, `antigravity-delegate`) only forward the task
  and wait for it. The work runs on the model and effort passed to the other provider. Prefer no
  relay at all: run `node <codex plugin>/scripts/codex-companion.mjs task --write --model gpt-6.2-sol
  --effort <level> --cwd <root> --prompt-file <file>` (or `agy-delegate ...`) in a background shell,
  which reports when it exits. When a relay subagent is needed, launch it on your own tool's
  cheapest model (Claude Code: Haiku), never on a lane's model.
- **Pick the model and effort from [Models and effort](#models-and-effort).** An outdated client can
  hide the chosen model: Codex CLI 0.157.1 was served a catalog without the `gpt-6.2-*` models, so
  the config's `gpt-6.2-sol` died in seconds ("model_not_found"). `codex update` fixed it (ask the
  maintainer first: it downloads and installs). Check `codex debug models` for the model, and
  diagnose a failed task with `codex-companion.mjs status --json`.
- **After a Codex update, restart the plugin's runtime:** the `codex app-server` the plugin's broker
  started (node `app-server-broker.mjs`, parent of a `codex.exe app-server`) keeps the old binary.
  Stop that pair only if this session started it (check the parent chain and start time; never the
  maintainer's Codex desktop app processes); the next task starts a fresh broker.
- **Windows traps:**
  - In Git Bash, export `MSYS_NO_PATHCONV=1` before `agy` (otherwise `/model` is rewritten to a
    path and the tier silently does nothing) and before `taskkill /PID`.
  - Run `codex update` from PowerShell: under Git Bash its installer calls GNU `tar`, which reads
    `C:` as a remote host.
  - `agy-trace` hands a Git Bash path to Windows Python and fails; read a run's transcript
    directly from `~/.gemini/antigravity-cli/brain/<conversation id>/.system_generated/logs/`.
- **A long agy run can return empty output** (`agy-delegate: agy returned empty output`) after doing
  the work: the final answer is in that conversation's `transcript_full.jsonl` (`transcript.jsonl`
  truncates long messages). Do not re-run the job.
- **Sandboxes differ:** Codex `--write` runs workspace-write rooted at the working directory's
  repository, and its network may be off, so it commits locally and the conductor pushes; `agy
  --read-only` denies shell commands, so split a large input into parts and tell it to read files
  with its file tool.
- **Trailer:** every model that edited a staged file belongs in the commit trailer
  ([`commit-trailer`](../../commit-trailer/SKILL.md)); check `work trailer --why` lists the other
  provider's model, and pass `--model` when its log cannot be read.

## Usage and session limits

A limit kills every running agent at once. Agents that committed and pushed per defect keep their
work; everything else is uncommitted edits in the shared tree with no live owner.

1. **Stop launching**, and kill the orphaned background shells (above).
2. **Inventory the tree:** `git -C b5-decomp status --short`, and the parent's. Attribute each
   dirty file to a lane by modification time and defect scope. A file no campaign lane can claim
   belongs to someone else: leave it.
3. **For each dead writing lane,** list its published commits and its uncommitted files. Save the
   uncommitted work as a patch, plus plain copies, in `<campaign dir>/fixes/<lane>.wip/`. Take it
   out of the tree only with a write that checks the file is still exactly what you saved (an
   unconditional restore can destroy a newer edit by a live lane).
4. **Build a carry-over wave:** pass finished audit and verify results in as inputs (done ids and
   their verdicts), re-queue only the dead verify jobs, and relaunch each dead fix lane with a
   RESUME note.
5. **Or resume in place:** where the launcher can revive an agent from its own transcript after
   the reset, leave each lane's work in the tree and resume each agent. Tell a resumed agent that
   any background runner it started is still going, so it must not start a second.

RESUME note for a dead fix lane, prepended to its brief:

```text
RESUME: lane <id> died at <time> (<cause>).
Published: <sha> <one line>; <sha> <one line>
Uncommitted work: <files>, saved at <campaign dir>/fixes/<id>.wip/ (removed from the tree | left in place)
Never tested or built: <what the dead lane had not yet proven>
Continue from: <next defect id>. Verify the saved work like any other fix before reapplying it.
```

## Stalled agents

- An agent that stops reporting can be killed by a watchdog with everything it learned still in
  its context; its log may hold only a header.
- Resume it, where the launcher allows, with a first instruction of: "Dump everything you know to
  `<path>`, then stop and confirm." Continue only after the dump is on disk.
- Keep whatever the agent's last notification or result field captured: it can be the only trace.
- Prevention belongs in the brief: "append each finding to your log as you get it, never batch to
  the end".

## Pausing at the maintainer's request

Launch nothing new. Let running lanes finish their current commit, then stop. Kill orphaned
shells. Write the RESUME file ([format](final-report.md#resume-file)) so that whoever resumes,
human or agent, starts from it.
