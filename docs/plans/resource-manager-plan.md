# WorkForce: resource manager, factory and token savings

Agreed 6 December 2026.

## Rules for the whole project
- **Code first, agents second.** Anything deterministic is code. A model is called only where judgement is needed.
- **Specs are loaded, never assumed.** Moving to a bigger server must need no code change.
- **Agents are told the limits** of the machine they run on.

## Machine profile
- Detected at start: cores, memory, GPU, disk.
- Overrides in `workforce.env` as `WORKFORCE_MACHINE_...` lines.
- WorkForce uses half the machine by default; the owner can raise it up to 100%, as a share or as exact cores and memory, in the file or by telling the Captain in chat (code applies it).
- No GPU or too little power: agents are told they cannot train here, and that a small smoke run is still allowed.

## Queue (all code)
- Sizes: quick (under 2 minutes), medium (up to 15 minutes), long (a few hours, one at a time).
- Quick jobs have their own lane, so tests never wait behind an experiment.
- One sandbox, with limits per job for time, memory and cores. The scheduler does not know how jobs are started, so a container per job can replace this on a bigger server.
- Priority: Lead within a team, Captain across teams, the owner overrides. Urgent work jumps the queue and never interrupts a running job.

## Estimates
- The technical agent requesting a run states the estimate. A first run is a best guess.
- Real run time and memory of every run are saved; later estimates for the same kind of run come from that history.
- A run is stopped at twice its estimate and reported. Its partial output is kept so a resubmitted run can continue, then deleted once used or the task is closed.

## When a job does not fit this machine
1. Code refuses it with the reason; the agent is told to try a smaller test.
2. If the smaller test cannot give a meaningful (statistically significant) result, the agent reports to the Lead.
3. The Lead passes it to the Captain, who decides whether to drop it.
4. The owner hears only if the Captain cannot decide.
5. Dropped jobs go on a "needs a bigger machine" list for rerunning after an upgrade.

## Compute budget
- Each team has a weekly allowance of compute time, split by the Captain from what the machine has.
- Code checks every request against it. Only a request over the allowance goes to the Lead, who may ask the Captain for more.

## People
- **Foreman:** a character driven by the scheduler; no model. Conflicts code cannot settle go to the Captain.
- **Tester:** writes and runs tests beside the engineer; takes one of the five seats in a technical team. QA only reviews and never writes.

## Money
- A code report to the Captain: spend by team and by task, forecast against the cap.
- No advisor agent yet; add one only if the Captain's decisions prove poor.

## Factory (office)
- One, at the far end of the atrium.
- Belt = the queue; machines = running jobs; crates coloured by team with progress bar and time left; reject bin for failures.
- Overload is visible: machines glow amber near the limit, and vent steam with a red light when saturated or jobs wait too long. A wall gauge shows cores and memory in use.

## Token savings agreed
1. Code runs the project's checks before QA; failures go straight back to the worker.
2. Lead's final approval is automatic when QA approved, all checks passed and no protected file was touched. The Lead is called otherwise.
3. A request that can only go to one team skips the Captain's planning run.
4. Training: one agent per role trains and its lesson is copied to the others with that role.
5. A package request with no warnings at all is approved by code; the Lead is called for anything doubtful.

## Later
- Other machines (a cluster, a cloud) as extra machines with their own profiles.
- A container per job.
