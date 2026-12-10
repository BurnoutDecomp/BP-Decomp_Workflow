---
name: stop
description: >-
  User-invoked only: the maintainer's `/stop` command for ending a work session. `/stop hard`: stop
  now; stop every agent, other-platform job and background shell this session started, write a short RESUME
  note of where things are, and reply in a few lines; no landing, no checks, no waiting. `/stop` (no
  argument): launch nothing new and stop nothing; let the running agents and jobs finish, land,
  record and push their work so everything ends committed and stable, then write the RESUME note.
  Not for stopping one agent mid-task (campaign-conductor).
disable-model-invocation: true
---

# Stop the session

The maintainer ends a session with `/stop` or `/stop hard`. Both end with a RESUME note that lets
the next session, human or agent, pick up without this conversation. They differ in what happens
before the note.

| Command | Running agents and jobs | Landing | Speed |
|---|---|---|---|
| `/stop hard` | stop them now | none: uncommitted work stays where it is, listed in the note | minutes, nothing more |
| `/stop` | let them finish; launch nothing new | land, record, push everything they produce | as long as they take |

Both: kill only processes this session started, never another session's or the maintainer's.

## `/stop hard`: stop now, note where things are

Do these, in this order, and nothing else:

1. **Stop what this session started.** Your own tool's subagents at the launcher (Claude Code:
   TaskStop on each running agent; Codex and Antigravity: their own stop or cancel command for the
   sub-agents and tasks they started), jobs on other platforms (a Codex task:
   `codex-companion.mjs cancel <job>`, run from the job's cwd; an Antigravity job:
   `antigravity:cancel`), and background shells this session launched (records, bmchecks, XEX
   builds, waiters): stop them by task id or by command line.
   Re-list until nothing of yours runs. A banner in a brief stops nothing
   ([campaign-conductor](../campaign-conductor/references/launch-and-recovery.md#stopping-agents)).
2. **Do not** commit, rebase, push, record, re-check, or wait for anything to finish. Uncommitted
   work in a lane tree stays there: the tree is durable and the note lists it.
3. **Collect the state in one pass**, one line each: every worktree's `git status -sb` first line and
   its dirty-file count; what was running when you stopped it; unapplied requests
   (`python scratch/BYTEMATCH_1123/pending_requests.py` in a byte-match campaign); anything held.
4. **Write the RESUME note** in the campaign folder's `RESUME.md` (or `scratch/RESUME-<date>.md` when
   there is no campaign): the time, "stopped hard", what was stopped, each tree's uncommitted work,
   the last pushed record, pending requests and held items, and the first three steps to resume.
   Format: [final-report](../campaign-conductor/references/final-report.md).
5. **One memory line** pointing at the note (the date and "stopped hard").
6. **Reply in five lines at most**: stopped, where the note is, what is uncommitted.

## `/stop`: let everything finish, end committed and stable

1. **Launch nothing new**: no agents, no jobs on any platform, no new lanes or relaunches, from now on.
   Stop nothing that runs.
2. **As each agent or job finishes, land its work** as the session normally does: review it, push
   what is verified, apply its name requests before the record that needs them, and record.
3. **When the last one is done**: a final record and its XEX link (byte-match: `work match record
   --pull --push`), then check the CI runs it triggers (`gh run list --limit 5`) and fix a failure
   you caused. Every tree ends pushed or with its leftover listed; claims released.
4. **Write the RESUME note** (as in step 4 above, "stopped soft") and one memory line.
5. **Report**: what landed since `/stop`, the final record, and where the note is.

## Resuming

Read the RESUME note first, then the campaign's routing and handoff files it names. Nothing the
note calls uncommitted is lost: it is in the named tree. A hard stop's uncommitted work is unverified
until its lane (or the next one) checks it like any other change.
