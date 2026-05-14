# NFT Mint Bot

A small, dependency-light Python script that watches a smart contract on
Ethereum (or any EVM chain) for a boolean state — by default `mintActive()` —
and the instant it flips to `true`, signs and broadcasts a mint transaction
from a wallet whose private key is loaded from the environment.

> **Operational warning.** Anyone with the `PRIVATE_KEY` controls that wallet.
> Use a fresh / low-balance wallet, keep the value in a `.env` file that is
> never committed (a `.gitignore` for `.env` is included), and prefer
> `DRY_RUN=true` for first runs.

## Layout

```
nft-mint-bot/
├── abi/
│   └── default_mint_abi.json   # minimal ABI: mintActive() + mint() / mint(uint256)
├── bot.py                      # the bot
├── tests/
│   ├── MintToggle.sol          # mock contract source (for transparency)
│   ├── MintToggle.json         # pre-compiled abi + bytecode used by simulate.py
│   ├── recompile_mock.py       # only needed if you modify MintToggle.sol
│   └── simulate.py             # in-memory end-to-end simulation of bot.py
├── requirements.txt            # runtime deps
├── requirements-dev.txt        # adds eth-tester + py-solc-x for simulate.py
├── .env.example
└── README.md
```

## Setup

```bash
cd nft-mint-bot
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# then edit .env and fill in INFURA_RPC_URL, CONTRACT_ADDRESS, PRIVATE_KEY
```

If your contract's ABI is different from the default (e.g. the mint function
has a different name or signature), drop the full ABI JSON somewhere and set
`ABI_PATH=/absolute/path/to/your-abi.json` in `.env`. Update
`MINT_FUNCTION`, `MINT_ACTIVE_FUNCTION`, `MINT_QUANTITY`, and `MINT_VALUE_WEI`
to match.

## Running

```bash
# First, smoke-test without broadcasting:
DRY_RUN=true python bot.py

# When you're confident, run for real:
python bot.py
```

### Simulating without touching a real chain

`tests/simulate.py` spins up an in-memory EVM via `eth-tester`/`py-evm`,
deploys a mock contract that mimics the surface this bot expects, and drives
`bot.py`'s real logic against it. Useful for confirming everything works with
zero risk before pointing the bot at a real wallet.

```bash
pip install -r requirements-dev.txt
python tests/simulate.py
```

The script exercises the live-broadcast path, the dry-run path, and config
validation. A clean run prints `=== all simulation assertions passed ===`.

The bot logs every poll cycle at `DEBUG` level — set `LOG_LEVEL=DEBUG` if you
want to watch it tick. At `INFO` level (the default) it only logs state
transitions, errors, and the mint result.

Exit codes:

| Code | Meaning                                                  |
| ---- | -------------------------------------------------------- |
| 0    | mint confirmed (or dry-run completed, or stopped early)  |
| 1    | configuration error (missing env var, bad address, etc.) |
| 2    | mint tx reverted at `eth_estimateGas` time               |
| 3    | mint tx submitted but didn't confirm before the timeout  |
| 4    | mint tx submitted and confirmed but reverted on-chain    |

## Environment variables

See [`.env.example`](./.env.example) for the full list with comments. Required:

- `INFURA_RPC_URL` — your JSON-RPC endpoint (Infura, Alchemy, your own node…)
- `CONTRACT_ADDRESS` — the NFT contract
- `PRIVATE_KEY` — hex private key of the wallet that signs the mint.
  **If this is left blank in `.env` (or unset), the bot will prompt you for
  it securely at startup via `getpass` (hidden input, kept in memory only,
  never written to any file).** The prompt is skipped in non-interactive
  contexts so e.g. systemd / Docker runs fail loudly instead of hanging.

Common optional knobs:

- `MINT_FUNCTION` (default `mint`), `MINT_ACTIVE_FUNCTION` (default `mintActive`)
- `MINT_QUANTITY` (default `1`; set to `0` for a no-arg `mint()`)
- `MINT_VALUE_WEI` (default `0`; use this for paid mints)
- `MAX_FEE_GWEI` / `MAX_PRIORITY_FEE_GWEI` (EIP-1559)
- `GAS_LIMIT` (skip estimation if you know the right number)
- `POLL_INTERVAL_SECONDS` (default `3`)
- `DRY_RUN=true` to log the would-be tx without sending it

## How it works

1. Loads config from environment / `.env`.
2. Connects to the RPC, derives the sender from `PRIVATE_KEY`, attaches the
   contract ABI.
3. Calls `mintActive()` every `POLL_INTERVAL_SECONDS`. RPC errors are logged
   and retried (the loop never crashes on transient failures).
4. As soon as it returns `true`, builds a mint transaction:
   - estimates gas from the node (or uses `GAS_LIMIT`),
   - uses EIP-1559 fee fields when the chain supports them, otherwise falls
     back to legacy `gasPrice`,
   - signs locally with `PRIVATE_KEY` (the key never leaves the process).
5. Sends the raw transaction, waits up to 10 minutes for a receipt, and logs
   the result.

`SIGINT` / `SIGTERM` cleanly exit between polls.
