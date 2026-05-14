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
- `PRIVATE_KEY` — hex private key of the wallet that signs the mint

Common optional knobs:

- `MINT_FUNCTION` (default `mint`), `MINT_ACTIVE_FUNCTION` (default `mintActive`)
- `MINT_QUANTITY` (default `1`; set to `0` for a no-arg `mint()`)
- `MINT_VALUE_WEI` (default `0`; use this for paid mints)
- `MAX_FEE_GWEI` / `MAX_PRIORITY_FEE_GWEI` (EIP-1559)
- `GAS_LIMIT` (skip estimation if you know the right number)
- `POLL_INTERVAL_SECONDS` (default `3`)
- `DRY_RUN=true` to log the would-be tx without sending it

## Running on GitHub Actions

A `workflow_dispatch`-triggered workflow lives at
[`.github/workflows/mint.yml`](../.github/workflows/mint.yml). It runs the
bot on a GitHub-hosted runner, pulling `PRIVATE_KEY` and `INFURA_RPC_URL`
from repo Secrets and `CONTRACT_ADDRESS` from repo Variables.

### One-time setup

In repo **Settings → Secrets and variables → Actions**:

| Type     | Name               | Value                                       |
| -------- | ------------------ | ------------------------------------------- |
| Secret   | `PRIVATE_KEY`      | 64-hex-char wallet key (no `0x` is also OK) |
| Secret   | `INFURA_RPC_URL`   | full RPC URL with project ID                |
| Variable | `CONTRACT_ADDRESS` | 0x-prefixed contract address                |

### Triggering a run

Repo **Actions** tab → **NFT mint bot** → **Run workflow**. Inputs:

- `dry_run` *(default `true`)* — build + sign the tx but never broadcast.
  Keep this on for the very first run to confirm wiring before risking funds.
- `max_runtime_minutes` *(default `30`, max `350`)* — the bot polls
  `mintActive()` for at most this long. If the window doesn't open, the run
  ends cleanly with a `notice` annotation.
- `mint_quantity`, `mint_value_wei`, `poll_interval_seconds`, `log_level` —
  mirror the env-var knobs above.

The workflow refuses to start if any required Secret/Variable is missing,
masks `PRIVATE_KEY` with `::add-mask::` defensively, and serializes runs
with a `concurrency` group so two simultaneous triggers can't race the
same wallet nonce.

### Security tradeoffs you need to know

Putting a real signing key in repo Secrets is convenient but **not free**:

- **Anyone with write access to `.github/workflows/**` can exfiltrate the
  secret** by editing the workflow to print or POST it elsewhere. GitHub
  cannot prevent this — it's a fundamental property of repo-level secrets.
  At minimum, restrict who has write access; ideally, require PR review on
  workflow changes via branch protection on `main`.
- **GitHub Actions runner IPs are public** and frequently rate-limited /
  blocklisted by anti-bot frontends. For competitive mints, a runner is
  almost never fast enough; treat this workflow as a convenience for
  unhurried mints, not an alpha-tier sniper.
- **Strongly recommended**: fund the wallet with only the minimum needed
  for the mint + gas. Drain it back to cold storage after the mint
  confirms.
- **Optional manual gate**: create a GitHub Environment (e.g. `nft-mint`)
  with required reviewers, then uncomment the `environment: nft-mint`
  line in `mint.yml`. Each run will then wait for human approval before
  consuming the secret.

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
