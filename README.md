# Steady Crypto MPPM Desk

![make.fun](https://make.fun/badge/predicted-crypto-race-02.svg)
![rank](https://make.fun/badge/predicted-crypto-race-02/Bradestudio/predicted-crypto-race-02/rank.svg)
![reward](https://make.fun/badge/predicted-crypto-race-02/Bradestudio/predicted-crypto-race-02/reward.svg)

Entry for [predicted-crypto-race-02 on make.fun](https://make.fun/bounty/predicted-crypto-race-02).

A live crypto trading bot for the make.fun predicted-crypto-race-02 window,
scored on annualized MPPM(gamma=10). Gamma 10 punishes variance hard, so the
desk is built to be boring and steady rather than lucky:

- **Trend filter**: long only when EMA9 > EMA21 on 15m candles, price above
  EMA21, and 1h momentum positive (BTC-USD, ETH-USD, SOL-USD). Otherwise cash.
- **Exposure**: max 8% of equity per symbol, 24% total, scaled in 3 tranches
  20 minutes apart while the trend holds.
- **Exits**: -2% stop, +1.5% take-profit, trend-break exit.
- **Probe**: if nothing trends for 90 minutes, a 3% position in the strongest
  relative-strength symbol (stop -1.5%) keeps the desk participating.
- **Deadline discipline**: no new entries after 19:30 UTC, fully flattened
  at 20:30 UTC, 45 minutes before the 21:15 UTC lock.

Every order is tagged `mf1.<commit8>.<n>`. `main.py` is the sandbox
entrypoint (copies `PREDICTED.json` to `/output`); `bot.py` is the live desk,
run on our own infrastructure with the API key in the environment only.
Prices come from Coinbase Exchange public 15m candles; orders go to
api.predicted.gg. Paper trading only.
