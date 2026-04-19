# Bot Trade Demo

This is a personal trading bot project built to research and execute an `SMC (Smart Money Concepts)` strategy on crypto market data, using the same core logic for both `backtesting` and `live execution`.

The goal of the project is not just to generate buy or sell signals, but to build a trading pipeline that can be validated end to end:

- Entry signals are based on market structure, order blocks, and liquidity behavior.
- Entries are refined with a `multi-timeframe` flow to reduce repainting.
- Stop loss, take profit, and risk sizing are normalized into a clear trade plan.
- Backtest and live execution share the same logic to reduce behavioral drift between research and production use.

![Dashboard](docs/screenshots/image.png)
![Exchange](docs/screenshots/image2.png)

## Strategy Logic

### 1. Market Context Detection

The strategy reads candlestick data and detects key structural events:

- `CHoCH (Change of Character)`: early sign of short-term directional change.
- `BOS (Break of Structure)`: confirmation that structure has continued or clearly broken.
- `Swing High / Swing Low`: used to define structure and opposite-side take-profit targets.

From these events, the bot determines whether the current market context is `bullish` or `bearish` before evaluating entries.

### 2. Order Block Creation and Management

After a structural break is detected, the system creates `Order Blocks` and tags them by the event that activated them:

- `CHoCH-based OB`
- `BOS-based OB`

Order blocks with the same bias can be merged when:

- their price zones overlap
- the break events occur within a small distance of each other

This helps reduce noise and consolidates multiple small zones into a more meaningful reaction area.

### 3. Liquidity Confirmation

Once an order block is active, the bot does not enter immediately. It waits for additional liquidity confirmation after the break:

- `EQH/EQL` is used as evidence that the market has formed a recognizable liquidity area.
- The setup can require a post-break liquidity event before it becomes tradable.

An important detail is that liquidity state is updated bar by bar inside the strategy loop, instead of using future-known status from the full dataset.

### 4. Entry Conditions

Entry happens when price retraces back into the order block zone, typically around the `50%` level of the block.

The bot applies multiple filters before opening a trade:

- valid touch of the OB inside the allowed confirmation window
- optional `FVG`, `IFVG`, or both as confluence
- optional reversal candlestick pattern requirement
- optional simple reversal logic based on wick rejection or displacement
- optional blocking of `CHoCH` setups when the actual entry candle moves against the intended trade under IFVG conditions
- optional requirement for an opposite-side liquidity target before entry

In practice, the strategy does not treat every OB touch as a trade. It scores setups through several confirmation layers to filter out weak entries.

### 5. Multi-Timeframe Execution

The project supports two operating modes:

- `single timeframe`: signal generation and entry happen on the same timeframe
- `multi timeframe`: structure is computed on the signal timeframe, while the actual entry is refined on a smaller entry timeframe

Example:

- `5m` for detecting CHoCH, BOS, and order blocks
- `1m` for locating the first candle that truly touches the zone and satisfies the reversal condition

This design improves entry precision and reduces repainting issues that appear when decisions are made only from larger closed candles.

### 6. Risk Management and Take Profit

Each signal is converted into a `trade plan` containing:

- `entry price`
- `stop loss`
- `take profit`
- `rr_ratio`
- `risk_per_trade`

Take profit can be configured in several ways:

- `fixed RR`
- opposite order block
- opposite swing
- higher-timeframe liquidity
- combination of opposite OB or swing

If no structural target is available, the system can either:

- skip the trade
- or fall back to `fixed RR`

The project also includes a `flex TP risk boost` mechanism, which allows controlled risk scaling when a setup offers better-than-baseline RR.

## Technical Design

### Anti-Lookahead / Anti-Repainting

This is one of the most important parts of the strategy design:

- An order block becomes active only at its `break_index`, when the break is actually known.
- `EQH/EQL`, `FVG`, and `IFVG` are only consumed from their confirmation point onward.
- Zone mitigation is checked using the current bar only, instead of relying on globally precomputed flags.
- In live mode, incomplete candles are dropped to avoid using still-forming data.

This keeps backtest behavior closer to the real decision conditions of live trading.

### Layered Architecture

The project is split into clear responsibility layers:

- `src/strategy/`: strategy and signal-generation logic
- `src/backtest/`: trade simulation, statistics, and report generation
- `src/live/`: live signal scanning and execution helpers
- `src/indicators/`: indicator modules used by the SMC strategy

This makes it possible to evolve the strategy without rewriting the entire backtest engine.

### Performance Optimization

- `Numba JIT` is used for repeated computation paths such as exit simulation and price-array processing.
- Indicator precomputation is separated from the causal runtime loop to preserve realistic logic while keeping execution fast across multiple symbols.

## Technology Stack

- `Python`
- `Pandas`, `NumPy`
- `Numba`
- `YAML` configuration
- terminal dashboard for live monitoring

## Project Structure

```text
src/
├── strategy/      # Core strategy logic (SMC, entry filters, risk logic)
├── indicators/    # CHoCH, BOS, OB, EQH/EQL, FVG, IFVG, swing, ADX, patterns
├── backtest/      # Trade simulation, statistics, report generation
├── live/          # Live signal generation and execution helpers
└── config/        # Runtime configuration
```

## Quick Start

```bash
python -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
pip install -e .

cp src/config/live.ex.yaml src/config/live.yaml
cp src/config/backtest.ex.yaml src/config/backtest.yaml
cp src/config/strategy.ex.yaml src/config/strategy.yaml

python -m src.backtest.main
python -m src.live.run
```

## Short CV Description

`Built a Python-based crypto trading bot implementing Smart Money Concepts (CHoCH/BOS, Order Block, liquidity confirmation, FVG/IFVG) with multi-timeframe entry, anti-lookahead backtesting, and configurable risk management for both research and live trading workflows.`
