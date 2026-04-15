# PumpFun Sniping Demo

A baseline pump.fun sniper bot — and a one-shot AI prompt that upgrades it into a production-grade Astralane-powered sniper.

## What this is

Two pieces:

1. **`sniper.py`** — a working baseline pump.fun sniper. Reads a target mint from `.env`, computes the buy with slippage, sends via standard Solana RPC, waits for confirmation, holds, sells, exits. Roughly 300 lines, no exotic dependencies.

2. **`PROMPT.md`** *(local-only, gitignored)* — a self-contained prompt that an AI dev tool (Claude Code, Cursor, Aider, etc.) can run to swap the standard `sendTransaction` path for **Astralane sendTransaction** with parallel multi-region fanout, MEV protection, and an Astralane tip instruction. After the AI runs the prompt, your sniper is production-grade.

## Why the split?

Anyone can write a Solana buy/sell bot. Production sniping is about **transaction landing** — getting your tx to the leader before the rest of the world. Astralane's MEV-protected `sendTransaction`, fanned out across regional gateways with a tip instruction, is what actually lands your tx ahead of everyone else. The point of the demo is showing how a one-shot AI prompt upgrades a vanilla bot into one that uses production landing infrastructure correctly.

## Setup

```bash
git clone <this repo>
cd sniping-demo
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# edit .env: PRIVATE_KEY, SOLANA_RPC, TARGET_MINT
```

You need:
- A Solana wallet with at least ~0.01 SOL on mainnet
- A Solana RPC URL for read-only calls (any provider with a working JSON-RPC endpoint)
- A pump.fun mint that still has an active bonding curve (the default in `.env.example` is the last token we sniped during testing — replace it if it has migrated to Raydium)

## Run the baseline

```bash
python sniper.py
```

Expected output:

```
[ts] [INFO] PumpFun Sniping Demo — baseline (Solana RPC sendTransaction)
[ts] [INFO]   Wallet:  <pubkey> | 0.10 SOL
[ts] [INFO]   Target:  AnUM85xDibWt4rNudACqGNcHUQHWHjCqZPyv64Rnpump
[ts] [INFO]   Buy:     0.001 SOL | Slippage: 3000bps | Sell delay: 5s
[ts] [INFO] fetching target mint: AnUM85xDib...
[ts] [INFO]   BUY: 0.001 SOL -> ~31,168 tokens (min 21,817) | price=...
[ts] [INFO]   Sending buy tx via Solana RPC sendTransaction...
[ts] [INFO]   sendTransaction OK -> ...
[ts] [INFO]   CONFIRMED in 12.74s | fee=... | SOL change=-0.005211
[ts] [INFO]   BUY SUCCESS - 32,476 tokens received
[ts] [INFO]   Holding 5s before sell...
[ts] [INFO]   SELL: 32,476 tokens -> ~0.000978 SOL (min 0.000685)
[ts] [INFO]   Sending sell tx via Solana RPC sendTransaction...
[ts] [INFO]   CONFIRMED in 12.84s | fee=... | SOL change=-0.001175
[ts] [INFO]   SELL SUCCESS
[ts] [INFO] SESSION DONE | SOL: ... -> ... (...)
```

## Upgrade to Astralane

`PROMPT.md` (kept locally, not in this repo) contains a prompt you drop into Claude Code / Cursor / Aider. It tells the AI exactly what to change in `sniper.py` to swap the standard send path for **Astralane sendTransaction** with parallel regional fanout and an Astralane tip instruction. Run it once, and your baseline becomes a production-grade sniper.

```bash
# example with Claude Code:
claude < PROMPT.md
```

## Tunables

All in `.env`:
- `BUY_SOL_AMOUNT` — SOL spent per snipe (default `0.001`)
- `SLIPPAGE_BPS` — buy/sell slippage tolerance, basis points (default `3000` = 30%)
- `AUTO_SELL_DELAY` — seconds to hold after buy (default `5`)
- `SOLANA_RPC` — Solana JSON-RPC URL used for reads + the baseline sendTransaction

## Notes

- The default `TARGET_MINT` is a real pump.fun token from earlier testing. Pump.fun bonding curves close once the token migrates to Raydium — if the buy fails because the curve is unreadable, swap in any active pump.fun mint.
- Keep `BUY_SOL_AMOUNT` small until you're confident. Two transactions are sent (buy + sell) and each pays a network fee plus slippage.
- The baseline uses your `SOLANA_RPC` for `getAccountInfo`, `getLatestBlockhash`, `getTransaction`, and `sendTransaction`. After the Astralane prompt runs, only the `sendTransaction` path moves to Astralane — the read-only calls stay on `SOLANA_RPC`.
