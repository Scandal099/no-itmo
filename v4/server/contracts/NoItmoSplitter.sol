// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title NoItmoSplitter — On-chain авто-сплит выручки NO ITMO v4 (API-резерв + личный кошелёк)
/// @notice Деплоится на Base Mainnet (Chain ID 8453, газ ~$0.001, USDC: 0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913)
///         или Polygon/Arbitrum/BSC. Любой входящий USDC/USDT или ETH делится атомарно:
///         apiShareBps (например, 2000 = 20%) -> apiReserveWallet (резерв под OpenRouter / криптокарту),
///         остаток (8000 = 80%)               -> ownerWallet (чистая прибыль владельца).
interface IERC20Minimal {
    function balanceOf(address account) external view returns (uint256);
    function transfer(address to, uint256 value) external returns (bool);
    function transferFrom(address from, address to, uint256 value) external returns (bool);
}

contract NoItmoSplitter {
    uint256 public constant BPS_DENOMINATOR = 10_000;
    uint256 public constant MAX_API_SHARE_BPS = 5_000; // защита: не более 50% на API-резерв

    address public owner;
    address public immutable token;       // USDC на Base: 0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913
    address public apiReserveWallet;      // Кошелёк для пополнения OpenRouter / криптокарты Auto Top-Up
    address public ownerWallet;           // Личный кошелёк прибыли владельца
    uint256 public apiShareBps;           // Доля API в базисных пунктах (2000 = 20%)

    uint256 private _locked = 1;

    event Distributed(address indexed tokenAddress, uint256 totalAmount, uint256 apiAmount, uint256 ownerAmount);
    event NativeDistributed(uint256 totalAmount, uint256 apiAmount, uint256 ownerAmount);
    event WalletsUpdated(address indexed apiReserveWallet, address indexed ownerWallet);
    event ApiShareUpdated(uint256 oldBps, uint256 newBps);
    event OwnershipTransferred(address indexed previousOwner, address indexed newOwner);

    error Unauthorized();
    error ZeroAddress();
    error InvalidShare();
    error NothingToDistribute();
    error Reentrancy();
    error TransferFailed();

    modifier onlyOwner() {
        if (msg.sender != owner) revert Unauthorized();
        _;
    }

    modifier nonReentrant() {
        if (_locked != 1) revert Reentrancy();
        _locked = 2;
        _;
        _locked = 1;
    }

    /// @param _token            Адрес ERC-20 токена (Base USDC: 0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913)
    /// @param _apiReserveWallet Кошелёк под OpenRouter / криптокарту
    /// @param _ownerWallet      Личный кошелёк прибыли
    /// @param _apiShareBps      Доля на API в базисных пунктах (2000 = 20%)
    constructor(
        address _token,
        address _apiReserveWallet,
        address _ownerWallet,
        uint256 _apiShareBps
    ) {
        if (_token == address(0) || _apiReserveWallet == address(0) || _ownerWallet == address(0)) {
            revert ZeroAddress();
        }
        if (_apiShareBps > MAX_API_SHARE_BPS) revert InvalidShare();
        owner = msg.sender;
        token = _token;
        apiReserveWallet = _apiReserveWallet;
        ownerWallet = _ownerWallet;
        apiShareBps = _apiShareBps;
    }

    /// @notice Автоматический сплит всех токенов (USDC/USDT), накопившихся на адресе контракта.
    ///         Вызывается без ограничений сервером NO ITMO (treasury.py) или вручную с любого адреса.
    function distribute() external nonReentrant returns (uint256 apiAmount, uint256 ownerAmount) {
        uint256 bal = IERC20Minimal(token).balanceOf(address(this));
        if (bal == 0) revert NothingToDistribute();
        return _splitERC20(token, bal);
    }

    /// @notice Депозит + мгновенный сплит в одной атомарной транзакции (требует предварительный approve).
    function depositAndSplit(uint256 amount) external nonReentrant returns (uint256 apiAmount, uint256 ownerAmount) {
        if (amount == 0) revert NothingToDistribute();
        _safeTransferFrom(token, msg.sender, address(this), amount);
        return _splitERC20(token, amount);
    }

    /// @notice Сплит любого другого ERC-20 токена, если на контракт прислали не основной токен.
    function distributeOtherToken(address otherToken) external onlyOwner nonReentrant returns (uint256 apiAmount, uint256 ownerAmount) {
        if (otherToken == address(0)) revert ZeroAddress();
        uint256 bal = IERC20Minimal(otherToken).balanceOf(address(this));
        if (bal == 0) revert NothingToDistribute();
        return _splitERC20(otherToken, bal);
    }

    /// @notice Если на контракт прислали нативный ETH/MATIC — делит сразу при поступлении.
    receive() external payable nonReentrant {
        if (msg.value == 0) return;
        uint256 apiAmt = (msg.value * apiShareBps) / BPS_DENOMINATOR;
        uint256 ownerAmt = msg.value - apiAmt;
        if (apiAmt > 0) {
            (bool ok1, ) = apiReserveWallet.call{value: apiAmt}("");
            if (!ok1) revert TransferFailed();
        }
        if (ownerAmt > 0) {
            (bool ok2, ) = ownerWallet.call{value: ownerAmt}("");
            if (!ok2) revert TransferFailed();
        }
        emit NativeDistributed(msg.value, apiAmt, ownerAmt);
    }

    function setWallets(address _apiReserveWallet, address _ownerWallet) external onlyOwner {
        if (_apiReserveWallet == address(0) || _ownerWallet == address(0)) revert ZeroAddress();
        apiReserveWallet = _apiReserveWallet;
        ownerWallet = _ownerWallet;
        emit WalletsUpdated(_apiReserveWallet, _ownerWallet);
    }

    function setApiShareBps(uint256 _apiShareBps) external onlyOwner {
        if (_apiShareBps > MAX_API_SHARE_BPS) revert InvalidShare();
        uint256 old = apiShareBps;
        apiShareBps = _apiShareBps;
        emit ApiShareUpdated(old, _apiShareBps);
    }

    function rescueToken(address anyToken, address to, uint256 amount) external onlyOwner nonReentrant {
        if (anyToken == address(0) || to == address(0)) revert ZeroAddress();
        _safeTransfer(anyToken, to, amount);
    }

    function transferOwnership(address newOwner) external onlyOwner {
        if (newOwner == address(0)) revert ZeroAddress();
        emit OwnershipTransferred(owner, newOwner);
        owner = newOwner;
    }

    function _splitERC20(address tok, uint256 bal) internal returns (uint256 apiAmount, uint256 ownerAmount) {
        apiAmount = (bal * apiShareBps) / BPS_DENOMINATOR;
        ownerAmount = bal - apiAmount;
        if (apiAmount > 0) _safeTransfer(tok, apiReserveWallet, apiAmount);
        if (ownerAmount > 0) _safeTransfer(tok, ownerWallet, ownerAmount);
        emit Distributed(tok, bal, apiAmount, ownerAmount);
    }

    /// @dev Безопасный transfer (поддерживает и нестандартные ERC-20 вроде USDT без bool return).
    function _safeTransfer(address tok, address to, uint256 value) internal {
        (bool ok, bytes memory data) = tok.call(abi.encodeWithSelector(IERC20Minimal.transfer.selector, to, value));
        if (!ok || (data.length > 0 && !abi.decode(data, (bool)))) revert TransferFailed();
    }

    function _safeTransferFrom(address tok, address from, address to, uint256 value) internal {
        (bool ok, bytes memory data) = tok.call(abi.encodeWithSelector(IERC20Minimal.transferFrom.selector, from, to, value));
        if (!ok || (data.length > 0 && !abi.decode(data, (bool)))) revert TransferFailed();
    }
}
