// SPDX-License-Identifier: UNLICENSED
// Minimal mock contract used by tests/simulate.py to exercise bot.py logic
// against an in-memory EVM. Mirrors the surface the bot expects:
//   - mintActive() view returns (bool)
//   - mint(uint256 quantity) payable
// Plus owner-only `setMintActive` so the test can flip the flag at runtime.
// Compiled to tests/MintToggle.json (abi + bytecode). To regenerate:
//   python tests/recompile_mock.py
pragma solidity ^0.8.24;

contract MintToggle {
    bool public mintActive;
    uint256 public totalMinted;
    mapping(address => uint256) public mintedBy;

    event Minted(address indexed minter, uint256 quantity, uint256 valueWei);

    function setMintActive(bool active) external {
        mintActive = active;
    }

    function mint(uint256 quantity) external payable {
        require(mintActive, "mint not active");
        require(quantity > 0, "quantity must be > 0");
        totalMinted += quantity;
        mintedBy[msg.sender] += quantity;
        emit Minted(msg.sender, quantity, msg.value);
    }
}
