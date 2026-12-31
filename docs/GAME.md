# LineShift

A plant and production-line planning game for operations research teams.

You run the Indian manufacturing network of a maker of rail and truck components for **20 years**. The world moves week by week, but like a real management team you plan **once a quarter**: 80 quarterly reviews. You start with three plants: Faridabad, Pune and Chennai. Four more sites (Sanand, Hosur, Nagpur and Visakhapatnam) can be opened if you build them. Over two decades the market can grow two- to three-fold, so where and when to add capacity is the long game. You make six products: four for railways and two for trucks and buses.

Every week the world changes. You learn about it at the next quarterly review, from the quarter's report and news feed. Some news comes before the event. A rumour is unconfirmed news of that kind: it reaches you a quarter or more ahead, and about three in four come true:
- customers grow, shrink or invite bids;
- commodity prices move;
- the import duty on electronics changes in the budget;
- workers resign and serve their notice period;
- a rival opens a plant next door;
- the monsoon floods a plant.

You do not play by clicking. **You write an agent: a Python policy that reads each quarter's report and returns the plan for the next quarter.** It is scored on many hidden futures.

## Quarterly planning

At each review (weeks 0, 13, 26 and so on) your agent sees the company as it stands and a report of the quarter just ended. It returns a plan, and then the next 13 weeks run without it:
- the shop floor follows your production rules week by week;
- the purchasing system follows your reorder rules and places any orders you scheduled;
- hires arrive and projects advance;
- people resign, machines break, customers change their orders and prices move. Nobody tells your agent until the next review.

So the plan has to carry its own buffers and rules. A forecast tells you what to expect; the rules decide how the company behaves when the forecast is wrong.

Everything is synthetic: customers, plants and all numbers are invented and illustrative. In head-to-head play the two fictitious companies are CRS (Coach & Road Supplies) and SSI (Standard Supplies India).

## Links

| What | Where |
|---|---|
| Arena and leaderboard | https://143-110-248-16.sslip.io/ |
| Register your team | https://143-110-248-16.sslip.io/register |
| My team (setup checks, your matches) | https://143-110-248-16.sslip.io/team |
| Starter pack (this repository as a zip) | https://143-110-248-16.sslip.io/team: paste your team token, then **Download the starter pack** |
| Organisers' GitHub App (install it on your team repository) | https://github.com/apps/lineshift-arena |

The arena address to use for `--server` is `https://143-110-248-16.sslip.io`. The play workflow in your repository already has it built in.

## What is in your repository

Your team repository (the starter pack) holds:

- `agent.py`: a complete agent that already plays a full game (it plays exactly like the baseline). Improve it one function at a time; each says what it does today and what to try:

  | Function | What it decides |
  |---|---|
  | `forecast()` | expected orders per product next quarter, as a low / expected / high range |
  | `stock()` | finished units each plant keeps ready |
  | `purchasing()` | the (s, S) reorder rules for steel, aluminium and electronics |
  | `hiring()` | new hires per plant |
  | `capacity()` | new lines and plants (the baseline never builds any) |

  These five are starting points. You may change the rest of the file too, including what `act()` does: for example, add overtime or a wage premium to the plan. Keep the class `Agent` and its methods `reset(info)` and `act(obs)`. You play each match once as each company, and the two start with different plants open, so read the plants from `obs["sites"]` (`"open"` says which are running) instead of fixing names such as those in the examples below.

- `starter.ipynb`: runs a duel against the baseline, shows who won and the skill profile, plays both seats on three hidden worlds, and writes the 3D replay. Change a function, run it again, keep what wins.
- `requirements.txt`: packages you add, from the allowed list.

**Setting up** (registration, token, repository, secret, the organisers' GitHub App, the first run) and **checking your setup** are in [README.md](../README.md): do the six steps there on day one, with the agent as it comes. Then improve the agent; every push is picked up by itself. This document is the rulebook: the game, the agent interface and the competition.

## Quick start

You need Python 3.9 or later. No packages are required; the engine uses only the standard library. `--round 2` plays the competition rules, with the forced line move; without it you get the simpler practice rules.

```
python -m lineshift play  --agent lineshift.agents:BaselineAgent --seed 3 --replay out/replay.json --html out/replay.html
python -m lineshift score --agent lineshift.agents:BaselineAgent --seeds 0-19
python -m lineshift score --agent agent.py:Agent --seeds 0-19 --round 2
```

Open `out/replay.html` in a browser to watch the game. The viewer is a 3D city view that loads three.js from a CDN, so it needs an internet connection.

In the 3D view:
- drag to pan, right-drag (or shift-drag) to rotate, and scroll to zoom;
- double-click a plant to fly to it, or press 1–5 to jump to a plant and 0 for the overview;
- each hall is a production line, with its product on the sign;
- crates in the yard are finished stock; steel coils, aluminium ingots and containers are raw materials;
- the small figures are staff: blue experienced, amber trainees, red on notice;
- the ring around each customer shows its on-time delivery.

You will also see:
- plants grow building by building as you add lines;
- trucks carry goods to customers;
- smoke shows output;
- cranes mark construction;
- floods stop plants;
- a blinking red cross marks a line that has broken down.

Click a plant to see its lines, staff, stock and materials. Drag the timeline to move through the 20 years.

## Writing an agent

```python
class Agent:
    def reset(self, info):        # once per game: the full world file plus a distance table
        self.info = info

    def act(self, obs):           # once per quarter: return the plan (all keys optional)
        return {
            # production rule per site and product, kept until you change it:
            #   a number = fixed weekly target; a list = week-by-week targets for the quarter;
            #   {"stock_target": u, "cap": u} = make to order and keep u units of finished stock
            #   (default: run at capacity)
            "produce":  {"PUN": {"IPN": {"stock_target": 60}, "PST": 45}},
            "purchase": [{"site": "PUN", "commodity": "steel", "qty": 30000},             # now
                         {"site": "PUN", "commodity": "steel", "qty": 30000, "week": 6}], # 6 weeks into the quarter
            "reorder":  [{"site": "PUN", "commodity": "electronics", "below": 900, "up_to": 1500}],
                                                              # checked every week; replaces last quarter's rules
            "hire":     {"PUN": 12},                          # arrive after 3 weeks, limited by the local labour pool
            "transfer": [{"from": "FBD", "to": "SND", "n": 20}],
            "overtime": {"FBD": 0.1},                         # up to 25%: more output, higher cost and attrition
            "wage_premium": {"PUN": 0.05},                    # pay above the market rate to keep people
            "projects": [
                {"type": "add_line",  "site": "CHN", "product": "FLK"},
                {"type": "move_line", "line": "FBD-MRB-1", "to": "SND"},
                {"type": "open_site", "site": "HSR"},
                {"type": "close_line", "line": "CHN-LGR-1"},
                {"type": "close_site", "site": "FBD", "to": "PUN"}   # only once every FBD line is closed or moving out
            ],
            "rfq": {"RFQ02": "accept"},                      # new customers, and former customers bidding again
            "priority": ["C03", "C01"],                       # customers served first when stock is short (default: oldest order first)
            "forecast": {"PST": {"p10": 88, "p50": 99, "p90": 110}}
                # optional: your own forecast of your orders, units/week over the coming quarter, as an 80% range;
                # graded by accuracy and bias of p50 against the orders that came in; not used by the simulator,
                # so turn it into buffers yourself. A plain number is read as a point forecast.
        }
```

**Closing a plant** (`close_site`) saves its fixed cost (₹3–5.5 cr a week), but it is a 13-week wind-down: no hiring and no new lines there meanwhile. The order is refused unless every line at the plant is already closed, moved or has a stop date, and no project is still running there. Until the closing week the plant stays open: lines with a stop date keep producing to your plan until that date, and the fixed cost is still paid. At the end, its stock and incoming deliveries go to the plant your agent names as `to` in the order (any other open plant, your choice), and staff are offered jobs there (about 60% accept, at the transfer cost). The others take a closure package of 12 weeks' pay. The land and buildings sell for half their remaining book value. Reopening a closed plant takes at least 26 weeks and costs 60% of its original book value.

**A decision in the wrong form** never stops the game. A single bad entry (an unknown site, a negative quantity) is skipped. A whole part in the wrong shape (text where a number belongs, a list where a dict belongs, a decision that is not a JSON object) is ignored from the point of the fault; entries before it in that part may already have been applied. At the next review `obs["rejected"]` says what was ignored and `obs["bad_decisions"]` counts the decisions that had such a part. In a head-to-head game, **the fifth such decision forfeits the game**. `python -m lineshift check` fails on any of them, so you will see it before the arena does.

See `lineshift/agents/baseline.py` for a rule-based policy. `lineshift/agents/expander.py` shows how to use projects. It is deliberately naive: it builds whenever demand nears capacity, without comparing sites, costs or timing.

### What the agent sees at each review (`obs`)

| Key | What it contains |
|---|---|
| `week`, `quarter`, `date`, `cash`, `next_review_week` | Where you are |
| `commodity_price`, `commodity_history`, `import_duty`, `lead_weeks` | Market data |
| `sites` | Per site: open or not, headcount, effective workers, people on notice, pending hires, required crew, staffing level, wage, materials on hand and on order, finished stock, capacity this week, landed material cost |
| `lines` | Every line: site, product, status (building, ramping, running, moving out), capacity factor, last output |
| `customers` | Your weekly orders from each customer per product for the last 26 weeks, backlog, on-time rate over 12 weeks and escalation level. Customers send no forecasts: your own forecast starts from this history. |
| `market_share`, `rival` | Head to head only: your share of each customer, and what you can see of the rival |
| `rfqs` | Open requests for quotation, with volumes, start week and price |
| `projects`, `mandates` | Your projects in progress, and obligations announced to you |
| `news` | All news since the last review, each with its week and marked `confirmed` or `rumour`. Rumours come early enough to act on at a review before the event, and about three in four come true: talk of a raw-material price move (14 to 26 weeks ahead; `tags` give the `commodity` and `direction`), talk of a rival plant near one of your towns (before it is announced; the hiring market there then tightens for most of a year), and in July the long-range forecast of a heavy monsoon for Chennai (a flood follows in October to December in about three seasons out of four, against one in three without the forecast). A rival plant, once confirmed, is announced 14 to 22 weeks before its hiring starts |
| `disruptions` | Floods, landslides, cyclones, bans, heat waves, water shortages and equipment failures that started since the last review or are still going on, with their weeks. You learn about them here, never as they happen |
| `history` | The last 52 weeks: revenue, EBIT, cash, service, lost sales, and per site the units produced, resignations, hires arrived and headcount |
| `reorder_rules`, `scheduled_purchases` | Your standing purchasing rules and orders still waiting to be placed |
| `rejected`, `bad_decisions` | What was ignored from your last decision because it was not in the form above, and how many of your decisions so far had such a part (five forfeit a head-to-head game) |

## How the world works

- **Demand:** orders arrive every week. **How steady they are differs from world to world:** in some worlds a customer orders about the same every week, in others its orders come in lumps, with quiet weeks and sudden large ones, and a quarter can run well above or below the one before. You are not told which kind of world you are in: read it from your own order history (`demand_history`) and size your stock and your forecast range to it. Rated matches are played on worlds kept on the arena, which are on the whole rougher than the worlds you generate on your laptop, so an agent tuned only on calm local games will run short. Rail customers expect delivery within 2 weeks and charge 0.5% of the order value for each week late. Truck customers expect delivery the same week and cancel after 3 weeks. Rail demand grows each year and peaks around the January–March year-end. Truck demand follows a cycle and dips after commodity shocks.
- **Service:** if a customer's 12-week on-time rate stays below 88% (rail) or 90% (truck), they escalate. If it stays low, they leave for good.
- **Capacity:** each line has a rated weekly output and needs a crew of 50–80. Overtime adds up to 25%. A new line costs 22–33 crore and takes 12–20 weeks to build, then ramps up. Half the cost is paid at the start and half on completion. Once installed, a line costs 0.15% of its price every week (energy, maintenance, indirect staff), whether it runs or not. A line pays back in about a year when it is busy, and never when it stands idle.
  - **Moving a line:** costs 40% of a new one. The old line runs for 4 more weeks, the new one is ready after 14 weeks and then ramps up. Plan stock to bridge the gap.
  - **Opening a site:** 70–80 crore (before inflation) and 26–30 weeks. Sites hold five to eight lines.
- **Breakdowns:** after the first 30 weeks, a major equipment failure can stop the lines of one product at one plant for 3–6 weeks without warning, about once every two years. Products made at only one site (mounting frames and vestibule couplings at the start) are the most exposed. Safety stock or a second site protects you, at a cost.
- **Materials:** steel, aluminium and imported electronic modules, with lead times of 3, 4 and 8 weeks. You pay when you order. Prices are volatile, and the duty on electronics changes with the budget.
- **People:** labour is about 8% of revenue. Annual attrition is 16–28% depending on the town, and rises with a tight labour market and overtime; a wage premium lowers it but is paid to everyone. People who resign keep working through a 4-week notice period. New hires start at 30% productivity and reach full productivity after 16 weeks. Hiring is limited by each town's labour pool, and slows further when a rival is hiring there.
- **Inflation:** costs rise about 4% a year and contract prices 4.5%; wage settlements follow the labour market each April.
- **Customers you lose** move to a competitor, but may invite bids again two to four years later, at a lower price.
- **Workforce:** headcount falls only through attrition and transfers; there is no action to cut staff.
- **Money:** every open plant has weekly fixed costs. Stock costs 0.25% of its value per week to hold. Negative cash is charged 12% interest. Below −200 crore the bank calls in the loan and the game ends. Growth, a forced move and a supplier problem in the same year can push you there.

## How you are ranked

**Teams are ranked only by head-to-head duels in the live arena** (see "The arena" below). Each duel is decided by the company value at the end, using the formula below for both companies. The solo game and its score are your practice ground: use them to develop and test, but they do not count for the ranking.

## Company value

```
score = cash + 0.8 × inventory value + 0.5 × book value of plants and lines + 2 × (EBIT of the last 26 weeks)
```

Insolvency costs an extra 100 crore. The last term values the business you leave behind, so running down stock or starving customers in the final weeks does not pay. Plants and lines count at half their book value, which is what specialised equipment fetches on resale; a line is only worth its full cost if it earns it.

In practice runs, `python -m lineshift score` averages this value over the seeds you choose.

## Skill profile

The game tests several disciplines at once, and good teams rarely excel at all of them. Every run therefore also reports a **skill profile**. It does not change the ranking; it shows where an agent is strong. The replay viewer draws it as a radar chart on the score card.

| Skill | Measured by |
|---|---|
| Forecasting | The way demand planners are measured, on the optional `forecast` you submit at each review for the coming quarter (your average weekly orders per product; the expected value `p50` is what counts). **Accuracy** = 1 − (sum of absolute misses ÷ sum of actual orders), in units, over all products and quarters; **bias** = total forecast ÷ total actual − 1 (positive = forecasting too high). Grade = accuracy (10% off in total = 90). The `p10`–`p90` range is optional: its quantile loss and the share of actuals inside it are reported, not graded. Not graded if you submit none. |
| Procurement | Price paid for materials compared with the average price over the game, and sales lost because material ran out |
| Capacity planning | Share of demand served, including business from customers who left, and how busy the installed lines were |
| Workforce | Sales lost because crews were short, people paid beyond what the lines need, and attrition above 20% a year |
| Customer service | On-time delivery and customers lost |
| Resilience | On-time delivery during and just after disruptions and breakdowns |
| Financial result | EBIT margin over the 20 years (18% earns full marks) |

Procurement compares each order with the average price in the 13 weeks before and after it, so 50 means "bought at the market average". Teams that read the news and time their buying can score well above that.

Grades run from 0 to 100. The bands are a first cut and will be recalibrated on real submissions. `python -m lineshift score` prints the average profile across seeds.

| Agent (8 seeds, round 1, 20 years) | Forecast | Procure | Capacity | Workforce | Service | Resilience | Finance |
|---|---|---|---|---|---|---|---|
| Baseline | 55 | 11 | 2 | 80 | 0 | 68 | 27 |
| Expander | 73 | 22 | 33 | 88 | 75 | 93 | 60 |
| Organisers' reference policy | 80 | 35 | 46 | 84 | 80 | 93 | 84 |

## Shifted quarters

You train on the standard calendar: reviews at weeks 0, 13, 26 and so on, with quarters that end in early April, July, October and January. The hidden evaluation can shift the calendar, so a quarter may end in mid-May instead. The same world then produces different quarterly numbers, and rules tuned to a fixed calendar ("the year-end peak is always in my fourth quarter") stop working. Try it with `--offset 6` or `--offset random`. Your agent always sees `review_offset`, `next_review_week` and the date.

## Head to head

In the head-to-head mode two agents run competing companies in one market:
- **CRS** starts in Faridabad, Pune and Chennai; **SSI** starts with the same lines in Sanand, Hosur and Nagpur. Both may open plants anywhere else, including in each other's towns. Plants, customers and numbers are synthetic.
- The market is twice the solo market, and the two companies start identical: every customer splits its demand 50/50. At each quarterly review a customer moves up to 5 points of its business to the company that served it better that quarter (on-time delivery, and a nearby plant), so one good quarter turns 50/50 into 55/45. A customer always keeps at least 10% with each company. Customers grow over the years, and the total is split by these shares.
- New customers invite bids that both companies can accept; the better supplier for that customer wins.
- Weather hits whoever has a plant in the town. Every town has its own: floods in Chennai and Sanand, landslides near Pune, air-quality bans in Faridabad, cyclones in Visakhapatnam, water shortages in Hosur and heat waves in Nagpur. The inland towns (Sanand, Hosur, Nagpur) stop less often and for a shorter time, but lie further from most customers. Equipment failures are mirrored so both companies suffer alike.
- At each review your agent also sees `market_share` (your share of each customer) and `rival`: the rival's plants and lines, market share, on-time rate and revenue over the last 52 weeks. News of the rival's construction and contract wins arrives in your feed. You never see its plan, stock or cash.

```
python -m lineshift duel --a agent.py:Agent --b lineshift.agents:BaselineAgent --seed 3 --html out/duel.html
python -m lineshift tournament --agents agent.py:Agent,lineshift.agents:BaselineAgent,lineshift.agents.expander:ExpanderAgent --seeds 0-3
```

## The arena

A live server ranks every team by **Elo rating**. Rated matches are played in the automatic runs ([how a rated run works](#how-a-rated-run-works-step-by-step)); how a match is scored and how the rating moves is in [One match = two duels](#one-match--two-duels-with-sides-swapped-highest-total-value-wins). The house agents (six rule-based agents of graded strength) are your practice opponents; they never play rated matches. The arena's page shows ratings, recent form, the matches being played, and recent results with their replays.

## How the competition works

The competition has three phases: the season (practice from your laptop, rated matches from your repository), the code freeze, and the final, which runs your code on our server. **Dates:** launch on 15 December 2026; code freeze on 31 January 2027. The exact dates of the final will be announced later: expect it around mid-February 2027.

### 1. Season: practise from your laptop, get rated from your repository

There are two ways to play in the season. **From your laptop you practise against the house agents; nothing you play there changes the leaderboard. Your rating comes only from the automatic runs** the arena starts in your GitHub repository (see below), where you meet other teams.

| | Practice | Rated |
|---|---|---|
| Where your agent runs | your laptop, or a `LineShift play` run you start by hand | GitHub Actions in your repository, started by the arena |
| Opponent | a house agent | other teams of similar rating |
| How often | as often as you like | up to 3 runs a day |
| Changes the leaderboard | no | yes |
| Shown on the arena page as | "practice, not rated" | a result with your rating change |

**Practice.** Your agent runs on your laptop (the command is in [README.md](../README.md), "Build your agent") or in a `LineShift play` run you start by hand, and plays the **house agents**, a different one each match:
- **Anything goes on your side:** any language or library, your own GPU, AI models, data you prepared, even a person checking the plan. The server only sees your answers. (Not so in the final, which runs your code on our server.)
- Practice matches are played like rated ones (deadlines, the chess clock, take-over, forfeits: see the steps below).
- They are not rated: your rating, games and form do not change, and you never meet another team this way. You get the result, the match log and the replay.
- Rated matches go first: when a round of automatic runs needs a slot, the newest practice match is stopped to make room (your client says so and gets the next free slot). A practice match is also stopped after 45 minutes, and each team gets up to 100 practice matches and 8 hours of practice a day (UTC), whichever comes first; after that your client stops with a message.
- **While your laptop client or a hand-started run is connected, the arena starts no rated runs for your team.** Stop the laptop client with Ctrl+C when you are done. Hand-started runs never count towards the pause for runs that fail to connect.
- **House agents:** six sparring partners of graded strength, from `BaselineAgent` (never builds) to `ChampionAgent`. Their code is in `lineshift/agents/` (`baseline.py`, `expander.py`, `house.py`): read it, run them locally with `python -m lineshift tournament`, and beat them.

**Rated: the automatic runs.** The arena starts your agent itself on GitHub Actions, in your own repository, up to three times a day, against teams of similar rating. **These are the only matches that change your rating**, and the rating from them alone is the ranking that counts for qualification. Your code never leaves your repository. To stop taking part, uninstall the App. The steps of a run are below.
- **Every match is a new world:** no two matches are played on the same scenario, and each rated world is played once only, so nothing learned in one match can be reused in another.
- **Watch the arena:** the arena's web page shows the leaderboard, the matches being played right now (each company's value as the game runs; in a rated match the values are shown with a delay of four game years) and the recent results. Every finished match can be replayed there by anyone in the 3D viewer. The replay shows the two companies side by side: live figures, what each decided at every quarterly review, and a report on the quarter just finished (late orders, lost sales, and each product's forecast against the orders that came). So other teams can watch how your company was run, and you theirs.
- The server records every observation it sent you and every decision you sent back (a decision over 32 KB is noted by its size only). Practice matches' logs and replays are kept for 7 days, rated ones for the whole competition. Download the logs of your own matches with `python -m lineshift connect --server <arena address> --token <team token> --logs match_logs` and replay one with `python -m lineshift check . --log match_logs/<match>.jsonl` to see how your current agent would have decided.

#### How a rated run works, step by step

**1. When your team is called.** The arena looks every few seconds for a new round of automatic runs. Your team can be called when all of these hold:
- your repository is registered and has the organisers' GitHub App;
- you have had fewer than 3 runs today (UTC), and the last one was at least an hour ago;
- your runs are not paused (two runs in a row that did not connect pause them for a day);
- you are not connected from a laptop, not playing, and no connection test of yours is running.

At least two teams must be ready. As in a chess pairing, the teams with the fewest runs today go first, the highest rated of them before the others, and each is paired with a ready team close to its rating, if possible not one of its last three opponents: a round is two teams and one match. The arena then starts the `LineShift play` workflow in both repositories through the GitHub App, and your My team page says "run requested".

**2. On GitHub.** The workflow runs in your repository, on your Actions minutes. It installs `requirements.txt` and starts `python -m lineshift connect` with your `LINESHIFT_TOKEN` secret. The client connects to the arena and says which run and which repository it belongs to.

**3. Gathering.** The round waits up to two minutes for both teams to connect:
- a team whose run does not connect, or cannot be started because of its own setup (App removed, no workflow, wrong permissions), is left out. (When GitHub itself is down, nobody is charged and the run is given back.) My team says why, read from the run's log on GitHub (a wrong token, a failed step, no minutes left, ...). **The failed run counts as one of its 3 runs that day and costs it 2 rating points**, and two in a row pause its runs for a day;
- a client that is out of date (an old `lineshift/` folder in your repository) is sent home, with that reason. From the start of the bankruptcy rule (see 5) this costs 2 rating points, once your team has played a rated match. The current starter pack is on My team;
- if only one team comes, the arena calls in the next ready team closest to its rating (up to two more tries). If none comes, the run ends without a match: it does not count for the team that came, and its rating does not change.

**Stepping away costs too** (from 31 December 2026). A team that gets no rated run at all in a day, while other teams play (its repository or App removed, or a laptop client kept connected all day), loses 6 rating points that day. A rating cannot be kept by not playing. This includes teams that have not finished their setup, so a team that never plays falls below the starting rating of 1200. A new team is not charged for its first 2 days. Failed runs while you are still setting up cost nothing extra.

**4. Playing.** The two teams play one match, and it takes a slot from practice when the arena is full. The match is two games on the same hidden scenario and the same rated world, with the companies swapped:
- the two games run at the same time and in step: neither shows a quarter before the other has reached it;
- each game is 20 years, 80 quarterly decisions, each with a deadline of up to 30 seconds. A missed deadline runs that quarter on your standing rules, a disconnected agent is replaced by the baseline agent, and five decisions in the wrong form forfeit the game.
- **Each game has a chess clock: 20 minutes of thinking time per team** for its 80 decisions (15 seconds on average, at most 30 for any one). Your clock runs only from the moment your agent is asked until it answers (a missed deadline counts in full); waiting for the opponent or for the other game does not count. **The first team to run out of time loses that game**, and a lost game loses the match.
- **The clock keeps the whole run inside the play workflow's 45 minutes.** The two games of a match move in step, and your client answers both side by side: a solver written in C, such as HiGHS or OR-Tools, can work on both at once on GitHub's two cores, while pure Python takes turns, so plan for both decisions of a quarter together within about 15 seconds on average. The final gives the same 20 minutes per game, so an agent that keeps its clock in the season also fits the final.

Your agent is not told which team it plays. On the arena's page a running rated match shows as "Team 1 vs Team 2", and the names appear when it ends.

**5. Result.** The higher total company value over the two games wins the match. Totals within 1% are a draw, and a forfeited game loses the match. **Bankruptcy rule: a company that goes insolvent (cash below −200 crore) forfeits that game**; if both go insolvent in the same week, the values decide. The rule applies to matches started from the date given in the announcements on the arena's page. In the real world, going bankrupt does not make a company the winner, and it should not here either. Each match updates the Elo ratings once. Results and replays appear on the arena's page.

**6. End of the run.** When the match is done, the arena tells your client to stop and the workflow ends. A run takes from about 4 Actions minutes (a fast agent) up to about 45 (both teams at their full clock). The 2,000 free minutes a month cover 3 runs a day at about 20 minutes a run, so a fast agent saves minutes for later in the season.

### 2. Code freeze and verification

To qualify for the final, your agent must run **as code on our server, with no internet**. Build it that way from the start.
- At the code freeze the leaderboard is recorded as it stands. The top 30 teams go to the final and the next 5 are reserves; each gives the organisers the full 40-character commit hash of its repository.
- **To qualify, a team needs at least 20 rated matches, 5 of them in the last 14 days before the freeze.** A rating won early and then kept by not playing does not count; a team below either number is skipped, and the next one moves up.
- **Settle on your agent a few days before the freeze.** Your place at the freeze is the rating your rated matches have earned, and a team gets at most 3 rated runs a day, so a change made in the last hours has no matches behind it and cannot lift your rating. The commit you hand in is the code that plays the final, so hand in the agent you trust most.
- Repository rules: `agent.py` at the top level with a class `Agent`; optionally `requirements.txt` with packages from the allowed list (numpy, scipy, pandas, scikit-learn, statsmodels, pulp, ortools, networkx), optionally pinned with `==`; other files your agent reads (trained models, tables), at most 50 MB in total and 20 MB per file.
- **Randomness is allowed** (for example a forecasting model you trained with some randomness). A fixed random seed still makes your own results easier to compare.
- **No network and no external AI services.** Models must run inside the container from files in your repository.
- **Verification:** we build your commit in the official container and play it through full games: it must play cleanly, with no crashes, no timeouts and nothing outside the repository rules. A team that fails is replaced by the next team on the ranking. Run the same checks yourself with `python -m lineshift check . --container`.

**Check it yourself first, as often as you like,** with `python -m lineshift check .`: it runs the same checks (see "Check it yourself" in [README.md](../README.md)).

### 3. Final: on our server

The 30 finalists' verified commits play a full round robin on our server: every finalist against every other, on several fresh worlds that no team has played, running each company once on each world, in containers. A match is the two games on one world; the higher total company value wins it (1 point; totals within 1% are a draw, half a point each). Finalists are ranked by points, then by their average margin. **This table, not the leaderboard, is the final order**, and it is published in full.

**How your code runs on the server:** every match starts your code as a fresh container with no network, a read-only file system (a small `/tmp` is writable), 2 GB of memory, one CPU, at most 128 processes, no privileges and an unprivileged user. The simulator talks to your agent as JSON over standard input and output (`lineshift/agent_server.py`); anything you print goes to the error log. **Thinking time in the final:** your agent has **20 minutes in total per game** for its 80 quarterly decisions (and `reset`), that is 15 seconds a decision on average, on one CPU. Time is counted per game, so a slow decision can be balanced by fast ones. An agent that uses up its 20 minutes, or hangs or dies, forfeits that game. An exception inside `act` only costs you that quarter: the company runs on with its standing rules. In the season the arena gives 30 seconds per decision instead; plan for the final's average. If you use an optimiser with a time limit, prefer an iteration or node limit to a wall-clock one: a wall-clock limit can give worse decisions on a slower machine.

For offline checks you can still run a fixed round robin between your own versions with `python -m lineshift tournament`.

## Rounds

There is one competition: teams against teams, head to head, under the full rules. On the command line the full rules are `--round 2`. `--round 1`, the default, is a simpler practice setting without the forced line move; some tables in this document were made with it and say so.

The arena plays the full rules from launch: the forced line move is on for both companies (in the second year CRS's pressing-shop lease in Faridabad, SSI's in Sanand, ends and the MRB line must leave before a deadline or be shut with a 25 crore fine), and duels use shifted quarter calendars. The phases (season, code freeze, final) are in [How the competition works](#how-the-competition-works); after the final, the teams present their approach to the jury.

Teams have 1 to 4 members.

### One match = two duels with sides swapped, highest total value wins

The two companies are close but not identical. Their home towns cost the same to run on average, but the towns lie in different places, have room for a different number of lines, and in any one match differ a little in cost. With the same agent on both sides SSI still ends ahead slightly more often than CRS. Every pairing therefore plays two games on the same hidden seed: first agent X runs CRS and agent Y runs SSI, then they swap. Each agent's company values from the two games are added up and **the higher total wins the match** (1); totals within 1% are a draw (0.5). Each agent has run each company once on the same scenario, so the stronger company gives nobody an advantage. The starting conditions of a match also move a little with its hidden seed: starting cash (up to 15% either way), each customer's demand (10%), and each town's wages (5%), fixed costs (8%), hiring pool (20%) and staff turnover (15%), drawn separately for every town. Both games of a match use the same starting conditions, so the comparison stays like for like, but no two matches start from quite the same position: read your starting numbers from `info` and `obs` and do not hard-code them. Elo is updated once per match:

    expected_X = 1 / (1 + 10^((R_Y - R_X) / 400))
    R_X_new    = R_X + K * (match_score_X - expected_X)        K = 40 for the first 20 matches, then 20

Example with K = 20: X is rated 1400, Y 1600, so X is expected to score 0.24.

| Result for X | X's rating | Y's rating |
|---|---|---|
| wins the match | +15.2 | −15.2 |
| draws | +5.2 | −5.2 |
| loses | −4.8 | +4.8 |

Beating a stronger agent earns a lot; a draw against one still earns something; losing to one costs little.

## Reference results

Solo practice scores (seeds 0–7, 20 years):

| Agent | Standard rules | With the forced line move (competition rules) |
|---|---|---|
| `IdleAgent` (does nothing) | −431 cr | −426 cr |
| `BaselineAgent` (never invests) | 2,078 cr | −304 cr |
| `ExpanderAgent` (naive capacity rules) | 10,179 cr | 10,669 cr |
| Organisers' reference policy (not published) | 12,476 cr | 10,792 cr |

Over 20 years, never investing slowly ruins the company, and naive investing leaves value on the table.

Demo arena, from an earlier build of the game (150 rated 20-year duels in 14 minutes on one 14-core laptop; house agents plus two sample teams). It shows what a leaderboard looks like; the numbers are not a target:

| # | Agent | Elo | Games | W-D-L |
|---|---|---|---|---|
| 1 | Reference policy (house) | 1,511 | 47 | 46-1-0 |
| 2 | Naive expander (house) | 1,303 | 48 | 30-1-17 |
| 3 | careful_builder (sample team) | 1,286 | 52 | 29-2-21 |
| 4 | steady_supply (sample team) | 1,117 | 53 | 19-0-34 |
| 5 | Baseline (house) | 1,108 | 59 | 23-2-34 |
| 6 | Idle (house) | 905 | 41 | 0-0-41 |

The reference policy is competent rather than clever: a trend-and-season forecast, lines built only when the forecast needs them, cheapest-site choice, safety stock for single-site products, and buying ahead of rumoured price rises. Strong teams should beat it.
