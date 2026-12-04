# First-time setup on Ubuntu

About 30 minutes. Run commands in a terminal, from the `WorkForce` folder unless told otherwise.

## 1. Install Docker

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
```

Log out and back in, then check: `docker run --rm hello-world`.

## 2. Create the GitHub App (gives agents access to chosen private repos)

1. GitHub -> your profile picture -> Settings -> Developer settings -> GitHub Apps -> **New GitHub App**.
2. Name: anything unique, e.g. `grant-workforce`. Homepage URL: your WorkForce repo URL.
3. Untick **Webhook -> Active**.
4. Repository permissions: **Contents: Read and write**, **Pull requests: Read and write**.
   (Metadata: Read-only is added automatically.) Leave everything else at No access.
5. "Where can this GitHub App be installed?": **Only on this account**. Create the app.
6. Note the **App ID** shown at the top of the app's page.
7. Scroll to **Private keys** -> **Generate a private key**. A `.pem` file downloads.
8. Left sidebar -> **Install App** -> Install -> **Only select repositories** -> choose
   `GymGrowth` -> Install.
9. The page you land on has a URL ending in `/installations/<number>`. That number is
   the **Installation ID**.

## 3. Configure

```bash
mkdir -p data secrets
mv ~/Downloads/*.private-key.pem secrets/github-app.pem
chmod 600 secrets/github-app.pem
cp .env.example .env
cp config/seed.example.toml config/seed.toml
```

Edit `.env`: set `ANTHROPIC_API_KEY`, `WORKFORCE_GITHUB_APP_ID` and
`WORKFORCE_GITHUB_APP_INSTALLATION_ID`. Leave `WORKFORCE_GITHUB_TOKEN` empty.

Edit `config/seed.toml`: check `default_branch` matches GymGrowth's default branch
(`main` or `master`), and rename the agent if you like.

`.env`, `secrets/`, `data/` and `config/seed.toml` are ignored by git. Never commit them.

## 4. Start

```bash
docker compose build
docker compose run --rm api workforce seed /config/seed.toml
docker compose up -d
```

Check it is alive: `curl http://127.0.0.1:8000/health` should print `{"status":"ok"}`.
The interactive API page is at http://127.0.0.1:8000/docs.

## 5. Run the first task

```bash
docker compose run --rm api workforce add-task 1 \
  "Add a CONTRIBUTING.md" \
  --description "Create CONTRIBUTING.md at the repo root explaining how to set up and run the project, based on what the README and code show." \
  --assignee-id 1
```

Watch the agent work: `docker compose logs -f worker`.
See the result: `curl http://127.0.0.1:8000/tasks/1`. When `status` is `in_review`,
`pr_url` links to the pull request on GymGrowth.

If `status` is `blocked`, `blocked_reason` says why. Fix the cause, then retry:

```bash
curl -X POST http://127.0.0.1:8000/tasks/1/transition \
  -H 'Content-Type: application/json' -d '{"status": "ready"}'
```

## Everyday commands

| Do | Command |
|---|---|
| Stop everything | `docker compose down` |
| Start again | `docker compose up -d` |
| Apply new code | `git pull && docker compose build && docker compose up -d` |
| Apply seed changes | `docker compose run --rm api workforce seed /config/seed.toml` |
| See the board | `curl http://127.0.0.1:8000/projects/1/board` |

The API listens on this machine only. Remote access over Tailscale arrives in a later phase.
