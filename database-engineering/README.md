# database-engineering

An [Agent Skill](https://agentskills.io/specification) that gives a coding agent a working method for persistence: discover, define what must hold, implement, and verify by running it. It comes with references on 10 paradigms and 22 engines, offline checking scripts, and an evaluation suite that runs against real databases.

It covers the whole persistence layer, from choosing a store and modeling data to repositories, transactions, migrations, caching and troubleshooting. It does not depend on a model, language, framework or database.

## Install

Copy or link the `database-engineering` folder into the skills directory of your agent. The folder name has to stay `database-engineering`.

| Agent | Personal | In a repository |
|---|---|---|
| [Claude Code](https://code.claude.com/docs/en/skills) | `~/.claude/skills/` | `.claude/skills/` |
| [Codex](https://developers.openai.com/codex/skills) | `~/.agents/skills/` | `.agents/skills/` |
| [Cursor](https://cursor.com/docs/context/skills) | see its documentation | `.cursor/skills/` |
| [GitHub Copilot](https://docs.github.com/en/copilot/concepts/agents/about-agent-skills) | `~/.copilot/skills/` or `~/.agents/skills/` | `.github/skills/`, `.claude/skills/` or `.agents/skills/` |
| [Gemini CLI](https://geminicli.com/docs/cli/skills/) | `~/.gemini/skills/` or `~/.agents/skills/` | `.gemini/skills/` or `.agents/skills/` |
| [opencode](https://opencode.ai/docs/skills/) | `~/.config/opencode/skills/` or `~/.agents/skills/` | `.opencode/skills/` or `.agents/skills/` |

```bash
git clone https://github.com/igorcalbuquerque/igoralbuquerqueskills.git
mkdir -p ~/.claude/skills
ln -s "$PWD/igoralbuquerqueskills/database-engineering" ~/.claude/skills/database-engineering
```

Restart the agent afterwards. With an agent that has no skill support, ask it to read `database-engineering/SKILL.md` and follow it.

The directories come from each vendor's documentation (checked 2026-12-10). The skill was only run in Claude Code.

## Use

Ask for the task. The agent loads the skill by its description:

- "Add an endpoint that transfers credit between two accounts."
- "This report takes 8 seconds. Make it fast."
- "We need a NOT NULL column on a table with 200 million rows."
- "Model comments and likes in MongoDB."
- "Which database should we use for this?"

`SKILL.md` is about 120 lines. The agent opens other files, or sections of them, only when the task needs them.

## Contents

| Path | What it is |
|---|---|
| `SKILL.md` | Workflow, guardrails, index of references, Definition of Done |
| `references/fundamentals/` | Modeling, transactions, queries, indexes, distribution, security, operations, troubleshooting |
| `references/persistence/` | Patterns, data access, concurrency, outbox and idempotency, pagination and bulk, migrations, caching, testing |
| `references/decisions/` | 15 decision frameworks |
| `references/paradigms/` | 10 paradigms |
| `references/engines/` | 22 engines, with versions, limits and sources |
| `scripts/` | Offline checks and their tests |
| `evals/` | 16 evaluation cases, verifiers and runner |

## Scripts

They read files, never connect to a database, and need Python 3.10+ with [uv](https://docs.astral.sh/uv/) (or the packages named in each script header).

```bash
uv run scripts/analyze_sql.py --engine postgresql queries.sql repository.py
uv run scripts/check_migration.py --engine postgresql --engine-version 16 migrations/0042_add_status.sql
uv run scripts/analyze_plan.py --engine postgresql plan.json --baseline plan-before.json
uv run scripts/validate_skill.py
```

Exit codes: 0 no findings, 1 findings, 2 wrong usage, 3 part of the input was not analyzed. Findings are hints from static analysis, not proof, and a clean result is no guarantee.

## Evaluation

Each case has a prompt, a small project, a `verify.py` that exercises the delivered code, a good solution, and bad solutions that must fail named checks. The runner starts throwaway containers on 127.0.0.1 and removes them.

```bash
evals() { uv run --no-project --with-requirements evals/requirements.txt evals/run_evals.py "$@"; }

# Check the verifiers themselves. Needs Docker, costs nothing.
evals selftest

# Compare with and without the skill. Needs the claude command. Billed.
evals run --out results --model claude-sonnet-5-5 --runs 3
uv run scripts/aggregate_evals.py results --cases evals/cases
```

The agent under test runs commands on your machine with your user's rights, limited by the tool list in `run_evals.py`. Run it where that is acceptable, such as a virtual machine.

`evals/rubrics/scoring.md` explains the scoring and how to read it.

### Status on 2026-12-11

| Part | State |
|---|---|
| Verifiers of all 16 cases | Run. Good solutions pass every check, bad solutions fail the checks they were written to fail |
| Pilot: 3 cases, 2 runs per arm, Claude Sonnet 5.5 | Run on 2026-12-10 |
| 5 harder cases, 3 runs per arm, Claude Sonnet 5.5 | Run three times on 2026-12-11: before a fix, after it, and after trimming the skill |
| The other 8 cases with a model | Not run |

**The only clear benefit is in vector search, and it costs tokens.**

The pilot (`inventory-concurrency`, `safe-migration`, `tenant-isolation`): without the skill the model passed every check. With it, one run of `tenant-isolation` missed one check, and the runs used on average 1.9 times the tokens. The missed check was an index that the agent removed because `check_migration.py` reported it. That advice and `SKILL.md` were corrected before the second measurement. Two checks were relaxed after the baseline was seen, because they refused sound solutions; both arms were scored with the corrected checks.

The first run of the harder cases found three problems. The skill was never loaded for the ClickHouse report. One vector-search run failed 7 of 8 checks, because it read `hnsw.*` settings with `current_setting()` on a fresh connection, where pgvector has not registered them yet. And in both arms the search query lost the HNSW index once the driver prepared it. The description, `SKILL.md` and `references/engines/pgvector.md` were then corrected, with the pgvector behaviour reproduced on PostgreSQL 18 and pgvector 1.0 first.

The fix raised `vector-search` from 88% to 96% and left the other cases at 100% in both arms, but the skill used 1.4 to 4.3 times the tokens. `SKILL.md` was then trimmed: references read in one turn, engine files read by section (`awk` on the level-2 headings, which `validate_skill.py` now checks), paradigm files only for modeling or choosing a store.

After trimming (pass rate of executable checks, mean of 3 runs):

| Case | Without | With | Tokens with / without |
|---|---|---|---|
| booking-schema | 100% | 100% | 1.5x |
| financial-transfers | 100% | 100% | 3.3x |
| redis-cache | 100% | 100% | 1.5x |
| usage-analytics | 100% | 100% | 2.6x |
| vector-search | 88% | 96% | 1.4x |

- The skill was loaded in all 15 runs, and every run read engine files by section.
- Tokens with the skill fell 25% from the previous measurement (2.7 to 2.0 million over 15 runs), to 1.9 times the runs without it.
- `vector-search` is the only case with a gain. Over both measurements after the fix, 5 of 6 runs with the skill kept the index-ordered scan; none of 6 without it did.
- The other cases pass every check in both arms, so they show only the cost. `financial-transfers` costs the most: the skill makes the agent write and race its own tests.

## Limitations

- **Guardrails are instructions.** They reduce mistakes but cannot stop an agent. Give it a read-only role, no production credentials, and a tool policy that asks before it acts.
- **Facts age.** Each engine file names its versions and the date it was checked. Verify limits, prices and defaults for anything newer.
- **How facts were checked.** Key behaviour was run on PostgreSQL, MySQL, SQL Server, Oracle Free, SQLite, MongoDB, Redis, Cassandra, ScyllaDB, Neo4j, Qdrant, Milvus, Elasticsearch, OpenSearch, InfluxDB 3 Core, TimescaleDB and ClickHouse in single-node containers. BigQuery, Snowflake, paid editions, clusters and older versions come from vendor documentation only. DynamoDB and Firestore behaviour in the cloud, such as throttling, was not reproduced.
- **Script coverage differs.** Migration rules are most complete for PostgreSQL and MySQL. Plans are read for PostgreSQL, MySQL and SQLite only.
- **Evaluation cases** were written by the same author as the skill, use Python, and cover 7 engines plus one decision task.

## License

MIT, like the rest of this repository.
