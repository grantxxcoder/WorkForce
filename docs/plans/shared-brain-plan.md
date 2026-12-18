# WorkForce: shared brain plan

Brainstormed 18 December 2026. Nothing built yet. A shared memory ("brain") per company, person, project, team and agent, so agents look things up instead of asking another agent and spending tokens.

Read sections 11 and 12 first: they hold the review and the decisions that replace parts of sections 1 to 10.

## Summary
- Three layers: live state (already in SQLite, answered by code), knowledge (the brain), episodes (transcripts, searched only).
- SQLite is the source of truth; a one-way Markdown export gives an Obsidian graph for free; an in-office Brain view later.
- Code labels memories deterministically; agents only fill fixed slots. Same fact, same key.
- Trust = source reliability x verification x freshness, with freshness decaying by how fast that kind of fact changes.
- Notes are re-verified only when read, never proactively. Unread notes cost nothing and drift to archive.
- A Brain dashboard view proves whether it pays for itself.

## 1. Storage
- Tables: `notes`, `edges`, `entities`, `note_entities`, append-only `brain_events` (audit trail).
- Search: FTS5 keyword search first; similarity search (sqlite-vec) optional later.
- Postgres plus pgvector only when the multi-company server arrives. No graph database.
- **Decided: cuckoo filter** (supports deletes, unlike a Bloom filter) for "does this key exist?": before every write (dedup), before cold archive tiers, and for asking across people and companies. (Dropped for now; see section 12.)

## 2. Labels (deterministic)
- Address: `scope` (company › person › project › team › agent), `type`, `subject` (entity id from a registry), `facet` (fixed list per type). Key = hash of the four.
- Code fills scope, author, evidence links, timestamps. The agent picks type, facet and subject from closed lists and writes the content.
- Same key again = the new note supersedes the old one; history kept.
- Lint in code rejects bad writes with a reason (unknown subject, no evidence, live state written as memory); max 3 retries.
- Reads: exact (`brain.get(subject, type, facet)`, filter then index, no model) or fuzzy (search) when the subject cannot be named.
- **Decided: types and facets grow with approval.** Team facets by the Lead, company-wide by the Captain. Each needs a definition, one example and a "not to be confused with" line; code flags near-duplicate names. Agents get the current list injected each run, so no retraining is needed just to know it exists. The Coach steps in only if lint keeps rejecting an agent's use of it.
- **Decided: the Archivist registers new kinds of subject**, running only when a request is queued, on the cheaper model. Code registers new things of a known kind (file, package, paper with DOI).

## 3. Note size
- **Decided: no one-sentence limit. A note holds at most 10 bullets.**
- A bullet with its own subject becomes a child memory (own key, linked `part_of` to the parent); other bullets stay inline. Code does the splitting from structured bullets, not a model.
- **Decided: depth 2.** A parent may have children; children may not have children. This caps only the parent/sub-memory split; links between notes are unlimited, so the graph itself has any depth.

## 4. Across people and companies
- Decided earlier: checks across companies and people from the start.
- **Re-opened 18 December.** A shared filter leaks what exists (a "maybe" tells an outsider you hold something about subject X). Proposed instead: filters stay private; each side exposes a code-only "do you have this key?" check, answered by the owner's code under the rules graph. No tokens, nothing leaks beyond what the rules allow.
- Proposed visibility model: nothing is labelled per memory. Code files each note in the scope of the task it came from; a scope is private by default; a rule on an edge of the rules graph opens a whole scope to someone (e.g. one project shared with a client). A Lead may only narrow a note's visibility, never widen it. Secrets are never shareable. The key check answers "yes" only for keys in scopes the asker may read.

## 5. Trust and staleness
Three separate numbers per note, all set by code:
- **Source reliability** `R`: owner 1.0; code-generated 0.95; verified by Lead or QA 0.85; agent-proposed 0.5; external web 0.3, raised when a second source agrees.
- **Freshness** `F = 2^(-age / half-life)`. Half-life set by volatility class, chosen by code from type, facet and subject kind, never by the agent:
  - Permanent (decisions, the owner's preferences, published results): no decay.
  - Slow (architecture, lessons, how-tos): about 90 days.
  - Fast (code-level facts, package versions, web content): about 7 days.
  - Events override time: a linked file changes, a package updates, or a contradiction appears, and freshness drops at once.
  - Half-lives tuned from data: code measures how often each class is actually superseded.
- **Event penalties (decided 18 December: constants, stored in log form).** `rho` for an event = the chance a note is still correct after that event. Kept as constants in bits in one versioned config file (not scattered in code), starting values:

  | Event on a linked subject | rho | Bits |
  |---|---|---|
  | File changed | 1/4 | -2 |
  | File deleted or renamed | 1/16 | -4 |
  | Package version bumped | 1/2 | -1 |
  | Contradiction opened (until resolved) | 1/2 | -1 |
  | A note it depends on superseded | 1/2 | -1 |
  | Web source changed or unreachable | 1/2 | -1 |

  - Later tuned from data: each time a note is re-verified after an event, code records whether it was still correct. Constants change only through the config file, with history.
  - **Prior stored and updated (18 December):** Beta-Binomial per event type. Stored: the prior (guess rho0 and strength m, e.g. m = 10, i.e. worth 10 observations) and running counts k (still correct) and n (re-checked). Estimate = (k + m x rho0) / (n + m), updated on every re-check, so no hard minimum is needed. About 50 re-checks gives roughly +/-0.12 on rho (about +/-0.7 bits); 72 gives +/-0.10; 288 gives +/-0.05. The live constant changes only when it falls outside the 95% interval. Optional: counts shrink by 1% a week so the estimate follows change.
  - Caveats: only notes that get read are re-checked (bias towards popular notes); one file change hitting many notes gives correlated results; the re-checker can be wrong. The dashboard shows each rho with its interval and n.
- **Importance** `I`: how often it is read and how costly it is if wrong. Decides what gets re-verified first; does not raise trust.
- **Trust** `T = R x V x F` (V: 1 if verified, 0.6 if not).
  - T at least 0.7: use as fact.
  - 0.4 to 0.7: use, but flagged "check before acting".
  - Below 0.4: ignore; re-verify on read or ask the agent.
- **Decided 18 December: work in log space.** Store log-trust `L = log2 T` (zero or below), a sum instead of a product: `L = log2 R + log2 V - age/half-life + sum of event penalties`. Each half-life costs one bit; thresholds become L >= -0.51 (use) and L >= -1.32 (flagged). Log values: owner 0, code -0.07, verified -0.23, agent-proposed -1.0, web -1.74, unverified -0.74.
- Unverified agent notes land below the flag line, so they appear only as marked hints until a review verifies them, matching the existing rule that notes are reminders, never evidence.
- Every note carries its source, the date logged and the date last verified.
- Memories are data, never instructions. Web-sourced notes are tagged external.
- (Trust in bits and the Beta-Binomial updating are dropped for now; see section 12.)

## 6. Upkeep: is it worth it?
- Re-verify on read only. A note that nobody reads costs nothing to keep.
- Store "why", not "what": volatile code facts are re-read from the repo, not kept fresh in the brain.
- Rough assumptions to replace with measured values: asking an agent about 8k tokens; a brain lookup about 0.5k; re-verifying a note about 2k. A lookup plus a re-verify (2.5k) still beats asking (8k).
- Keep re-verifying a note only while reads x (ask cost - lookup cost) is greater than changes x verify cost, i.e. it is read at least about once per four changes. Below that, archive it.
- Not worth it if the measured stale-answer rate stays high or the hit rate stays low; the dashboard shows this.
- Net value per lookup = hit rate x (ask cost - share needing re-verify x verify cost) - lookup cost - wrong-answer rate x cost of a mistake. With the assumed numbers the brain breaks even in tokens at a hit rate of about 7% (break-even, not a target); the real risk is wrong answers acted on, since one mistake (rework) can cost more than many lookups save. If 2% of lookups led to a 50k-token mistake, break-even would rise to about 20%. A "hit" means the brain gave a usable answer, including ones re-verified on read.

## 7. Contradictions
- **Decided:** code adds a `contradicts` edge; the Lead resolves it, or the Captain if it crosses teams or the Lead cannot. The owner's word outranks everyone.

## 8. Brain dashboard view
- **Decided**, showing: notes made over time; distribution of importance; distribution of staleness; a brain health score; tokens saved; stale answers; relevant answers.
- Also proposed: hit rate (brain answered, no agent asked), open contradictions, re-verify queue.
- **Decided 18 December, added:** net tokens saved (savings minus writing and upkeep); wrong answers acted on (mistakes traced to a brain note); misses list (questions the brain could not answer, i.e. what to record next); coverage (share of agent-to-agent questions the brain could have answered); lint rejections by role (training signal for the Coach); filter false-positive rate as measured.
- How "relevant" and "stale" are measured: the reading agent marks each note served as used or not used (one field in its reply schema); a served note later superseded or contradicted counts as a stale answer.
- Health score: a weighted mix of hit rate, share of reads served at trust 0.7 or higher, stale-answer rate (negative) and contradiction backlog (negative). Weights to be tuned.

## 9. Safety and lifecycle
- Secret scanner on every write.
- Unread notes archived to cold storage; decisions are never deleted.
- **Backups: an idea for later, not part of the first build (18 December).** Proposed: nightly snapshots on the server kept 30 days, plus an encrypted copy off the machine (key in the secrets file); both rotate, so a deletion is complete after 30 days. Committing the Obsidian export to git dropped, because git would keep deleted memories forever.
- **Decided: WorkForce owns memories contributed to it**, with an option to delete them.
- Proposed deletion flow: the scope's owner deletes; content is wiped and a tombstone keeps key, date, who and reason, so links show "deleted"; writing the same key again asks first; children go with the parent unless linked elsewhere; a "forget completely" option also purges backups at once.
- Start-up: import existing notes files, decisions and the design spec.

## 10. Training
- Writing drill and reading drill for the Coach, graded in code; one agent per role trains, then copied to the role.
- The reading drill passes only if the agent queries the brain instead of messaging another agent. (Reworded in section 12.)

## 11. Review (18 December)

**Design problems**
- One key per (scope, type, subject, facet) means a second, different fact about the same subject silently replaces the first.
- Verification rides on existing reviews, so a reviewer can pass a note it never checked.
- Notes written in a shared scope can carry content the run read from a private scope.
- Precedents applied automatically conflict with operating-plan rule 6 (nothing applies by itself). The reading drill as written conflicts with rule 19 (never hold back a question).
- Hints below the trust line should not be served at all; models treat anything in context as true.
- Leak paths: links, children and `contradicts` edges across scopes; a global entity registry; one Obsidian export of everything; the misses list; tombstone reasons; unsalted key hashes.
- The baseline is unmeasured: how many questions agents ask each other, and what each costs.

**Maths**
- `R` and `V` count verification twice. A verified lesson is usable for only 25 days and a verified code fact for 2 days, with nothing changed.
- Any event penalty below 0.47 sends a verified note to "ignore", so the penalties act as a switch and tuning them (Beta-Binomial) changes nothing.
- Time decay on code facts double-counts the file-change events. Proposed: store a hash of the evidence; unchanged hash = still fresh, checked by code.
- The 7% arithmetic is right but the model leaves out write cost, and mistakes belong inside the hit term. Result: above about 15% wrong answers acted on, no hit rate pays; and if agents write ten notes per note read, writing costs more than a hit saves.
- With verify-on-read, upkeep always pays; the "one read per four changes" archive rule is not needed.
- The sample-size sums are correct.

**First build (one PR, no model calls)**
- Operating-plan item H on brain tables: every inbox answer, approval reason and package verdict becomes a note written by code.
- When a new question reaches the owner, code attaches up to three matching earlier answers. He still answers; "same as before" is counted. This measures the hit rate with a human checking, before any agent relies on the brain.
- A baseline count of agent questions and their token cost from the existing run records.
- Tables: `notes` (key, scope, type, subject, facet, claim, body, source, evidence, state, superseded_by, dates), `notes_fts`, `brain_events` (append-only), `brain_served` (which note was shown where). Own scope only.
- A list page under Views and `workforce brain list/get/search/delete`.
- Tests: the same input gives the same key; replacing a note keeps its history; a private note and a missing note look identical to another person; the secret scanner rejects keys and tokens; a deleted note leaves no content; one inbox answer makes exactly one note even if replayed; the database upgrades in place.
- Then: PR 2 the Captain reads precedents; PR 3 agent proposals with lint and the Coach drills; cross-person scopes only after privacy part 3.

## 12. Decisions after the review (18 December)
- **Dropped for now:** the cuckoo filter, trust in bits and Beta-Binomial updating; also parked: depth-2 splitting, health score, similarity search, Obsidian export, facet approval flow. Trust is a state (current, needs check, superseded, deleted) plus the source. Re-check outcomes are logged so the numbers can be fitted later.
- **One shared database with scopes** (not a file per person). Every read path goes through one scope filter, covered by a test.
- **Teams on the same project may read each other's notes directly**, with no limit.
- **The repository stays public for now.** Brain data lives only in the ignored data folder, and a check refuses any brain file in a commit.
- **The 16 December checklist is run before the brain PR is built.**
- **Sharing a scope** takes one tick per scope for colleagues; each note is approved for client companies for now; a note whose run read something private outside the scope is held for a tick.
- **Precedents** are shown to the owner as a suggestion with a one-tap "same as before"; the Captain answers for him only on answers he has ticked "always", telling him in one line each time.
- Fixes proposed and not objected to:
  - Overwriting: the key is unique only for decisions and preferences; lessons and findings allow many per subject, with near-duplicates flagged by code.
  - Evidence: never typed by the agent. Code attaches the run, the files it opened, the pull request and check results; the agent only points at items from that list, and code confirms any quoted text really appears there. Three levels: by code or the owner; evidence checked by code; a reviewer's judgement (labelled as such, never "fact").
  - Reading drill: passes when the agent checks the brain first and still asks when nothing usable comes back.
  - Hints are not served to agents; they sit on the list page as "awaiting review".
  - Leaks: links hidden unless both ends are readable; entity names carry a scope; exports and the misses list per person; tombstones show no reason to others; keys are plain and never leave the server.

## Readiness
The workforce is not yet ready to be handed the whole build list. Before that: run the 16 December checklist; enforce the monthly cap and add the kill switch (owner-only code); add the WorkForce project to the seed file and try the second copy; give the Captain one small item end to end; then brain PR 1; then one request at a time, widening only when the scorecard shows a good first-time pass rate.

## Next
- The owner runs the 16 December checklist.
- Then build PR 1 (section 11, "First build").
