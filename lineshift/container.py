"""Build a team's agent image from a pinned GitHub commit, and register it with the arena.

    python -m lineshift build-agent --team blue_falcons --repo https://github.com/org/repo --commit 3f2a9c1e... --arena arena

What it does:
1. Checks the inputs: an https GitHub URL, a full 40-character commit hash, a simple team name.
2. Clones the repository and checks out exactly that commit (later pushes do not change the agent).
3. Checks the repository: `agent.py` with a class `Agent` at the top level, size limits, and a
   `requirements.txt` limited to the allowed packages, with no URLs, git links or pip options.
4. Writes a build context with the team's code, the lineshift package and a Dockerfile that installs
   the requirements at build time (the only step with network access) and runs as an unprivileged user.
5. Builds the image with podman (or docker) and adds it to <arena>/teams.json, where the arena picks
   it up. Without a container engine it prepares the build context and prints the command.

The arena then starts the image for every match with no network, a read-only file system and
memory, CPU and process limits (see lineshift/remote.py).
"""
import json
import os
import re
import shutil
import subprocess

from .remote import container_engine

HERE = os.path.dirname(os.path.abspath(__file__))
BASE_IMAGE = "python:3.11.9-slim"
ALLOWED_PACKAGES = {"numpy", "scipy", "pandas", "scikit-learn", "statsmodels", "pulp", "ortools", "networkx"}
MAX_REPO_MB = 50
MAX_FILE_MB = 20

DOCKERFILE = """FROM {base}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin agent
WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --only-binary=:all: -r /app/requirements.txt
COPY lineshift /app/lineshift
COPY team /app/team
RUN chmod -R a-w /app
USER 10001
ENTRYPOINT ["python", "-m", "lineshift.agent_server", "/app/team/agent.py:Agent"]
"""


class SubmissionError(ValueError):
    pass


def check_inputs(team, repo, commit):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_\-]{1,39}", team or ""):
        raise SubmissionError("team name: 2-40 characters, lower-case letters, digits, - and _")
    if not re.fullmatch(r"https://github\.com/[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+?(\.git)?/?", repo or ""):
        raise SubmissionError("repo must be an https://github.com/<owner>/<repo> URL")
    if not re.fullmatch(r"[0-9a-f]{40}", commit or ""):
        raise SubmissionError("commit must be the full 40-character hash")


def check_requirements(text, allowed=ALLOWED_PACKAGES):
    """Only allowed packages, optionally pinned with ==, >=, <= or ~=; nothing else."""
    clean = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("-") or "://" in line or "@" in line or "git+" in line or "/" in line or "\\" in line:
            raise SubmissionError(f"requirements: only plain package names are allowed, not {line!r}")
        m = re.fullmatch(r"([A-Za-z0-9_.\-]+)\s*((?:==|>=|<=|~=)\s*[0-9][0-9A-Za-z.\-]*)?", line)
        if not m:
            raise SubmissionError(f"requirements: cannot read {line!r}")
        name = m.group(1).lower().replace("_", "-")
        if name not in allowed:
            raise SubmissionError(f"requirements: {name} is not on the allowed list ({', '.join(sorted(allowed))})")
        clean.append(line)
    return clean


def check_repo(path):
    total = 0
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d != ".git"]
        for f in files:
            size = os.path.getsize(os.path.join(root, f))
            if size > MAX_FILE_MB * 2 ** 20:
                raise SubmissionError(f"{f} is larger than {MAX_FILE_MB} MB")
            total += size
    if total > MAX_REPO_MB * 2 ** 20:
        raise SubmissionError(f"repository is larger than {MAX_REPO_MB} MB")
    agent = os.path.join(path, "agent.py")
    if not os.path.exists(agent):
        raise SubmissionError("agent.py is missing at the top level of the repository")
    with open(agent, encoding="utf-8", errors="replace") as f:
        if not re.search(r"^class\s+Agent\b", f.read(), re.M):
            raise SubmissionError("agent.py has no top-level class Agent")
    req = os.path.join(path, "requirements.txt")
    if os.path.exists(req):
        with open(req, encoding="utf-8", errors="replace") as f:
            return check_requirements(f.read())
    return []


def prepare_context(src, ctx, requirements):
    """Build context: team code (without .git), the lineshift package, requirements and Dockerfile."""
    if os.path.exists(ctx):
        shutil.rmtree(ctx)
    os.makedirs(ctx)
    shutil.copytree(src, os.path.join(ctx, "team"), ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"))
    shutil.copytree(HERE, os.path.join(ctx, "lineshift"), ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "viewer"))
    with open(os.path.join(ctx, "requirements.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(requirements) + ("\n" if requirements else ""))
    with open(os.path.join(ctx, "Dockerfile"), "w", encoding="utf-8") as f:
        f.write(DOCKERFILE.format(base=BASE_IMAGE))


def register(arena_dir, entry):
    path = os.path.join(arena_dir, "teams.json")
    teams = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            teams = json.load(f)
    teams = [t for t in teams if t["team"] != entry["team"]] + [entry]   # newest commit replaces the old one
    os.makedirs(arena_dir, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(teams, f, indent=2)
    return path


def build_agent(team, repo, commit, workdir="builds", arena_dir=None, engine=None, dry_run=False, log=print):
    check_inputs(team, repo, commit)
    src = os.path.abspath(os.path.join(workdir, team, commit[:12], "src"))
    ctx = os.path.abspath(os.path.join(workdir, team, commit[:12], "context"))
    if os.path.exists(src):
        shutil.rmtree(src)
    os.makedirs(os.path.dirname(src), exist_ok=True)
    log(f"cloning {repo} at {commit[:12]}")
    subprocess.run(["git", "clone", "--quiet", "--no-checkout", "--filter=blob:none", repo, src], check=True)
    subprocess.run(["git", "-C", src, "-c", "advice.detachedHead=false", "checkout", "--quiet", commit], check=True)
    head = subprocess.run(["git", "-C", src, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    if head != commit:
        raise SubmissionError(f"checked out {head}, expected {commit}")
    reqs = check_repo(src)
    prepare_context(src, ctx, reqs)
    image = f"lineshift-agent-{team}:{commit[:12]}"
    engine = engine or container_engine()
    cmd = [engine or "podman", "build", "--pull=missing", "-t", image, ctx]
    if dry_run or not engine:
        log("no container engine found; build context ready. Build it with:" if not engine else "dry run; build with:")
        log("  " + " ".join(cmd))
    else:
        log(f"building {image}")
        subprocess.run(cmd, check=True)
    entry = {"team": team, "image": image, "repo": repo, "commit": commit, "built": bool(engine and not dry_run)}
    if arena_dir:
        log(f"registered in {register(arena_dir, entry)}")
    return entry
