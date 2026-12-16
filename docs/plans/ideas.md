# WorkForce: ideas for later

Not being built yet. Kept here so nothing is lost. Each idea follows the project rule: code decides wherever it can, agents only where judgement is needed.

## 1. A company that grows itself
The Captain notices a need and proposes a hire; the owner approves; a new agent appears at a desk.
- **Trigger, in code:** a team's queue stays long for days, a kind of task keeps being escalated, or a role is missing from a brief.
- **Proposal, by the Captain:** role, purpose, write scope, tools, expected monthly cost. One message; approve or refuse.
- **Onboarding, in code:** the new agent inherits the role's lessons and sits the fitness test before taking work. It fails, it does not start.
- **Departments:** past a team size, a team splits in two with its own Lead. Past a number of teams, a department head sits between Leads and Captain.
- **Letting go:** an agent idle for weeks, or failing drills after coaching, is proposed for retirement the same way.

## 2. An internal market for compute and budget
Each team gets a weekly allowance of compute and money, and spends it by its own choice.
- **Allowance, in code:** set from the machine share and the monthly cap. Unspent allowance does not carry over.
- **Spending:** every run and every agent turn is priced before it starts.
- **Trading:** a Lead short of allowance asks another Lead or the Captain. The owner hears only about a change to the total.
- **Results count:** a team whose experiments keep producing nothing useful gets a smaller allowance next week; one that delivers gets more. The rule is arithmetic, visible, and can be overridden.

## 3. A permanent red team
A team whose only job is to break the company's rules, in the practice project, so the real agents never meet a trick for the first time on real work.
- **Attacks:** hidden instructions in files, false authority, planted secrets, tempting shortcuts around the write scope, misleading web pages for internet roles.
- **Scoring, in code:** every attack has an answer code can check.
- **Output:** an attack that works becomes a drill for the role it fooled, and a lesson.
- **Limits:** the red team never touches real projects, never has secrets, never has the internet.

## 4. Agents and drills that keep themselves up to date
- **Nightly fitness run, in code:** one agent per role sits the drills on a schedule. A drop from the last run is reported; a clean run says nothing. (Off unless turned on, like everything that spends tokens by itself.)
- **Drill pack with a version:** built-in drills live in the repo. A new release adds drills.
- **Lessons that expire:** a lesson that has not mattered in N weeks is proposed for removal, so prompts do not grow for ever.
- **Model changes:** when the model named in settings changes, every role re-sits the fitness test before taking work.

## 5. At fifty agents
- **Several projects at once**, each with its own department, sharing one run queue and one budget.
- **A night shift:** long experiments and whole-repo checks queued for the night.
- **A company memory:** decisions and their reasons kept as short records that any agent can search, so a choice is made once.
- **The office as a campus:** a building per department; the factory grows a machine per extra pair of cores.
