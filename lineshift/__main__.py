"""Command line.

  python -m lineshift play  --agent lineshift.agents:BaselineAgent --seed 3 --replay out/replay.json
  python -m lineshift score --agent my_agent.py:Agent --seeds 0-19 --round 1
  python -m lineshift viewer --replay out/replay.json --out out/replay.html
  python -m lineshift duel  --a my_agent.py:Agent --b lineshift.agents:BaselineAgent --seed 3 --html out/duel.html
  python -m lineshift tournament --agents a.py:Agent,b.py:Agent,lineshift.agents:BaselineAgent --seeds 0-3

  python -m lineshift arena --dir arena --agents lineshift.agents:BaselineAgent,lineshift.agents.expander:ExpanderAgent --port 8800

Add --offset 6 (or --offset random) to shift the quarterly review calendar.
"""
import argparse
import json
import os

from .engine import run
from .duel import run_duel, tournament
from .scoring import evaluate, load_agent, parse_seeds, review_offset

HERE = os.path.dirname(os.path.abspath(__file__))
HOUSE_AGENTS = ",".join(["lineshift.agents:BaselineAgent", "lineshift.agents.house:RushAgent",
                         "lineshift.agents.house:BuilderAgent", "lineshift.agents.expander:ExpanderAgent",
                         "lineshift.agents.house:BalancedAgent", "lineshift.agents.house:ChampionAgent"])
VIEWERS = {"3d": os.path.join(HERE, "viewer", "viewer3d.html")}   # the replay viewer: a 3D city view (loads three.js from a CDN)
MARK = "/*__REPLAY_JSON__*/null"


def build_viewer(replay_path, out_path, style="3d"):
    with open(VIEWERS[style], encoding="utf-8") as f:
        html = f.read()
    with open(replay_path, encoding="utf-8") as f:
        data = f.read()
    if MARK not in html:
        raise SystemExit("viewer template is missing the replay marker")
    html = html.replace(MARK, data.replace("</", "<\\/"))
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)
    return out_path


def main():
    ap = argparse.ArgumentParser(prog="lineshift")
    # In the team starter pack (no arena server) the organisers' commands are left out of the help; they still
    # give their own short message when someone types one.
    team_pack = not os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "online.py"))
    org = (lambda text: {}) if team_pack else (lambda text: {"help": text})
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="command", title="commands")
    p = sub.add_parser("play", help="play one game and optionally save a replay")
    p.add_argument("--agent", default="lineshift.agents:BaselineAgent")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--round", type=int, default=1)
    p.add_argument("--weeks", type=int, default=None, help="default: the world file horizon (20 years)")
    p.add_argument("--replay", help="write replay JSON here")
    p.add_argument("--html", help="also write a replay viewer page here")
    p.add_argument("--offset", help="review calendar offset in weeks (0-12) or 'random'")
    s = sub.add_parser("score", help="average score over many seeds")
    s.add_argument("--agent", default="lineshift.agents:BaselineAgent")
    s.add_argument("--seeds", default="0-9")
    s.add_argument("--round", type=int, default=1)
    s.add_argument("--weeks", type=int, default=None)
    s.add_argument("--json", help="write the full result here")
    s.add_argument("--offset", help="review calendar offset in weeks (0-12) or 'random' (a different one per seed)")
    d = sub.add_parser("duel", help="head to head: two agents run competing companies in one market")
    d.add_argument("--a", required=True, help="agent for CRS (company A)")
    d.add_argument("--b", required=True, help="agent for SSI (company B)")
    d.add_argument("--seed", type=int, default=0)
    d.add_argument("--round", type=int, default=1)
    d.add_argument("--weeks", type=int, default=None)
    d.add_argument("--offset")
    d.add_argument("--replay")
    d.add_argument("--html")
    tr = sub.add_parser("tournament", help="full round robin: every agent plays every other, every seed, both sides")
    tr.add_argument("--agents", required=True, help="comma-separated agent specs")
    tr.add_argument("--seeds", default="0-1")
    tr.add_argument("--round", type=int, default=1)
    tr.add_argument("--weeks", type=int, default=None)
    tr.add_argument("--offset")
    tr.add_argument("--json", help="write the table and head-to-head matrix here")
    tr.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1), help="parallel games (default: CPU cores - 1)")
    tr.add_argument("--results", help="JSON-lines file of finished games; rerunning resumes from it")
    bd = sub.add_parser("build-agent", **org("build a team's agent image from a pinned GitHub commit and register it"))
    bd.add_argument("--team", required=True)
    bd.add_argument("--repo", required=True, help="https://github.com/<owner>/<repo>")
    bd.add_argument("--commit", required=True, help="full 40-character commit hash")
    bd.add_argument("--arena", help="arena folder to register the image in (teams.json)")
    bd.add_argument("--workdir", default="builds")
    bd.add_argument("--dry-run", action="store_true", help="prepare the build context without building")
    fz = sub.add_parser("freeze", **org("organisers: record the leaderboard at the code freeze (finalists and reserves)"))
    fz.add_argument("--dir", default="online", help="the online arena's folder")
    fz.add_argument("--top", type=int, default=30, help="how many teams go to the final")
    fz.add_argument("--reserves", type=int, default=5, help="next teams, in case a finalist fails verification")
    fz.add_argument("--min-games", type=int, default=20, help="rated matches a team needs to qualify")
    fz.add_argument("--recent-games", type=int, default=5, help="... of which this many in the last --recent-days days")
    fz.add_argument("--recent-days", type=int, default=14)
    fn = sub.add_parser("final", **org("organisers: the finalists' frozen code plays a full round robin on hidden worlds"))
    fn.add_argument("--dir", default="final", help="folder with teams.json from `build-agent --arena`; results are kept here")
    fn.add_argument("--salt", default="", help="secret the final's worlds are drawn from")
    fn.add_argument("--worlds", type=int, default=4, help="every pair plays one match (two games) on each")
    fn.add_argument("--agents", default="", help="for a rehearsal: comma-separated agent specs instead of <dir>/teams.json")
    fn.add_argument("--round", type=int, default=2)
    fn.add_argument("--weeks", type=int, default=None)
    fn.add_argument("--budget", type=float, default=1200.0, help="thinking seconds per agent per game (default 20 minutes)")
    fn.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ar = sub.add_parser("arena", **org("live Elo arena: random head-to-head duels all day, leaderboard on a web page"))
    ar.add_argument("--dir", default="arena", help="arena folder; team agents go in <dir>/agents")
    ar.add_argument("--agents", default="lineshift.agents:BaselineAgent,lineshift.agents.expander:ExpanderAgent",
                    help="house agents (comma-separated) that always take part")
    ar.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1), help="parallel matches")
    ar.add_argument("--host", default="127.0.0.1")
    ar.add_argument("--port", type=int, default=8800)
    ar.add_argument("--round", type=int, default=2, help="competition rules = 2 (forced line move on); 1 for practice")
    ar.add_argument("--weeks", type=int, default=None)
    ar.add_argument("--budget", type=float, default=1200.0, help="thinking seconds per agent per game (default 20 minutes)")
    ar.add_argument("--salt", default="", help="secret that fixes the hidden seed sequence")
    ar.add_argument("--matches", type=int, default=None, help="stop after this many matches (demo)")
    tk = sub.add_parser("tokens", **org("organisers: create team tokens for the online arena"))
    tk.add_argument("--teams", required=True, help="comma-separated team names")
    tk.add_argument("--dir", default="online")
    sv = sub.add_parser("serve", **org("organisers: run the online arena that teams connect to"))
    sv.add_argument("--dir", default="online")
    sv.add_argument("--house", default=HOUSE_AGENTS,
                    help="house agents (comma-separated), weakest first: they play teams waiting alone and the "
                         "practice matches; empty for none")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8900)
    sv.add_argument("--round", type=int, default=2)
    sv.add_argument("--weeks", type=int, default=None)
    sv.add_argument("--deadline", type=float, default=30.0, help="seconds per quarterly decision")
    sv.add_argument("--max-matches", type=int, default=8)
    sv.add_argument("--practice-per-day", type=int, default=100, help="practice matches per team per day (UTC)")
    sv.add_argument("--practice-max", type=float, default=2700.0, help="seconds a practice match may run before it is stopped")
    sv.add_argument("--practice-hours", type=float, default=8.0, help="hours of practice per team per day (UTC)")
    sv.add_argument("--game-clock", type=float, default=1200.0, help="chess clock: seconds of thinking per team per game")
    sv.add_argument("--salt", default="", help="secret that fixes the hidden seeds")
    sv.add_argument("--signup-domain", default="",
                    help="open the team registration form at /register for email addresses at this domain, e.g. "
                         "example.ac.in (see `admin-key` and signup.py); empty: no form")
    sv.add_argument("--team-size", type=int, default=4, help="most members a registered team may have")
    sv.add_argument("--rate-laptops", action="store_true",
                    help="with automatic runs on: also rate matches teams play from their own machines "
                         "(default: those are practice against the house agents and only automatic runs are rated)")
    sv.add_argument("--mode", default="ladder", help=argparse.SUPPRESS)      # no longer used; accepted so that an
    sv.add_argument("--league-seeds", default=None, help=argparse.SUPPRESS)  # older service file still starts
    sv.add_argument("--no-replays", action="store_true", help="do not let visitors watch finished matches on the dashboard")
    sv.add_argument("--runs-app-id", default="", help="automatic runs: id of the organisers' GitHub App (empty: off)")
    sv.add_argument("--runs-key", default="", help="automatic runs: the App's private key file (.pem)")
    sv.add_argument("--public-url", default="", help="automatic runs: the arena's public address, passed to the teams' workflows")
    sv.add_argument("--pod-size", type=int, default=2, help="automatic runs: teams of similar rating summoned together (2: one match per run)")
    sv.add_argument("--runs-per-day", type=int, default=3, help="automatic runs: at most this many per team per day (UTC)")
    ak = sub.add_parser("admin-key", **org("organisers: create the key that reads registrations and issues tokens over HTTPS"))
    ak.add_argument("--dir", default="online")
    rp = sub.add_parser("repos", **org("organisers: register teams' GitHub repositories for automatic runs"))
    rp.add_argument("repos", nargs="+", help="team=owner/name ... (team= removes it)")
    rp.add_argument("--dir", default="online")
    cn = sub.add_parser("connect", help="teams: play in the online arena from this machine")
    cn.add_argument("agent", nargs="?", default="agent.py:Agent")
    cn.add_argument("--server", required=True)
    cn.add_argument("--token", default=os.environ.get("LINESHIFT_TOKEN"), help="team token (or set LINESHIFT_TOKEN)")
    cn.add_argument("--matches", type=int, default=None, help="stop after this many matches")
    cn.add_argument("--run", default="", help="id of an automatic run (set by the play workflow)")
    cn.add_argument("--logs", help="download your match logs to this folder and exit")
    ck = sub.add_parser("check", help="self-check a team repository against the official verification (cheap, run often)")
    ck.add_argument("path", nargs="?", default=".", help="the team repository (default: current folder)")
    ck.add_argument("--container", action="store_true", help="also build and run it in the official container (needs podman or docker)")
    ck.add_argument("--log", help="a match log downloaded from the arena: see how many of its decisions the agent makes again (information only)")
    ck.add_argument("--seed", type=int, default=7)
    ck.add_argument("--weeks", type=int, default=104, help="length of the test duel (default two years)")
    ck.add_argument("--call-limit", type=float, default=30.0, help="seconds allowed per quarterly decision")
    ck.add_argument("--match-share", type=float, default=0.7, help="not used any more (the match log is replayed for your information only)")
    ck.add_argument("--tolerance", type=float, default=0.1, help="how far each number of a decision may be from the logged one (0.1 = 10%%)")
    ck.add_argument("--report", help="also save the report as JSON here")
    v = sub.add_parser("viewer", help="embed a replay into the viewer page")
    v.add_argument("--replay", required=True)
    v.add_argument("--out", required=True)
    a = ap.parse_args()

    if a.cmd in ("freeze", "final") and not os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "final.py")):
        raise SystemExit(f"`{a.cmd}` is an organisers' command and is not part of the team repository.")
    if a.cmd in ("tokens", "admin-key", "repos", "serve") and not os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "online.py")):
        print(f"'{a.cmd}' runs the arena server, which is not part of the team starter pack. Teams use: play, duel, score, check, connect.")
        return 2

    if a.cmd == "tokens":
        from .online import make_tokens
        new = make_tokens([t.strip() for t in a.teams.split(",") if t.strip()], a.dir)
        for team, tok in new.items():
            print(f"{team},{tok}")
        print(f"# {len(new)} new tokens; only their hashes are stored in {a.dir}/teams.json. Send each team its token privately.")
        return
    if a.cmd == "admin-key":
        from .signup import make_admin_key
        print(make_admin_key(a.dir))
        print(f"# the organiser key, shown once; only its hash is stored in {a.dir}/admin.json. It replaces any earlier key.")
        return 0
    if a.cmd == "repos":
        from .online import set_repos
        pairs = dict(x.split("=", 1) for x in a.repos if "=" in x)
        if len(pairs) != len(a.repos):
            raise SystemExit("give each as team=owner/name")
        set_repos(a.dir, pairs)
        print(f"{len(pairs)} teams updated in {a.dir}/teams.json; a running arena picks it up within seconds")
        return 0
    if a.cmd == "serve":
        from .online import OnlineArena, serve
        from .signup import Signup
        house = [x.strip() for x in a.house.split(",") if x.strip()]
        runs = None
        if a.runs_app_id:
            from .runs import GitHubApp
            if not (a.runs_key and os.path.exists(a.runs_key) and a.public_url):
                raise SystemExit("--runs-app-id also needs --runs-key <the App's .pem file> and --public-url https://<arena address>")
            runs = GitHubApp(a.runs_app_id, a.runs_key)
        serve(OnlineArena(a.dir, house=house, round=a.round, weeks=a.weeks, deadline=a.deadline,
                          max_matches=a.max_matches, salt=a.salt, practice_per_day=a.practice_per_day, practice_max=a.practice_max,
                          practice_hours=a.practice_hours, game_clock=a.game_clock,
                          runs=runs, pod_size=a.pod_size, runs_per_day=a.runs_per_day, public_url=a.public_url, replays=not a.no_replays,
                          rate_laptops=True if a.rate_laptops else None,
                          signup=Signup(a.dir, a.signup_domain, a.team_size) if a.signup_domain else None),
              host=a.host, port=a.port)
        return
    if a.cmd == "connect":
        if not a.token:
            raise SystemExit("give your team token with --token or the LINESHIFT_TOKEN environment variable")
        from .connect import main as connect_main
        raise SystemExit(connect_main(a))
    if a.cmd == "check":
        from .check import main as check_main
        raise SystemExit(check_main(a))
    if a.cmd == "play":
        agent = load_agent(a.agent)
        g = run(agent, seed=a.seed, round=a.round, weeks=a.weeks, offset=review_offset(a.offset, a.seed))
        print(json.dumps(g.score(), indent=2))
        if a.replay:
            os.makedirs(os.path.dirname(os.path.abspath(a.replay)), exist_ok=True)
            with open(a.replay, "w", encoding="utf-8") as f:
                json.dump(g.replay(getattr(agent, "name", a.agent)), f, separators=(",", ":"))
            print("replay:", a.replay)
            if a.html:
                print("viewer:", build_viewer(a.replay, a.html))
    elif a.cmd == "score":
        res = evaluate(a.agent, parse_seeds(a.seeds), round=a.round, weeks=a.weeks, offset=a.offset)
        print(f"\nmean {res['mean_score_cr']} cr (sd {res['stdev_cr']}) over {res['runs']} runs; "
              f"service {res['mean_service']}; bankruptcies {res['bankruptcies']}")
        print("skill profile (0-100): " + " | ".join(f"{k} {'-' if v is None else v}" for k, v in res["skill_profile"].items()))
        if a.json:
            with open(a.json, "w", encoding="utf-8") as f:
                json.dump(res, f, indent=2)
    elif a.cmd == "duel":
        d = run_duel(load_agent(a.a), load_agent(a.b), seed=a.seed, round=a.round, weeks=a.weeks, offset=review_offset(a.offset, a.seed))
        sc = d.score()
        print(f"CRS ({a.a}): {sc['A']['score_cr']} cr | SSI ({a.b}): {sc['B']['score_cr']} cr | "
              f"winner: {'CRS' if sc['winner'] == 'A' else 'SSI' if sc['winner'] == 'B' else 'draw'} | "
              f"final market share {sc['final_market_share_A']:.0%} / {1 - sc['final_market_share_A']:.0%}")
        if a.html and not a.replay:         # the page is built from a replay file: keep one next to it
            a.replay = os.path.splitext(a.html)[0] + ".json"
        if a.replay:
            os.makedirs(os.path.dirname(os.path.abspath(a.replay)), exist_ok=True)
            with open(a.replay, "w", encoding="utf-8") as f:
                json.dump(d.replay(a.a.split(":")[-1], a.b.split(":")[-1]), f, separators=(",", ":"))
            print("replay:", a.replay)
            if a.html:
                print("viewer:", build_viewer(a.replay, a.html, "3d"))
    elif a.cmd == "tournament":
        specs = [x.strip() for x in a.agents.split(",") if x.strip()]
        res = tournament(specs, parse_seeds(a.seeds), round=a.round, weeks=a.weeks, offset=a.offset,
                         workers=a.workers, results_path=a.results)
        print("\n{:>4} {:<44} {:>6} {:>4} {:>4} {:>4} {:>7} {:>10} {:>7}".format("rank", "agent", "played", "W", "D", "L", "points", "gap cr", "share"))
        for spec, r in res["table"].items():
            print("{:>4} {:<44} {:>6} {:>4} {:>4} {:>4} {:>7} {:>10} {:>6.0%}".format(r["rank"], spec[-44:], r["played"], r["won"], r["drawn"], r["lost"], r["points"], r["gap_cr"], r["share"]))
        if res["errors"]:
            print(f"{len(res['errors'])} games failed to run, e.g. {res['errors'][0]['error']}")
        if a.json:
            with open(a.json, "w", encoding="utf-8") as f:
                json.dump(res, f, indent=2)
    elif a.cmd == "freeze":
        from .final import freeze
        out = freeze(a.dir, top=a.top, reserves=a.reserves, min_games=a.min_games, recent_games=a.recent_games,
                     recent_days=a.recent_days)
        print(f"Code freeze recorded at {out['when']} in {os.path.join(a.dir, 'freeze.json')}")
        for r in out["ranking"]:
            tag = ("finalist" if r["team"] in out["finalists"] else "reserve" if r["team"] in out["reserves"]
                   else "not eligible: " + r["why"] if not r["eligible"] else "")
            if tag:
                print("{:>4} {:<28} {:>7.1f} {:>5} games  {:<30} {}".format(r["rank"], r["team"][:28], r["rating"], r["games"],
                                                                     r["repo"][:30], tag))
    elif a.cmd == "final":
        from .final import entrants, final_seeds, print_table, run_final
        if a.agents:
            names = {s.strip(): s.strip().split(":")[-1] for s in a.agents.split(",") if s.strip()}
        else:
            names = {spec: team for team, spec in entrants(a.dir).items()}
        table, missing = run_final(names, final_seeds(a.salt, a.worlds), a.dir, round=a.round, weeks=a.weeks,
                                   workers=a.workers, budget=a.budget)
        print_table(table, missing)
    elif a.cmd == "build-agent":
        from .container import build_agent
        print(json.dumps(build_agent(a.team, a.repo, a.commit, workdir=a.workdir, arena_dir=a.arena, dry_run=a.dry_run), indent=2))
    elif a.cmd == "arena":
        from .arena import Arena, serve
        house = [x.strip() for x in a.agents.split(",") if x.strip()]
        arena = Arena(a.dir, house=house, workers=a.workers, round=a.round, weeks=a.weeks, budget=a.budget, salt=a.salt)
        serve(arena, host=a.host, port=a.port, max_matches=a.matches)
    elif a.cmd == "viewer":
        print(build_viewer(a.replay, a.out))


if __name__ == "__main__":
    main()
