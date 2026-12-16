from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .config import (
    DEFAULT_CHAIN_ID,
    DEFAULT_CONTRACT_ADDRESS,
    DEFAULT_USDC_ADDRESS,
    DEFAULT_USDC_DECIMALS,
)


# Hard limit enforced by the contract (MAX_RECIPIENTS).
MAX_RECIPIENTS = 200
# Fee basis points denominator used by the contract: fee = amount * feeBps / 10000.
BPS_DENOMINATOR = 10000

# Gas policy: estimate * 1.5, or a conservative floor if estimation fails.
GAS_MULTIPLIER_NUM = 3
GAS_MULTIPLIER_DEN = 2
APPROVE_GAS_FLOOR = 100_000
SPRAY_GAS_BASE = 120_000
SPRAY_GAS_PER_RECIPIENT = 65_000

ZERO_ADDRESS = '0x' + '0' * 40
_ADDRESS_RE = re.compile(r'^0x[0-9a-fA-F]{40}$')


# Minimal ABI for the Sourcify-verified SprayContract on peaq (solc 0.8.20).
_RECIPIENT_TUPLE = {
    'name': 'recipients',
    'type': 'tuple[]',
    'internalType': 'struct SprayContract.Recipient[]',
    'components': [
        {'name': 'recipient', 'type': 'address', 'internalType': 'address payable'},
        {'name': 'amount', 'type': 'uint256', 'internalType': 'uint256'},
    ],
}

SPRAAY_ABI: List[Dict[str, Any]] = [
    {
        'type': 'function', 'name': 'sprayETH', 'stateMutability': 'payable',
        'inputs': [_RECIPIENT_TUPLE], 'outputs': [],
    },
    {
        'type': 'function', 'name': 'sprayToken', 'stateMutability': 'nonpayable',
        'inputs': [{'name': 'token', 'type': 'address'}, _RECIPIENT_TUPLE], 'outputs': [],
    },
    {
        'type': 'function', 'name': 'sprayEqual', 'stateMutability': 'payable',
        'inputs': [
            {'name': 'token', 'type': 'address'},
            {'name': 'recipients', 'type': 'address[]', 'internalType': 'address payable[]'},
            {'name': 'amountPerRecipient', 'type': 'uint256'},
        ],
        'outputs': [],
    },
    {
        'type': 'function', 'name': 'calculateFee', 'stateMutability': 'view',
        'inputs': [{'name': 'amount', 'type': 'uint256'}],
        'outputs': [{'name': '', 'type': 'uint256'}],
    },
    {
        'type': 'function', 'name': 'calculateTotalCost', 'stateMutability': 'view',
        'inputs': [{'name': 'totalAmount', 'type': 'uint256'}],
        'outputs': [{'name': '', 'type': 'uint256'}],
    },
    {
        'type': 'function', 'name': 'feeBps', 'stateMutability': 'view',
        'inputs': [], 'outputs': [{'name': '', 'type': 'uint256'}],
    },
    {
        'type': 'function', 'name': 'paused', 'stateMutability': 'view',
        'inputs': [], 'outputs': [{'name': '', 'type': 'bool'}],
    },
    {
        'type': 'function', 'name': 'owner', 'stateMutability': 'view',
        'inputs': [], 'outputs': [{'name': '', 'type': 'address'}],
    },
    {'type': 'error', 'name': 'EnforcedPause', 'inputs': []},
    {
        'type': 'error', 'name': 'SafeERC20FailedOperation',
        'inputs': [{'name': 'token', 'type': 'address'}],
    },
]

ERC20_ABI: List[Dict[str, Any]] = [
    {
        'type': 'function', 'name': 'balanceOf', 'stateMutability': 'view',
        'inputs': [{'name': 'account', 'type': 'address'}],
        'outputs': [{'name': '', 'type': 'uint256'}],
    },
    {
        'type': 'function', 'name': 'allowance', 'stateMutability': 'view',
        'inputs': [{'name': 'owner', 'type': 'address'}, {'name': 'spender', 'type': 'address'}],
        'outputs': [{'name': '', 'type': 'uint256'}],
    },
    {
        'type': 'function', 'name': 'approve', 'stateMutability': 'nonpayable',
        'inputs': [{'name': 'spender', 'type': 'address'}, {'name': 'value', 'type': 'uint256'}],
        'outputs': [{'name': '', 'type': 'bool'}],
    },
    {
        'type': 'function', 'name': 'decimals', 'stateMutability': 'view',
        'inputs': [], 'outputs': [{'name': '', 'type': 'uint8'}],
    },
]


@dataclass(frozen=True)
class SpraayResult:
    ok: bool
    data: Dict[str, Any]
    error: str


class SpraayValidationError(ValueError):
    """Raised when a settlement request is rejected before touching the chain."""


# ---------------------------------------------------------------------------
# Pure helpers (no web3 required)
# ---------------------------------------------------------------------------

def is_address(value: Any) -> bool:
    return isinstance(value, str) and bool(_ADDRESS_RE.match(value.strip()))


def parse_amount(value: Any, decimals: int) -> int:
    """Convert a human decimal amount (e.g. "1.25") into base units. Must be > 0."""
    if isinstance(value, bool) or value is None:
        raise SpraayValidationError(f'invalid amount: {value!r}')
    text = str(value).strip()
    try:
        dec = Decimal(text)
    except (InvalidOperation, ValueError):
        raise SpraayValidationError(f'invalid amount: {value!r}') from None
    if not dec.is_finite():
        raise SpraayValidationError(f'invalid amount: {value!r}')
    if dec <= 0:
        raise SpraayValidationError(f'amount must be greater than zero: {value!r}')
    scaled = dec.scaleb(decimals)
    if scaled != scaled.to_integral_value():
        raise SpraayValidationError(f'amount {value!r} has more than {decimals} decimal places')
    return int(scaled)


def format_amount(raw: int, decimals: int) -> str:
    """Convert base units into a human decimal string (no trailing zeros)."""
    dec = Decimal(int(raw)).scaleb(-decimals)
    text = format(dec, 'f')
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return text or '0'


def calculate_fee(amount: int, fee_bps: int) -> int:
    """Mirror of SprayContract.calculateFee: (amount * feeBps) / 10000 (floor)."""
    return (int(amount) * int(fee_bps)) // BPS_DENOMINATOR


def calculate_total_cost(amount: int, fee_bps: int) -> int:
    """Mirror of SprayContract.calculateTotalCost: amount + fee (fee is charged on top)."""
    return int(amount) + calculate_fee(amount, fee_bps)


def validate_recipients(addresses: Sequence[str], amounts: Sequence[int]) -> None:
    """Validate a batch before it reaches the chain (mirrors and tightens contract checks)."""
    if len(addresses) != len(amounts):
        raise SpraayValidationError('recipients and amounts length mismatch')
    if not addresses:
        raise SpraayValidationError('at least one recipient is required')
    if len(addresses) > MAX_RECIPIENTS:
        raise SpraayValidationError(
            f'too many recipients: {len(addresses)} (max {MAX_RECIPIENTS})'
        )
    seen = set()
    for addr, amount in zip(addresses, amounts):
        if not is_address(addr):
            raise SpraayValidationError(f'invalid recipient address: {addr!r}')
        key = addr.strip().lower()
        if key == ZERO_ADDRESS:
            raise SpraayValidationError('zero address is not a valid recipient')
        if key in seen:
            raise SpraayValidationError(f'duplicate recipient: {addr}')
        seen.add(key)
        if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
            raise SpraayValidationError(f'amount for {addr} must be greater than zero')


def parse_recipients_json(text: str) -> Tuple[List[str], List[str]]:
    """
    Parse `[{"address": "0x..", "amount": "1.25"}, ...]` into (addresses, human amounts).

    Amounts are converted to base units by the client once the token decimals are known.
    """
    try:
        data = json.loads(text or '')
    except Exception as e:
        raise SpraayValidationError(f'recipients_json is not valid JSON: {e}') from None
    if not isinstance(data, list):
        raise SpraayValidationError('recipients_json must be a JSON array')
    addresses: List[str] = []
    amounts: List[str] = []
    for i, item in enumerate(data):
        if not isinstance(item, dict):
            raise SpraayValidationError(f'recipients_json[{i}] must be an object with address and amount')
        if 'amount' not in item or isinstance(item.get('amount'), bool) or item.get('amount') is None:
            raise SpraayValidationError(f'recipients_json[{i}] is missing amount')
        addresses.append(str(item.get('address') or '').strip())
        amounts.append(str(item.get('amount')).strip())
    return addresses, amounts


def parse_address_list_json(text: str) -> List[str]:
    """Parse `["0x..", "0x.."]` into a list of address strings."""
    try:
        data = json.loads(text or '')
    except Exception as e:
        raise SpraayValidationError(f'recipients_json is not valid JSON: {e}') from None
    if not isinstance(data, list) or not all(isinstance(a, str) for a in data):
        raise SpraayValidationError('recipients_json must be a JSON array of address strings')
    return [a.strip() for a in data]


def buffered_gas(estimate: Optional[int], floor: int) -> int:
    """Apply the 1.5x safety multiplier, falling back to `floor` if estimation failed."""
    if not estimate or estimate <= 0:
        return int(floor)
    return -(-int(estimate) * GAS_MULTIPLIER_NUM // GAS_MULTIPLIER_DEN)


def spray_gas_floor(recipient_count: int) -> int:
    return SPRAY_GAS_BASE + SPRAY_GAS_PER_RECIPIENT * int(recipient_count)


def _require_web3():
    try:
        from web3 import Web3  # type: ignore
    except Exception as exc:
        raise RuntimeError('web3>=6.0.0 is required for peaq_ros2_spraay') from exc
    return Web3


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------

class SpraayClient:
    """
    web3.py client for the Spraay batch settlement contract on peaq EVM.

    Safety behaviors:
    - Fee basis points are read live from the contract (never hardcoded).
    - paused() is checked before any settlement.
    - ERC-20 approval is bounded to calculateTotalCost(total) (never unlimited).
    - Settlement is simulated with eth_call before broadcasting.
    - Gas = estimate * 1.5, with a floor fallback when estimation fails.
    - effectiveGasPrice falls back to the submitted gasPrice (peaq may omit it).
    """

    SPRAAY_CONTRACT = DEFAULT_CONTRACT_ADDRESS
    USDC_ON_PEAQ = DEFAULT_USDC_ADDRESS
    PEAQ_CHAIN_ID = DEFAULT_CHAIN_ID

    def __init__(
        self,
        *,
        rpc_url: str,
        private_key: str = '',
        contract_address: str = DEFAULT_CONTRACT_ADDRESS,
        usdc_address: str = DEFAULT_USDC_ADDRESS,
        usdc_decimals: int = DEFAULT_USDC_DECIMALS,
        chain_id: int = DEFAULT_CHAIN_ID,
        receipt_timeout_sec: float = 180.0,
        web3: Any = None,
    ) -> None:
        self._rpc_url = rpc_url
        self._private_key = private_key or ''
        self._contract_address = contract_address or DEFAULT_CONTRACT_ADDRESS
        self._usdc_address = usdc_address or DEFAULT_USDC_ADDRESS
        self._usdc_decimals = int(usdc_decimals)
        self._chain_id = int(chain_id)
        self._receipt_timeout_sec = receipt_timeout_sec
        self._w3 = web3

    # -- plumbing -----------------------------------------------------------

    @property
    def w3(self):
        if self._w3 is None:
            if not self._rpc_url:
                raise RuntimeError('spraay.evm.rpc_url is not configured')
            Web3 = _require_web3()
            self._w3 = Web3(Web3.HTTPProvider(self._rpc_url, request_kwargs={'timeout': 30}))
        return self._w3

    @property
    def has_signer(self) -> bool:
        return bool(self._private_key)

    @staticmethod
    def _checksum(address: str) -> str:
        Web3 = _require_web3()
        addr = (address or '').strip()
        if not is_address(addr):
            raise SpraayValidationError(f'invalid address: {address!r}')
        body = addr[2:]
        checksummed = Web3.to_checksum_address(addr.lower())
        # Mixed-case input must carry a valid EIP-55 checksum (catches typos).
        if body != body.lower() and body != body.upper() and addr != checksummed:
            raise SpraayValidationError(f'address has an invalid checksum: {address!r}')
        return checksummed

    def _load_account(self):
        if not self._private_key:
            raise RuntimeError('No signing key configured (set env PEAQ_SPRAAY_PRIVATE_KEY)')
        from eth_account import Account  # type: ignore

        return Account.from_key(self._private_key)

    def signer_address(self) -> str:
        return str(self._load_account().address)

    def _spraay(self):
        return self.w3.eth.contract(address=self._checksum(self._contract_address), abi=SPRAAY_ABI)

    def _erc20(self, token: str):
        return self.w3.eth.contract(address=self._checksum(token), abi=ERC20_ABI)

    def _resolve_token(self, token: str) -> Tuple[str, int]:
        token = (token or '').strip() or self._usdc_address
        checksummed = self._checksum(token)
        if checksummed.lower() == ZERO_ADDRESS:
            raise SpraayValidationError('token must be an ERC-20 address (native PEAQ is not supported here)')
        if checksummed.lower() == self._usdc_address.lower():
            return checksummed, self._usdc_decimals
        return checksummed, int(self._erc20(checksummed).functions.decimals().call())

    def _estimate_gas(self, fn, sender: str, floor: int) -> int:
        try:
            est = int(fn.estimate_gas({'from': sender}))
        except Exception:
            est = 0
        return buffered_gas(est, floor)

    def _send(self, fn, account, *, nonce: int, gas_price: int, floor: int):
        gas = self._estimate_gas(fn, account.address, floor)
        tx = fn.build_transaction({
            'from': account.address,
            'nonce': nonce,
            'chainId': self._chain_id,
            'gas': gas,
            'gasPrice': gas_price,
        })
        signed = account.sign_transaction(tx)
        raw = getattr(signed, 'raw_transaction', None) or getattr(signed, 'rawTransaction')
        tx_hash = self.w3.eth.send_raw_transaction(raw)
        receipt = self.w3.eth.wait_for_transaction_receipt(tx_hash, timeout=self._receipt_timeout_sec)
        return _hex(tx_hash), receipt, gas_price

    # -- read-only ----------------------------------------------------------

    def get_contract_info(self) -> SpraayResult:
        try:
            spraay = self._spraay()
            data = {
                'contract_address': str(spraay.address),
                'fee_bps': int(spraay.functions.feeBps().call()),
                'paused': bool(spraay.functions.paused().call()),
                'owner': str(spraay.functions.owner().call()),
                'usdc_address': self._checksum(self._usdc_address),
                'chain_id': self._chain_id,
            }
            return SpraayResult(ok=True, data=data, error='')
        except Exception as e:  # noqa: BLE001
            return SpraayResult(ok=False, data={}, error=_err(e))

    def estimate_fee(self, total_amount: str) -> SpraayResult:
        """Estimate fee for a human-decimal USDC total using live contract state."""
        try:
            raw = parse_amount(total_amount, self._usdc_decimals)
            spraay = self._spraay()
            fee_bps = int(spraay.functions.feeBps().call())
            fee = int(spraay.functions.calculateFee(raw).call())
            total = int(spraay.functions.calculateTotalCost(raw).call())
            data = {
                'fee_bps': fee_bps,
                'amount_raw': str(raw),
                'fee_raw': str(fee),
                'total_with_fee_raw': str(total),
                'fee_amount': format_amount(fee, self._usdc_decimals),
                'total_with_fee': format_amount(total, self._usdc_decimals),
            }
            return SpraayResult(ok=True, data=data, error='')
        except Exception as e:  # noqa: BLE001
            return SpraayResult(ok=False, data={}, error=_err(e))

    # -- settlement ---------------------------------------------------------

    def batch_settle(
        self,
        token: str,
        recipients: Sequence[str],
        amounts: Sequence[Any],
        *,
        from_address: str = '',
        dry_run: bool = False,
    ) -> SpraayResult:
        """Pay each recipient its own amount (human decimals) in one sprayToken call."""
        try:
            token_addr, decimals = self._resolve_token(token)
            raw_amounts = [parse_amount(a, decimals) for a in amounts]
            validate_recipients(list(recipients), raw_amounts)
            checksummed = [self._checksum(a) for a in recipients]
            fn = self._spraay().functions.sprayToken(
                token_addr, [(a, amt) for a, amt in zip(checksummed, raw_amounts)]
            )
            return self._settle(
                fn=fn, token=token_addr, decimals=decimals, recipients=checksummed,
                raw_amounts=raw_amounts, from_address=from_address, dry_run=dry_run, mode='sprayToken',
            )
        except Exception as e:  # noqa: BLE001
            return SpraayResult(ok=False, data={}, error=_err(e))

    def batch_settle_equal(
        self,
        token: str,
        recipients: Sequence[str],
        amount_per: Any,
        *,
        from_address: str = '',
        dry_run: bool = False,
    ) -> SpraayResult:
        """Pay every recipient the same amount (human decimals) in one sprayEqual call."""
        try:
            token_addr, decimals = self._resolve_token(token)
            raw_per = parse_amount(amount_per, decimals)
            raw_amounts = [raw_per] * len(recipients)
            validate_recipients(list(recipients), raw_amounts)
            checksummed = [self._checksum(a) for a in recipients]
            fn = self._spraay().functions.sprayEqual(token_addr, checksummed, raw_per)
            return self._settle(
                fn=fn, token=token_addr, decimals=decimals, recipients=checksummed,
                raw_amounts=raw_amounts, from_address=from_address, dry_run=dry_run, mode='sprayEqual',
            )
        except Exception as e:  # noqa: BLE001
            return SpraayResult(ok=False, data={}, error=_err(e))

    def _settle(
        self,
        *,
        fn,
        token: str,
        decimals: int,
        recipients: List[str],
        raw_amounts: List[int],
        from_address: str,
        dry_run: bool,
        mode: str,
    ) -> SpraayResult:
        account = self._load_account()
        signer = str(account.address)
        requested = (from_address or '').strip()
        if requested and requested.lower() != signer.lower():
            raise SpraayValidationError(
                'from_address does not match the configured signer (PEAQ_SPRAAY_PRIVATE_KEY)'
            )

        w3 = self.w3
        chain_id = int(w3.eth.chain_id)
        if chain_id != self._chain_id:
            raise RuntimeError(f'RPC chain_id {chain_id} does not match configured chain_id {self._chain_id}')

        spraay = self._spraay()
        if bool(spraay.functions.paused().call()):
            return SpraayResult(ok=False, data={}, error='Spraay contract is paused')

        fee_bps = int(spraay.functions.feeBps().call())
        total = sum(raw_amounts)
        total_cost = int(spraay.functions.calculateTotalCost(total).call())
        fee = total_cost - total

        erc20 = self._erc20(token)
        balance = int(erc20.functions.balanceOf(signer).call())
        allowance = int(erc20.functions.allowance(signer, spraay.address).call())
        needs_approval = allowance < total_cost
        floor = spray_gas_floor(len(recipients))

        details: Dict[str, Any] = {
            'mode': mode,
            'from_address': signer,
            'token': token,
            'decimals': decimals,
            'fee_bps': fee_bps,
            'recipient_count': len(recipients),
            'recipients': [
                {'address': a, 'amount_raw': str(amt), 'amount': format_amount(amt, decimals)}
                for a, amt in zip(recipients, raw_amounts)
            ],
            'total_raw': str(total),
            'total': format_amount(total, decimals),
            'fee_raw': str(fee),
            'fee': format_amount(fee, decimals),
            'total_cost_raw': str(total_cost),
            'total_cost': format_amount(total_cost, decimals),
            'balance_raw': str(balance),
            'allowance_raw': str(allowance),
            'approval_required': needs_approval,
            'approval_amount_raw': str(total_cost) if needs_approval else '0',
        }

        if balance < total_cost:
            return SpraayResult(
                ok=False,
                data=details,
                error=(
                    f'insufficient token balance: have {format_amount(balance, decimals)}, '
                    f'need {format_amount(total_cost, decimals)}'
                ),
            )

        approve_fn = erc20.functions.approve(spraay.address, total_cost)

        if dry_run:
            if needs_approval:
                # transferFrom would revert without allowance, so the settlement cannot
                # be simulated yet; report the approval estimate and the gas floor.
                details['approval_gas_estimate'] = self._estimate_gas(approve_fn, signer, APPROVE_GAS_FLOOR)
                details['settle_gas_estimate'] = floor
                details['simulated'] = False
            else:
                fn.call({'from': signer})
                details['settle_gas_estimate'] = self._estimate_gas(fn, signer, floor)
                details['simulated'] = True
            return SpraayResult(ok=True, data={'tx_hash': '', 'status': 'dry_run', 'details': details}, error='')

        nonce = int(w3.eth.get_transaction_count(signer, 'pending'))
        gas_price = int(w3.eth.gas_price)

        if needs_approval:
            approval_hash, approval_receipt, _ = self._send(
                approve_fn, account, nonce=nonce, gas_price=gas_price, floor=APPROVE_GAS_FLOOR
            )
            details['approval_tx_hash'] = approval_hash
            if int(_get(approval_receipt, 'status', 0)) != 1:
                return SpraayResult(ok=False, data=details, error=f'approval transaction reverted: {approval_hash}')
            nonce += 1

        # Simulate against current state to surface revert reasons before spending gas.
        fn.call({'from': signer})

        tx_hash, receipt, sent_gas_price = self._send(fn, account, nonce=nonce, gas_price=gas_price, floor=floor)
        gas_used = int(_get(receipt, 'gasUsed', 0) or 0)
        effective_gas_price = int(_get(receipt, 'effectiveGasPrice', 0) or sent_gas_price)
        details.update({
            'tx_hash': tx_hash,
            'block_number': int(_get(receipt, 'blockNumber', 0) or 0),
            'gas_used': gas_used,
            'effective_gas_price': effective_gas_price,
            'gas_cost_wei': str(gas_used * effective_gas_price),
        })
        ok = int(_get(receipt, 'status', 0)) == 1
        status = 'confirmed' if ok else 'reverted'
        return SpraayResult(
            ok=ok,
            data={'tx_hash': tx_hash, 'status': status, 'details': details},
            error='' if ok else f'settlement transaction reverted: {tx_hash}',
        )


def _get(obj: Any, key: str, default: Any = None) -> Any:
    try:
        val = obj[key]
    except Exception:
        val = getattr(obj, key, default)
    return default if val is None else val


def _hex(value: Any) -> str:
    if isinstance(value, (bytes, bytearray)):
        return '0x' + bytes(value).hex()
    text = value.hex() if hasattr(value, 'hex') and not isinstance(value, str) else str(value)
    return text if text.startswith('0x') else '0x' + text


def _err(e: Exception) -> str:
    msg = str(e) or e.__class__.__name__
    return msg
