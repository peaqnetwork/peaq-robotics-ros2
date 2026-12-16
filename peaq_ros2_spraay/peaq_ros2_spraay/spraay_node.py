from __future__ import annotations

import json
from typing import Any, Dict

import rclpy
from rclpy.node import Node

from peaq_ros2_interfaces.srv import (
    SpraayBatchSettle,
    SpraayBatchSettleEqual,
    SpraayEstimateFee,
    SpraayGetContractInfo,
)

from .config import load_private_key_from_env, load_spraay_config_from_params
from .spraay_client import SpraayClient, parse_address_list_json, parse_recipients_json


# String params that hold 0x... addresses. ros2 CLI parses unquoted 0x values as numbers.
_ADDRESS_PARAMS = ('spraay.contract.address', 'spraay.usdc.address')


class SpraayNode(Node):
    """
    ROS2 node exposing Spraay batch settlement (1-to-N ERC-20/USDC payouts) on peaq EVM.

    Security invariants:
    - The signing key is loaded only from env `PEAQ_SPRAAY_PRIVATE_KEY`.
    - We never accept private keys / mnemonics over ROS services or params.
    - ERC-20 approvals are bounded to calculateTotalCost (never unlimited).
    """

    def __init__(self) -> None:
        super().__init__('peaq_spraay_node')

        # Env-derived defaults so PEAQ_SPRAAY_* env vars still apply when params are not set.
        defaults = load_spraay_config_from_params({})

        # Match existing repo pattern: allow unified YAML overlay
        self.declare_parameter('config.yaml_path', '')
        self.declare_parameter('spraay.enabled', defaults.enabled)
        self.declare_parameter('spraay.evm.rpc_url', defaults.evm_rpc_url)
        self.declare_parameter('spraay.evm.chain_id', defaults.chain_id)
        self.declare_parameter('spraay.contract.address', defaults.contract_address)
        self.declare_parameter('spraay.usdc.address', defaults.usdc_address)
        self.declare_parameter('spraay.usdc.decimals', defaults.usdc_decimals)

        # NOTE: ros2 CLI interprets unquoted 0x... values as numbers (DOUBLE).
        # Always pass addresses quoted in launch/CLI, e.g.:
        #   -p spraay.usdc.address:=\"0xabc...\"
        params: Dict[str, Any] = {}
        for name in self._parameters.keys():
            val = self.get_parameter(name).value
            if name in _ADDRESS_PARAMS and isinstance(val, float):
                try:
                    val = hex(int(val))
                except Exception:
                    val = str(val)
            params[name] = val

        self.cfg = load_spraay_config_from_params(params)

        if not self.cfg.enabled:
            self.get_logger().warn(
                'Spraay integration is disabled (spraay.enabled=false). '
                'Services will be available but will return errors until enabled.'
            )

        if not self.cfg.evm_rpc_url:
            self.get_logger().warn('spraay.evm.rpc_url is empty; all services will fail until configured.')

        private_key = load_private_key_from_env()
        if not private_key:
            self.get_logger().warn(
                'PEAQ_SPRAAY_PRIVATE_KEY is not set; read-only services work, settlement will fail.'
            )

        self._client = SpraayClient(
            rpc_url=self.cfg.evm_rpc_url,
            private_key=private_key,
            contract_address=self.cfg.contract_address,
            usdc_address=self.cfg.usdc_address,
            usdc_decimals=self.cfg.usdc_decimals,
            chain_id=self.cfg.chain_id,
        )

        # Services
        self._srv_settle = self.create_service(
            SpraayBatchSettle, '~/batch/settle', self._handle_batch_settle
        )
        self._srv_settle_equal = self.create_service(
            SpraayBatchSettleEqual, '~/batch/settle_equal', self._handle_batch_settle_equal
        )
        self._srv_estimate = self.create_service(
            SpraayEstimateFee, '~/batch/estimate_fee', self._handle_estimate_fee
        )
        self._srv_info = self.create_service(
            SpraayGetContractInfo, '~/contract/info', self._handle_contract_info
        )

        self.get_logger().info(f'peaq_spraay_node ready (contract={self.cfg.contract_address})')

    def _handle_batch_settle(self, request: SpraayBatchSettle.Request, response: SpraayBatchSettle.Response):
        if not self.cfg.enabled:
            response.success = False
            response.error = 'spraay.enabled=false'
            return response

        try:
            addresses, amounts = parse_recipients_json(request.recipients_json)
        except ValueError as e:
            response.success = False
            response.error = str(e)
            return response

        res = self._client.batch_settle(
            (request.token or '').strip(),
            addresses,
            amounts,
            from_address=(request.from_address or '').strip(),
            dry_run=bool(request.dry_run),
        )
        return self._fill_settle_response(response, res)

    def _handle_batch_settle_equal(
        self, request: SpraayBatchSettleEqual.Request, response: SpraayBatchSettleEqual.Response
    ):
        if not self.cfg.enabled:
            response.success = False
            response.error = 'spraay.enabled=false'
            return response

        amount = (request.amount_per_recipient or '').strip()
        if not amount:
            response.success = False
            response.error = 'amount_per_recipient is required'
            return response

        try:
            addresses = parse_address_list_json(request.recipients_json)
        except ValueError as e:
            response.success = False
            response.error = str(e)
            return response

        res = self._client.batch_settle_equal(
            (request.token or '').strip(),
            addresses,
            amount,
            from_address=(request.from_address or '').strip(),
            dry_run=bool(request.dry_run),
        )
        return self._fill_settle_response(response, res)

    def _fill_settle_response(self, response, res):
        details = res.data.get('details', res.data) if res.data else {}
        response.tx_hash = str(res.data.get('tx_hash') or '')
        response.status = str(res.data.get('status') or ('failed' if not res.ok else ''))
        response.details_json = json.dumps(details) if details else ''
        response.success = bool(res.ok)
        response.error = res.error if not res.ok else ''
        if res.ok:
            self.get_logger().info(
                f'Spraay settlement status={response.status} tx_hash={response.tx_hash or "-"}'
            )
        else:
            self.get_logger().error(f'Spraay settlement failed: {res.error}')
        return response

    def _handle_estimate_fee(self, request: SpraayEstimateFee.Request, response: SpraayEstimateFee.Response):
        if not self.cfg.enabled:
            response.success = False
            response.error = 'spraay.enabled=false'
            return response

        total_amount = (request.total_amount or '').strip()
        if not total_amount:
            response.success = False
            response.error = 'total_amount is required'
            return response

        res = self._client.estimate_fee(total_amount)
        if not res.ok:
            response.success = False
            response.error = res.error
            return response

        response.fee_amount = str(res.data.get('fee_amount') or '')
        response.total_with_fee = str(res.data.get('total_with_fee') or '')
        response.fee_bps = int(res.data.get('fee_bps') or 0)
        response.success = True
        response.error = ''
        return response

    def _handle_contract_info(
        self, request: SpraayGetContractInfo.Request, response: SpraayGetContractInfo.Response
    ):
        if not self.cfg.enabled:
            response.success = False
            response.error = 'spraay.enabled=false'
            return response

        res = self._client.get_contract_info()
        if not res.ok:
            response.success = False
            response.error = res.error
            return response

        response.contract_address = str(res.data.get('contract_address') or '')
        response.fee_bps = int(res.data.get('fee_bps') or 0)
        response.paused = bool(res.data.get('paused'))
        response.owner = str(res.data.get('owner') or '')
        response.usdc_address = str(res.data.get('usdc_address') or '')
        response.success = True
        response.error = ''
        return response


def main(args=None) -> None:
    rclpy.init(args=args)
    node = SpraayNode()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            node.destroy_node()
        except Exception:
            pass
        try:
            if rclpy.ok():
                rclpy.shutdown()
        except Exception:
            pass
