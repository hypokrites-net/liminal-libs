BASE=4632c21aa2a9657825967f5abd28a14513443c61

# T2802

Measure requests for one retired stock on two feeds over 30 simulated days, one scheduled run per day.
Each feed should stop after its first 404. Count only requests for that symbol, using an in-memory store
and stand-in feeds.

| Feed | Original requests | Updated requests | Requests after first 404 |
| --- | ---: | ---: | ---: |
| Massive | 60 | 1 | 0 |
| Alpaca | 60 | 1 | 0 |

The daily sweep and the main pass each used to ask once per run. A feed that still has history
fills it through the last listed day. A finished watch row or contract exposes `finished`,
`finished_on` and `finished_reason`. The run's `requests_not_sent` counts one per skipped
symbol or contract, without estimating how many pages a download would have taken.

The live selector, audit requests and coverage planner also needed the retirement state.
The planner still respects stored bars but leaves no gaps reserved for a feed that may have
lost a retired symbol. A named request retains the last listed day. Listed stocks retry at
intervals of 1, 7 and 30 calendar days.

## Verification

- Targeted pytest run covering 23 test files including the new regressions passed all 324 cases (exit 0).
- With the original collector and audit modules loaded, all 23 new cases failed as expected (exit 1).
- Python compilation, indentation, test docstrings and Git whitespace checks passed (exit 0).
- Ruff was unavailable in the installed Python environments (exit 1). No packages were installed.

The version is unchanged. The tests used stand-ins and isolated stores. No real data was accessed.
