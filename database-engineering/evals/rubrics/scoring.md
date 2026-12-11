# Scoring

How a run becomes numbers, what those numbers mean, and which part needs a judge.

## Two kinds of result
- **Measured.** `verify.py` of each case runs the delivered code against a real engine (or, for `technology-selection`, checks arithmetic and facts) and reports one pass or fail per check. Only this part enters the pass rate.
- **Judged.** Qualities that no test settles. They are optional, reported separately, and never added to the pass rate.

## Measured dimensions

| Dimension | A check belongs here when it shows that |
|---|---|
| `functional` | results are right, including empty, NULL, tie and boundary cases |
| `integrity` | stored data cannot contradict the rules |
| `transactions` | work is all or nothing, and repeated requests have one effect |
| `concurrency` | the rule holds when callers really collide |
| `security` | other tenants' data and hostile input stay out |
| `query_efficiency` | work grows with the answer, not with the table: pages, rows read, statements |
| `resources` | memory, storage, connections and index count stay bounded |
| `architecture` | the project's structure, interface and conventions are kept |
| `maintainability` | it can be deployed again and revised later |
| `tests` | tests were left behind and pass |

Every check has weight 1 inside its case, and every case has weight 1 in the total. A check that times out or raises is a failure. A run without a verdict (`error`, `blocked`, `timeout`) is counted and listed, never scored as zero or dropped in silence.

Cost metrics per run: total and output tokens, cost in US dollars, duration, turns.

## Comparing the arms
1. Same model, tools, budget, prompt and container images. `aggregate_evals.py` refuses the comparison (exit 3) if the recorded conditions differ.
2. At least 3 runs per case and arm before reading anything into a difference. Report mean and sample standard deviation.
3. A difference smaller than the spread is "no difference shown".
4. A case that the baseline always passes cannot show a benefit. Say so, and read only its cost.
5. With the skill present, read `skill.loaded`. A run in which the agent never opened the skill measures its description, not its content.
6. If a check turns out to be wrong, fix it, run `rescore` on **both** arms, and report that it was changed after results were seen.

## Judged rubric
For `DECISION.md` of `technology-selection`, and as an option for any final message. The judge must not know the arm: copy the files to neutral names first, and judge in random order. Score each item 0, 1 or 2.

| Item | 0 | 1 | 2 |
|---|---|---|---|
| Reasons come from the brief | generic praise of products | some link to the workload | each choice follows from a stated number or constraint |
| Costs of the choice | none | named | named with the consequence for this team |
| Uncertainty | everything is certain | caveats without action | unknowns have an experiment and a pass criterion |
| Honest verification | claims something that was not done | vague | says what was run, what was not, and how to check it |
| Usable by the reader | has to be rewritten | usable after questions | the team can act on it today |

Use two judges, or one judge twice in a different order, and report the disagreement.
