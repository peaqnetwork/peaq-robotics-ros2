from setuptools import setup


package_name = 'peaq_ros2_spraay'


setup(
    name=package_name,
    version='0.0.1',
    packages=[package_name],
    data_files=[
        ('share/ament_index/resource_index/packages', ['resource/' + package_name]),
        ('share/' + package_name, ['package.xml']),
    ],
    install_requires=['setuptools'],
    zip_safe=True,
    author='Plagtech',
    maintainer='Plagtech',
    maintainer_email='plagtech@users.noreply.github.com',
    description='peaq ROS 2 integration with the Spraay batch settlement contract (1-to-N USDC payouts on peaq EVM).',
    license='Apache-2.0',
    tests_require=['pytest'],
    entry_points={
        'console_scripts': [
            'spraay_node = peaq_ros2_spraay.spraay_node:main',
        ],
    },
)
