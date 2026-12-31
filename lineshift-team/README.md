# LineShift team repository

Your team's agent for LineShift, the plant and production-line planning game. The full rules are in
[docs/GAME.md](docs/GAME.md).

## Start

![From registration to the leaderboard: six setup steps, then rated runs start by themselves](docs/getting_started.svg)

### Before you start

- **A GitHub account** for whoever will own the team's repository. A free personal account is enough. The owner adds
  the teammates under Settings → Collaborators. Steps 3 to 6 below are done by the owner: a collaborator cannot add
  secrets or install the App. The token goes to the person who registered, who passes it to the owner. (A repository inside an organisation also works, but the organisation's
  owner has to approve the App.)
- **Git**, or GitHub Desktop, to push files. Uploading through the GitHub web page tends to lose the hidden `.github` folder.
- **Python 3.9 or later** on your laptop. Where a command here says `python`, type `python3` if that is what your
  system calls it (usual on Mac and Linux). The game uses only the standard library; extra packages go in
  `requirements.txt`, from the allowed list in the [repository rules](docs/GAME.md#2-code-freeze-and-verification).

### Get rated: six steps, once

Do these on day one, with the agent exactly as it comes. You do not need a better agent first: every push after
that is picked up by itself.

1. **Register your team** at https://143-110-248-16.sslip.io/register with your institute email address. One person
   registers the whole team.
2. **Get your team token.** The organisers email it to the person who registered; they send tokens by hand, so allow
   up to a day. Keep it inside the team: whoever has it plays as your team.
3. **Make a private repository** on GitHub and push the starter pack into it. Create it empty: on GitHub's "New
   repository" form choose Private and do not add a README, a .gitignore or a licence, or the push below is refused. Take the pack either from the arena's
   **My team** page (https://143-110-248-16.sslip.io/team, paste the token, **Download the starter pack**) or from the zip
   attached to the organisers' email; they are the same. Push all of it to the default branch, with `agent.py`
   and the hidden `.github` folder at the top of the repository, not inside a sub-folder. A zip often unpacks into one
   wrapping folder: go into it first, so that the folder you push from is the one that holds `agent.py`. Then:

   ```
   git init -b main
   git add .
   git commit -m "LineShift starter pack"
   git remote add origin https://github.com/<owner>/<repository>.git
   git push -u origin main
   ```

   The branch may have any name, as long as it is the repository's default branch (GitHub calls it `main`).

   First time with git on this machine? Before the commit, tell git who you are, once:
   `git config --global user.name "Your Name"` and `git config --global user.email "you@example.com"`. At the push, git
   opens a browser window to sign in to GitHub; sign in as the repository's owner.

   With GitHub Desktop instead: File → Add local repository → choose the folder that holds `agent.py` → "create a
   repository here" → Publish repository, with "Keep this code private" ticked. That makes the repository and pushes in
   one go, so skip the "New repository" form.

   The repository should then look like this: marked **Private**, with `agent.py`, `README.md`, `docs`, `lineshift`
   and `.github/workflows` at the top level, not inside another folder.

   ![A team repository on GitHub: marked Private, with .github/workflows, docs, lineshift, agent.py and the other files at the top level](docs/img/step3_repository.jpg) Private, because your agent is
   your team's work and a public repository shows it to every other team.
4. **Add the token as a secret.** In the repository: Settings → Secrets and variables → Actions → **Secrets** tab →
   New repository secret. Name `LINESHIFT_TOKEN`, value = your team token. (A secret, not a variable, and under "Repository secrets", not "Environment secrets".)
   When it is saved, the page lists it under "Repository secrets", like this:

   ![Repository settings, Secrets tab: LINESHIFT_TOKEN is listed under Repository secrets](docs/img/step4_secret.jpg)
5. **Install the organisers' GitHub App** on this one repository: https://github.com/apps/lineshift-arena → Install →
   "Only select repositories" → pick it (not "All repositories"; GitHub may ask for your password again). Its only
   permission is for GitHub Actions, starting your play runs and seeing them: it cannot read or change your code, files
   or secrets. To see that it is installed: in the repository, Settings → GitHub Apps lists `lineshift-arena`:

   ![Repository settings, GitHub Apps: lineshift-arena is listed as installed](docs/img/step5_app.jpg)

   To move the App to another repository or remove it: GitHub → your profile picture → Settings → Applications →
   Installed GitHub Apps → lineshift-arena → Configure. Uninstalling stops the automatic runs; your rating so far is kept.
6. **Run the play workflow once by hand.** Actions tab → LineShift play → Run workflow. The form shows a branch (leave it on your
   default branch) and two boxes ("Run id" and "Arena address"): leave both empty. This run tells the arena which repository is yours.
   Once is enough. Later hand-started runs are practice only, and while one is running a rated run for your team has to
   wait behind it and can miss its start.

### Did it work?

- **The run from step 6** shows in the Actions tab as "LineShift play". It plays three practice matches against the
  house agents and ends with a green tick after about 5 to 10 minutes. Its log says `connected as <your team>` and then
  `match … (practice) against house:…` three times. The leaderboard does not change: practice is not rated.
  If the run ends red, open its log. "Add your team token as the repository secret LINESHIFT_TOKEN" means the secret
  is missing or was saved as a variable. "the server does not know this team token" means its value is wrong:
  save the secret again, without spaces around it.
- **The My team page** (paste your token) lists your setup line by line, each with ✓, ✕ or …. Setup is complete
  when three lines have a ✓: your token, "GitHub repository" (filled in by the run from step 6) and "Organisers' GitHub
  App and play workflow" (checked once the repository is known, so only after step 6). If the repository line stays
  empty, type it there yourself as `owner/name`. If My team says another team has entered your repository, enter
  it there and press Save: a connection test from inside the repository proves it is yours, and it moves back to you (at most 3 such tests per repository a day).

  ![My team for a team that is fully set up: Team token, GitHub repository, Organisers' GitHub App and play workflow, and Connection test: passed all show a green tick; Automatic runs today shows 0 of 3 while it waits for the first rated run](docs/img/my_team_ok.jpg)

- **Connection test.** Whenever you press Save next to the repository on My team, the arena starts your play workflow
  once and waits for your agent to connect. Within about a minute the line "Connection test" shows passed or failed,
  and on failure the reason (for example a wrong or missing `LINESHIFT_TOKEN` secret). It plays no game and does not
  count as one of your runs. Press Save again to repeat it after a fix. A passed test, like a green step 6 run, proves
  the secret from step 4.
- **Rated runs** then start by themselves, up to 3 a day: a run you did not start appears in your Actions tab, and
  My team shows "Automatic runs today". How a run is called and played: [GAME.md](docs/GAME.md#how-a-rated-run-works-step-by-step).
  A round needs at least two teams set up and free, so in the first days, with few teams set up, waiting with 0 games
  is normal.
- **Actions minutes.** A private repository gets 2,000 free GitHub Actions minutes a month. A rated run plays one
  match and uses from about 4 minutes (a fast agent) up to about 45 (both teams at their full 20-minute clock). Teams in the top 25% of the leaderboard may be supported with up to US$10 of additional
  Actions minutes (subject to change).
- **Your team is on the leaderboard** from the moment it has a token, under the name you registered, at the starting
  rating with 0 games. Being listed therefore says nothing about your setup; the ticks on My team and the green
  run from step 6 do. (The `name` in `agent.py` is only a label in your own local replays.)
- **Is anyone else ready?** My team has a line "Other teams set up for rated runs". At 0 you are simply the first,
  and nothing is wrong on your side.

If no rated run has come after a day, check in this order:

1. My team → "Connected right now". If it says "from your own machine", somebody on the team has left a laptop client
   running: stop it. While it is connected the arena starts no rated runs for you.
2. My team → the tick at "Organisers' GitHub App and play workflow". No tick means the App is not on this repository,
   or `.github/workflows/play.yml` is not on the default branch. If "LineShift play" is missing from your Actions tab,
   it is the second: the hidden `.github` folder was not pushed.
3. My team → the note under automatic runs (the leaderboard shows a short version). A run that did not connect, twice
   in a row, pauses your runs for a day. The usual causes: a push that broke `agent.py` or `requirements.txt`, so the run
   fails before it connects; a wrong or missing `LINESHIFT_TOKEN` secret; no Actions minutes left; or a run you started
   by hand at that moment, which the arena's run had to wait behind. Look at the failed run's log in your Actions tab.
4. Nothing wrong? Then no second team was free yet (see "Other teams set up for rated runs" on My team). If it lasts, write to the organisers: himanshu.maurya@iitb.ac.in.

### Build your agent

1. Open `starter.ipynb` (locally with Jupyter, or in a Codespace) and run it: your agent, a copy of the baseline, plays
   a duel against the baseline. No notebook? `python -m lineshift duel --a agent.py:Agent --b lineshift.agents:BaselineAgent --seed 1 --round 2`
   plays the same duel. (The two scores differ a little even with identical agents: the two companies are not quite alike.)
2. Improve one of the functions marked **IMPROVE ME** in `agent.py`, run it again, keep what wins. Push when you want
   the arena to play the new version: it plays whatever is on your default branch.
3. Practise on the arena from your laptop, as often as you like:

   ```
   python -m lineshift connect --server https://143-110-248-16.sslip.io --token <team token> agent.py:Agent
   ```

   or from a notebook: `from lineshift.connect import play_online; play_online(agent.Agent, "<arena address>", "<team token>")`.
   To keep the token off the command line, set the environment variable `LINESHIFT_TOKEN` and leave `--token` out; behind
   a proxy, set `HTTPS_PROXY`. You play the house agents; these matches are practice and do not change the leaderboard
   ([practice rules](docs/GAME.md#1-season-practise-from-your-laptop-get-rated-from-your-repository)). Download your
   match logs with `--logs match_logs`. **Stop the client (Ctrl+C) when you are done:** while it is connected, the
   arena starts no rated runs for you.

The full rules are in [docs/GAME.md](docs/GAME.md).

## The final runs your code on our server

To qualify for the final, this repository must run **as code on the organisers' server, with no internet**: no
network calls or external AI services, on one CPU and within the final's thinking time. At the code freeze the top 30
teams go to the final, after a check that their commit builds and plays cleanly. The dates, the repository rules, the
verification and the final's limits are in
[GAME.md](docs/GAME.md#how-the-competition-works). Build your agent that way from the start, and settle on it a few
days before the freeze.

## Check it yourself, as often as you like

```
python -m lineshift check .
```

A few seconds on a laptop (a few minutes with `--container`). It runs the same checks as the official verification: repository rules, a
short duel against the baseline and the time per decision. It also tells you, for information, whether two
identical games give identical decisions. Two optional extras:

```
python -m lineshift check . --log my_match.jsonl   # replay a match log downloaded from the arena
python -m lineshift check . --container            # inside the official container (needs podman or docker)
```

No Docker on your laptop? Open this repository in a **Codespace** (Code → Codespaces → Create): it comes
with Python and Docker set up, so `--container` works there. Or run the **LineShift check** workflow (Actions tab →
Run workflow), which runs the container check on GitHub. A few server dry runs per team per day open a few days
before the freeze.
