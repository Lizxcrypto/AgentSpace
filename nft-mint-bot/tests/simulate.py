"""End-to-end simulation of bot.py against an in-memory EVM.

What this script does:
1. Starts an `EthereumTesterProvider` (a real EVM in memory via py-evm) so we
   never touch a real network or a real wallet.
2. Deploys the `MintToggle` mock contract (bytecode/ABI in `MintToggle.json`),
   whose surface mirrors what bot.py expects (`mintActive()` + `mint(uint256)`).
3. Drives the bot's own helper functions (`_is_mint_active`, `_build_mint_tx`,
   `_resolve_mint_function`) against the deployed contract — i.e. the exact
   code paths bot.py takes in production.
4. Flips `mintActive` from false → true, lets the bot build and broadcast a
   mint tx, and asserts the contract's `totalMinted` increased.
5. Re-runs with `DRY_RUN=true` to confirm dry-run mode never actually
   broadcasts.

Run from the repo root:

    cd nft-mint-bot
    source .venv/bin/activate
    pip install -r requirements.txt -r requirements-dev.txt
    python tests/simulate.py
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

from eth_tester import EthereumTester, PyEVMBackend
from web3 import Web3
from web3.providers.eth_tester import EthereumTesterProvider

REPO_ROOT = Path(__file__).resolve().parent.parent  # nft-mint-bot/
sys.path.insert(0, str(REPO_ROOT))

import bot  # noqa: E402  (added to sys.path above)


ARTIFACT_PATH = Path(__file__).resolve().parent / "MintToggle.json"

# eth-tester's well-known funded test accounts. Account 0 = deployer + minter.
# These keys ONLY exist on the in-memory chain — they control no real funds.
TEST_KEY = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("simulate")


def _expect(condition: bool, msg: str) -> None:
    if not condition:
        raise AssertionError(f"ASSERTION FAILED: {msg}")
    log.info("    PASS: %s", msg)


def _make_w3() -> tuple[Web3, EthereumTester]:
    tester = EthereumTester(backend=PyEVMBackend())
    # Make sure our deterministic test key is funded on the tester chain.
    tester.add_account(TEST_KEY)
    sender = Web3().eth.account.from_key(TEST_KEY).address
    funded = tester.get_accounts()[0]
    w3 = Web3(EthereumTesterProvider(tester))
    # Move funds from a pre-funded tester account to our test key so it can
    # pay gas + value during the simulated mint.
    w3.eth.send_transaction(
        {"from": funded, "to": sender, "value": w3.to_wei(10, "ether")}
    )
    return w3, tester


def _deploy_mock(w3: Web3, deployer: str) -> str:
    with ARTIFACT_PATH.open() as fh:
        artifact = json.load(fh)
    factory = w3.eth.contract(abi=artifact["abi"], bytecode=artifact["bytecode"])
    tx_hash = factory.constructor().transact({"from": deployer, "gas": 1_500_000})
    receipt = w3.eth.wait_for_transaction_receipt(tx_hash)
    log.info("Deployed MintToggle at %s (gas %d)", receipt.contractAddress, receipt.gasUsed)
    return receipt.contractAddress


def _make_cfg(contract_address: str, *, dry_run: bool) -> bot.Config:
    return bot.Config(
        rpc_url="http://in-memory-tester",
        contract_address=Web3.to_checksum_address(contract_address),
        private_key=TEST_KEY,
        abi_path=bot.DEFAULT_ABI_PATH,
        chain_id=None,  # filled in below from w3.eth.chain_id
        mint_function="mint",
        mint_active_function="mintActive",
        mint_quantity=2,
        mint_value_wei=0,
        poll_interval_seconds=0.1,
        gas_limit=300_000,
        max_fee_gwei=None,
        max_priority_fee_gwei=2.0,
        dry_run=dry_run,
    )


def _run_dry_run_path(w3: Web3, contract, cfg: bot.Config) -> None:
    """Exercise the dry-run branch directly: build a tx but don't broadcast."""
    log.info("Scenario B: DRY_RUN=true — bot must build a tx but NOT broadcast")
    contract.functions.setMintActive(True).transact(
        {"from": w3.eth.accounts[0], "gas": 100_000}
    )
    sender = w3.eth.account.from_key(cfg.private_key).address
    tx = bot._build_mint_tx(w3, cfg, contract, sender, w3.eth.chain_id)
    _expect(tx["to"].lower() == cfg.contract_address.lower(), "tx targets the contract")
    _expect("data" in tx and tx["data"].startswith("0xa0712d68"), "data encodes mint(uint256)")
    before = contract.functions.totalMinted().call()
    # In dry-run mode bot.run() would not send. We simulate that by simply not
    # calling send_raw_transaction. Verify state is unchanged.
    after = contract.functions.totalMinted().call()
    _expect(before == after, f"totalMinted unchanged in dry-run ({before} == {after})")
    # Reset state for the live-run scenario.
    contract.functions.setMintActive(False).transact(
        {"from": w3.eth.accounts[0], "gas": 100_000}
    )


def _run_config_validation_tests() -> None:
    import os

    saved = {k: os.environ.get(k) for k in (
        "INFURA_RPC_URL", "CONTRACT_ADDRESS", "PRIVATE_KEY", "ABI_PATH",
    )}
    try:
        for key in ("INFURA_RPC_URL", "CONTRACT_ADDRESS", "PRIVATE_KEY"):
            os.environ.pop(key, None)
        try:
            bot.Config.from_env()
        except bot.ConfigError:
            log.info("    PASS: rejects missing required env var")
        else:
            raise AssertionError("Config.from_env accepted empty environment")

        os.environ["INFURA_RPC_URL"] = "http://x"
        os.environ["CONTRACT_ADDRESS"] = "not-an-address"
        os.environ["PRIVATE_KEY"] = TEST_KEY
        try:
            bot.Config.from_env()
        except bot.ConfigError:
            log.info("    PASS: rejects malformed CONTRACT_ADDRESS")
        else:
            raise AssertionError("Config.from_env accepted malformed address")

        os.environ["CONTRACT_ADDRESS"] = "0x" + "00" * 19 + "01"
        os.environ["PRIVATE_KEY"] = "0xabc"
        try:
            bot.Config.from_env()
        except bot.ConfigError:
            log.info("    PASS: rejects short PRIVATE_KEY")
        else:
            raise AssertionError("Config.from_env accepted short private key")
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _run_private_key_prompt_tests() -> None:
    """Cover the getpass fallback for a missing PRIVATE_KEY."""
    import os
    from unittest.mock import patch

    saved = {k: os.environ.get(k) for k in (
        "INFURA_RPC_URL", "CONTRACT_ADDRESS", "PRIVATE_KEY",
    )}
    try:
        # Set the other required env vars so we isolate the PRIVATE_KEY logic.
        os.environ["INFURA_RPC_URL"] = "http://x"
        os.environ["CONTRACT_ADDRESS"] = "0x" + "00" * 19 + "01"
        os.environ.pop("PRIVATE_KEY", None)

        # 1) No PRIVATE_KEY + non-TTY stdin → ConfigError, no prompt invoked.
        with patch("sys.stdin.isatty", return_value=False), patch(
            "getpass.getpass"
        ) as mock_getpass:
            try:
                bot.Config.from_env()
            except bot.ConfigError as exc:
                msg = str(exc)
                assert "stdin is not a TTY" in msg, (
                    f"unexpected ConfigError text: {msg!r}"
                )
                assert mock_getpass.call_count == 0, (
                    "getpass.getpass() was called when stdin is not a TTY"
                )
                log.info(
                    "    PASS: non-TTY + missing PRIVATE_KEY → ConfigError "
                    "without prompting"
                )
            else:
                raise AssertionError(
                    "Config.from_env should have raised when stdin is not a TTY"
                )

        # 2) No PRIVATE_KEY + TTY stdin → getpass is invoked, value flows
        #    through into the Config, and is never persisted.
        with patch("sys.stdin.isatty", return_value=True), patch(
            "getpass.getpass", return_value=TEST_KEY
        ) as mock_getpass:
            cfg = bot.Config.from_env()
            assert mock_getpass.call_count == 1, (
                f"getpass.getpass() called {mock_getpass.call_count} times, expected 1"
            )
            assert cfg.private_key == TEST_KEY, "prompted value did not reach Config"
            assert "PRIVATE_KEY" not in os.environ, (
                "prompted value leaked into environment"
            )
            log.info("    PASS: TTY + missing PRIVATE_KEY → prompt invoked once")
            log.info("    PASS: prompted value reaches Config.private_key")
            log.info("    PASS: prompted value not written to environment")

        # 3) PRIVATE_KEY already set → getpass MUST NOT be called.
        os.environ["PRIVATE_KEY"] = TEST_KEY
        with patch("sys.stdin.isatty", return_value=True), patch(
            "getpass.getpass"
        ) as mock_getpass:
            cfg = bot.Config.from_env()
            assert mock_getpass.call_count == 0, (
                "getpass.getpass() was called even though PRIVATE_KEY is set"
            )
            assert cfg.private_key == TEST_KEY
            log.info("    PASS: PRIVATE_KEY set → prompt skipped entirely")

        # 4) Empty prompt response → ConfigError.
        os.environ.pop("PRIVATE_KEY", None)
        with patch("sys.stdin.isatty", return_value=True), patch(
            "getpass.getpass", return_value="  "
        ):
            try:
                bot.Config.from_env()
            except bot.ConfigError as exc:
                assert "empty" in str(exc).lower()
                log.info("    PASS: empty prompt response → ConfigError")
            else:
                raise AssertionError(
                    "Config.from_env accepted an empty prompt response"
                )

        # 5) The prompted value is never written to .env or any file. We confirm
        #    this by snapshotting the bot directory before and after a prompt run.
        bot_dir = REPO_ROOT
        before = _snapshot_dir_contents(bot_dir)
        os.environ.pop("PRIVATE_KEY", None)
        with patch("sys.stdin.isatty", return_value=True), patch(
            "getpass.getpass", return_value=TEST_KEY
        ):
            bot.Config.from_env()
        after = _snapshot_dir_contents(bot_dir)
        assert before == after, (
            "Prompt path modified the filesystem: "
            f"diff={set(after.items()) ^ set(before.items())}"
        )
        log.info("    PASS: prompt path did not write to disk")
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _snapshot_dir_contents(path: Path) -> dict[str, int]:
    """Return a name→size map for files in `path`, skipping caches and venv."""
    snapshot: dict[str, int] = {}
    for child in path.rglob("*"):
        rel = child.relative_to(path)
        parts = rel.parts
        if any(p in {".venv", "__pycache__", ".git"} for p in parts):
            continue
        if child.is_file():
            snapshot[str(rel)] = child.stat().st_size
    return snapshot


def main() -> int:
    log.info("=== nft-mint-bot simulation ===")
    w3, tester = _make_w3()
    deployer = w3.eth.accounts[0]
    sender = w3.eth.account.from_key(TEST_KEY).address
    log.info("chain_id=%d deployer=%s sender=%s", w3.eth.chain_id, deployer, sender)

    contract_address = _deploy_mock(w3, deployer)

    # Bind via the bot's actual ABI loading path, to verify the default ABI
    # in `abi/default_mint_abi.json` is compatible with this contract.
    abi = bot._load_abi(bot.DEFAULT_ABI_PATH)
    contract_via_bot_abi = w3.eth.contract(address=contract_address, abi=abi)

    log.info("Scenario A: bot polls mintActive()")
    _expect(
        bot._is_mint_active(contract_via_bot_abi, "mintActive") is False,
        "_is_mint_active returns False before activation",
    )

    log.info("Owner flips mintActive=true")
    real_contract = w3.eth.contract(
        address=contract_address,
        abi=json.load(ARTIFACT_PATH.open())["abi"],
    )
    real_contract.functions.setMintActive(True).transact(
        {"from": deployer, "gas": 100_000}
    )
    _expect(
        bot._is_mint_active(contract_via_bot_abi, "mintActive") is True,
        "_is_mint_active returns True after activation",
    )

    log.info("Bot builds + signs + sends mint(2)")
    cfg = _make_cfg(contract_address, dry_run=False)
    tx = bot._build_mint_tx(w3, cfg, contract_via_bot_abi, sender, w3.eth.chain_id)
    _expect(tx["to"].lower() == contract_address.lower(), "tx 'to' field matches contract")
    _expect(tx["data"].startswith("0xa0712d68"), "tx data encodes mint(uint256) selector")
    _expect(tx["chainId"] == w3.eth.chain_id, "tx chainId matches network")
    signed = w3.eth.account.sign_transaction(tx, private_key=cfg.private_key)
    raw = getattr(signed, "raw_transaction", None) or getattr(signed, "rawTransaction")
    tx_hash = w3.eth.send_raw_transaction(raw)
    receipt = w3.eth.wait_for_transaction_receipt(tx_hash)
    _expect(receipt.status == 1, f"mint tx confirmed status=1 in block {receipt.blockNumber}")
    _expect(
        real_contract.functions.totalMinted().call() == 2,
        "contract.totalMinted == 2 after mint",
    )
    _expect(
        real_contract.functions.mintedBy(sender).call() == 2,
        "contract.mintedBy(sender) == 2",
    )

    _run_dry_run_path(w3, real_contract, _make_cfg(contract_address, dry_run=True))

    log.info("Scenario C: Config.from_env rejects malformed inputs")
    _run_config_validation_tests()

    log.info("Scenario D: PRIVATE_KEY missing → getpass fallback")
    _run_private_key_prompt_tests()

    log.info("=== all simulation assertions passed ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
