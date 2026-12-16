# WorkForce: self-work, views, companies, rules graph, clients, inbox

Agreed 16 December 2026. A prototype for one owner. Project rule still applies: code decides wherever it can.

## 1. WorkForce working on itself
- **Architect:** a separate agent on the largest model. Reads the whole repo and the plan docs, writes nothing, thinks a change through with the owner in chat, hands a plan to the Captain.
- Plan docs live in the repo (`docs/plans/`) so the Architect can read them.
- The largest model for the Architect only, with a cap per conversation.
- Self-changes are built in a second copy; the owner promotes it once checks pass.
- Guard, permissions, budget and secrets code are merged only by the owner.

## 2. Side menu and Agents view
- One side menu replaces the bottom bar: **Views** (Office, Agents, Notifications, later Graph and Manual), **Actions**.
- Agents view: one flip tile per agent. Front: name, role, team. Back: current task, status, model, scope and tools, spend this week, last fitness result, last active.
- Workers are numbered by role ("Tester 2"). Only the Captain, the Leads and the Architect have names.
- Sort and filter by team, project, name, status, model.

## 3. Companies and people
- Each person is their own company unit: own Captain, budget, model key, repos, memory. Nothing shared by default.
- Each person brings their own model key.
- Between people, agents only ask and answer. Contact is Captain to Captain first.
- Shareable by default: nothing until the owner ticks it. Code never.
- Cost: the asker pays for the ask, the answerer for the answer, with a daily cap on answering.
- A request for work (not information) becomes a request to the owner's Captain and waits for the owner.
- **Privacy:** others see agents moving and online, nothing else. Messages, tasks, logs and tiles are private to the owner.
- **Setup lobby** before entering: agents, what they may share, rules of engagement, cap on answering, then a fitness test.

## 4. Campus
- A building per company. A floor per person, stairs between floors. Agents visibly cross the road to the host company.
- **Hub rule, hard-coded:** client companies talk only to the host company, never to each other. The graph cannot draw such an edge.
- Expected size: 3 people at first, possibly 50.

## 5. Rules-of-engagement graph
- Node = agent. Edge A to B = "A may contact B" under a rule.
- A rule holds: allowed topics, what A must check first (notes, project map, precedents), limits per day, hours, urgent override. Code checks it before any message.
- Today's chain of command appears as locked edges; only the owner can unlock one. New edges are added on top.
- Rules are set per team or role, with per-agent overrides.
- **Rank:** per person, then per project as fallback. Higher rank wins; the stricter rule wins a draw.
- Each person decides who may contact their agents and what their agents share.
- When a senior joins, juniors get a broadcast to **acknowledge** the terms. Until acknowledged, the junior's agents cannot contact the senior's agents.
- View: pan, zoom, click an edge to edit; a flow chart of how a request travels; filters by company, team, project.

## 6. Clients
- A client building holds only a representative agent, which belongs to the host company and is configured per client. The client pays for it.
- Channel: email first. Web chat or a messaging app later.
- The representative has no access to anything; everything a client sends is untrusted.
- It answers from approved docs or files a ticket to a support Lead. A human approves every reply for now; a list of replies it may send unasked comes later.
- **Client work:** only work relevant to that client; always a report first; the host's person approves, then the client; the code change still waits for the host's sign-off.

## 7. Notifications inbox
- One inbox per person for everything that needs a human.
- Each item: who, what, why, cost or risk, link to the report. Approve, decline, or answer.
- Nothing expires; nothing applies by itself.
- Settle it in chat or in the inbox; one resolves the other.
- Bulk approve only for docs and tests; never code or anything involving a client.
- Chat pings only for urgent items and anything blocking work, within the owner's hours.
- Filters by company, project, kind. Resolved items form the record.
- Later: handing an item to someone else.

## Build order
1. Side menu, Agents view (built)
2. Notifications inbox (built for today's approvals)
3. Architect and the second-copy flow (built)
4. Rules graph for the owner's own agents (built: the chain's lines, a rule per line, traffic, the flow chart; not yet: lines beyond the chain, rank, hours)
5. Companies, people, setup lobby, campus
6. Client representative over email
