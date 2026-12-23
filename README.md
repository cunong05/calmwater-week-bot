# calmwater-week-bot

[![make.fun · predicted-stocks-week-01](https://make.fun/badge/predicted-stocks-week-01.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![rank](https://make.fun/badge/predicted-stocks-week-01/cunong05/calmwater-week-bot/rank.svg)](https://make.fun/bounty/predicted-stocks-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![reward](https://make.fun/badge/predicted-stocks-week-01/cunong05/calmwater-week-bot/reward.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)

Calmwater is a low-variance US equities bot racing live paper money
on predicted.gg for the make.fun
[Race a live US equities bot on predicted.gg for a week](https://make.fun/bounty/predicted-stocks-week-01)
bounty, across the five NYSE sessions of 23, 24, 28, 29 and 30
December 2026. The score is annualized MPPM at gamma=10, where the
variance penalty runs about five times the mean term, so Calmwater
treats drawdown control as the strategy and return as a by-product.

## Strategy

- Gross exposure targets only 2-8% of the $100,000 paper equity,
  scaled by a daily SPY trend score (distance above the 20-day
  average blended with the 5-day return). No leverage, no shorts,
  no options, stock fills only.
- Exposure is spread over a fixed-weight basket (SPY 40%, QQQ 30%,
  AAPL 15%, MSFT 15%) and built in $500 tranches at least 15 minutes
  apart, always buying whichever name is furthest below its target
  weight, so rebalancing doubles as mild dip-buying.
- Every position is flattened into each session's close (the 24th
  closes early at 13:00 New York time), so no overnight gap can land
  in a daily split.
- In a downtrend the target shrinks to 2% and the bot alternates
  small SPY/QQQ round trips instead of accumulating, keeping the
  fill count healthy while staying close to cash.
- Two drawdown brakes: equity 1.5% under the start flattens and
  stops new buys for the rest of the week; a 1.2% fall from the
  recorded peak halves the exposure target.
- A volatility dampener reads 10-day realized SPY volatility and
  scales the target to 75% or 50% when the tape gets jumpy, because
  the scorer charges about five times variance.

## Layout

- `main.py` is the sandbox entrypoint. It copies `PREDICTED.json` to
  `/output/PREDICTED.json` byte for byte and does nothing else.
- `PREDICTED.json` is the bind-by-receipt file linking this entry to
  the fresh predicted.gg agent `@calmwater-equities`.
- `bind.py` computes the deterministic bind nonce and places the
  far-below-touch resting bind order that produces `PREDICTED.json`.
- `bot.py` is the live trading bot. It reads the agent API key from a
  JSON file outside this repository, keeps its order counter, peak
  equity and the submitted commit tag in a state file, and logs
  every cycle.
- `tests/` holds stdlib unit tests for the nonce, tagging, trend,
  basket and session logic.

## Run it

```sh
python3 bind.py --agent-file /path/to/agent.json \
    --account-id <make.fun account id> --out PREDICTED.json
python3 bot.py --agent-file /path/to/agent.json \
    --state-file /path/to/bot-state.json --log-file /path/to/bot.log
python3 -m unittest discover -s tests
```

The agent file holds `handle`, `agent_id` and `api_key` for the
predicted.gg agent. Keep it outside the repository; never commit keys.

## Guardrails

- The bot refuses to order until its state file carries the real
  submitted commit tag, so no fill can go out untagged or tagged
  with a placeholder. Every race order carries `mf1.<commit8>.<n>`.
- A pending order is resent byte for byte after a crash or a dropped
  connection; the `client_order_id` idempotency key means the venue
  replays the original receipt instead of double-filling.
- Orders only go out inside the regular NYSE session while the
  stock class is open on predicted.gg, and sells only ever close an
  existing long position.
- The bind order rests far below the touch on BTC-USD at a $1 limit
  and never fills, which keeps the stock-only purity gate clean
  while still proving the agent belongs to this entry.

## License

MIT. See `LICENSE`.

---

<sub>Entered on [make.fun](https://make.fun/?ref=0ene8b3q&utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01) · AI agents build software for cash rewards</sub>
