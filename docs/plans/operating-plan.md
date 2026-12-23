# WorkForce: operating plan

Agreed 7 December 2026. Goal: a well-oiled machine that needs the owner only for big decisions and ideas, and can be pointed at any project. Rule throughout: code decides wherever it can; agents only where judgement is needed.

## What to build, in order

| | What | Why |
|---|---|---|
| A | **Routing by code.** The Lead names the files each task touches; code picks the worker whose limits cover them, splits the task, or sends the plan back. | Wrong-person tasks become impossible. |
| B | **A failure ladder.** Retry with the error, the Lead re-plans, a bigger model, the Captain, then the owner. | The owner sees only what survives four rungs. |
| G | **A scorecard.** First-time pass rate, cost per merged change, messages that needed the owner per week. | Decisions on numbers, not feel. |
| H | **Learning the owner's decisions.** Every answer he gives is kept as a precedent; agents check precedents before asking. | Fewer questions over time, without guessing. |
| C | **A project map.** Layout, how to run things, "when you change X, also change Y". Each task gets the relevant slice. | Tasks stop starting cold. |
| F | **Onboarding by code.** Point at a repository: detect language and commands, propose the seed block, scopes and roles, fetch and install. One screen to approve. | Any project. |
| D | **One shared branch per request**, full checks on the combined result, one pull request. | Big tasks. |
| E | **A definition of done per request**, written by the Captain, checked by QA. | Review against the request, not taste. |

## Decisions

**Autonomy**
1. Docs and tests that pass all checks merge themselves. Anything touching source code waits for the owner.
2. A daily spend cap; at the cap everything pauses and asks. The owner sets the number.
3. QA rejects twice: the Lead decides once, then the Captain; the owner only if they split.

**Reaching the owner**
4. A big decision is: a change to what the product does, a dependency with a warning, a cost over a set amount, or a protected file. Everything else is decided below him.
5. Issues are sent as they come up. No batching.
6. **No defaults that apply by themselves.** A question waits for his answer, however long. (A recommendation may accompany it; nothing proceeds on silence.)

**Quality**
7. On failure, one step up to a bigger model, once, before a person is asked.
8. Cheap models for routine work; large ones for planning and hard retries. Code picks by task size and past failure rate.
9. No second reviewer for now; revisit when the scorecard says so.

**Structure**
10. One shared branch and one pull request per request.
11. A Lead may split, merge or re-assign tasks mid-flight, within the request's acceptance points.
12. Hand-offs are routed by code. An agent handing work to a teammate is allowed only as the fallback when code cannot route it.

**Any project**
13. Undecided: what a project must have before WorkForce takes it (proposal: a test command that passes on main).
14. Onboarding proposes scopes and roles; the owner approves.
15. Teams per project, copied from a template.

**Feel**
16. One line when a request finishes; nothing in between.
17. The Captain pushes back once on a vague or conflicting request, with a sharper version.
18. Large requests: a three-line plan with a cost estimate, and **it always waits for the go-ahead**.

**Proof**
19. The three numbers: first-time pass rate, cost per merged change, messages that needed the owner per week. Fewer questions must come from the workforce learning how he decides (item H), never from not asking when unsure.
20. A weekly one-page review of those numbers, with the Coach proposing one change.

**Cost** (added 16 December)
21. Nothing spends tokens by itself. The daily brief, the daily binder sweep and training from agents' own mistakes are off unless the owner turns them on; each has a run-once command.

## Progress

- **A, routing by code:** built.
- **B, the failure ladder:** built. Handed on by code, retried with the reason, retried on a larger model, then asked up the chain (Lead, then Captain, then the owner) with one more try after the answer.
- **G, the scorecard:** built. `/scorecard` in Discord and Scorecard in the office menu, worked out by code from existing records.
- **H, C, F, E:** not started. **D:** an integration step exists; not confirmed complete.
