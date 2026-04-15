"""PumpFun sniping demo — baseline. Buys + holds + sells a single pump.fun mint via standard Solana RPC sendTransaction."""

import os
import struct
import time
import json
import base64
import requests
from datetime import datetime, timezone

from dotenv import load_dotenv
load_dotenv()

from solders.keypair import Keypair
from solders.pubkey import Pubkey
from solders.system_program import TransferParams, transfer
from solders.instruction import Instruction, AccountMeta
from solders.message import MessageV0
from solders.transaction import VersionedTransaction
from solders.address_lookup_table_account import AddressLookupTableAccount
from solana.rpc.api import Client


def _require_env(name: str) -> str:
    val = os.environ.get(name)
    if not val:
        raise SystemExit(f"missing required env var {name} (set it in .env)")
    return val


PRIVATE_KEY = _require_env("PRIVATE_KEY")
HELIUS_API_KEY = _require_env("HELIUS_API_KEY")
TARGET_MINT = _require_env("TARGET_MINT")

BUY_SOL_AMOUNT = float(os.environ.get("BUY_SOL_AMOUNT", "0.001"))
SLIPPAGE_BPS = int(os.environ.get("SLIPPAGE_BPS", "3000"))
AUTO_SELL_DELAY = int(os.environ.get("AUTO_SELL_DELAY", "5"))

SOLANA_RPC = os.environ.get(
    "SOLANA_RPC",
    f"https://mainnet.helius-rpc.com/?api-key={HELIUS_API_KEY}",
)

PUMPFUN = Pubkey.from_string("6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P")
SYSTEM_PROGRAM = Pubkey.from_string("11111111111111111111111111111111")
TOKEN_2022 = Pubkey.from_string("TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb")
ATA_PROGRAM = Pubkey.from_string("ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL")
COMPUTE_BUDGET = Pubkey.from_string("ComputeBudget111111111111111111111111111111")
FEE_PROGRAM = Pubkey.from_string("pfeeUxB6jkeY1Hxd7CsFCAjcbHA9rWtchMGdZ6VojVZ")
LOOKUP_TABLE_ADDR = Pubkey.from_string("J7tuiJanfndJWHzdLEgxFVwFkdyaryi96tjxwhPgckse")

GLOBAL_CONFIG, _ = Pubkey.find_program_address([b"global"], PUMPFUN)
EVENT_AUTHORITY, _ = Pubkey.find_program_address([b"__event_authority"], PUMPFUN)
GLOBAL_VOL_ACC, _ = Pubkey.find_program_address([b"global_volume_accumulator"], PUMPFUN)
FEE_CONFIG_SEED2 = bytes([1, 86, 224, 246, 147, 102, 90, 207, 68, 219, 21, 104, 191, 23, 91, 170, 81, 137, 203, 151, 245, 210, 255, 59, 101, 93, 43, 182, 253, 109, 24, 176])
FEE_CONFIG, _ = Pubkey.find_program_address([b"fee_config", FEE_CONFIG_SEED2], FEE_PROGRAM)
BUY_FEE_RECIPIENT = Pubkey.from_string("CebN5WGQ4jvEPvsVU4EoHEpgzq1VV7AbicfhtW4xC9iM")
SELL_FEE_RECIPIENT = Pubkey.from_string("62qc2CNXwrYqQScmEdiZFFAnJR262PxWEuNQtxfafNgV")
MAYHEM_FEE_RECIPIENT = Pubkey.from_string("GesfTA3X2arioaHp8bbKdjG9vJtskViWACZoYvxp4twS")

COMPUTE_UNIT_PRICE = 7_547_169
COMPUTE_UNIT_LIMIT = 150_000

BUY_EXACT_SOL_IN_DISC = bytes.fromhex("38fc74089edfcd5f")
SELL_DISC = bytes.fromhex("33e685a4017f83ad")


def log(msg, level="INFO"):
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    print(f"[{ts}] [{level}] {msg}", flush=True)


def derive_bonding_curve(mint):
    pda, _ = Pubkey.find_program_address([b"bonding-curve", bytes(mint)], PUMPFUN)
    return pda

def derive_bc_token_acct(bc, mint):
    pda, _ = Pubkey.find_program_address([bytes(bc), bytes(TOKEN_2022), bytes(mint)], ATA_PROGRAM)
    return pda

def derive_creator_vault(creator):
    pda, _ = Pubkey.find_program_address([b"creator-vault", bytes(creator)], PUMPFUN)
    return pda

def derive_bonding_curve_v2(mint):
    pda, _ = Pubkey.find_program_address([b"bonding-curve-v2", bytes(mint)], PUMPFUN)
    return pda

def derive_user_vol_acc(user):
    pda, _ = Pubkey.find_program_address([b"user_volume_accumulator", bytes(user)], PUMPFUN)
    return pda

def derive_user_ata(owner, mint):
    pda, _ = Pubkey.find_program_address([bytes(owner), bytes(TOKEN_2022), bytes(mint)], ATA_PROGRAM)
    return pda


def get_bonding_curve_info(client, bonding_curve):
    try:
        resp = client.get_account_info(bonding_curve)
        if not resp.value:
            return None
        data = bytes(resp.value.data)
        creator = Pubkey.from_bytes(data[49:81])
        is_mayhem = bool(data[81]) if len(data) > 81 else False
        cashback = bool(data[82]) if len(data) > 82 else False
        return {"creator": creator, "is_mayhem": is_mayhem, "cashback": cashback}
    except Exception:
        return None


def read_curve_reserves(client, bonding_curve):
    try:
        resp = client.get_account_info(bonding_curve)
        if not resp.value:
            return None
        data = bytes(resp.value.data)
        vtr = struct.unpack("<Q", data[8:16])[0]
        vsr = struct.unpack("<Q", data[16:24])[0]
        return {"vtr": vtr, "vsr": vsr}
    except Exception:
        return None


def fetch_lookup_table(client, addr):
    resp = client.get_account_info(addr)
    data = bytes(resp.value.data)
    addrs = []
    for i in range(0, len(data) - 56, 32):
        if 56 + i + 32 <= len(data):
            addrs.append(Pubkey.from_bytes(data[56 + i:56 + i + 32]))
    return AddressLookupTableAccount(key=addr, addresses=addrs)


def ix_compute_price(microlamports):
    return Instruction(COMPUTE_BUDGET, struct.pack("<BQ", 3, microlamports), [])

def ix_compute_limit(units):
    return Instruction(COMPUTE_BUDGET, struct.pack("<BI", 2, units), [])

def ix_create_ata(payer, mint, ata):
    return Instruction(ATA_PROGRAM, bytes([1]), [
        AccountMeta(payer, True, True), AccountMeta(ata, False, True),
        AccountMeta(payer, False, False), AccountMeta(mint, False, False),
        AccountMeta(SYSTEM_PROGRAM, False, False), AccountMeta(TOKEN_2022, False, False),
    ])

def ix_buy(user, mint, bc, bc_token, user_ata, creator_vault, sol_lamports, min_tokens,
           fee_recipient=BUY_FEE_RECIPIENT):
    data = BUY_EXACT_SOL_IN_DISC + struct.pack("<QQ", sol_lamports, min_tokens)
    bc_v2 = derive_bonding_curve_v2(mint)
    accounts = [
        AccountMeta(GLOBAL_CONFIG, False, False),
        AccountMeta(fee_recipient, False, True),
        AccountMeta(mint, False, False),
        AccountMeta(bc, False, True),
        AccountMeta(bc_token, False, True),
        AccountMeta(user_ata, False, True),
        AccountMeta(user, True, True),
        AccountMeta(SYSTEM_PROGRAM, False, False),
        AccountMeta(TOKEN_2022, False, False),
        AccountMeta(creator_vault, False, True),
        AccountMeta(EVENT_AUTHORITY, False, False),
        AccountMeta(PUMPFUN, False, False),
        AccountMeta(GLOBAL_VOL_ACC, False, False),
        AccountMeta(derive_user_vol_acc(user), False, True),
        AccountMeta(FEE_CONFIG, False, False),
        AccountMeta(FEE_PROGRAM, False, False),
        AccountMeta(bc_v2, False, False),
    ]
    return Instruction(PUMPFUN, data, accounts)

def ix_sell(user, mint, bc, bc_token, user_ata, creator_vault, token_amount, min_sol,
            fee_recipient=SELL_FEE_RECIPIENT, cashback=False):
    data = SELL_DISC + struct.pack("<QQ", token_amount, min_sol)
    bc_v2 = derive_bonding_curve_v2(mint)
    accounts = [
        AccountMeta(GLOBAL_CONFIG, False, False),
        AccountMeta(fee_recipient, False, True),
        AccountMeta(mint, False, False),
        AccountMeta(bc, False, True),
        AccountMeta(bc_token, False, True),
        AccountMeta(user_ata, False, True),
        AccountMeta(user, True, True),
        AccountMeta(SYSTEM_PROGRAM, False, False),
        AccountMeta(creator_vault, False, True),
        AccountMeta(TOKEN_2022, False, False),
        AccountMeta(EVENT_AUTHORITY, False, False),
        AccountMeta(PUMPFUN, False, False),
        AccountMeta(FEE_CONFIG, False, False),
        AccountMeta(FEE_PROGRAM, False, False),
    ]
    if cashback:
        accounts.append(AccountMeta(derive_user_vol_acc(user), False, True))
    accounts.append(AccountMeta(bc_v2, False, False))
    return Instruction(PUMPFUN, data, accounts)


def send_transaction(tx) -> str:
    encoded = base64.b64encode(bytes(tx)).decode()
    payload = {
        "jsonrpc": "2.0", "id": 1, "method": "sendTransaction",
        "params": [encoded, {
            "encoding": "base64",
            "skipPreflight": True,
            "maxRetries": 0,
        }],
    }
    r = requests.post(SOLANA_RPC, json=payload, timeout=10)
    data = r.json()
    if "error" in data:
        raise Exception(f"sendTransaction error: {data['error']}")
    return data["result"]


def wait_confirm(sig, timeout=30):
    start = time.time()
    while time.time() - start < timeout:
        try:
            r = requests.post(SOLANA_RPC, json={
                "jsonrpc": "2.0", "id": 1, "method": "getTransaction",
                "params": [sig, {"encoding": "json", "maxSupportedTransactionVersion": 0}],
            }, timeout=3)
            res = r.json().get("result")
            if res:
                elapsed = time.time() - start
                meta = res.get("meta", {})
                if meta.get("err") is None:
                    fee = meta.get("fee", "?")
                    pre = meta.get("preBalances", [])
                    post = meta.get("postBalances", [])
                    delta = (post[0] - pre[0]) if pre and post else 0
                    log(f"  CONFIRMED in {elapsed:.2f}s | fee={fee} | SOL change={delta/1e9:+.6f}")
                    return True
                else:
                    log(f"  TX FAILED in {elapsed:.2f}s | error={json.dumps(meta['err'])}", "ERROR")
                    return False
        except Exception:
            pass
        time.sleep(0.5)
    log(f"  TIMEOUT after {time.time() - start:.1f}s", "ERROR")
    return False


def get_token_balance(client, ata) -> int:
    try:
        return int(client.get_token_account_balance(ata).value.amount)
    except Exception:
        return 0


def snipe(keypair, mint, bonding_curve, client, lookup_table) -> bool:
    user = keypair.pubkey()
    user_ata = derive_user_ata(user, mint)
    bc_token = derive_bc_token_acct(bonding_curve, mint)

    bc_info = get_bonding_curve_info(client, bonding_curve)
    if not bc_info:
        log(f"not sniping {mint}")
        return False
    creator = bc_info["creator"]
    is_mayhem = bc_info["is_mayhem"]
    cashback = bc_info["cashback"]
    creator_vault = derive_creator_vault(creator)
    buy_fee_recip = MAYHEM_FEE_RECIPIENT if is_mayhem else BUY_FEE_RECIPIENT
    sell_fee_recip = MAYHEM_FEE_RECIPIENT if is_mayhem else SELL_FEE_RECIPIENT

    curve = read_curve_reserves(client, bonding_curve)
    if not curve:
        log(f"not sniping {mint}")
        return False

    sol_lamports = int(BUY_SOL_AMOUNT * 1e9)
    vtr, vsr = curve["vtr"], curve["vsr"]
    sol_after_fee = sol_lamports * 99 // 100
    expected = vtr - (vsr * vtr) // (vsr + sol_after_fee)
    min_tokens = expected * (10000 - SLIPPAGE_BPS) // 10000
    price_per_token = BUY_SOL_AMOUNT / (expected / 1e6) if expected > 0 else 0

    log(f"  BUY: {BUY_SOL_AMOUNT} SOL -> ~{expected/1e6:,.2f} tokens (min {min_tokens/1e6:,.2f}) | price={price_per_token:.10f} SOL/token")

    blockhash = client.get_latest_blockhash().value.blockhash

    buy_ixs = [
        ix_compute_price(COMPUTE_UNIT_PRICE),
        ix_compute_limit(COMPUTE_UNIT_LIMIT),
        ix_create_ata(user, mint, user_ata),
        ix_buy(user, mint, bonding_curve, bc_token, user_ata, creator_vault,
               sol_lamports, min_tokens, fee_recipient=buy_fee_recip),
    ]
    msg = MessageV0.try_compile(user, buy_ixs, [lookup_table], blockhash)
    buy_tx = VersionedTransaction(msg, [keypair])

    log("  Sending buy tx via Solana RPC sendTransaction...")
    try:
        sig = send_transaction(buy_tx)
    except Exception as e:
        log(f"  buy send failed: {e}", "ERROR")
        return False
    log(f"  sendTransaction OK -> {sig[:20]}..")

    if not wait_confirm(sig):
        return False

    time.sleep(1)
    balance = get_token_balance(client, user_ata)
    if balance == 0:
        log("  Token balance is 0 after buy", "ERROR")
        return False
    log(f"  BUY SUCCESS - {balance/1e6:,.2f} tokens received")

    if AUTO_SELL_DELAY > 0:
        log(f"  Holding {AUTO_SELL_DELAY}s before sell...")
        time.sleep(AUTO_SELL_DELAY)

        balance = get_token_balance(client, user_ata)
        if balance == 0:
            log("  Tokens gone before sell", "WARN")
            return True

        curve = read_curve_reserves(client, bonding_curve)
        if not curve:
            log("  curve unreadable for sell - keeping tokens", "ERROR")
            return True
        vtr, vsr = curve["vtr"], curve["vsr"]
        exp_sol = (vsr - (vsr * vtr) // (vtr + balance)) * 99 // 100
        min_sol = max(1, exp_sol * (10000 - SLIPPAGE_BPS) // 10000)
        log(f"  SELL: {balance/1e6:,.2f} tokens -> ~{exp_sol/1e9:.6f} SOL (min {min_sol/1e9:.6f})")

        blockhash = client.get_latest_blockhash().value.blockhash
        sell_ixs = [
            ix_compute_price(COMPUTE_UNIT_PRICE),
            ix_compute_limit(COMPUTE_UNIT_LIMIT),
            ix_sell(user, mint, bonding_curve, bc_token, user_ata, creator_vault,
                    balance, min_sol, fee_recipient=sell_fee_recip, cashback=cashback),
        ]
        msg = MessageV0.try_compile(user, sell_ixs, [lookup_table], blockhash)
        sell_tx = VersionedTransaction(msg, [keypair])

        log("  Sending sell tx via Solana RPC sendTransaction...")
        try:
            sell_sig = send_transaction(sell_tx)
        except Exception as e:
            log(f"  sell send failed: {e}", "ERROR")
            return True
        log(f"  sendTransaction OK -> {sell_sig[:20]}..")
        if wait_confirm(sell_sig):
            log("  SELL SUCCESS")
        else:
            log("  SELL FAILED", "ERROR")

    return True


def main():
    log("PumpFun Sniping Demo — baseline (Solana RPC sendTransaction)")
    keypair = Keypair.from_base58_string(PRIVATE_KEY)
    client = Client(SOLANA_RPC)

    sol = client.get_balance(keypair.pubkey()).value
    log(f"  Wallet:  {keypair.pubkey()} | {sol/1e9:.6f} SOL")
    log(f"  Target:  {TARGET_MINT}")
    log(f"  Buy:     {BUY_SOL_AMOUNT} SOL | Slippage: {SLIPPAGE_BPS}bps | Sell delay: {AUTO_SELL_DELAY}s")

    mint = Pubkey.from_string(TARGET_MINT)
    bonding_curve = derive_bonding_curve(mint)
    lookup_table = fetch_lookup_table(client, LOOKUP_TABLE_ADDR)

    log(f"fetching target mint: {mint}")
    snipe(keypair, mint, bonding_curve, client, lookup_table)

    final_sol = client.get_balance(keypair.pubkey()).value
    log("")
    log(f"SESSION DONE | SOL: {sol/1e9:.6f} -> {final_sol/1e9:.6f} ({(final_sol-sol)/1e9:+.6f})")


if __name__ == "__main__":
    main()
