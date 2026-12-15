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
        result = launch(job.brief, model=job.model, effort=job.effort)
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

**Choose the model and reasoning effort together.** Honor the maintainer's explicit settings,
budget and concurrency cap. Use your own platform unless the maintainer authorizes another
for this task ([Agents from other providers](#agents-from-other-providers)). A model appearing
in a catalog or an example grants no permission to delegate.

1. **Check the launcher's current catalog** for available models and the efforts each supports.
   Recheck after a release or a change of launcher. A family name, catalog rank or effort label
   alone tells you little about cost or quality across versions.
2. **Identify the hardest judgment.** A bounded, single-file change with a deterministic check
   can use a lighter setting. Shared layouts, ambiguous assembly and independent fidelity
   reviews need enough reasoning to catch errors even when the bytes match. For a batch,
   choose a pair that can handle the hardest item.
3. **Choose the lowest expected cost per verified result** among capable pairs. Compare a
   stronger model at light or medium effort with a smaller one at higher effort. Account for
   retries, review corrections, time and available quota. Prefer recent results on similar
   repo tasks. Current benchmarks can guide a first choice when local evidence is sparse.
   Benchmark cost per task, token prices and subscription usage measure different things.
4. **Verify the effective pair in the parent** before each distinct launch configuration,
   including CLI launches. Set both explicitly where supported and check any inherited defaults.
   If a requested setting is unavailable, report the mismatch before substituting anything.
5. **Reassess after verification.** When uncertain, try a bounded representative assignment
   before scaling up. Escalate effort or change models if the work exposes a harder judgment
   or repeated review failures. Keep the same acceptance checks.

Codex effort `max` or `ultra` requires an explicit request by name. Any mode that starts its own
agents must also respect delegation permissions and the cap. Keep each provider's work on its
own platform. TU reviews also follow the [review policy](../../reconstruct-tu/references/review-policy.md).
For native X360 work, see [byte-matching examples and trial criteria](../../byte-match/SKILL.md#choosing-models-for-a-byte-matching-campaign).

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
- **Each provider has its own usage limits.** Check current capacity where available and tell
  the maintainer which platform you would use and why.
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
- **Prefer a direct call to the authorized provider.** The Codex and
  Antigravity plugin subagents (`codex:codex-rescue`, `antigravity-delegate`) only forward the task
  and wait for it. For example, run `node <codex plugin>/scripts/codex-companion.mjs task --write
  --model <model-id> --effort <level> --cwd <root> --prompt-file <file>` in a background shell
  for an approved writing task. If a relay is needed, select its settings separately from the
  worker's using [Models and effort](#models-and-effort).
- **Check the actual client.** An outdated client can hide a model. For `model_not_found`,
  check `codex debug models` and diagnose the task with `codex-companion.mjs status --json`.
  Ask the maintainer before installing an update.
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
