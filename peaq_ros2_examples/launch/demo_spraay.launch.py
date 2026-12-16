"""
Launch file for Spraay batch settlement demo (peaq EVM USDC, 1-to-N payouts).

This starts:
- peaq_spraay_node (ROS2 services wrapping the Spraay contract via web3.py)

The signing key is read only from env PEAQ_SPRAAY_PRIVATE_KEY (never from YAML or params).

You should point it to the unified config YAML (peaq_robot.yaml / peaq_robot.example.yaml copy):
  export PEAQ_SPRAAY_PRIVATE_KEY=0x...
  ros2 launch peaq_ros2_examples demo_spraay.launch.py config_yaml:=/work/peaq_ros2_examples/config/peaq_robot.yaml
"""

import os
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node


def generate_launch_description():
    config_yaml_arg = DeclareLaunchArgument(
        'config_yaml',
        default_value=os.getenv('PEAQ_ROS2_CONFIG_YAML', ''),
        description='Path to unified YAML config (passed as config.yaml_path)',
    )

    spraay_node = Node(
        package='peaq_ros2_spraay',
        executable='spraay_node',
        name='peaq_spraay_node',
        output='screen',
        parameters=[{
            'config.yaml_path': LaunchConfiguration('config_yaml'),
        }],
        arguments=['--ros-args', '--enable-rosout-logs'],
    )

    ld = LaunchDescription()
    ld.add_action(config_yaml_arg)
    ld.add_action(spraay_node)
    return ld
