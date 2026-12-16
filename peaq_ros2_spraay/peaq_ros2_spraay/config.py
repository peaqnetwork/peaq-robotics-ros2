"""
Config loading for peaq_ros2_spraay.

This repo's convention:
- Support ROS params (launch/CLI)
- Optional unified YAML overlay via param `config.yaml_path`
- Env var fallbacks (similar to peaq_ros2_core / peaq_ros2_tether)

The signing key is NEVER read from YAML or ROS params. It is loaded only from
the `PEAQ_SPRAAY_PRIVATE_KEY` env var (see `load_private_key_from_env`).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Dict

try:
    import yaml  # type: ignore

    _HAS_YAML = True
except Exception:
    _HAS_YAML = False


# Live, Sourcify-verified Spraay deployment on peaq mainnet.
DEFAULT_RPC_URL = 'https://peaq.api.onfinality.io/public'
DEFAULT_CHAIN_ID = 3338
DEFAULT_CONTRACT_ADDRESS = '0x08fA5D1c16CD6E2a16FC0E4839f262429959E073'
DEFAULT_USDC_ADDRESS = '0xbbA60da06c2c5424f03f7434542280FCAd453d10'
DEFAULT_USDC_DECIMALS = 6

PRIVATE_KEY_ENV = 'PEAQ_SPRAAY_PRIVATE_KEY'


def _expand(path: str) -> str:
    return os.path.expanduser(path or '').strip()


@dataclass(frozen=True)
class SpraayConfig:
    enabled: bool
    evm_rpc_url: str
    chain_id: int
    contract_address: str
    usdc_address: str
    usdc_decimals: int


def load_private_key_from_env() -> str:
    """Return the signing key from env (empty string if unset)."""
    return os.getenv(PRIVATE_KEY_ENV, '').strip()


def load_spraay_config_from_params(params: Dict[str, Any]) -> SpraayConfig:
    """
    Load spraay config from ROS params + unified YAML overlay.

    YAML format (top-level):
    spraay:
      enabled: true
      evm:
        rpc_url: "https://..."
        chain_id: 3338
      contract:
        address: "0x..."
      usdc:
        address: "0x..."
        decimals: 6
    """

    # Defaults from env (explicit so behavior is predictable in Docker/robots)
    enabled = os.getenv('PEAQ_SPRAAY_ENABLED', 'false').lower() == 'true'
    evm_rpc_url = os.getenv('PEAQ_SPRAAY_EVM_RPC', DEFAULT_RPC_URL).strip()
    contract_address = os.getenv('PEAQ_SPRAAY_CONTRACT', DEFAULT_CONTRACT_ADDRESS).strip()
    usdc_address = os.getenv('PEAQ_SPRAAY_USDC', DEFAULT_USDC_ADDRESS).strip()
    try:
        chain_id = int(os.getenv('PEAQ_SPRAAY_CHAIN_ID', str(DEFAULT_CHAIN_ID)))
    except Exception:
        chain_id = DEFAULT_CHAIN_ID
    try:
        usdc_decimals = int(os.getenv('PEAQ_SPRAAY_USDC_DECIMALS', str(DEFAULT_USDC_DECIMALS)))
    except Exception:
        usdc_decimals = DEFAULT_USDC_DECIMALS

    # Overlay from ROS params (flat)
    def _get_bool(key: str, cur: bool) -> bool:
        if key not in params:
            return cur
        return bool(params[key])

    def _get_str(key: str, cur: str) -> str:
        if key not in params:
            return cur
        return str(params[key]).strip()

    def _get_int(key: str, cur: int) -> int:
        if key not in params:
            return cur
        try:
            return int(params[key])
        except Exception:
            return cur

    enabled = _get_bool('spraay.enabled', enabled)
    evm_rpc_url = _get_str('spraay.evm.rpc_url', evm_rpc_url)
    chain_id = _get_int('spraay.evm.chain_id', chain_id)
    contract_address = _get_str('spraay.contract.address', contract_address)
    usdc_address = _get_str('spraay.usdc.address', usdc_address)
    usdc_decimals = _get_int('spraay.usdc.decimals', usdc_decimals)

    # Unified YAML overlay (preferred in this repo)
    yaml_path = str(params.get('config.yaml_path') or os.getenv('PEAQ_ROS2_CONFIG_YAML', '')).strip()
    if yaml_path:
        if not _HAS_YAML:
            raise RuntimeError('PyYAML is required to load config.yaml_path for peaq_ros2_spraay')
        with open(_expand(yaml_path), 'r') as f:
            data = yaml.safe_load(f) or {}
        spraay = data.get('spraay', {}) or {}
        if isinstance(spraay, dict):
            enabled = bool(spraay.get('enabled', enabled))
            evm = spraay.get('evm', {}) or {}
            if isinstance(evm, dict):
                evm_rpc_url = str(evm.get('rpc_url', evm_rpc_url)).strip()
                try:
                    chain_id = int(evm.get('chain_id', chain_id))
                except Exception:
                    pass
            contract = spraay.get('contract', {}) or {}
            if isinstance(contract, dict):
                contract_address = str(contract.get('address', contract_address)).strip()
            usdc = spraay.get('usdc', {}) or {}
            if isinstance(usdc, dict):
                usdc_address = str(usdc.get('address', usdc_address)).strip()
                try:
                    usdc_decimals = int(usdc.get('decimals', usdc_decimals))
                except Exception:
                    pass

    return SpraayConfig(
        enabled=enabled,
        evm_rpc_url=evm_rpc_url,
        chain_id=chain_id,
        contract_address=contract_address,
        usdc_address=usdc_address,
        usdc_decimals=usdc_decimals,
    )
