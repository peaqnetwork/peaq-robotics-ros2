#!/usr/bin/env python3
"""
Demo: peaq ROS2 + Spraay batch settlement (fleet payouts in USDC on peaq EVM).

This demo expects `peaq_spraay_node` to be running.

Recommended:
- Enable `spraay:` in the unified YAML config (copy example).
- Export the payer key (never put it in YAML): export PEAQ_SPRAAY_PRIVATE_KEY=0x...
- Start the node via:
    ros2 launch peaq_ros2_examples demo_spraay.launch.py config_yaml:=/ABS/PATH/peaq_robot.yaml

Fleet settlement (optional):
- PEAQ_SPRAAY_DEMO_RECIPIENTS="0xRobotA:1.25,0xRobotB:0.80,0xRobotC:2.10"
  Each entry is `address:amount` (per-robot shift earnings in USDC). If every entry
  omits `:amount`, all robots are paid PEAQ_SPRAAY_DEMO_AMOUNT (default 0.10) each.
- The settlement is a dry run unless PEAQ_SPRAAY_DEMO_EXECUTE=true.
"""

import json
import os

import rclpy
from rclpy.node import Node

from peaq_ros2_interfaces.srv import (
    SpraayBatchSettle,
    SpraayBatchSettleEqual,
    SpraayEstimateFee,
    SpraayGetContractInfo,
)


def _parse_recipients(text: str):
    entries = [e.strip() for e in (text or '').split(',') if e.strip()]
    addresses, amounts = [], []
    for entry in entries:
        addr, _, amount = entry.partition(':')
        addresses.append(addr.strip())
        amounts.append(amount.strip())
    return addresses, amounts


class _Demo(Node):
    def __init__(self) -> None:
        super().__init__('peaq_spraay_demo')
        self.info_cli = self.create_client(SpraayGetContractInfo, '/peaq_spraay_node/contract/info')
        self.fee_cli = self.create_client(SpraayEstimateFee, '/peaq_spraay_node/batch/estimate_fee')
        self.settle_cli = self.create_client(SpraayBatchSettle, '/peaq_spraay_node/batch/settle')
        self.settle_equal_cli = self.create_client(SpraayBatchSettleEqual, '/peaq_spraay_node/batch/settle_equal')

    def _call(self, cli, req):
        fut = cli.call_async(req)
        rclpy.spin_until_future_complete(self, fut)
        return fut.result()

    def run(self) -> int:
        if not self.info_cli.wait_for_service(timeout_sec=10.0):
            self.get_logger().error('Service not available: /peaq_spraay_node/contract/info')
            return 2

        # 1) Contract state (fee is read live from chain)
        info = self._call(self.info_cli, SpraayGetContractInfo.Request())
        if not info or not info.success:
            self.get_logger().error(f'ContractInfo failed: {getattr(info, "error", "")}')
            return 3
        self.get_logger().info(
            f'Spraay contract={info.contract_address} fee_bps={info.fee_bps} '
            f'paused={info.paused} usdc={info.usdc_address}'
        )

        # 2) Fee quote for an example end-of-shift fleet payout
        freq = SpraayEstimateFee.Request()
        freq.total_amount = '100'
        fee = self._call(self.fee_cli, freq)
        if not fee or not fee.success:
            self.get_logger().error(f'EstimateFee failed: {getattr(fee, "error", "")}')
            return 4
        self.get_logger().info(
            f'Paying 100 USDC across the fleet costs {fee.total_with_fee} USDC '
            f'(fee {fee.fee_amount} USDC @ {fee.fee_bps} bps) in ONE transaction'
        )

        # 3) Optional: settle the fleet in one transaction (dry run by default)
        addresses, amounts = _parse_recipients(os.getenv('PEAQ_SPRAAY_DEMO_RECIPIENTS', ''))
        if not addresses:
            self.get_logger().info('Skipping settlement (set PEAQ_SPRAAY_DEMO_RECIPIENTS to try one).')
            return 0

        if any(amounts) and not all(amounts):
            self.get_logger().error('PEAQ_SPRAAY_DEMO_RECIPIENTS: give an amount for every robot or for none.')
            return 5

        dry_run = os.getenv('PEAQ_SPRAAY_DEMO_EXECUTE', 'false').lower() != 'true'
        if all(amounts):
            req = SpraayBatchSettle.Request()
            req.recipients_json = json.dumps(
                [{'address': a, 'amount': amt} for a, amt in zip(addresses, amounts)]
            )
            req.token = ''
            req.dry_run = dry_run
            res = self._call(self.settle_cli, req)
        else:
            req = SpraayBatchSettleEqual.Request()
            req.recipients_json = json.dumps(addresses)
            req.amount_per_recipient = os.getenv('PEAQ_SPRAAY_DEMO_AMOUNT', '0.10')
            req.token = ''
            req.dry_run = dry_run
            res = self._call(self.settle_equal_cli, req)

        if not res or not res.success:
            self.get_logger().error(f'Settlement failed: {getattr(res, "error", "")}')
            if res and res.details_json:
                self.get_logger().error(f'details={res.details_json}')
            return 5

        details = json.loads(res.details_json or '{}')
        self.get_logger().info(
            f'Settlement status={res.status} tx_hash={res.tx_hash or "-"} '
            f'robots={details.get("recipient_count")} total={details.get("total")} '
            f'fee={details.get("fee")} total_cost={details.get("total_cost")}'
        )
        return 0


def main() -> None:
    rclpy.init()
    node = _Demo()
    try:
        code = node.run()
    finally:
        try:
            node.destroy_node()
        except Exception:
            pass
        rclpy.shutdown()
    raise SystemExit(code)


if __name__ == '__main__':
    main()
