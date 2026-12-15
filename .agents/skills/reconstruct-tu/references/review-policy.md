# Review policy: the reverser chooses

Not every TU needs a separate full review; an always-on strong-model review per TU is the
main quota sink. `progress/review.config.json` is a menu and a policy, not an auto-router:
you, the reverser agent, read it and decide per TU whether to review and with what, then
invoke that choice yourself. The reviewer's own procedure is the `review-tu` skill.

## After a clean `work submit`

1. **Classify** the TU as `trivial`, `standard` or `complex` using `review.classify_hints`
   (roughly: one self-contained idiom with no type recovery / a few functions with modest
   control flow / real type or struct-offset recovery, ambiguous control flow, or shared
   header edits that can ripple).
2. **Skip or review.**
   - Skip when `review.enabled` is false (or `review.mode` is `never`), or the class is
     `trivial` per `review.selection_guidance`: the compile gate plus your own self-check is
     the gate. Record it yourself:
     `work review <tu> --verdict pass --notes "trivial; gate-only"`.
   - `review.mode` `always` reviews every TU; `tiered` is this policy.
   - Parity GREEN lets a trivial or standard TU skip the LLM review; YELLOW prefers a review;
     RED means review and look hard at the flagged signal.
   - Otherwise review.
3. **Choose the reviewer** using [Models and effort](../../campaign-conductor/references/launch-and-recovery.md#models-and-effort)
   and `review.selection_guidance`. Use only authorized providers with `have: true`. The shipped
   model IDs and thinking ladders are examples. Check the selected launcher's current options
   and honor any explicit local restrictions. For a batch, choose one pair for the hardest
   judgment across all packets. Escalate when unsure about FP precision, signedness, offsets
   or inferred data tables. Check the effective model and effort before launch.
4. **Invoke exactly one fresh-eyes reviewer**, giving it only the packet path(s)
   (`progress/reviews/<tu>.md`, as `work submit` printed). Never share your reconstruction
   reasoning, and never review your own work inline.
   - **In-session subagent.** If you can spawn subagents in your session and the model it
     would run fits the tier (not an unnecessary drain compared with a smaller model reachable
     by CLI), prefer it.
     - Claude Code: `/review-tu <packet path> [<packet path> ...]` runs the reviewer as a
       fresh forked subagent.
     - Codex, Antigravity, other tools: spawn one fresh subagent, give it only the packet
       path(s), and tell it to follow `.agents/skills/review-tu/SKILL.md`.
   - **CLI flow.** If you have no in-session subagent tool, if the in-session model would be
     excessively large or expensive for the tier, or if the model you need is only reachable
     through a host CLI (`claude`, `codex`, `agy`, ...): run the chosen provider's `command`
     template through your shell, substituting `{model}`, `{thinking_flag}` and
     `{packet_path}`. A provider other than the tool you run in is another platform: ask the
     user in chat and wait for a clear yes before the first such review in a task (AGENTS.md).
     Its entry in `providers` is not that yes.
     - `{thinking_flag}` uses the provider's template with `{thinking}` replaced by the chosen
       supported level. If effort is fixed or encoded in the model ID, omit the flag and
       verify the effective setting.
     - `{packet_path}`: the path of the packet file. Never inline the packet contents as a
       shell argument: escaping breaks, and it is a command-injection risk.
   - **Quota.** Never more than one subagent at a time, and never one per function: reviews
     are per TU. For a batch, exactly ONE subagent reviews every packet in a single session,
     or run the CLI reviews sequentially in a single command.
5. **Capture the verdict.** The reviewer must output a line `VERDICT: pass` or
   `VERDICT: fail` (one per TU in a batch). Treat a missing verdict line as `fail` (needs
   human review). Record each:
   `work review <tu> --verdict pass|fail [--notes "..."]`. A pass marks the TU `done` (its
   functions `reviewed`); a fail returns it to `in_progress` with the reviewer's notes. Fix,
   re-submit, review again.
6. **No config?** Review every non-trivial TU on your own platform. Apply the same model
   and effort criteria in step 3 using the launcher's current catalog.

`--notes` replaces the TU's note in the ledger. If the TU carries a `corrected path <path>`
note (a misattributed TU, see quality-rules.md), repeat it in the verdict notes.
