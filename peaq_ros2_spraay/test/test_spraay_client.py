"""Tests for the Spraay batch settlement client (no network access)."""

import json

import pytest

from peaq_ros2_spraay.config import (
    DEFAULT_CHAIN_ID,
    DEFAULT_CONTRACT_ADDRESS,
    DEFAULT_USDC_ADDRESS,
    PRIVATE_KEY_ENV,
    load_private_key_from_env,
    load_spraay_config_from_params,
)
from peaq_ros2_spraay.spraay_client import (
    MAX_RECIPIENTS,
    SpraayClient,
    SpraayValidationError,
    buffered_gas,
    calculate_fee,
    calculate_total_cost,
    format_amount,
    parse_address_list_json,
    parse_amount,
    parse_recipients_json,
    spray_gas_floor,
    validate_recipients,
)


def _addr(i: int) -> str:
    return '0x' + format(i, '040x')


# ---------------------------------------------------------------------------
# Fee math (must match SprayContract: fee = amount * feeBps / 10000, charged on top)
# ---------------------------------------------------------------------------

def test_fee_matches_contract_math_at_30_bps():
    assert calculate_fee(1_000_000, 30) == 3_000  # 1 USDC -> 0.003 USDC
    assert calculate_total_cost(1_000_000, 30) == 1_003_000
    assert calculate_fee(100_000_000, 30) == 300_000  # 100 USDC -> 0.30 USDC


def test_fee_rounds_down_like_solidity():
    assert calculate_fee(333, 30) == 0  # 333 * 30 / 10000 = 0.999
    assert calculate_fee(334, 30) == 1
    assert calculate_total_cost(333, 30) == 333


def test_fee_follows_live_fee_bps():
    assert calculate_fee(1_000_000, 0) == 0
    assert calculate_fee(1_000_000, 500) == 50_000  # MAX_FEE_BPS


# ---------------------------------------------------------------------------
# Amount parsing
# ---------------------------------------------------------------------------

def test_parse_amount_human_decimals():
    assert parse_amount('1.25', 6) == 1_250_000
    assert parse_amount('0.000001', 6) == 1
    assert parse_amount(2, 6) == 2_000_000
    assert format_amount(1_250_000, 6) == '1.25'
    assert format_amount(1_003_000, 6) == '1.003'
    assert format_amount(0, 6) == '0'


@pytest.mark.parametrize('bad', ['0', '-1', '', 'abc', 'NaN', 'inf', '0.0000001', None, True])
def test_parse_amount_rejects_bad_values(bad):
    with pytest.raises(SpraayValidationError):
        parse_amount(bad, 6)


# ---------------------------------------------------------------------------
# Recipient validation
# ---------------------------------------------------------------------------

def test_validate_recipients_accepts_valid_batch():
    validate_recipients([_addr(1), _addr(2)], [1, 2])


def test_validate_recipients_max_count():
    addrs = [_addr(i + 1) for i in range(MAX_RECIPIENTS)]
    validate_recipients(addrs, [1] * MAX_RECIPIENTS)
    addrs.append(_addr(MAX_RECIPIENTS + 1))
    with pytest.raises(SpraayValidationError, match='too many recipients'):
        validate_recipients(addrs, [1] * len(addrs))


def test_validate_recipients_empty():
    with pytest.raises(SpraayValidationError, match='at least one'):
        validate_recipients([], [])


def test_validate_recipients_zero_address():
    with pytest.raises(SpraayValidationError, match='zero address'):
        validate_recipients(['0x' + '0' * 40], [1])


def test_validate_recipients_zero_amount():
    with pytest.raises(SpraayValidationError, match='greater than zero'):
        validate_recipients([_addr(1)], [0])


def test_validate_recipients_duplicates_case_insensitive():
    a = '0x' + 'ab' * 20
    with pytest.raises(SpraayValidationError, match='duplicate'):
        validate_recipients([a, a.upper().replace('0X', '0x')], [1, 1])


def test_validate_recipients_bad_address():
    with pytest.raises(SpraayValidationError, match='invalid recipient'):
        validate_recipients(['0x1234'], [1])


def test_parse_recipients_json():
    text = json.dumps([
        {'address': _addr(1), 'amount': '1.25'},
        {'address': _addr(2), 'amount': 0.5},
    ])
    addrs, amounts = parse_recipients_json(text)
    assert addrs == [_addr(1), _addr(2)]
    assert amounts == ['1.25', '0.5']


@pytest.mark.parametrize('text', ['', 'not json', '{}', '[1]', '[{"address": "0x00"}]'])
def test_parse_recipients_json_rejects_bad_shapes(text):
    with pytest.raises(SpraayValidationError):
        parse_recipients_json(text)


def test_parse_address_list_json():
    assert parse_address_list_json(json.dumps([_addr(1), _addr(2)])) == [_addr(1), _addr(2)]
    with pytest.raises(SpraayValidationError):
        parse_address_list_json('[1, 2]')


# ---------------------------------------------------------------------------
# Gas policy
# ---------------------------------------------------------------------------

def test_buffered_gas_multiplier_and_floor():
    assert buffered_gas(100_000, 50_000) == 150_000
    assert buffered_gas(3, 1) == 5  # rounds up
    assert buffered_gas(0, 77_000) == 77_000
    assert buffered_gas(None, 77_000) == 77_000
    assert spray_gas_floor(2) > spray_gas_floor(1)


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

def test_config_defaults_point_at_live_deployment(monkeypatch):
    for key in ('PEAQ_SPRAAY_ENABLED', 'PEAQ_SPRAAY_EVM_RPC', 'PEAQ_SPRAAY_CONTRACT',
                'PEAQ_SPRAAY_USDC', 'PEAQ_SPRAAY_CHAIN_ID', 'PEAQ_SPRAAY_USDC_DECIMALS',
                'PEAQ_ROS2_CONFIG_YAML'):
        monkeypatch.delenv(key, raising=False)
    cfg = load_spraay_config_from_params({})
    assert cfg.enabled is False
    assert cfg.chain_id == DEFAULT_CHAIN_ID == 3338
    assert cfg.contract_address == DEFAULT_CONTRACT_ADDRESS
    assert cfg.usdc_address == DEFAULT_USDC_ADDRESS
    assert cfg.usdc_decimals == 6


def test_config_from_params(monkeypatch):
    monkeypatch.delenv('PEAQ_ROS2_CONFIG_YAML', raising=False)
    cfg = load_spraay_config_from_params({
        'spraay.enabled': True,
        'spraay.evm.rpc_url': ' https://rpc.example ',
        'spraay.evm.chain_id': 3338,
        'spraay.usdc.decimals': '6',
    })
    assert cfg.enabled is True
    assert cfg.evm_rpc_url == 'https://rpc.example'
    assert cfg.usdc_decimals == 6


def test_config_yaml_overlay(tmp_path, monkeypatch):
    monkeypatch.delenv('PEAQ_ROS2_CONFIG_YAML', raising=False)
    yaml_path = tmp_path / 'peaq_robot.yaml'
    yaml_path.write_text(
        'spraay:\n'
        '  enabled: true\n'
        '  evm:\n'
        '    rpc_url: "https://peaq.api.onfinality.io/public"\n'
        '  contract:\n'
        f'    address: "{DEFAULT_CONTRACT_ADDRESS}"\n'
        '  usdc:\n'
        f'    address: "{DEFAULT_USDC_ADDRESS}"\n'
        '    decimals: 6\n',
        encoding='utf-8',
    )
    cfg = load_spraay_config_from_params({'config.yaml_path': str(yaml_path), 'spraay.enabled': False})
    assert cfg.enabled is True
    assert cfg.evm_rpc_url == 'https://peaq.api.onfinality.io/public'
    assert cfg.contract_address == DEFAULT_CONTRACT_ADDRESS


def test_config_ignores_private_key_in_yaml(tmp_path, monkeypatch):
    monkeypatch.delenv(PRIVATE_KEY_ENV, raising=False)
    yaml_path = tmp_path / 'peaq_robot.yaml'
    yaml_path.write_text('spraay:\n  enabled: true\n  private_key: "0xdeadbeef"\n', encoding='utf-8')
    cfg = load_spraay_config_from_params({'config.yaml_path': str(yaml_path)})
    assert not hasattr(cfg, 'private_key')
    assert load_private_key_from_env() == ''
    monkeypatch.setenv(PRIVATE_KEY_ENV, ' 0xabc ')
    assert load_private_key_from_env() == '0xabc'


# ---------------------------------------------------------------------------
# Client behavior against a fake chain (requires web3 for address checksums)
# ---------------------------------------------------------------------------

class _Call:
    def __init__(self, chain, name, args):
        self.chain, self.name, self.args = chain, name, args

    def call(self, tx=None):
        self.chain.calls.append((self.name, self.args))
        return self.chain.view(self.name, self.args)

    def estimate_gas(self, tx=None):
        return 50_000

    def build_transaction(self, tx):
        return dict(tx, data=self.name, args=self.args)


class _Functions:
    def __init__(self, chain):
        self._chain = chain

    def __getattr__(self, name):
        return lambda *args: _Call(self._chain, name, args)


class _Contract:
    def __init__(self, chain, address):
        self.address = address
        self.functions = _Functions(chain)


class _Eth:
    def __init__(self, chain):
        self.chain = chain
        self.chain_id = 3338
        self.gas_price = 100_000_000_000

    def contract(self, address, abi):
        return _Contract(self.chain, address)

    def get_transaction_count(self, addr, block):
        return 7

    def send_raw_transaction(self, raw):
        self.chain.sent.append(raw)
        return bytes([len(self.chain.sent)]) * 32

    def wait_for_transaction_receipt(self, tx_hash, timeout=None):
        # peaq may omit effectiveGasPrice -> client must fall back to gasPrice.
        return {'status': 1, 'gasUsed': 90_000, 'blockNumber': 123}


class _FakeChain:
    def __init__(self, *, paused=False, fee_bps=30, balance=10**12, allowance=0):
        self.paused, self.fee_bps, self.balance, self.allowance = paused, fee_bps, balance, allowance
        self.calls, self.sent = [], []
        self.eth = _Eth(self)

    def view(self, name, args):
        if name == 'paused':
            return self.paused
        if name == 'feeBps':
            return self.fee_bps
        if name == 'calculateTotalCost':
            return calculate_total_cost(args[0], self.fee_bps)
        if name == 'calculateFee':
            return calculate_fee(args[0], self.fee_bps)
        if name == 'balanceOf':
            return self.balance
        if name == 'allowance':
            return self.allowance
        if name == 'owner':
            return _addr(99)
        return None


class _FakeSigned:
    def __init__(self, tx):
        self.raw_transaction = tx


class _FakeAccount:
    address = _addr(42)

    @staticmethod
    def sign_transaction(tx):
        return _FakeSigned(tx)


def _client(chain, monkeypatch):
    pytest.importorskip('web3')
    client = SpraayClient(rpc_url='http://fake', private_key='0x' + '11' * 32, web3=chain)
    monkeypatch.setattr(client, '_load_account', lambda: _FakeAccount)
    return client


def test_settle_refuses_when_paused(monkeypatch):
    chain = _FakeChain(paused=True)
    res = _client(chain, monkeypatch).batch_settle('', [_addr(1)], ['1'])
    assert not res.ok
    assert 'paused' in res.error
    assert chain.sent == []


def test_settle_approval_is_bounded_to_total_cost(monkeypatch):
    chain = _FakeChain(allowance=0)
    res = _client(chain, monkeypatch).batch_settle('', [_addr(1), _addr(2)], ['1', '2.5'])
    assert res.ok, res.error
    approve_tx, spray_tx = chain.sent
    assert approve_tx['data'] == 'approve'
    assert approve_tx['args'][1] == calculate_total_cost(3_500_000, 30) == 3_510_500
    assert spray_tx['data'] == 'sprayToken'
    assert spray_tx['nonce'] == approve_tx['nonce'] + 1
    assert spray_tx['gas'] == 75_000  # 50k estimate * 1.5
    details = res.data['details']
    assert res.data['status'] == 'confirmed'
    assert details['fee'] == '0.0105'
    assert details['effective_gas_price'] == chain.eth.gas_price  # fallback used
    assert ('sprayToken', spray_tx['args']) in chain.calls  # simulated before sending


def test_settle_skips_approval_when_allowance_sufficient(monkeypatch):
    chain = _FakeChain(allowance=10**12)
    res = _client(chain, monkeypatch).batch_settle_equal('', [_addr(1), _addr(2)], '0.5')
    assert res.ok, res.error
    assert [tx['data'] for tx in chain.sent] == ['sprayEqual']


def test_settle_dry_run_does_not_broadcast(monkeypatch):
    chain = _FakeChain(allowance=0)
    res = _client(chain, monkeypatch).batch_settle('', [_addr(1)], ['1'], dry_run=True)
    assert res.ok, res.error
    assert res.data['status'] == 'dry_run'
    assert res.data['details']['approval_required'] is True
    assert chain.sent == []


def test_settle_insufficient_balance(monkeypatch):
    chain = _FakeChain(balance=1_000_000)
    res = _client(chain, monkeypatch).batch_settle('', [_addr(1)], ['1'])
    assert not res.ok
    assert 'insufficient token balance' in res.error
    assert chain.sent == []


def test_settle_rejects_mismatched_from_address(monkeypatch):
    chain = _FakeChain()
    res = _client(chain, monkeypatch).batch_settle('', [_addr(1)], ['1'], from_address=_addr(5))
    assert not res.ok
    assert 'from_address' in res.error


def test_settle_rejects_duplicates_before_chain(monkeypatch):
    chain = _FakeChain()
    res = _client(chain, monkeypatch).batch_settle('', [_addr(1), _addr(1)], ['1', '1'])
    assert not res.ok
    assert 'duplicate' in res.error
    assert chain.calls == []
