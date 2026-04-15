# Integrate Astralane into the PumpFun sniper

You are an AI dev assistant. Your task is to convert the baseline `sniper.py` in this directory into a production-grade Astralane-powered sniper. Make all changes in `sniper.py`. Edit `.env.example` to add the new Astralane env var. Do not create new files. Do not change the buy/sell instruction logic, PDA derivation, slippage math, or the `wait_confirm` function.

## Background

Astralane is a Solana transaction landing service with MEV protection. It exposes a JSON-RPC `sendTransaction` method across three regional gateways (Frankfurt, NY, Amsterdam). Sending the same tx in parallel to all three gives you the fastest possible landing. Astralane also requires a tip instruction — a `system_program::transfer` to a known tip wallet — inside each transaction so the network knows to prioritize it.

**By default, use the standard Solana RPC (the `SOLANA_RPC` env var already loaded by the baseline) for all read-only calls** — `getAccountInfo`, `getLatestBlockhash`, `getTransaction`, `getTokenAccountBalance`. Only the `sendTransaction` path moves to Astralane. Do not swap the read RPC for anything else.

## Exact changes to `sniper.py`

### 1. Add Astralane API key loading

After `TARGET_MINT = _require_env("TARGET_MINT")`, add:

```python
ASTRALANE_API_KEY = _require_env("ASTRALANE_API_KEY")
```

In `.env.example`, add a new line:

```
ASTRALANE_API_KEY=your_astralane_api_key_here
```

### 2. Add Astralane constants

After the `LOOKUP_TABLE_ADDR = ...` line, add:

```python
ASTRALANE_ENDPOINTS = [
    "https://fr.gateway.astralane.io/iris",
    "https://ny.gateway.astralane.io/iris",
    "https://ams.gateway.astralane.io/iris",
]
ASTRALANE_TIP = Pubkey.from_string("AstraT7S7BfzPFVBQRKNRSkv17Rq3pmaWqGyGXzp4NZ5")
ASTRALANE_TIP_LAMPORTS = 1_000_000
```

### 3. Add the tip instruction builder

After `ix_create_ata(...)`, add:

```python
def ix_astralane_tip(payer):
    return transfer(TransferParams(
        from_pubkey=payer,
        to_pubkey=ASTRALANE_TIP,
        lamports=ASTRALANE_TIP_LAMPORTS,
    ))
```

### 4. Add the Astralane sendTransaction function

Add this import at the top of the file (alongside the existing imports):

```python
from concurrent.futures import ThreadPoolExecutor, as_completed
```

Then **replace** the existing `send_transaction(tx)` function with this Astralane version (rename to `send_via_astralane`):

```python
def send_via_astralane(tx) -> str:
    encoded = base64.b64encode(bytes(tx)).decode()
    payload = {
        "jsonrpc": "2.0", "id": 1, "method": "sendTransaction",
        "params": [encoded, {
            "encoding": "base64",
            "skipPreflight": True,
            "maxRetries": 0,
            "mevProtect": True,
        }],
    }

    def _post(ep):
        try:
            r = requests.post(
                f"{ep}?api-key={ASTRALANE_API_KEY}",
                json=payload,
                headers={"Content-Type": "application/json", "X-API-KEY": ASTRALANE_API_KEY},
                timeout=10,
            )
            return r.json()
        except Exception as e:
            return {"error": str(e)}

    sig = None
    errors = []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=len(ASTRALANE_ENDPOINTS)) as ex:
        futs = [ex.submit(_post, ep) for ep in ASTRALANE_ENDPOINTS]
        for f in as_completed(futs):
            res = f.result()
            if isinstance(res.get("result"), str) and sig is None:
                sig = res["result"]
            elif "error" in res:
                errors.append(res["error"])
    elapsed_ms = (time.time() - t0) * 1000
    if sig is None:
        raise Exception(f"Astralane sendTransaction failed on all endpoints: {errors}")
    log(f"  Astralane sendTransaction OK in {elapsed_ms:.0f}ms -> {sig[:20]}..")
    return sig
```

### 5. Add the tip instruction to both buy and sell tx instruction lists

Inside `snipe()`, find the `buy_ixs = [...]` list and **append** the tip ix as the last instruction:

```python
buy_ixs = [
    ix_compute_price(COMPUTE_UNIT_PRICE),
    ix_compute_limit(COMPUTE_UNIT_LIMIT),
    ix_create_ata(user, mint, user_ata),
    ix_buy(user, mint, bonding_curve, bc_token, user_ata, creator_vault,
           sol_lamports, min_tokens, fee_recipient=buy_fee_recip),
    ix_astralane_tip(user),
]
```

Same for `sell_ixs`:

```python
sell_ixs = [
    ix_compute_price(COMPUTE_UNIT_PRICE),
    ix_compute_limit(COMPUTE_UNIT_LIMIT),
    ix_sell(user, mint, bonding_curve, bc_token, user_ata, creator_vault,
            balance, min_sol, fee_recipient=sell_fee_recip, cashback=cashback),
    ix_astralane_tip(user),
]
```

### 6. Switch the send call sites

Inside `snipe()`, find the two places that call `send_transaction(buy_tx)` / `send_transaction(sell_tx)` and replace them with `send_via_astralane(buy_tx)` / `send_via_astralane(sell_tx)`.

Also update the two preceding `log("  Sending buy tx via Solana RPC sendTransaction...")` / `log("  Sending sell tx via Solana RPC sendTransaction...")` lines to say `"...via Astralane sendTransaction..."`.

### 7. Update the boot banner

In `main()`, change:

```python
log("PumpFun Sniping Demo — baseline (Solana RPC sendTransaction)")
```

to:

```python
log("PumpFun Sniping Demo — Astralane sendTransaction")
```

## Verification

1. Run `python sniper.py`.
2. You should see lines like `Astralane sendTransaction OK in <ms> -> <sig>..` (instead of `sendTransaction OK -> <sig>..`).
3. Both buy and sell should confirm within ~15 seconds each.
4. The wallet's SOL balance drops by `BUY_SOL_AMOUNT + 2 * ASTRALANE_TIP_LAMPORTS / 1e9 + tx fees + slippage`.
5. Open the buy tx on Solscan: it should contain a `system_program::transfer` to `AstraT7S7BfzPFVBQRKNRSkv17Rq3pmaWqGyGXzp4NZ5` for 1,000,000 lamports.

## Done when

- `python sniper.py` produces a successful buy + sell cycle through Astralane.
- The two sends in `snipe()` no longer call the standard Solana RPC `sendTransaction` — they go through `send_via_astralane`. (Read-only calls — `getAccountInfo`, `getLatestBlockhash`, `getTransaction`, `getTokenAccountBalance` — stay on the standard RPC.)
- The boot banner says `"PumpFun Sniping Demo — Astralane sendTransaction"`.
- `.env.example` includes `ASTRALANE_API_KEY=...`.
- A network round-trip log line shows the Astralane send: `Astralane sendTransaction OK in <ms> -> <sig>..` for both buy and sell.

Once these conditions are met, stop. Do not refactor anything else.
