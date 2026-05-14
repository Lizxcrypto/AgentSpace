"""NFT minting bot.

Polls a configurable boolean getter (default: `mintActive`) on an ERC-721/1155
contract via an Infura JSON-RPC endpoint and, the moment it flips true,
broadcasts a mint transaction signed with a private key from the environment.

Configuration is read from environment variables (see .env.example). Nothing
in this file should ever be hardcoded with a key, address, or RPC URL.
"""

from __future__ import annotations

import getpass
import json
import logging
import os
import signal
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from web3 import Web3
from web3.contract import Contract
from web3.exceptions import ContractLogicError, TransactionNotFound
from web3.middleware import ExtraDataToPOAMiddleware

LOG = logging.getLogger("nft_mint_bot")

DEFAULT_ABI_PATH = Path(__file__).resolve().parent / "abi" / "default_mint_abi.json"


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or invalid."""


@dataclass(frozen=True)
class Config:
    rpc_url: str
    contract_address: str
    private_key: str
    abi_path: Path
    chain_id: int | None
    mint_function: str
    mint_active_function: str
    mint_quantity: int
    mint_value_wei: int
    poll_interval_seconds: float
    gas_limit: int | None
    max_fee_gwei: float | None
    max_priority_fee_gwei: float
    dry_run: bool

    @classmethod
    def from_env(cls) -> "Config":
        rpc_url = _required_env("INFURA_RPC_URL")
        contract_address = _required_env("CONTRACT_ADDRESS")
        private_key = _resolve_private_key()

        if not Web3.is_address(contract_address):
            raise ConfigError(
                f"CONTRACT_ADDRESS={contract_address!r} is not a valid address"
            )
        if not private_key.startswith("0x"):
            private_key = "0x" + private_key
        if len(private_key) != 66:
            raise ConfigError("PRIVATE_KEY must be a 32-byte hex string")
        try:
            int(private_key, 16)
        except ValueError as exc:
            raise ConfigError("PRIVATE_KEY is not valid hex") from exc

        abi_path_env = os.getenv("ABI_PATH", "").strip()
        abi_path = Path(abi_path_env).expanduser() if abi_path_env else DEFAULT_ABI_PATH
        if not abi_path.is_file():
            raise ConfigError(f"ABI file not found at {abi_path}")

        return cls(
            rpc_url=rpc_url,
            contract_address=Web3.to_checksum_address(contract_address),
            private_key=private_key,
            abi_path=abi_path,
            chain_id=_optional_int_env("CHAIN_ID"),
            mint_function=os.getenv("MINT_FUNCTION", "mint").strip() or "mint",
            mint_active_function=(
                os.getenv("MINT_ACTIVE_FUNCTION", "mintActive").strip() or "mintActive"
            ),
            mint_quantity=_optional_int_env("MINT_QUANTITY", default=1) or 0,
            mint_value_wei=_optional_int_env("MINT_VALUE_WEI", default=0) or 0,
            poll_interval_seconds=_optional_float_env(
                "POLL_INTERVAL_SECONDS", default=3.0
            )
            or 3.0,
            gas_limit=_optional_int_env("GAS_LIMIT"),
            max_fee_gwei=_optional_float_env("MAX_FEE_GWEI"),
            max_priority_fee_gwei=_optional_float_env(
                "MAX_PRIORITY_FEE_GWEI", default=2.0
            )
            or 2.0,
            dry_run=_bool_env("DRY_RUN", default=False),
        )


def _required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ConfigError(f"Missing required env var: {name}")
    return value


def _resolve_private_key(
    prompt: str = "Enter PRIVATE_KEY (input hidden; not saved to disk): ",
) -> str:
    """Return the private key from the environment, or prompt for it.

    The prompt fallback only triggers when ``PRIVATE_KEY`` is absent/empty AND
    the process is attached to an interactive terminal. In non-interactive
    contexts (systemd, Docker without ``-it``, CI) we raise a ``ConfigError``
    so the operator gets a clear failure instead of a process hanging on a
    prompt no one can answer.

    The value entered at the prompt lives only in memory; it is never written
    to ``.env`` or any other file. The Config object is the only place that
    holds it for the lifetime of the process.
    """
    value = os.getenv("PRIVATE_KEY", "").strip()
    if value:
        return value
    if not sys.stdin.isatty():
        raise ConfigError(
            "Missing required env var: PRIVATE_KEY (and stdin is not a TTY, "
            "so the interactive prompt fallback is disabled)"
        )
    LOG.warning(
        "PRIVATE_KEY not found in environment — prompting securely. "
        "This value will NOT be written to .env or any other file."
    )
    try:
        value = getpass.getpass(prompt).strip()
    except (EOFError, KeyboardInterrupt) as exc:
        raise ConfigError("PRIVATE_KEY prompt cancelled") from exc
    if not value:
        raise ConfigError("PRIVATE_KEY prompt returned an empty value")
    return value


def _optional_int_env(name: str, default: int | None = None) -> int | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc


def _optional_float_env(name: str, default: float | None = None) -> float | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc


def _bool_env(name: str, default: bool = False) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "y", "on"}


def _load_abi(abi_path: Path) -> list[dict[str, Any]]:
    with abi_path.open("r", encoding="utf-8") as fh:
        abi = json.load(fh)
    if not isinstance(abi, list):
        raise ConfigError(f"ABI at {abi_path} must be a JSON array")
    return abi


def _build_web3(cfg: Config) -> Web3:
    w3 = Web3(Web3.HTTPProvider(cfg.rpc_url, request_kwargs={"timeout": 30}))
    # Some Infura networks (e.g. Polygon, BSC, Optimism) include extra fields
    # in block headers that the default middleware rejects. The POA middleware
    # is safe to add for mainnet too -- it just no-ops there.
    w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
    if not w3.is_connected():
        raise ConfigError(f"Cannot reach RPC at {cfg.rpc_url}")
    return w3


def _resolve_mint_function(contract: Contract, name: str, quantity: int):
    """Return a callable bound function for `contract.functions.<name>`.

    Picks the overload that matches the supplied quantity if multiple exist
    (e.g. `mint()` vs `mint(uint256)`).
    """
    try:
        candidates = contract.find_functions_by_name(name)
    except AttributeError:
        # Older web3.py versions: fall back to direct attribute access.
        return contract.functions[name](quantity) if quantity else contract.functions[name]()

    if not candidates:
        raise ConfigError(f"Mint function {name!r} not present in ABI")

    # Pick the variant whose input count matches what we have available.
    desired_inputs = 1 if quantity else 0
    for fn in candidates:
        if len(fn.abi.get("inputs", [])) == desired_inputs:
            return fn(quantity) if desired_inputs else fn()
    # Fall back to the first candidate; the call will fail clearly if the args
    # don't match.
    fn = candidates[0]
    return fn(quantity) if fn.abi.get("inputs") else fn()


def _build_mint_tx(
    w3: Web3,
    cfg: Config,
    contract: Contract,
    sender: str,
    chain_id: int,
) -> dict[str, Any]:
    bound_call = _resolve_mint_function(contract, cfg.mint_function, cfg.mint_quantity)
    tx_params: dict[str, Any] = {
        "from": sender,
        "nonce": w3.eth.get_transaction_count(sender, "pending"),
        "value": cfg.mint_value_wei,
        "chainId": chain_id,
    }

    # EIP-1559 fee fields. If max_fee not configured, derive from the latest base fee.
    priority_fee_wei = w3.to_wei(cfg.max_priority_fee_gwei, "gwei")
    if cfg.max_fee_gwei is not None:
        max_fee_wei = w3.to_wei(cfg.max_fee_gwei, "gwei")
    else:
        latest = w3.eth.get_block("latest")
        base_fee = latest.get("baseFeePerGas")
        if base_fee is None:
            # Legacy chain: fall back to gasPrice.
            tx_params["gasPrice"] = w3.eth.gas_price
            built = bound_call.build_transaction(tx_params)
            built["gasPrice"] = w3.eth.gas_price
            if cfg.gas_limit is not None:
                built["gas"] = cfg.gas_limit
            return built
        max_fee_wei = base_fee * 2 + priority_fee_wei

    tx_params["maxFeePerGas"] = max_fee_wei
    tx_params["maxPriorityFeePerGas"] = priority_fee_wei

    built = bound_call.build_transaction(tx_params)
    if cfg.gas_limit is not None:
        built["gas"] = cfg.gas_limit
    return built


def _is_mint_active(contract: Contract, fn_name: str) -> bool:
    try:
        getter = contract.get_function_by_name(fn_name)
    except AttributeError:
        # Older web3.py versions
        getter = getattr(contract.functions, fn_name)
    except ValueError as exc:
        raise ConfigError(
            f"State getter {fn_name!r} not found on contract ABI"
        ) from exc
    result = getter().call()
    if not isinstance(result, bool):
        raise ConfigError(
            f"{fn_name}() returned {result!r}, expected bool"
        )
    return result


def _wait_for_receipt(w3: Web3, tx_hash: bytes, timeout: float = 600.0):
    """Poll for the receipt; return it or None on timeout."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            return w3.eth.get_transaction_receipt(tx_hash)
        except TransactionNotFound:
            time.sleep(2.0)
    return None


def run(cfg: Config) -> int:
    abi = _load_abi(cfg.abi_path)
    w3 = _build_web3(cfg)

    account = w3.eth.account.from_key(cfg.private_key)
    sender = account.address
    chain_id = cfg.chain_id if cfg.chain_id is not None else w3.eth.chain_id

    contract = w3.eth.contract(address=cfg.contract_address, abi=abi)

    LOG.info(
        "Connected: chain_id=%s sender=%s contract=%s poll=%.2fs dry_run=%s",
        chain_id,
        sender,
        cfg.contract_address,
        cfg.poll_interval_seconds,
        cfg.dry_run,
    )
    LOG.info(
        "Watching %s() — will call %s(%s) value=%d wei when it becomes true",
        cfg.mint_active_function,
        cfg.mint_function,
        cfg.mint_quantity if cfg.mint_quantity else "",
        cfg.mint_value_wei,
    )

    stop = {"flag": False}

    def _handle_signal(signum, _frame):
        LOG.info("Caught signal %s — shutting down after current poll", signum)
        stop["flag"] = True

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    while not stop["flag"]:
        try:
            active = _is_mint_active(contract, cfg.mint_active_function)
        except ContractLogicError as exc:
            LOG.warning("%s() reverted: %s — retrying", cfg.mint_active_function, exc)
            time.sleep(cfg.poll_interval_seconds)
            continue
        except Exception as exc:  # noqa: BLE001 -- log + continue, don't crash
            LOG.warning("RPC error while polling: %s — retrying", exc)
            time.sleep(cfg.poll_interval_seconds)
            continue

        if not active:
            LOG.debug("mintActive=false, sleeping %.2fs", cfg.poll_interval_seconds)
            time.sleep(cfg.poll_interval_seconds)
            continue

        LOG.info("mintActive=true — preparing mint transaction")
        try:
            tx = _build_mint_tx(w3, cfg, contract, sender, chain_id)
        except ContractLogicError as exc:
            LOG.error("Mint tx build reverted (eth_estimateGas): %s", exc)
            return 2

        if cfg.dry_run:
            LOG.info(
                "[DRY_RUN] Would send tx: to=%s value=%s gas=%s maxFee=%s maxPriority=%s data=%s",
                tx.get("to"),
                tx.get("value"),
                tx.get("gas"),
                tx.get("maxFeePerGas") or tx.get("gasPrice"),
                tx.get("maxPriorityFeePerGas"),
                tx.get("data", "")[:74] + "…" if tx.get("data") else "",
            )
            return 0

        signed = w3.eth.account.sign_transaction(tx, private_key=cfg.private_key)
        raw_tx = getattr(signed, "raw_transaction", None) or getattr(signed, "rawTransaction")
        tx_hash = w3.eth.send_raw_transaction(raw_tx)
        LOG.info("Mint tx submitted: %s", tx_hash.hex())

        receipt = _wait_for_receipt(w3, tx_hash)
        if receipt is None:
            LOG.warning("Mint tx %s did not confirm within timeout", tx_hash.hex())
            return 3
        if receipt.status == 1:
            LOG.info(
                "Mint confirmed in block %d (gas used %d)",
                receipt.blockNumber,
                receipt.gasUsed,
            )
            return 0
        LOG.error("Mint tx %s reverted on-chain", tx_hash.hex())
        return 4

    LOG.info("Stopped before mintActive became true")
    return 0


def _configure_logging() -> None:
    level_name = os.getenv("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, level_name, logging.INFO),
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    _configure_logging()
    try:
        cfg = Config.from_env()
    except ConfigError as exc:
        LOG.error("Configuration error: %s", exc)
        return 1
    return run(cfg)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
